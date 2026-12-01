# GuXun Backend

FastAPI + SQLite service for personal self-hosting. It covers A-share, Hong Kong (Stock Connect), and US quotes, mini charts, public news ingestion, deduplication, impact scoring, and watchlists. The HTTP contract is [`docs/openapi.yaml`](../docs/openapi.yaml).

For Docker and systemd, start from the repository root and follow [deploy/README.md](../deploy/README.md). The notes below are for a local virtualenv install.

## Install and run

Python 3.12 or newer is recommended.

```sh
python3.12 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements.txt
backend/.venv/bin/python -m pip install -e scoring
cp .env.example backend/.env
# or: cp backend/.env.example backend/.env
```

On Windows PowerShell:

```powershell
python -m venv backend\.venv
.\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.\backend\.venv\Scripts\python.exe -m pip install -e scoring
Copy-Item .env.example backend\.env
.\backend\scripts\run.ps1
```

You can also start Uvicorn directly:

```sh
backend/.venv/bin/python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

The OpenAPI UI is at `http://127.0.0.1:8000/docs`. Once `API_TOKEN` is set, that page also requires the token; `/v1/health` stays open. Logs are written under `backend/logs/`. The first start loads the instrument seed, creates a small default watchlist, and refreshes reference data and news in the background. Existing databases are updated idempotently from the seed version.

Always set `API_TOKEN` in `backend/.env` (or the root `.env` used by Docker) before exposing the port beyond loopback.

## Configuration

`.env` is not committed. Relative paths resolve against `backend/` for a local install, or `/app` in Docker. The root [`.env.example`](../.env.example) and [`backend/.env.example`](../backend/.env.example) are identical.

| Variable | Default | Meaning |
| --- | --- | --- |
| `DB_PATH` | `data/app.db` | SQLite database; created automatically with WAL enabled |
| `API_TOKEN` | empty | Always required for `/v1/server-info` and `/v1/diagnostics`. When set, every route except `GET /`, `HEAD /`, `/v1/health` and CORS preflight needs `X-Api-Token` or a `token` query parameter |
| `SCORER` | `openai` | `openai`, `heuristic`, or the optional `codex` / `kimi` CLI fallbacks |
| `OPENAI_API_KEY` | empty | Key for official OpenAI or another OpenAI-compatible provider |
| `OPENAI_MODEL` | `gpt-5.4-mini` | Model ID understood by the chosen provider |
| `OPENAI_BASE_URL` | unset | Leave unset for official OpenAI. Set to the API root for DeepSeek, OpenRouter, Ollama, and similar services |
| `INGEST_INTERVAL_SEC` | `180` | News ingest interval, minimum 30 seconds |
| `ENABLE_CN_FLASH_FEEDS` | `true` | 财联社, 东方财富, and 新浪 flash wires |
| `ENABLE_GLOBAL_RSS_FEEDS` | `true` | Yahoo, Google News, CNBC, WSJ, Eastmoney, optional Finnhub |
| `ENABLE_COMMUNITY_FEEDS` | `true` | V2EX, Hacker News, Elite Trader |
| `CUSTOM_RSS_FEEDS` | empty | Custom RSS/Atom name and URL pairs or a JSON array. Runs on the regular interval, including when all three built-in groups are off. See [feed syntax](../docs/BACKEND.md#news-ingest). |
| `DISABLED_NEWS_SOURCES` | empty | Comma-separated source IDs or display names to skip |
| `DISABLED_QUOTE_PROVIDERS` | empty | Comma-separated quote providers to skip (`tencent`, `sina`, `yahoo`, `eastmoney`, `finnhub`) |
| `FINNHUB_API_KEY` | empty | Optional official supplement for US company news and quotes |
| `CORS_ORIGINS` | empty | Comma-separated browser origins; empty disables browser CORS |
| `PUBLIC_URL_FILE` | `data/public_url.txt` | Optional file whose contents are surfaced by `/v1/server-info` |

Timeouts, monthly budget caps, and retry settings for the OpenAI-compatible client are documented in `.env.example`. Boolean toggles accept `1` / `true` / `yes` / `on` and `0` / `false` / `no` / `off`.

## Data and scheduled work

- **Instruments.** A-shares come from the Shanghai, Shenzhen, and Beijing exchange directories; Hong Kong names from the Stock Connect buy lists; US names from Nasdaq filters and the Nasdaq Trader directory. A background job refreshes the catalog at most once a day. From `backend/` you can run `.venv/bin/python -m scripts.refresh_seed` to regenerate the offline seed.
- **Quotes.** Snapshots are cached for 5 seconds. Tencent and Sina are queried in batches of at most 80 symbols. When Tencent is missing a price or timestamp, Shanghai / Shenzhen / Beijing stocks, domestic ETFs, and Hong Kong names fall back to Sina, then Eastmoney and Yahoo. US names and the eight index symbols use Tencent then Yahoo, plus Finnhub when configured. Volume is in shares; turnover is in the quote currency. Advertised delays are estimates (about 5s for A-shares and 15s for US names on Tencent; 900s for Hong Kong), not exchange-certified figures.
- **Charts.** Intraday and forward-adjusted daily bars come from Tencent, with Yahoo as fallback. Results are cached for 60 seconds, at most 300 points.
- **News.** Sources can be disabled with the toggles above. Each source fails independently. The backend keeps about 7 days of stories, ingests at most 300 items per round (reserving room for watchlist-specific stories), and scores the newest 24 items (in batches of 4 when the OpenAI provider is active).
- **Clustering.** Stories in a six-hour window are merged when title-character bigram Jaccard is at least 0.5, or when they share a key figure plus at least two entities or keywords. The highest-credibility source remains the primary item; others go to `related_sources`.
- **Scoring.** Prefer `SCORER=openai` with your own key, or `SCORER=heuristic` for rules only. The OpenAI chain falls back to a local Codex CLI if it is installed, then to the heuristic. Truncated or invalid batch JSON is retried in halves with the same provider. Items still unresolved after retries use the heuristic. `/v1/server-info` reports the active provider. Each stored result records its scoring method as `model_version`.
- **Daily closes.** Closes are written for the watchlist, recently mentioned names, and research benchmarks, using each market's local close. From `backend/` run `.venv/bin/python -m app.event_study` to build `data/event-study.json`.
- **Operations.** Authenticated `/v1/server-info` shows the scorer, cooldown, queue depths, and per-source success times and failure counts. `backend/logs/backend.log` rotates at 10 MB and keeps 5 backups. Daily jobs and each ingest pass delete news older than 7 days.

All news and scores come from public information. Impact signals are not investment advice. Informal content is labeled as an unconfirmed rumor. Unofficial feeds are for personal self-hosted research; review third-party terms and disable sources you do not want to use.

## Tests

From the repository root:

```sh
backend/.venv/bin/python -m pytest -q scoring/tests backend/tests
```

Tests use a temporary SQLite file and checked-in fixtures. Broader behavior is described in [docs/BACKEND.md](../docs/BACKEND.md) and [docs/SCORING.md](../docs/SCORING.md).
