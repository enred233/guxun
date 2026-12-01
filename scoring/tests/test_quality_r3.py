import json
from datetime import datetime, timezone

import pytest

from stocknews_scoring import InstrumentLite, QuoteMove, RawNews, Scorer, llm_cli


UNIVERSE = [
    InstrumentLite("NVDA.US", "NVDA", "US", "英伟达", "Nvidia"),
    InstrumentLite("SNDK.US", "SNDK", "US", "闪迪", "SanDisk"),
    InstrumentLite("AMD.US", "AMD", "US", "超威", "AMD"),
    InstrumentLite("688981.SH", "688981", "A", "中芯国际"),
    InstrumentLite("002371.SZ", "002371", "A", "北方华创"),
    InstrumentLite("688519.SH", "688519", "A", "南亚新材"),
    InstrumentLite("002594.SZ", "002594", "A", "比亚迪"),
]


def news(title, *, summary="", lang="zh", source_type="media"):
    return RawNews(title, title, summary, "Reuters", datetime.now(timezone.utc), lang=lang, source_type=source_type)


def run_models(monkeypatch, item, **overrides):
    response = {
        "id": item.id, "title_zh": "市场报道", "instruments": [], "signal": "利好", "sentiment": 0.9,
        "reason": "公司预期改善", "analysis": "公司销售预期可能改善。利润率仍存在不确定性。",
        "claim": "", "status": "unverified", "evidence_quote": "", "evidence_source_type": "other", "confidence": 0,
        "sentiment_strength": 0.99, "novelty": 0.95, "is_rumor": False, "credibility": None,
        "event_type": "earnings",
    } | overrides
    monkeypatch.setattr(llm_cli, "run_llm", lambda *_: f"<<<JSON\n{json.dumps([response])}\nJSON>>>")


@pytest.mark.parametrize("title", [
    "英伟达股价下跌9.9%",
    "Nvidia shares tumbled 10%",
    "美国天然气期货涨超5%",
    "欧洲三大股指集体收跌",
    "LME铜价下跌5.5%",
    "纽约期银上涨6.2%",
])
def test_model_cannot_promote_quote_to_fundamental_or_apply_the_move_twice(monkeypatch, title):
    scorer = Scorer()
    scorer.set_universe(UNIVERSE)
    item = news(title)
    run_models(monkeypatch, item)
    [fresh] = scorer.score_batch([item])
    [repeated] = scorer.score_batch([item], recent_titles=[title])
    for result in (fresh, repeated):
        assert result.breakdown.quote_only
        assert not result.breakdown.direct_fundamental
        assert result.breakdown.sentiment_strength <= 0.45
        assert result.event_type == "other"
        assert scorer.apply_reaction(result, {"NVDA.US": QuoteMove(-10, 3)}) is result
    assert fresh.impact_score <= 50
    assert repeated.impact_score <= 45


def test_material_company_events_rank_above_standalone_quotes():
    scorer = Scorer(llm="heuristic")
    scorer.set_universe(UNIVERSE)
    quotes, capex, factory, earnings = scorer.score_batch([
        news("纽约期银上涨6.2%"),
        news("28.8亿元 688519拟投建高端覆铜板项目"),
        news("比亚迪正就西班牙工厂进行谈判"),
        news("英伟达股价上涨，公布业绩报告，净利润同比增长30%"),
    ])
    for result in (capex, factory, earnings):
        assert result.breakdown.direct_fundamental
        assert not result.breakdown.quote_only
        assert result.impact_score > quotes.impact_score


def test_verified_selloff_and_partial_rumor_are_kept_separate(monkeypatch):
    item = news(
        "Sandisk Sinks 14% as Memory Stocks Give Back Nvidia’s Huang Rally",
        summary="Sandisk fell 14% today, and Coherent fell with it. Nvidia slid on reports of an unconfirmed SEC probe.",
        lang="en",
    )
    run_models(
        monkeypatch, item, title_zh="传闻：闪迪股价下跌14%", is_rumor=True, credibility=90,
        analysis="监管调查已确定。经营风险已经增加。",
    )
    scorer = Scorer()
    scorer.set_universe(UNIVERSE)
    [result] = scorer.score_batch([item])
    assert result.model_version.startswith("openai-")
    assert result.title_zh == "闪迪股价下跌14%"
    assert (result.is_rumor, result.verification_status, result.credibility) == (False, "news", None)
    assert result.breakdown.quote_only and result.signal == "利空"
    assert "如果" in result.analysis and "监管调查" in result.analysis and "已确定" not in result.analysis


def test_named_public_quote_and_potential_merger_remain_distinct(monkeypatch):
    item = news(
        "Musk: Starlink “Is Illegal” in China. A Merger Would Put It Under One Roof With Tesla’s Shanghai Plant",
        summary="Musk said that Starlink is illegal in China, as Tesla and SpaceX negotiate a possible all-stock merger.",
        lang="en",
    )
    run_models(monkeypatch, item, title_zh="传闻：马斯克谈星链与特斯拉", is_rumor=True, credibility=75)
    [result] = Scorer().score_batch([item])
    assert not result.is_rumor and result.title_zh == "马斯克谈星链与特斯拉"
    assert "并购仍待证实" in result.analysis


