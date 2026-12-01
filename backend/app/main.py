from __future__ import annotations

import logging
import os
import socket
from contextlib import asynccontextmanager
from datetime import timedelta
from math import isfinite
from pathlib import Path
from time import monotonic
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime
from starlette.exceptions import HTTPException as StarletteHTTPException
from stocknews_scoring import openai_api, openai_usage
from stocknews_scoring.llm_cli import CODEX_MODEL, KIMI_MODEL

from . import __version__
from .cn_access import mainland_access, seed_proxy_etfs
from .collectors import configured_news_sources
from .config import Settings, get_settings
from .dashboard import register_dashboard
from .daily_closes import SOURCES as DAILY_CLOSE_SOURCES, DailyCloseCollector
from .db import Database
from .digest import DigestService
from .history import HistoryService
from .indices import INDEX_INSTRUMENTS, get_index_instrument
from .instruments import load_seed, seed_watchlist
from .logging_config import configure_logging
from .market_mood import MarketMoodService
from .markets import get_market_status
from .news_store import InvalidNewsCursor, NewsFilters
from .pipeline import BackendScheduler, IngestionService
from .quotes import QuoteService
from .schemas import (
    AddWatchlistItemRequest, HealthResponse, InstrumentDetail, InstrumentListResponse, MarketOverviewResponse,
    Diagnostics, Digest, Error, MarketMood, MarketStatusResponse, NewsItem, NewsListResponse, PriceHistory,
    QuoteListResponse, ServerInfo,
    SignalStats, SparklineListResponse, WatchlistImportRequest, WatchlistImportResponse, WatchlistItem, WatchlistResponse,
)
from .security import RateLimitMiddleware, RequestSizeLimitMiddleware, TokenAuthenticationMiddleware
from .signal_stats import TrackRecords, signal_stats
from .sparklines import SparklineService
from .timeutil import isoformat, parse_datetime, utc_now
from .tls import warn_if_ca_bundle_missing

logger = logging.getLogger(__name__)


def _read_public_url(path: Path) -> str | None:
    try:
        url = urlsplit(path.read_text(encoding="utf-8").strip())
        if url.scheme in {"http", "https"} and url.hostname and url.username is None and not any(
            character.isspace() for character in url.netloc
        ):
            # The tunnel file supplies an origin. Exclude credentials and any path, query, or fragment.
            return f"{url.scheme}://{url.netloc}"
    except (OSError, ValueError):
        pass
    return None


def _offset(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        value = int(cursor)
        if value < 0 or len(cursor) > 10:
            raise ValueError
        return value
    except ValueError:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail={"error": "invalid_cursor", "message": "分页游标必须是非负整数"})


def _next_cursor(offset: int, count: int, total: int) -> str | None:
    return str(offset + count) if offset + count < total else None


def _instrument_or_404(db: Database, instrument_id: str) -> dict:
    from fastapi import HTTPException
    item = db.get_instrument(instrument_id) or get_index_instrument(instrument_id)
    if not item:
        raise HTTPException(status_code=404, detail={"error": "not_found", "message": "标的不存在"})
    return item


