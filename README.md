# GuXun (股讯)

[中文文档 (README_CN.md)](README_CN.md)

[![CI](https://github.com/enred233/guxun/actions/workflows/ci.yml/badge.svg)](https://github.com/enred233/guxun/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/enred233/guxun)](https://github.com/enred233/guxun/releases)

Self-hosted, AI-powered stock news and quote tracker for **A-shares, Hong Kong, and US markets**. GuXun pairs a clean Material 3 Android app with a FastAPI backend that ranks public news and rumors by likely market impact, then shows beginners a clear **bullish / bearish / neutral** signal and a one-line reason.

You run the backend yourself. The public Android build does not ship a server address or access token. AI scoring is **bring your own key** (OpenAI, DeepSeek, OpenRouter, Ollama, or any OpenAI-compatible API). Signals are impact labels, not financial advice.

## Key Features

- **Multi-source news and rumor aggregation** — Chinese flash wires plus global and community feeds, with event clustering and source attribution. Unverified claims are labeled as rumors and never presented as fact.
- **BYOK AI scoring** — Optional LLM scoring with a deterministic heuristic fallback. Each story gets a 利好 / 利空 / 观望 signal, an impact score, and a short rationale.
- **A / HK / US quotes and watchlists** — Live or delayed quotes, mini charts, market status, and a personal watchlist across the three markets.
- **Material 3 Android client** — A focused, system-native UI with light/dark themes, offline caches, notifications, and home-screen widgets.
- **One-command self-hosting** — Docker Compose (or a systemd unit) with environment toggles for every unofficial news and quote feed.

## Architecture

```mermaid
flowchart LR
  App[Android App] --> API[FastAPI Backend<br/>SQLite + Scheduler]
  API --> LLM[BYOK LLM<br/>OpenAI / DeepSeek / OpenRouter / Ollama]
  API --> Feeds[Configurable Feeds<br/>News and Quotes]
```

## Quick Start (about 3 minutes)

1. Copy the environment template and create a data directory for the database.

   ```sh
   cp .env.example .env
   mkdir -p data
   # On Linux with a standard (rootful) Docker install:
   # sudo chown 10001:10001 ./data
   ```

   In `.env`, set a long random `API_TOKEN` (for example `openssl rand -hex 24`). For model scoring, also set `OPENAI_API_KEY` and leave `OPENAI_BASE_URL` unset when you use official OpenAI. For rules-only scoring with no key, set `SCORER=heuristic`.

2. Start the backend and wait until the health check passes:

   ```sh
   docker compose up -d --build --wait
   curl http://127.0.0.1:8000/v1/health
   ```

   To use a prebuilt release, replace `build: .` in `docker-compose.yml` with `image: ghcr.io/enred233/guxun:latest`. Run `docker compose pull` and then `docker compose up -d --wait` with the same `.env` and data directory. To pin a version, use `ghcr.io/enred233/guxun:v1.2.0`.

   Open [the status page](http://127.0.0.1:8000/) on the server host to check health and see the Android connection steps. The public page shows no secrets. For live scorer, source, and storage diagnostics, enter your token on the page. It sends the token to `/v1/diagnostics` in the `X-Api-Token` header.

3. Install the [latest OSS APK](https://github.com/enred233/guxun/releases/latest), or build from source with `deploy/build-oss-apk.sh` / `deploy/build-oss-apk.ps1`. The v1.1.0 build reports Android version 1.1.0 (versionCode 22) and uses a CI debug signature for sideloading. Before upgrading from v1.0.0, export your watchlist JSON. If the CI signing certificate differs, Android will reject the in-place update. In that case, uninstall v1.0.0, install the new APK, and import the JSON. Uninstalling erases local settings and cache unless you backed them up separately.

4. On first launch, enter your server URL (for example `http://<LAN-hostname>:8000` on a LAN) and the same `API_TOKEN`, tap **测试连接**, then **保存并进入**. You can also tap **跳过，稍后配置** and finish setup later in **我的**, or try demo data if no server is reachable yet.

A bare-metal install, systemd unit, and more Android build notes are in [deploy/README.md](deploy/README.md) and [docs/](docs/).

## BYOK LLM

Set `SCORER=openai` (the default) and point the OpenAI-compatible client at your provider. Leave `OPENAI_BASE_URL` unset for the official OpenAI API. Use `SCORER=heuristic` for fully local scoring with no API key.

| Provider | `OPENAI_BASE_URL` | Notes |
| --- | --- | --- |
| OpenAI | *(unset)* | Set `OPENAI_API_KEY` and `OPENAI_MODEL` (default `gpt-5.4-mini`). |
| DeepSeek | `https://api.deepseek.com/v1` | Example: `OPENAI_MODEL=deepseek-flash`. |
| OpenRouter | `https://openrouter.ai/api/v1` | Set `OPENAI_MODEL` to a model slug from the OpenRouter catalog. |
| Ollama (local) | `http://127.0.0.1:11434/v1` | Example: `OPENAI_MODEL=llama3.1`, `OPENAI_API_KEY=ollama`. From Docker Desktop use `http://host.docker.internal:11434/v1`. |

The provider must support the OpenAI Responses API or Chat Completions API. See [.env.example](.env.example) for timeout, budget, and retry settings.

## Configurable Data Sources

Unofficial news wires and quote endpoints (for example 财联社, 东方财富, 新浪, Tencent, and Yahoo) are **enabled by default** so a new install can run immediately. They are intended for **personal, self-hosted research only**. Review each third-party terms of use before you rely on them, and do not redistribute the data commercially.

These flags control backend news ingest and live quote providers. Chart history and any quotes the Android app fetches directly from a provider follow separate paths. You can turn whole groups off, or disable individual sources, with environment variables:

```env
ENABLE_CN_FLASH_FEEDS=true
ENABLE_GLOBAL_RSS_FEEDS=true
ENABLE_COMMUNITY_FEEDS=true
DISABLED_NEWS_SOURCES=
DISABLED_QUOTE_PROVIDERS=
```

Set `CUSTOM_RSS_FEEDS` using either syntax. The short form separates entries with commas. Use JSON when a name or URL contains a comma.

```env
CUSTOM_RSS_FEEDS=Desk|https://example.org/rss,Markets|https://example.org/atom
# or
CUSTOM_RSS_FEEDS='[{"name":"Markets","url":"https://example.org/atom"}]'
```

Use direct HTTP(S) feed URLs without embedded credentials. Set all three `ENABLE_*_FEEDS` flags above to `false` to collect only custom news on `INGEST_INTERVAL_SEC`. `DISABLED_NEWS_SOURCES` accepts either a display name or the stable `custom_rss:` ID from diagnostics.

An optional official `FINNHUB_API_KEY` can supplement US company news and quotes. Details are in [.env.example](.env.example) and [docs/BACKEND.md](docs/BACKEND.md).

## Android settings

Under **我的 → 服务器**, a live connection with a token shows the backend version, scorer, monthly AI usage, news source health and scoring backlog. Tap **刷新** to update. Older servers that return 404 show their basic connection information.

Under **自选备份**, copy or share the current watchlist as version 1 JSON, or paste a backup to merge it into the live list. Existing IDs are skipped. Demo mode supports export. The format and import rules are in [docs/ANDROID.md](docs/ANDROID.md).

## Documentation

- [docs/BACKEND.md](docs/BACKEND.md) — configuration, scheduling, APIs, and operations
- [docs/ANDROID.md](docs/ANDROID.md) — client build, first-run setup, and app behavior
- [docs/SCORING.md](docs/SCORING.md) — impact model, providers, and backtesting
- [docs/KNOWN_ISSUES.md](docs/KNOWN_ISSUES.md) — current limitations
- [docs/CHANGELOG.md](docs/CHANGELOG.md) — release history
- [docs/openapi.yaml](docs/openapi.yaml) — HTTP API contract
- [deploy/README.md](deploy/README.md) — Docker, systemd, and OSS APK builds
- [CONTRIBUTING.md](CONTRIBUTING.md) — development setup and pull requests
- [SECURITY.md](SECURITY.md) — vulnerability reporting and self-hosting practices

## Disclaimer

GuXun aggregates publicly available information and produces **impact / sentiment labels**. Nothing in the app or this repository is investment advice, an offer, or a recommendation to buy or sell any security. Informal posts and unconfirmed reports are always marked as rumors, with their sources and a credibility score. You are responsible for verifying sources, complying with data-provider terms, and making your own decisions.

## License

[MIT](LICENSE) © 2026 Yu Pan