@pytest.mark.parametrize(("title", "quote_only", "signal"), [
    ("Nvidia Stocks Fall 6.63% as Chip Rally Cools Before December Results", True, "利空"),
    ("Nvidia Jumped 19% Monday, Then Sank Double Digits", True, "利空"),
    ("Up 100% in 2026, AMD Will Trade at This Price in 2027", True, "观望"),
    ("Billionaire Tech Investor Has Been Loading Up On Shares of These 3 AI Chip Stocks", False, "观望"),
])
def test_rolling_quote_uses_current_move_and_ownership_is_not_a_quote(title, quote_only, signal):
    scorer = Scorer(llm="heuristic")
    scorer.set_universe(UNIVERSE)
    [result] = scorer.score_batch([news(title, lang="en")])
    assert (result.breakdown.quote_only, result.signal) == (quote_only, signal)


def test_single_source_rumor_credibility_is_capped_even_if_publisher_is_official():
    scorer = Scorer(llm="heuristic")
    original = news("网传潜在合并", source_type="official")
    [rumor] = scorer.score_batch([original])
    assert rumor.is_rumor and rumor.credibility == 40


@pytest.mark.parametrize(("translation", "expected"), [
    ("英伟达与博通，现在哪只更值得买\u200b入？", "基本面比较"),
    ("2026年上涨100%后，AMD在2027年的股价将达到这一水平", "走势展望"),
    ("英伟达目标价升高，机构称并非稳赚", "估值预期"),
])
def test_translated_title_is_cleaned(monkeypatch, translation, expected):
    item = news("Analysts compare Nvidia and Broadcom", lang="en")
    run_models(monkeypatch, item, title_zh=translation)
    [result] = Scorer().score_batch([item])
    assert expected in result.title_zh
    assert all(token not in result.title_zh for token in ("买入", "卖出", "目标价", "稳赚", "这一水平", "\u200b"))


def test_export_restrictions_omit_inferred_opposite_issuers_and_keep_explicit_ones(monkeypatch):
    scorer = Scorer()
    scorer.set_universe(UNIVERSE)
    item = news("美拟因中国芯片问题将Megaspeed列入实体清单", summary="措施可能压缩英伟达出口销售")
    run_models(monkeypatch, item, instruments=[
        {"instrument_id": "NVDA.US", "relevance": 0.9},
        {"instrument_id": "688981.SH", "relevance": 0.5},
        {"instrument_id": "002371.SZ", "relevance": 0.5},
    ])
    [inferred] = scorer.score_batch([item])
    assert inferred.signal == "利空"
    assert [ref.instrument_id for ref in inferred.instruments] == ["NVDA.US"]

    item.summary += "，中芯国际与北方华创可能受益于国产替代。"
    [explicit] = scorer.score_batch([item])
    assert explicit.signal == "观望"
    assert {ref.instrument_id for ref in explicit.instruments} == {"NVDA.US", "688981.SH", "002371.SZ"}
    assert "新增订单" in explicit.analysis and "压缩" in explicit.analysis


def test_nominal_price_share_grant_surfaces_dilution_and_conditions(monkeypatch):
    item = news("OpenAI and Meta Could Get 320 Million AMD Shares for a Penny Each", lang="en")
    run_models(monkeypatch, item)
    scorer = Scorer()
    scorer.set_universe(UNIVERSE)
    [result] = scorer.score_batch([item])
    assert result.signal == "观望"
    assert "摊薄" in result.reason and "归属条件" in result.analysis


@pytest.mark.parametrize("provider", ["heuristic", "kimi"])
def test_company_roundup_preserves_names_without_assigning_tesla_direction_to_others(monkeypatch, provider):
    item = news(
        "Lucid Rises 4% as Driverless Robotaxi Testing With Nuro and Uber Begins; "
        "Tesla Falls 2% Amid SpaceX Merger Talks, Rivian Edges Higher",
        summary="Lucid is down roughly three quarters this year, yet its robotaxi gamble just hit public roads.",
        lang="en",
    )
    run_models(monkeypatch, item, signal="利空", sentiment=-0.65)
    scorer = Scorer(llm=provider)
    scorer.set_universe([
        InstrumentLite("LCID.US", "LCID", "US", name_en="Lucid"),
        InstrumentLite("TSLA.US", "TSLA", "US", "特斯拉", "Tesla"),
        InstrumentLite("RIVN.US", "RIVN", "US", name_en="Rivian"),
        InstrumentLite("UBER.US", "UBER", "US", "优步", "Uber"),
    ])
    [result] = scorer.score_batch([item])
    assert {ref.instrument_id for ref in result.instruments} == {"LCID.US", "RIVN.US", "TSLA.US", "UBER.US"}
    assert result.signal == "观望"
    assert "LCID、RIVN股价走高" in result.analysis
    assert "特斯拉股价走低" in result.analysis


