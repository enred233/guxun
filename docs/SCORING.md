# 新闻影响评分

评分包按新闻的情绪强度、新奇度、来源可信度、行情反应和时效排序。利好、利空和观望描述消息可能带来的市场方向。影响分是信息流排序分，和后续收益的关系需要历史回测验证。

## 安装与运行

在仓库根目录创建虚拟环境。离线测试使用 pytest；在 Windows 上还需要 `tzdata`（已写入评分包的依赖标记）。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e ./scoring pytest
.venv/bin/python -m pytest -q scoring/tests
.venv/bin/python -m stocknews_scoring score \
  --in scoring/examples/news.json \
  --out /tmp/stocknews-results.json \
  --llm heuristic
```

在 Windows PowerShell 中，把 `.venv/bin/python` 换成 `.\.venv\Scripts\python.exe`，并把输出路径换成你的临时目录。

命令行 `score` 子命令默认使用离线的 `--llm heuristic`，目前可选 `heuristic`、`kimi` 或 `codex`。后端和 Python API 默认使用 `openai`（见下文）。`--cache-dir scoring/.cache` 可开启磁盘缓存。`score` 接受 UTF-8 JSON 新闻数组，或包含 `items`、可选 `universe` 和可选 `recent_titles` 的对象。每条新闻使用 `RawNews` 的字段，`published_at` 用 ISO 8601 时间，建议附 UTC 偏移。`universe` 采用 `InstrumentLite` 格式。输出为与输入顺序和长度一致的 `ScoreResult` 数组。

把评分包和后端装在同一个环境里，即可一次跑完两组测试：

```sh
.venv/bin/python -m pip install -r backend/requirements.txt
.venv/bin/python -m pytest -q scoring/tests backend/tests
```

后端通过 `pip install -e ./scoring` 安装本包。Python 构造器默认使用 `openai`；OpenAI 路径的默认批量大小为 4，其它提供方默认为 12，单次默认超时 240 秒。

```python
from stocknews_scoring import InstrumentLite, QuoteMove, RawNews, Scorer

scorer = Scorer(llm="openai", timeout=240, cache_dir=".cache/scoring")
scorer.set_universe(instruments)  # list[InstrumentLite]，HK 只传港股通名单
news: list[RawNews] = raw_news
results = scorer.score_batch(news, recent_titles=recent_titles)
if results:
    updated = scorer.apply_reaction(results[0], {"600519.SH": QuoteMove(1.2, 1.8)})
