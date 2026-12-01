"""Token accounting and monthly spend guard for the OpenAI scoring provider."""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta
from contextlib import contextmanager
from pathlib import Path
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_LOCK = threading.RLock()
_LAST_SUMMARY_DATE = ""
_UNRECORDED = {"score": 0.0, "rescore": 0.0, "translate": 0.0}
_PURPOSE = threading.local()

# USD per 1M tokens. Conservative fallback (gpt-5.4-mini) if the model is not listed.
_PRICES = {
    "gpt-5.4-mini": (0.75, 4.50, 0.075),
    "gpt-5.4-mini-2026-03-17": (0.75, 4.50, 0.075),
    "gpt-5.4-nano": (0.20, 1.25, 0.02),
    "gpt-5.4-nano-2026-03-17": (0.20, 1.25, 0.02),
    "gpt-5-mini": (0.25, 2.00, 0.025),
    "gpt-4.1-mini": (0.40, 1.60, 0.10),
    "gpt-4o-mini": (0.15, 0.60, 0.075),
}
_DEFAULT_PRICE = (0.75, 4.50, 0.075)


class BudgetExceeded(RuntimeError):
    """The configured monthly OpenAI budget has been reached."""


class ProviderQuota(RuntimeError):
    """The OpenAI API refused the call for billing or account quota reasons."""


class RateLimited(RuntimeError):
    """A short-lived OpenAI RPM/TPM rate limit, not a billing quota."""

    def __init__(self, message: str, retry_after: float = 15.0):
        super().__init__(message)
        try:
            delay = float(retry_after)
        except (TypeError, ValueError):
            delay = 15.0
        self.retry_after = max(1.0, min(delay, 60.0))



@contextmanager
def purpose(name: str):
    """Tag usage records (score, rescore, or translate) for spend caps."""
    previous = current_purpose()
    _PURPOSE.value = name if name in _UNRECORDED else "score"
    try:
        yield
    finally:
        _PURPOSE.value = previous


def current_purpose() -> str:
    value = getattr(_PURPOSE, "value", "score")
    return value if value in _UNRECORDED else "score"


def rescore_budget_usd() -> float:
    try:
        value = float(os.getenv("OPENAI_RESCORE_MONTHLY_BUDGET_USD", "15") or "15")
    except ValueError:
        value = 15.0
    return max(0.0, value)


def usage_log_path() -> Path:
    raw = os.getenv("OPENAI_USAGE_LOG", "").strip()
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parents[2] / "backend" / "logs" / "openai-usage.jsonl"


def monthly_budget_usd() -> float:
    try:
        value = float(os.getenv("OPENAI_MONTHLY_BUDGET_USD", "40") or "40")
    except ValueError:
        value = 40.0
    return max(0.0, value)


def estimate_cost(model: str, input_tokens: int, output_tokens: int, cached_tokens: int = 0) -> float:
    inp, out, cached = _PRICES.get(model, _DEFAULT_PRICE)
    billed_input = max(0, int(input_tokens) - max(0, int(cached_tokens)))
    return (billed_input * inp + max(0, int(output_tokens)) * out + max(0, int(cached_tokens)) * cached) / 1_000_000


def _month_prefix(now: datetime) -> str:
    return now.astimezone(_SHANGHAI).strftime("%Y-%m")


def month_spend_usd(now: datetime | None = None, purpose: str | None = None) -> float:
    path = usage_log_path()
    total = 0.0
    if path.is_file():
        prefix = _month_prefix(now or datetime.now(_SHANGHAI))
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if str(row.get("ts") or "").startswith(prefix):
                    if purpose and str(row.get("purpose") or "score") != purpose:
                        continue
                    total += float(row.get("usd") or 0)
        except OSError as exc:
            raise BudgetExceeded("OpenAI usage log is unreadable; refusing further spend") from exc
    with _LOCK:
        if purpose:
            total += _UNRECORDED.get(purpose, 0.0)
        else:
            total += sum(_UNRECORDED.values())
    return total


def _safe_month_spend(now: datetime | None = None) -> float:
    try:
        return month_spend_usd(now)
    except BudgetExceeded:
        return 0.0


def check_budget(model: str, est_input: int = 0, est_output: int = 0) -> None:
    budget = monthly_budget_usd()
    if budget <= 0:
        return
    pending = estimate_cost(model, est_input, est_output)
    spent = month_spend_usd()
    if spent + pending >= budget:
        raise BudgetExceeded(
            f"OpenAI monthly spend guard reached ({spent:.4f}+{pending:.4f} >= {budget:.2f} USD)"
        )


