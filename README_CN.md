# 股讯（GuXun）

[English README](README.md)

[![CI](https://github.com/enred233/guxun/actions/workflows/ci.yml/badge.svg)](https://github.com/enred233/guxun/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/enred233/guxun)](https://github.com/enred233/guxun/releases)

自托管的 AI 股票新闻与行情追踪工具，覆盖 **A 股、港股和美股**。股讯把清爽的 Material 3 Android 应用和 FastAPI 后端搭配在一起：汇集公开新闻与传闻，按可能的市场影响排序，并为入门用户给出清楚的 **利好 / 利空 / 观望** 信号和一句话理由。

后端由你自己运行。公开的 Android 安装包不内置服务器地址或访问令牌。AI 打分采用 **自带密钥（BYOK）** 模式，可接入 OpenAI、DeepSeek、OpenRouter、Ollama，或其他 OpenAI 兼容接口。信号只是影响标注，不是投资建议。

## 主要特性

- **多源新闻与传闻聚合** — 中文快讯，加上全球和社区源；同一事件会聚类并标明来源。未经证实的内容一律标为传闻，不会当成既成事实。
- **自带密钥的 AI 打分** — 可选大模型评分，并始终保留确定性的规则兜底。每条消息都有利好 / 利空 / 观望、影响分和简短理由。
- **A 股 / 港股 / 美股行情与自选** — 实时或延迟报价、迷你走势、市场状态，以及跨三个市场的自选列表。
- **Material 3 Android 客户端** — 界面简单、贴近系统风格，支持深浅色、离线缓存、通知和桌面小组件。
- **一条命令即可自托管** — 提供 Docker Compose（以及 systemd 单元），非官方新闻和行情源都可用环境变量开关。

## 架构

```mermaid
flowchart LR
  App[Android 应用] --> API[FastAPI 后端<br/>SQLite + 调度器]
  API --> LLM[自带密钥的大模型<br/>OpenAI / DeepSeek / OpenRouter / Ollama]
  API --> Feeds[可配置的数据源<br/>新闻与行情]
```

## 三分钟快速开始

1. 复制环境变量模板，并创建存放数据库的目录。

   ```sh
   cp .env.example .env
   mkdir -p data
   # 在 Linux 且使用常规（rootful）Docker 时：
   # sudo chown 10001:10001 ./data
   ```

   在 `.env` 中设置一串足够长的随机 `API_TOKEN`（例如 `openssl rand -hex 24`）。若要使用模型打分，再填写 `OPENAI_API_KEY`；使用官方 OpenAI 时不要设置 `OPENAI_BASE_URL`。若希望完全用规则打分、不使用任何密钥，设置 `SCORER=heuristic`。

2. 启动后端，并等到健康检查通过：

   ```sh
   docker compose up -d --build --wait
   curl http://127.0.0.1:8000/v1/health
   ```

   如需使用预构建镜像，将 `docker-compose.yml` 中的 `build: .` 替换为 `image: ghcr.io/enred233/guxun:latest`。依次运行 `docker compose pull` 和 `docker compose up -d --wait`，继续使用同一份 `.env` 和数据目录。要固定版本，可使用 `ghcr.io/enred233/guxun:v1.2.0`。

   在运行后端的电脑上打开[状态页](http://127.0.0.1:8000/)，可查看服务健康状态和 Android 连接步骤。公开页面不会显示密钥或令牌。需要查看评分器、数据源和存储诊断时，可在页面输入令牌，页面通过 `X-Api-Token` 请求头访问 `/v1/diagnostics`。

3. 安装 [最新的开源 APK](https://github.com/enred233/guxun/releases/latest)，或用 `deploy/build-oss-apk.sh` / `deploy/build-oss-apk.ps1` 自行编译。v1.1.0 构建的应用版本为 1.1.0（versionCode 22），公开 APK 使用 CI 调试签名，供自行安装。从 v1.0.0 升级前，请先导出自选备份 JSON。如果 CI 签名证书不同，Android 会拒绝覆盖安装。此时请卸载旧版、安装新版，再导入 JSON。卸载会清除本地设置和缓存，除非此前已另行备份。

4. 首次启动时，填写后端地址（例如局域网中的 `http://<局域网主机名>:8000`）和同样的 `API_TOKEN`，先点 **测试连接**，再点 **保存并进入**。也可以先点 **跳过，稍后配置**，之后在 **我的** 里补全；若暂时连不上服务器，还可以先体验演示数据。

物理机安装、systemd 单元和更多 Android 构建说明见 [deploy/README.md](deploy/README.md) 与 [docs/](docs/)。

## 自带密钥的大模型

将 `SCORER` 设为 `openai`（默认值），并把 OpenAI 兼容客户端指向你的服务商。使用官方 OpenAI 时不要设置 `OPENAI_BASE_URL`。若希望完全本地打分、不使用任何密钥，设置 `SCORER=heuristic`。

| 服务商 | `OPENAI_BASE_URL` | 说明 |
| --- | --- | --- |
| OpenAI | *（不设置）* | 填写 `OPENAI_API_KEY` 和 `OPENAI_MODEL`（默认 `gpt-5.4-mini`）。 |
| DeepSeek | `https://api.deepseek.com/v1` | 例如 `OPENAI_MODEL=deepseek-flash`。 |
| OpenRouter | `https://openrouter.ai/api/v1` | 将 `OPENAI_MODEL` 设为 OpenRouter 目录中的模型标识。 |
| Ollama（本地） | `http://127.0.0.1:11434/v1` | 例如 `OPENAI_MODEL=llama3.1`，`OPENAI_API_KEY=ollama`。若在 Docker Desktop 中访问宿主机上的 Ollama，使用 `http://host.docker.internal:11434/v1`。 |

目标服务需要支持 OpenAI Responses API 或 Chat Completions API。超时、预算和重试等设置见 [.env.example](.env.example)。

## 可配置的数据源

非官方新闻和行情接口（例如财联社、东方财富、新浪、腾讯、Yahoo）**默认开启**，方便新安装尽快跑起来。它们仅供 **个人自托管研究** 使用。使用前请自行查阅各第三方服务条款，不要把这些数据用于商业分发。

这些开关控制后端的新闻采集和实时行情来源。历史走势，以及 Android 应用自行向行情源发起的请求，不在这些开关范围内。可用环境变量关闭整组来源，或单独禁用某个源：

```env
ENABLE_CN_FLASH_FEEDS=true
ENABLE_GLOBAL_RSS_FEEDS=true
ENABLE_COMMUNITY_FEEDS=true
DISABLED_NEWS_SOURCES=
DISABLED_QUOTE_PROVIDERS=
```

自建实例可设置 `CUSTOM_RSS_FEEDS`，格式如下（二选一）。简写用逗号分隔各项，名称或网址含逗号时使用 JSON。

```env
CUSTOM_RSS_FEEDS=Desk|https://example.org/rss,Markets|https://example.org/atom
# 或
CUSTOM_RSS_FEEDS='[{"name":"Markets","url":"https://example.org/atom"}]'
```

填入不含登录凭据的 HTTP(S) 订阅直链。将上述三个 `ENABLE_*_FEEDS` 全部设为 `false` 即可只采集自定义源，周期为 `INGEST_INTERVAL_SEC`。`DISABLED_NEWS_SOURCES` 支持显示名称或诊断接口中的稳定 `custom_rss:` ID。

可选的官方 `FINNHUB_API_KEY` 可用于补充美股公司新闻和行情。细节见 [.env.example](.env.example) 和 [docs/BACKEND.md](docs/BACKEND.md)。

## Android 设置

连接真实服务器并配置令牌后，在「我的 → 服务器」可手动刷新后端版本、评分器、本月 AI 费用、新闻源健康状态与待评分数。旧版后端返回 404 时，应用显示基础连接信息。

「自选备份」可复制或分享当前列表，也可粘贴版本 1 的 JSON 合并到真实自选。已有 ID 会跳过。演示模式可导出演示列表。格式和合并规则见 [docs/ANDROID.md](docs/ANDROID.md)。

## 文档

- [docs/BACKEND.md](docs/BACKEND.md) — 配置、调度、接口与运维
- [docs/ANDROID.md](docs/ANDROID.md) — 客户端构建、首次配置和应用行为
- [docs/SCORING.md](docs/SCORING.md) — 影响模型、评分提供方和回测
- [docs/KNOWN_ISSUES.md](docs/KNOWN_ISSUES.md) — 当前已知限制
- [docs/CHANGELOG.md](docs/CHANGELOG.md) — 更新记录
- [docs/openapi.yaml](docs/openapi.yaml) — HTTP 接口契约
- [deploy/README.md](deploy/README.md) — Docker、systemd 与开源 APK 构建
- [CONTRIBUTING.md](CONTRIBUTING.md) — 开发环境与拉取请求说明
- [SECURITY.md](SECURITY.md) — 漏洞报告与自托管安全建议

## 免责声明

股讯汇总公开信息，并给出 **影响 / 情绪标注**。应用和本仓库中的任何内容都不是投资建议，也不构成买卖任何证券的要约或推荐。非正式帖文和未经证实的报道一律标为传闻，并附来源与可信度。核实来源、遵守数据提供方条款以及做出投资决策，均由你自行负责。

## 许可证

[MIT](LICENSE) © 2026 Yu Pan
