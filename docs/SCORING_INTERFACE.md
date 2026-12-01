# 评分模块接口（backend ⇄ scoring 契约）

后端（`backend/`，Kimi 负责）通过 Python 导入调用评分包（`scoring/`，Codex 负责）。
包名：`stocknews_scoring`，位于 `scoring/stocknews_scoring/`。后端用 `pip install -e ../scoring` 或把 `scoring/` 加入 `sys.path`。
数据结构定义以 `scoring/stocknews_scoring/models.py` 为准（Grok Bot 已提交骨架，字段不可随意改名；需要新增字段时只加可选字段并同步本文件）。

## 调用

```python
from stocknews_scoring import Scorer, RawNews, InstrumentLite, QuoteMove

scorer = Scorer(llm="kimi")          # 配额用尽时 kimi → codex → heuristic
scorer.set_universe(list_of_InstrumentLite)   # 全部可自选标的（A/港股通/美股），用于代码抽取与校验
results = scorer.score_batch(raw_news_list, recent_titles=[...])  # list[ScoreResult]，与输入同序同长
final = scorer.apply_reaction(result, {"600519.SH": QuoteMove(change_pct=1.2, volume_ratio=1.8)})
```

- `score_batch` 为每条输入返回结果。CLI 或解析失败时仍有 `heuristic-v3` 结果，配额错误优先尝试下一个 LLM。`active_provider` 显示当前可用提供方，默认冷却 3600 秒，之后优先恢复配置的提供方。`heuristic_only=True` 可在同一评分器中只跑本地规则。
- 单次 LLM 调用最多 12 条；同一时刻最多 1 个 LLM 子进程；单次超时 240 s。
- LLM 通过本机已登录的 CLI 无头调用（订阅额度，无 API key）：
  - Kimi：`kimi -m kimi-code/k3.1-pro --auto -p "<prompt>"`（在空临时目录中运行，prompt 要求不要使用任何工具，只输出 JSON）
  - Codex：`codex exec -m gpt-6.2-sol -c model_reasoning_effort=high -s read-only --skip-git-repo-check -o <out.txt> -`（prompt 从 stdin 传入）
- `impact_score`（0–100）公式起点：`100 * (0.30*sentiment_strength + 0.20*novelty + 0.20*source_cred + 0.20*reaction + 0.10*recency)`；reaction 未知时用 0.5 并把其权重的一半平摊到其他项（实现细节由 Codex 决定并写入文档）。
- 信号只能是 `利好` / `利空` / `观望`；`reason` ≤ 40 个汉字，给小白看的大白话，禁止“买入/卖出/目标价/稳赚”等字样。
- 主事件为匿名信源消息、社交平台传言或未证实的说法时，`is_rumor=True` 且 `verification_status="unverified"`。缺少独立佐证的媒体传闻可信度上限为 40，社区帖子一律标为未经证实，可信度上限为 35。已证实的主事件若伴有未证实的背景，仅在分析中注明条件。
- `RawNews.corroborating_sources` 是后端在同一事件内核定的其他独立发布方数，默认 0。自定义订阅和来源归属不明确的历史 RSS 不提供独立佐证。
- `RawNews.community_discussions` 为可选整数，默认 0，最高 4。后端在同一事件内取 6 小时内的不同社区数与任意 2 小时内的不同原帖数中的较大值。社区传闻的新奇度乘以 0.75，每增加一条有效讨论，倍率增加 0.05，最高为 0.90。有重复讨论时理由显示“多处讨论，尚未证实”。模型给出的情绪强度最高为该帖的启发式强度。明确的正规报道或公告印证后沿用其对应的 `news` 或 `official` 状态，并在 `related_sources` 保留社区帖链接。
- `RawNews.rumor_resolution` 默认空。复评时后端传入已跟踪的状态，包括 `unverified`，保留未解决传闻的可信度折扣。
- Kimi 和 Codex 在每条评分 JSON 中返回 `claim`、`status`（confirmed / denied / unverified）、`evidence_quote`、`evidence_source_type`（official / news / other）和整数 `confidence`（0–100）。无待核实主张时 claim 和引文为空。解析结果放在可选的 `ScoreResult.claim_assessment`。落库时按采集来源、原文引句及主张核验，只有同一主张的官方证据且置信度至少为 80 才能结束跟踪并触发结论提醒。
- 英文新闻在模型可用时返回简体中文标题，中文标题保留原意。两种标题都清理交易措辞和悬空指代。
- `ScoreBreakdown.low_information_qa` 为可选布尔字段，默认 `false`。互动问答回复缺少具体新事实时设为 `true`，规则评分、模型评分和行情更新均执行 55 分上限。
- `ScoreBreakdown` 的 `quote_only` 和 `direct_fundamental` 为可选布尔字段，缺省为 `false`，用于持久化纯行情封顶和直接公司事件优先规则。行情反应只更新有直接标的、存在新事实、非传闻的非行情事件，并按该标的相关度和事件新奇度缩放。