def ensure_rescore_budget(model: str = "", est_input: int = 4000, est_output: int = 1500) -> None:
    """Refuse backlog calls that would exceed the rescore cap or the monthly total."""
    model = (model or os.getenv("OPENAI_MODEL") or "gpt-5.4-mini").strip() or "gpt-5.4-mini"
    check_budget(model, est_input, est_output)
    cap = rescore_budget_usd()
    pending = estimate_cost(model, est_input, est_output)
    spent = month_spend_usd(purpose="rescore")
    if cap <= 0 or spent + pending >= cap:
        raise BudgetExceeded(
            f"OpenAI rescore spend guard reached ({spent:.4f}+{pending:.4f} >= {cap:.2f} USD)"
        )


def record_usage(model: str, input_tokens: int, output_tokens: int, cached_tokens: int = 0,
                 latency_ms: float = 0, news_count: int = 0) -> float:
    usd = estimate_cost(model, input_tokens, output_tokens, cached_tokens)
    now = datetime.now(_SHANGHAI)
    row = {
        "ts": now.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "model": model,
        "input_tokens": int(input_tokens),
        "output_tokens": int(output_tokens),
        "cached_tokens": int(cached_tokens),
        "usd": round(usd, 6),
        "latency_ms": round(latency_ms, 1),
        "news_count": int(news_count),
        "purpose": current_purpose(),
    }
    path = usage_log_path()
    line = json.dumps(row, ensure_ascii=True)
    kind = current_purpose()
    try:
        with _LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        _maybe_daily_summary(now, path)
    except OSError:
        with _LOCK:
            _UNRECORDED[kind] = _UNRECORDED.get(kind, 0.0) + usd
        logger.error("OpenAI usage log write failed; counted in-memory usd=%.6f", usd)
    logger.info(
        "OpenAI usage model=%s input=%d output=%d cached=%d usd=%.6f latency_ms=%.0f",
        model, input_tokens, output_tokens, cached_tokens, usd, latency_ms,
    )
    return usd


def _maybe_daily_summary(now: datetime, path: Path) -> None:
    global _LAST_SUMMARY_DATE
    today = now.strftime("%Y-%m-%d")
    yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    if _LAST_SUMMARY_DATE == today:
        return
    _LAST_SUMMARY_DATE = today
    if not path.is_file():
        return
    input_tokens = output_tokens = calls = 0
    usd = 0.0
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not str(row.get("ts") or "").startswith(yesterday):
                continue
            input_tokens += int(row.get("input_tokens") or 0)
            output_tokens += int(row.get("output_tokens") or 0)
            usd += float(row.get("usd") or 0)
            calls += 1
    except OSError:
        return
    logger.info(
        "OpenAI daily summary date=%s calls=%d input=%d output=%d usd=%.4f month_usd=%.4f budget=%.2f",
        yesterday, calls, input_tokens, output_tokens, usd, _safe_month_spend(now), monthly_budget_usd(),
    )


class RateLimiter:
    def __init__(self):
        self._lock = threading.Lock()
        self._times: list[float] = []

    def wait(self, *, deadline: float | None = None) -> None:
        try:
            limit = int(os.getenv("OPENAI_MAX_REQUESTS_PER_MINUTE", "30") or "30")
        except ValueError:
            limit = 30
        limit = max(1, limit)
        remaining = -1 if deadline is None else max(0, deadline - time.monotonic())
        if not self._lock.acquire(timeout=remaining):
            raise RateLimited("OpenAI rate limiter exceeded the request deadline", retry_after=1)
        try:
            now = time.monotonic()
            window = [t for t in self._times if now - t < 60]
            if len(window) >= limit:
                sleep_for = 60 - (now - window[0]) + 0.05
                if deadline is not None and now + sleep_for >= deadline:
                    raise RateLimited("OpenAI rate limiter exceeded the request deadline", retry_after=sleep_for)
                time.sleep(sleep_for)
                now = time.monotonic()
                window = [t for t in window if now - t < 60]
            if deadline is not None and now >= deadline:
                raise TimeoutError("OpenAI rate limiter exceeded the request deadline")
            window.append(now)
            self._times = window
        finally:
            self._lock.release()


limiter = RateLimiter()
