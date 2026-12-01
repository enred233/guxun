# GuXun Backend

The backend is a FastAPI application with a SQLite database and an in-process scheduler. It ingests public news, scores likely market impact, and serves quotes, watchlists, and digests to the Android client. This page describes the current service. The HTTP contract is [openapi.yaml](openapi.yaml). Docker and systemd installs are in [../deploy/README.md](../deploy/README.md); environment variables are summarized in [../backend/README.md](../backend/README.md).

## Layout

- `backend/app/` — FastAPI app, ingest, quotes, scoring glue, and scheduled jobs
- `backend/tests/` — pytest suite with a temporary database and fixtures
- `scoring/` — impact-scoring package, installed into the same environment
- `docs/openapi.yaml` — published API schema

A local virtualenv or the repository `Dockerfile` is enough to run it. The process listens on port 8000. `/v1/health` is unauthenticated and returns `{"status": "ok"}` when the API is up. It does not, by itself, prove that ingest or scoring has succeeded recently; use authenticated `/v1/server-info` for those details.

After `docker compose up`, open [the status and setup page](http://127.0.0.1:8000/) on the server host. The public page shows the backend version, checks health, and explains how to connect Android. It displays no secrets. The optional diagnostics form clears the password field on submit and sends the token in the `X-Api-Token` header to `/v1/diagnostics`. The browser keeps the token in memory only for that request.

## Authentication and CORS

Set `API_TOKEN` to a long random value before the service is reachable from another device. With a token configured:

- `GET /`, `HEAD /`, `/v1/health` and CORS preflight from a configured origin stay open. A preflight must include both `Origin` and `Access-Control-Request-Method`
- every other route requires the `X-Api-Token` header or a `token` query parameter

`/v1/server-info` and `/v1/diagnostics` always require a configured token. An empty token is appropriate only for a trusted loopback experiment. `CORS_ORIGINS` is a comma-separated allow-list. Leaving it empty disables browser cross-origin access.

Do not publish the API as plain HTTP on the public internet. A private VPN (for example Tailscale) or HTTPS in front of the process is the supported way to reach it from a phone away from home. See [../SECURITY.md](../SECURITY.md).

## Scheduling

On startup the app loads or migrates the SQLite file, ensures the instrument seed is present, and starts APScheduler jobs:

- news ingest on `INGEST_INTERVAL_SEC` (and a faster interval when `FAST_INGEST_INTERVAL_SEC` is set)
- scoring of newly ingested items, plus periodic rescoring of recent rows whose model or prompt version is stale
- quote refresh for the watchlist and names recently mentioned in news
- daily close collection at each market's local close
- catalog refresh at most once per day
- retention: news older than seven days is deleted

Ingest and scoring run as separate jobs so a slow model call does not block collection. If the preferred LLM is in cooldown, scoring continues with the next provider in the chain (see [SCORING.md](SCORING.md)).

## News ingest

Sources are grouped so you can switch them off without editing code:

| Toggle | Default | Typical sources |
| --- | --- | --- |
| `ENABLE_CN_FLASH_FEEDS` | on | 财联社电报, 东方财富快讯, 新浪快讯 |
| `ENABLE_GLOBAL_RSS_FEEDS` | on | Yahoo Finance, Google News, CNBC, WSJ Markets, Eastmoney news and notices, optional Finnhub |
| `ENABLE_COMMUNITY_FEEDS` | on | V2EX, Hacker News, Elite Trader |

`DISABLED_NEWS_SOURCES` accepts a comma-separated list of IDs or display names (for example `cls`, `cnbc_top`, `google_news`). Each source has its own timeout, retry, and failure counter. A single blocked or rate-limited source does not stop the others.

Set `CUSTOM_RSS_FEEDS` to `Desk|https://example.org/rss,Markets|https://example.org/atom` or `[{"name":"Markets","url":"https://example.org/atom"}]`. JSON supports literal commas. Supply direct HTTP(S) URLs without credentials. The collector rejects redirects, applies a five-second request timeout and limits each decoded body to 2 MiB. Invalid entries are logged by position. Repeated normalized URLs use the first name. Each URL has a stable `custom_rss:` ID in `/v1/diagnostics` under `sources.custom_rss_feeds`. Disable one ID or every feed with a given display name via `DISABLED_NEWS_SOURCES`. Set all three built-in news flags above to false for custom-only collection. The custom group runs every `INGEST_INTERVAL_SEC` seconds while at least one feed is enabled. Custom feeds observe cached robots.txt rules and persist Retry-After cooldowns across restarts. Relative article links resolve against the feed URL. Articles with unusable links remain visible without a source link. Display labels carry no publisher verification weight.

On upgrade, the backend checks legacy article hashes, cluster member IDs and collector metadata to recover custom attribution and queue affected live scores for recalculation. When a configured label and article origin match but a built-in feed could also have supplied the item, the backend marks it as historical RSS with uncertain attribution and gives it no independent-source credit. A shared built-in label with a third-party article link, or a historical cluster reference missing its URL or member identity, can leave too little evidence to identify the subscription. Historical score snapshots retain the scores recorded at the time.

Each ingest round inserts at most 300 new rows and reserves space for watchlist-specific stories so a burst of global headlines cannot crowd them out. Incoming items are clustered in a six-hour window when title-character bigram Jaccard is at least 0.5, or when they share a distinctive figure plus at least two entities or keywords. The highest-credibility source remains the primary row; the others are attached as `related_sources`.

These unofficial feeds exist so a self-hosted install can start quickly. They are for personal research. Review the providers' terms, and turn off anything you do not want the server to request.

## Quotes

Quote providers can be disabled with `DISABLED_QUOTE_PROVIDERS` (`tencent`, `sina`, `yahoo`, `eastmoney`, `finnhub`, or their `*_quotes` names). Live snapshots are cached for about five seconds. Tencent and Sina are queried in batches of at most 80 symbols.

The usual fallback order is:

- A-shares, domestic ETFs, and Hong Kong names: Tencent, then Sina, then Eastmoney, then Yahoo
- US names and the eight index symbols: Tencent, then Yahoo, plus Finnhub when `FINNHUB_API_KEY` is set

Volume is reported in shares and turnover in the quote currency. `delay_seconds` values are conservative estimates for free endpoints, not exchange-certified latencies (on Tencent, roughly 5 seconds for A-shares, 15 seconds for US names, and 15 minutes for Hong Kong). Intraday and daily history come from Tencent first, then Yahoo, and are cached for 60 seconds (at most 300 points). Sparkline requests share a short batch deadline so a slow symbol cannot stall the whole watchlist.

Eastmoney quote calls share a minimum 3-second interval. While that source is cooling down, the backend skips it and tries the next provider rather than blocking the request.

## Source health and circuit breaking

Outbound calls record successes and failures per source in SQLite, so a restart does not forget a cooldown. After several consecutive failures a source enters a cooling-off period that lengthens up to about 60 minutes. Authenticated `/v1/server-info` returns, for each source:

- `status`: `ok`, `degraded`, `cooling`, or `down`
- `consecutive_failures`, `last_error`, `cooldown_until`
- `error_count`, `last_success_at`

A successful call clears the consecutive-failure counter. Skipped calls (disabled, or waiting for a rate-limit slot) do not count as failures. This is the first place to look if news stops arriving or a market's quotes look stale.

## Scoring integration

`SCORER` defaults to `openai`. Configure `OPENAI_API_KEY` and, if you are not using official OpenAI, `OPENAI_BASE_URL`. `SCORER=heuristic` is fully local and needs no key. The Python package and the prompt / weight details live in [SCORING.md](SCORING.md).

The backend scores the newest incoming items first (24 per round; OpenAI batches of 4). A separate job walks recent rows whose stored version is older than the current heuristic or prompt version. `/v1/server-info` reports the currently active provider and queue depths. Each stored result keeps the `model_version` that actually produced it, so a fallback batch remains visible later.

## HTTP API

The authoritative list of routes, parameters, and schemas is [openapi.yaml](openapi.yaml). Interactive docs are at `/docs` on a running server. Once `API_TOKEN` is set, that UI also requires the token. Common routes include:

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/` | Public status and Android setup page (also supports `HEAD`) |
| `GET` | `/v1/health` | Liveness |
| `GET` | `/v1/server-info` | Version, scorer, ingest time, per-source health (token always required) |
| `GET` | `/v1/diagnostics` | Operator view of uptime, scoring usage and cooldown, source configuration and health, and SQLite storage (token always required) |
| `GET` | `/v1/market-status`, `/v1/market-overview` | Session flags and index snapshots |
| `GET` | `/v1/instruments`, `/v1/instruments/{id}` | Searchable catalog |
| `GET` / `POST` / `DELETE` | `/v1/watchlist` and `/v1/watchlist/items` | Personal watchlist |
| `POST` | `/v1/watchlist/import` | Merge up to 200 catalog IDs and report duplicates and ineligible entries |
| `GET` | `/v1/quotes`, `/v1/watchlist/quotes`, `/v1/quotes/sparklines`, `/v1/quotes/{id}/history` | Prices and charts |
| `GET` | `/v1/news`, `/v1/news/{id}` | Ranked or chronological news, including rumor state |
| `GET` | `/v1/digest` | Morning and close summaries for notifications |

Diagnostics reports whether the API token, OpenAI key, and custom OpenAI base URL are configured. The scorer model is for the preferred provider, which may be cooling down while a fallback provider is active. Monthly spend and budget are in USD for the OpenAI configuration. A `null` spend means the ledger is unavailable or the server uses another scorer. Storage reports the main database (`db_size_bytes`), write-ahead log (`wal_size_bytes`) and shared-memory file (`shm_size_bytes`) separately. An absent sidecar counts as zero. The row counts include the valid news backlog, indexed automatically on startup. `sources.enabled_news_sources` lists the enabled collectors even before their first health record.

`GET /v1/news?sort=impact` uses a short-lived, versioned cursor so a client that pages through the current ranking does not skip or repeat items when scores are updated mid-session. Time order and catalog listing keep a simple integer cursor. An expired or mismatched cursor returns HTTP 400 with `invalid_cursor`; the client should request the first page again.

## Data on disk

The default layout (local install) is:

- `backend/data/app.db` — application database (WAL mode)
- `backend/data/` — optional usage ledger, public-url file, and generated study output
- `backend/logs/backend.log` — rotating log (10 MB, five backups)

Stop the process before you copy the SQLite file, or use SQLite's online backup API. Docker Compose bind-mounts `./data` to `/app/data`.

## Tests

From the repository root, in a virtualenv that has `backend/requirements.txt` and the `scoring` package installed:

```sh
backend/.venv/bin/python -m pytest -q scoring/tests backend/tests
```

The suite uses temporary databases and checked-in fixtures and does not need a live provider key.