def test_earlier_move_for_same_company_does_not_trigger_mixed_direction():
    scorer = Scorer(llm="heuristic")
    scorer.set_universe(UNIVERSE)
    [result] = scorer.score_batch([
        news("Nvidia shares climb 4%, then fall 2%; AMD stock drops 3%", lang="en"),
    ])
    assert result.signal == "利空"
    assert "涨跌不一" not in result.reason


@pytest.mark.parametrize("provider", ["heuristic", "kimi"])
@pytest.mark.parametrize(("title", "summary", "limited"), [
    ("英伟达答投资者问", "有投资者向公司提问，网传签下2.35亿美元订单是否属实？公司回复，请关注后续公告。", True),
    ("英伟达在互动易回答提问", "公司表示，积极开拓新市场，感谢关注。", True),
    ("英伟达董秘回复", "在手订单情况良好，公司正争取获得更多订单。", True),
    ("投资者互动：英伟达回应业务进展", "公司表示，已取得海外产品注册证书。", False),
    ("英伟达在e互动回复", "公司回答表示，本季度净利润同比增长30%。", False),
    ("格林生物：今年三季度营业收入及净利润下降的原因主要系受汇兑损益的影响",
     "有投资者在互动平台向格林生物提问，贵公司三季度营收、净利润双降的原因是什么？"
     "格林生物回复称，公司2026年三季度营业收入及净利润下降的原因主要系受汇兑损益的影响。", True),
    ("英伟达董秘回复", "公司表示，三季度净利润下降20万元，主要受汇率波动影响。", True),
    ("英伟达董秘回复", "公司表示，三季度净利润下降主要系汇率波动，同时已签订供货合同。", False),
    ("英伟达董秘回复", "公司表示，受汇率变化影响，预计下季度净利润增长20%。", False),
    ("英伟达董秘回复", "公司表示，预计受汇率变化影响，下季度净利润增长20%。", False),
    ("英伟达董秘回复", "公司表示，预计受汇率变化影响，按当前订单测算，下季度净利润增长20%。", False),
    ("英伟达董秘回复", "公司表示，预计未来汇率企稳，上季度净利润下降20%，主要是汇率波动所致。", True),
    ("英伟达董秘回复", "公司表示，预计汇率将企稳。上季度净利润下降20%，主要受汇率波动影响。", True),
    ("英伟达董秘回复", "已签订芯片供货合同，合同金额为8亿元。", False),
    ("英伟达在互动平台披露产品进展", "公司回答表示，于2026年创新推出面向异质结电池的无铟双面铜电镀工艺路线。", False),
    ("英伟达董秘回复", "已向东南亚市场供货。", False),
    ("英伟达回应投资者", "有投资者向公司提问，是否有订单？已签署供货合同。", False),
    ("英伟达发布季度财报", "营业收入同比增长30%。", False),
])
def test_investor_reply_caps_both_scoring_paths_and_reactions(monkeypatch, provider, title, summary, limited):
    scorer = Scorer(llm=provider)
    scorer.set_universe(UNIVERSE)
    item = news(title, summary=summary)
    run_models(monkeypatch, item)
    result, = scorer.score_batch([item])
    assert result.model_version.startswith(provider)
    assert result.breakdown.low_information_qa is limited
    updated = scorer.apply_reaction(result, {"NVDA.US": QuoteMove(10, 3)})
    if limited:
        assert max(result.impact_score, updated.impact_score) <= 55
    elif provider == "kimi":
        assert result.impact_score > 55


@pytest.mark.parametrize("provider", ["heuristic", "kimi"])
@pytest.mark.parametrize(("headline", "summary", "quote"), [
    ("科创50指数涨1%", "", True), ("半导体板块午盘走强", "", True),
    ("半导体ETF持续下跌", "", True), ("Semiconductor ETF kept falling", "", True),
    ("半导体板块午盘走强", "英伟达签署新订单。", False),
    ("半导体板块午盘走强", "英伟达拿下芯片供货合同。", False),
    ("科技指数涨1%，央行宣布降息", "", False),
    ("The Semiconductor ETF Kept Falling After Nvidia Raised Its Forecast", "", False),
])
def test_quote_needs_a_move_without_a_separate_event(monkeypatch, provider, headline, summary, quote):
    scorer = Scorer(llm=provider)
    scorer.set_universe(UNIVERSE)
    item = news(headline, summary=summary)
    run_models(monkeypatch, item)
    result, = scorer.score_batch([item])
    assert result.model_version.startswith(provider)
    assert result.breakdown.quote_only is quote
    if quote:
        assert result.impact_score <= 50