```

`score_batch` 在模型调用、输出解析或单条校验失败时保留对应的启发式结果，并用 `model_version` 标明实际来源。评分进程内的所有 `Scorer` 实例共享一把锁，同一时刻最多运行一个模型调用。多进程部署需要由调用方统一调度。

## OpenAI 兼容接口

后端使用 `SCORER=openai` 时，在环境变量中设置 `OPENAI_API_KEY` 和 `OPENAI_MODEL`。使用官方 OpenAI 时不要设置 `OPENAI_BASE_URL`（留空字符串也会被当成自定义地址，应当省略该变量）。使用其他服务时，将它设为服务的 API 根地址，同时换成该服务的密钥和模型 ID。评分器优先调用 Responses API，并在需要时尝试 Chat Completions API。所选服务须支持其中一种接口及对应的请求参数。DeepSeek、OpenRouter 和 Ollama 的配置示例见 [`.env.example`](../.env.example)。

默认提供方链是 OpenAI → 本机 Codex CLI（若已安装）→ 启发式规则。将 `SCORER` 设为 `heuristic` 可完全离线运行；`codex` 和 `kimi` 仍可用于调用本机已登录的 CLI，但不是默认路径。

- 多条新闻的模型回复被截断或无法解析时，评分器将该批二分，由同一提供方分别重试。四条新闻最多发起七次评分尝试。单条重试仍失败时，只有该条改用启发式规则。拆分重试共享原批次的超时时间，并遵守请求频率、支出上限和冷却限制。达到限制时保留已完成的结果，剩余条目用规则评分。
- HTTP 429 会按 `Retry-After` 做较短退避；`insufficient_quota` 或账单类错误才会进入较长的冷却。`SCORER_COOLDOWN_MINUTES` 默认 60。冷却结束后恢复首选提供方。
- `/v1/server-info` 的 `scorer` 返回当前可用提供方，每条结果的 `model_version` 记录实际评分方式。采集和评分由独立调度任务运行。

## 旧分重算

启发式规则版本和 LLM 提示词版本都会写入（或附加在）`model_version`。启动后的评分任务会重算最近 48 小时已入库、版本已过期的旧分。启发式在首个评分轮次处理整个窗口。LLM 优先处理新采集的未评分新闻，空闲轮次每 `RESCORE_LLM_INTERVAL_SEC` 秒最多重算一批旧新闻，每批最多 12 条，默认 300 秒。本轮已经用启发式兜底写入的结果同样视为已重算。

部署前建议先在线备份数据库。在 `backend/` 可手动触发一批 LLM 重算，或用 `--heuristic` 立即处理整个 48 小时窗口。命令必须显式指定已有的 SQLite 文件，旧分窗口按运行时 UTC 计算。

```sh
cd backend
../.venv/bin/python -m app.rescore --db /path/to/app.db
../.venv/bin/python -m app.rescore --db /path/to/app.db --heuristic
```

## 规则与模型

- **标的关联。** 从标题和摘要中的中文名、英文名、别名及代码匹配上市公司。美股 ticker 需大写并满足词边界，`A`、`IT` 等易碰撞代码需有 `$`、交易所前缀或完整 `.US` 后缀。`Target`、`Block` 等同时是普通英文词的公司名只匹配首字母大写的写法，`price target` 不算提及 Target。与代码同拼写的混合大小写名称（如 `Meta`）按名称匹配。不以 0 开头的四位港股代码（如 `2020`、`3690`）需要 `.HK`、`HK`、`港股`、`代码` 等上下文。`sectors.py` 用中英文词识别商品、行业和宏观主题，并提供 A 股、港股通和美股的代表标的。主题标的仅从 `set_universe` 提供的标的池中取用，港股通资格也以该名单为准。每批最多提供 80 个候选，模型只可返回每条新闻自己的候选标的。主题间接关联优先选受影响最直接的代表标的，相关度限制在 0.3–0.6。启发式在缺少明确公司关联时采用主题代表。展示排序依次为标题提及、摘要提及、主题关联和仅有来源提示。未被正文提及的 `instrument_hints` 相关度最高 0.35，且不能单独成为主标的。
- **情绪。** 中英文金融词表覆盖业绩和指引、回购、增减持、中标获批、处罚诉讼、召回和管理层变动等事件。标题权重大于摘要，重复证据合并，否定和程度词调节强度，正负证据同时出现时相互抵减。事件前的“终止、取消、暂停、撤销”等词，以及 `cancels`、`withdraws` 等英文词会反转该事件的方向，“胜诉”“撤销立案”“closes probe”等官司和调查有利结果单独计为利好。`未来`、`非洲`、`无锡`、`无人机`、`非常` 等词中的否定字不触发反转。情绪分绝对值小于 0.2 时标为观望。英文标题在规则路径保留原文，模型路径提供简体中文译名。
- **可信度。** 交易所、监管及公司正式公告为 0.95，新华社、财联社、证券时报、Reuters、Bloomberg、WSJ、CNBC 等一线来源为 0.8，一般媒体或未知聚合为 0.6，社交、论坛及匿名来源基准为 0.25。Google News 优先查看署名、标题后缀或原媒体链接。后端在同一事件内按独立发布方去重，以结构化字段传入额外报道数；摘要自报的数量不参与计算，非传闻每家增加 0.05，增量最多 0.15，`source_cred` 最高 1。带“市场消息：”“据知情人士”等标记或模型识别出的传闻标为 `unverified`。传闻的公开可信度按社交、一般、一线、官方来源从 20、30、40、45 起算，每家额外报道加 5，上限 55。排序时将该可信度除以 100 作为 `source_cred`。报道是否独立仍需另行核实。传闻的理由必须包含“待证实”，分析用条件式措辞。
- **新奇度和时效。** 标题规范化后，以字符 bigram Jaccard 计算它与每条历史标题的相似度，新奇度为 `1 - 最大相似度`。模型可根据内容再降低该分。额外报道的计数从模型评分摘要中移除，同一事件的多源印证因此只改变可信度。标题本身与历史标题的相似度仍计入。时效为 `2^(-经过小时数 / 6)`，未来时间按零小时处理。
- **CLI 与 OpenAI 输出。** 本机 Kimi / Codex CLI 在独立临时目录内启动：Kimi 使用已登录的本地 CLI，Codex 使用只读沙箱和临时会话。解析支持 `<<<JSON` 和 `JSON>>>` 标记、JSON 代码块及纯数组。OpenAI 兼容路径走 HTTP API，不启动这些 CLI。理由限制 40 字。理由和分析只讲股票影响，出现“重复”“快讯”“来源”“本条新闻”等元评论、交易措辞或无效分析时使用规则模板替换。一次调用超时后，同一次 `score_batch` 的其余批次不再调用模型，只读缓存。
- **缓存。** 显式开启后，按模型版本和新闻 ID 存放已通过校验的 JSON，原子替换写入。新闻实质内容或标的池变化后重新调用模型，额外报道计数变化时复用模型判断并重新计算来源可信度。历史标题变化时重新计算规则新奇度，命中时也重新计算时效。启发式兜底结果不写入缓存。

主题表覆盖 27 类，每类分别列 2–4 个 A 股、港股通和美股代表。商品主题包含矿商和其他有业务敞口的公司。境内投资者可通过 QDII 等合规渠道获得境外市场敞口，直接交易资格取决于合规渠道和账户条件。[上交所 A 股列表](https://www.sse.com.cn/assortment/stock/list/share/) · [深交所 A 股名录（XLSX）](https://www.szse.cn/api/report/ShowReport?SHOWTYPE=xlsx&CATALOGID=1110&TABKEY=tab1) · [上交所港股通名单](https://www.sse.com.cn/services/hkexsc/disclo/eligible/) · [Nasdaq Trader 上市目录](https://www.nasdaqtrader.com/Trader.aspx?id=SymbolDirDefs) · [中国证监会跨境投资说明](https://www.csrc.gov.cn/csrc/c100028/c7634328/content.shtml)

入库聚类按主实体或合约、事件类型和交易日匹配，行情组保留最新报价并附相关来源。相近标题须有一致的主实体，避免同一写作模板合并不同公司。转载数量仍可展示，可信度加成按不同发布方名称计数。单一来源传闻可信度最高 40。主事实已明确的行情或经营事实保留原验证状态，未证实的原因以条件式表达。原始和翻译后的展示标题都清洗交易措辞。芯片管制新闻移除仅由行业主题推断的反向受益股，直接主体方向相反时整条标为观望并分别解释。交易日归组使用市场当地日期和夜盘换日规则。

## 影响分和行情反应

权重集中在 `scoring/stocknews_scoring/weights.py`，各输入项均在 0–1。

```text
raw = 0.30 × 情绪强度 + 0.20 × 新奇度 + 0.20 × 来源可信度
      + 0.20 × 有效行情反应 + 0.10 × 时效