def create_app(
    settings: Settings | None = None,
    db: Database | None = None,
    enable_background: bool = True,
) -> FastAPI:
    started_at = monotonic()
    settings = settings or get_settings()
    database = db or Database(settings.db_path, custom_feeds=settings.custom_rss_feeds)
    records = TrackRecords(database)

    def news_items(rows: list[dict]) -> list[dict]:
        return records.attach(news_store.serialize_many(rows))

    quotes = QuoteService(database, finnhub_api_key=settings.finnhub_api_key, settings=settings)
    ingestion = IngestionService(database, quotes, settings)
    news_store = ingestion.news
    history = HistoryService(database, quotes)
    sparklines = SparklineService(history)
    mood_service = MarketMoodService(news_store, quotes)
    digest_service = DigestService(news_store, history, mood_service)
    scheduler = BackendScheduler(database, ingestion)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal started_at
        started_at = monotonic()
        load_seed(database)
        seed_proxy_etfs(database)
        seed_watchlist(database)
        if enable_background:
            configure_logging()
            warn_if_ca_bundle_missing()
            DailyCloseCollector(database).register(scheduler.scheduler)
            scheduler.start()
        try:
            yield
        finally:
            scheduler.shutdown()
            sparklines.close()
            quotes.close()

    app = FastAPI(title="Stock News App API", version=__version__, lifespan=lifespan)
    register_dashboard(app)
    app.state.db = database
    app.state.settings = settings
    app.state.quotes = quotes
    app.state.ingestion = ingestion
    app.state.news = news_store
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware, allow_origins=list(settings.cors_origins), allow_credentials=False,
            allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
            allow_headers=["X-Api-Token", "Content-Type"],
        )
    app.add_middleware(RequestSizeLimitMiddleware)
    app.add_middleware(GZipMiddleware, minimum_size=500)
    app.add_middleware(TokenAuthenticationMiddleware, token=settings.api_token, cors_origins=settings.cors_origins)
    app.add_middleware(RateLimitMiddleware)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        if isinstance(exc.detail, dict):
            content = exc.detail
        else:
            code = {404: "not_found", 400: "bad_request", 401: "unauthorized", 409: "already_exists"}.get(exc.status_code, "http_error")
            content = {"error": code, "message": str(exc.detail)}
        return JSONResponse(status_code=exc.status_code, content=content, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        if request.url.path.endswith("/v1/watchlist/import") and any(
            e["type"] == "too_long" and e["loc"] == ("body", "items") for e in exc.errors()
        ):
            return JSONResponse(status_code=422, content={"error": "watchlist_import_too_large", "message": "每批最多导入 200 个标的"})
        return JSONResponse(status_code=422, content={"error": "validation_error", "message": "请求参数不符合接口要求"})

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception):
        logger.error(
            "Unhandled request error at %s", request.url.path,
            exc_info=(type(exc), exc, exc.__traceback__),
        )
        return JSONResponse(status_code=500, content={"error": "internal_error", "message": "服务器内部错误"})

    @app.get("/v1/health", response_model=HealthResponse, tags=["meta"])
    def health() -> dict:
        return {"status": "ok", "time": isoformat(utc_now())}

    @app.get("/v1/market-status", response_model=MarketStatusResponse, tags=["meta"])
    def market_status() -> dict:
        return {"markets": get_market_status(database)}

    @app.get("/v1/market-overview", response_model=MarketOverviewResponse, tags=["quotes"])
    def market_overview() -> dict:
        return {
            "indices": quotes.get_quotes(INDEX_INSTRUMENTS),
            "markets": get_market_status(database),
            "as_of": isoformat(utc_now()),
        }

    @app.get("/v1/market-mood", response_model=MarketMood, tags=["news"])
    def market_mood() -> dict:
        return mood_service.get()

    @app.get("/v1/signal-stats", response_model=SignalStats, tags=["news"])
    def signal_statistics(min_impact: float = Query(70, ge=0, le=100)) -> dict:
        return signal_stats(database, min_impact)

    @app.get("/v1/digest", response_model=Digest, tags=["news"])
    def daily_digest(kind: Literal["morning", "close"], market: Literal["A"] = "A") -> dict:
        digest = digest_service.get(kind)
        if digest is None:
            raise HTTPException(404, detail={"error": "digest_unavailable", "message": "当日简报尚未发布或休市"})
        return digest

    @app.get("/v1/instruments", response_model=InstrumentListResponse, tags=["instruments"])
    def instruments(
        q: str | None = Query(None, max_length=200),
        market: Literal["A", "HK", "US"] | None = None,
        limit: int = Query(20, ge=1, le=100),
        cursor: str | None = Query(None, max_length=10),
    ) -> dict:
        offset = _offset(cursor)
        items, total = database.list_instruments(q, market, limit, offset)
        return {"items": items, "next_cursor": _next_cursor(offset, len(items), total)}

    @app.get("/v1/instruments/{instrument_id}", response_model=InstrumentDetail, tags=["instruments"])
    def instrument(instrument_id: str) -> dict:
        item = _instrument_or_404(database, instrument_id)
        return {**item, "cn_access": mainland_access(item)}

    @app.get("/v1/watchlist", response_model=WatchlistResponse, tags=["watchlist"])
    def watchlist() -> dict:
        return {"items": database.list_watchlist()}

    @app.post("/v1/watchlist/items", response_model=WatchlistItem, status_code=201, tags=["watchlist"])
    def add_watchlist_item(body: AddWatchlistItemRequest) -> dict:
        result = database.import_watchlist([body.instrument_id])
        if result["invalid"]:
            reason = result["invalid"][0]["error"]
            messages = {"not_found": "标的不存在", "not_stock_connect": "该港股不在港股通范围内", "not_tradable": "该标的不可加入自选"}
            raise HTTPException(404 if reason == "not_found" else 422, {"error": reason, "message": messages[reason]})
        if not result["added"]:
            raise HTTPException(409, {"error": "already_exists", "message": "已在自选中"})
        return result["items"][0]

    @app.post("/v1/watchlist/import", response_model=WatchlistImportResponse, tags=["watchlist"],
              responses={401: {"model": Error}, 422: {"model": Error}})
    def import_watchlist(body: WatchlistImportRequest) -> dict:
        return database.import_watchlist(body.instrument_ids())

    @app.delete("/v1/watchlist/items/{instrument_id}", status_code=204, tags=["watchlist"])
    def remove_watchlist_item(instrument_id: str) -> Response:
        from fastapi import HTTPException
        if not database.remove_watchlist(instrument_id.upper()):
            raise HTTPException(status_code=404, detail={"error": "not_found", "message": "标的不在自选中"})
        return Response(status_code=204)

    @app.get("/v1/watchlist/quotes", response_model=QuoteListResponse, tags=["quotes"])
    def watchlist_quotes() -> dict:
        instruments = [row["instrument"] for row in database.list_watchlist()]
        return {"items": quotes.get_quotes(instruments), "as_of": isoformat(utc_now())}

    @app.get("/v1/quotes", response_model=QuoteListResponse, tags=["quotes"])
    def quote_list(instrument_ids: str = Query(..., max_length=2000)) -> dict:
        from fastapi import HTTPException
        ids = list(dict.fromkeys(value.strip().upper() for value in instrument_ids.split(",") if value.strip()))
        if not ids or len(ids) > 100:
            raise HTTPException(status_code=400, detail={"error": "bad_request", "message": "instrument_ids 需包含 1–100 个标的"})
        catalog = database.get_instruments(ids)
        items = []
        for instrument_id in ids:
            item = catalog.get(instrument_id) or get_index_instrument(instrument_id)
            if not item:
                raise HTTPException(status_code=404, detail={"error": "not_found", "message": "标的不存在"})
            items.append(item)
        return {"items": quotes.get_quotes(items), "as_of": isoformat(utc_now())}

    @app.get("/v1/quotes/sparklines", response_model=SparklineListResponse, tags=["quotes"])
    def quote_sparklines(ids: str = Query(..., max_length=2000)) -> dict:
        instruments = list(dict.fromkeys(value.strip().upper() for value in ids.split(",") if value.strip()))
        if not 1 <= len(instruments) <= 30:
            raise HTTPException(status_code=400, detail={"error": "bad_request", "message": "ids 需包含 1–30 个标的"})
        return sparklines.get(instruments)

    @app.get("/v1/quotes/{instrument_id}/history", response_model=PriceHistory, tags=["quotes"])
    def quote_history(
        instrument_id: str,
        range_name: Literal["1d", "5d", "1m", "6m", "1y"] = Query("1d", alias="range"),
    ) -> dict:
        item = _instrument_or_404(database, instrument_id)
        return history.get_history(item, range_name)

    @app.get("/v1/server-info", response_model=ServerInfo, tags=["meta"])
    def server_info() -> dict:
        addresses = set()
        try:
            addresses.update(socket.gethostbyname_ex(socket.gethostname())[2])
        except OSError:
            pass
        addresses.add("127.0.0.1")
        scorer, cooldown = ingestion.scorer_status()
        now = utc_now()
        configured = configured_news_sources(database.list_watchlist(), settings.finnhub_api_key, settings=settings)
        quote_sources = {"tencent_quotes", "sina_quotes", "eastmoney_quotes", "yahoo_quotes"}
        if settings.finnhub_api_key:
            quote_sources.add("finnhub_quotes")
        configured.update(source for source in quote_sources if settings.quote_provider_enabled(source))
        configured.update({
            "tencent_history", "yahoo_history",
            "calendar:a-share:sina", *DAILY_CLOSE_SOURCES.values(), "instruments_sse_southbound",
            "instruments_szse_southbound", "instruments_sse_main", "instruments_sse_star", "instruments_szse_a",
            "instruments_bse", "instruments_nasdaq_symbols", "instruments_nasdaq_screener",
        })
        return {
            "version": __version__, "public_url": _read_public_url(settings.public_url_file),
            "lan_urls": [f"http://{address}:8000" for address in sorted(addresses)],
            "scorer": scorer, "scorer_cooldown_seconds": cooldown,
            "rescore_queue_length": news_store.rescore_count(include_llm_pending=settings.scorer != "heuristic"),
            "ingest_intervals": settings.enabled_ingest_intervals,
            "scorer_counts_6h": database.scorer_counts_since(isoformat(now - timedelta(hours=6)), isoformat(now)),
            "translation_queue_length": news_store.translation_count(),
            "sources": database.source_health(configured), "last_ingest_at": database.get_meta("last_ingest_at"),
            "news_count_24h": news_store.count_24h(),
        }

    @app.get("/v1/diagnostics", response_model=Diagnostics, tags=["meta"], responses={401: {"model": Error}})
    def diagnostics() -> dict:
        active, cooldown = ingestion.scorer_status()
        model = {"codex": CODEX_MODEL, "kimi": KIMI_MODEL}.get(settings.scorer)
        monthly_usage = monthly_budget = None
        if settings.scorer == "openai":
            model = openai_api.openai_model()
            budget = openai_usage.monthly_budget_usd()
            monthly_budget = budget if isfinite(budget) else None
            try:
                spend = openai_usage.month_spend_usd()
            except (openai_usage.BudgetExceeded, AttributeError, TypeError, ValueError):
                # The ledger may be unreadable or contain malformed records.
                pass
            else:
                if isfinite(spend) and spend >= 0:
                    monthly_usage = spend

        return {
            "version": __version__,
            "uptime_seconds": int(monotonic() - started_at),
            "token_configured": bool(settings.api_token),
            "scorer": {
                "preferred_provider": settings.scorer,
                "active_provider": active,
                "model": model,
                "base_url_configured": bool(os.getenv("OPENAI_BASE_URL", "").strip()),
                "api_key_configured": bool(os.getenv("OPENAI_API_KEY", "").strip()),
                "cooldown_remaining_seconds": cooldown,
                "monthly_usage_usd": monthly_usage,
                "monthly_budget_usd": monthly_budget,
            },
            "sources": {
                "enable_cn_flash_feeds": settings.enable_cn_flash_feeds,
                "enable_global_rss_feeds": settings.enable_global_rss_feeds,
                "enable_community_feeds": settings.enable_community_feeds,
                "custom_rss_feeds": [{"id": feed.source_id, "name": feed.name} for feed in settings.custom_rss_feeds],
                "enabled_news_sources": sorted(configured_news_sources(database.list_watchlist(), settings.finnhub_api_key, settings=settings)),
                "disabled_news_sources": sorted(settings.disabled_news_sources),
                "disabled_quote_providers": sorted(settings.disabled_quote_providers),
                "health": database.source_health(),
            },
            "storage": database.storage_stats(),
        }

    @app.get("/v1/news", response_model=NewsListResponse, tags=["news"],
             responses={400: {"description": "游标无效或已过期，请刷新首页"}})
    def news_list(
        market: Literal["A", "HK", "US"] | None = None,
        instrument_id: str | None = Query(None, max_length=32),
        watchlist_only: bool = False,
        include_rumors: bool = True,
        min_impact: float | None = Query(None, ge=0, le=100),
        hours: int = Query(24, ge=1, le=168),
        sort: Literal["impact", "time"] = "impact",
        limit: int = Query(20, ge=1, le=100),
        cursor: str | None = Query(None, max_length=64),
    ) -> dict:
        instrument_id = instrument_id.upper() if instrument_id else None
        if sort == "impact":
            version, separator, position = (cursor or "").partition(".")
            if separator and (len(version) != 24 or not position.isdecimal()):
                raise HTTPException(400, detail={"error": "invalid_cursor", "message": "影响榜分页游标无效"})
            filters = NewsFilters(hours, market, instrument_id, watchlist_only, include_rumors, min_impact)
            try:
                rows, next_cursor = news_store.impact_page(
                    filters, limit, _offset(position if separator else cursor), version if separator else None)
            except InvalidNewsCursor:
                raise HTTPException(400, detail={"error": "invalid_cursor", "message": "影响榜游标已失效，请刷新首页"})
            return {"items": news_items(rows), "next_cursor": next_cursor}
        offset = _offset(cursor)
        rows, total = news_store.list_news(
            hours=hours, sort=sort, limit=limit, offset=offset, market=market,
            instrument_id=instrument_id,
            watchlist_only=watchlist_only, include_rumors=include_rumors,
            min_impact=min_impact,
        )
        return {"items": news_items(rows), "next_cursor": _next_cursor(offset, len(rows), total)}

    @app.get("/v1/news/alerts", response_model=NewsListResponse, tags=["news"])
    def news_alerts(since: AwareDatetime, min_impact: float = Query(75, ge=0, le=100),
                    watchlist_only: bool = True, cursor: str | None = Query(None, max_length=256)) -> dict:
        after = None
        if cursor is not None:
            stamp, _, key = cursor.partition("|")
            try:
                if not key or not stamp.endswith("Z"):
                    raise ValueError
                after = (isoformat(parse_datetime(stamp)).rstrip("Z"), key)
            except ValueError:
                raise HTTPException(400, detail={"error": "invalid_cursor", "message": "提醒分页游标无效"})
        rows, next_cursor = news_store.alerts(since, min_impact, watchlist_only, after)
        return {"items": news_store.serialize_many(rows), "next_cursor": next_cursor}

    @app.get("/v1/news/{news_id}", response_model=NewsItem, tags=["news"])
    def news_item(news_id: str) -> dict:
        from fastapi import HTTPException
        row = news_store.get_news(news_id)
        if not row:
            raise HTTPException(status_code=404, detail={"error": "not_found", "message": "新闻不存在或尚未评分"})
        return news_items([row])[0]

    return app


app = create_app()