L(x) = 1 / (1 + exp(-5 × (x - 0.64)))
impact = 100 × (L(raw) - L(0)) / (L(1) - L(0))
```

行情未知时，行情项保留 0.10 权重并取中性值 0.5，另一半权重每项加 0.025，平摊至其余四项。分解字段 `reaction` 此时为 `null`。启发式和模型输出经同一条曲线拉伸。未关联标的的条目拉伸后乘 0.6，最高 60。纯报价、指数或商品行情的情绪强度最高 0.45，影响分最高 50，新奇度低于 0.3 时最高 45。直接公司的财报、并购、监管和重大资本开支经校准后最多按新奇度增加 16 分。最终分数保留一位小数。

`apply_reaction` 只为具备直接标的、包含新事实的公司新闻考虑行情反应，纯股价波动、传闻及重发条目的反应保持为空。价格与成交量项分别取 `|change_pct| / 5` 和 `(volume_ratio - 1) / 2`，限制在 0–1。两项齐全时按 60% 和 40% 加权，缺一项时采用可用项。选取相关度乘反应强度最大的标的，其反应相对先验的偏移再乘标的相关度和新奇度。反向反应对有方向的信号以上限为先验。行情更新保留原评分时间和分析。

## 离线回测

```sh
.venv/bin/python -m stocknews_scoring.backtest \
  scoring/examples/backtest.json \
  --out /tmp/stocknews-backtest.json
```

输入 `events` 包含 `published_at`、`instrument_id` 和 `signal`，`instrument_benchmarks` 为标的到基准的映射，`instrument_closes` 按标的和交易市场本地日期给出收盘价，`benchmark_closes` 按基准和带 UTC 偏移的当地收盘时刻给出收盘价。基准日历应含事件发生时或更早的至少一个收盘，以及整个评估区间内的全部交易日。缺价用 `null`，使用一致复权口径。

以严格晚于发布时间的第一个基准收盘为入场点，恰逢收盘和盘后发布都顺延至下一交易日收盘。T+1 和 T+3 为入场后第 1 和第 3 个基准交易日。端点缺价单独记为排除，期限不顺延。超额收益为标的区间简单收益减去同期基准简单收益，利好超额为正或利空超额为负记为命中。零超额计未命中，观望计入平均超额收益，跳过方向命中率。

仓库中的 `scoring/examples/backtest.json` 是一小份虚构样本，只用来核对计算口径。该口径从收盘入场，覆盖不到新闻刚发布时的反应，也尚未纳入成本、滑点或事件重叠。

## 后续标定

先冻结带发布时间的历史事件、当时可用的标的池、模型和提示词版本、以及各市场日历。按时间切分调参与样本外区间，按 A 股、港股通、美股和来源分层，同时报告利好与利空两侧的样本量、覆盖率、平均超额和命中率。对照仅时间排序和仅启发式等基线，再比较权重、半衰期和未关联折扣。使用新闻发布时已经可见的数据估计信号表现，单独评估事后行情项，避免把事后价格变动作为事前预测输入。进一步计入交易成本、停牌、退市与同一事件的多篇转载，用置信区间衡量样本不确定性。小样本与词表规则容易漏掉跨语种复述、语境反转和隐晦事件。
