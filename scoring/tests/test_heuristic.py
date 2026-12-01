from datetime import datetime, timedelta, timezone

import pytest

from stocknews_scoring.heuristic import EntityMatcher, evaluate, novelty_score, source_assessment
from stocknews_scoring.models import InstrumentLite, RawNews


NOW = datetime(2026, 11, 24, 8, 0, tzinfo=timezone.utc)
UNIVERSE = (
    InstrumentLite("NVDA.US", "NVDA", "US", "英伟达", "NVIDIA Corporation", ["黄仁勋", "Jensen Huang"]),
    InstrumentLite("00700.HK", "700", "HK", "腾讯控股", "Tencent Holdings Limited"),
    InstrumentLite("600519.SH", "600519", "A", "贵州茅台", aliases=["茅台"]),
    InstrumentLite("A.US", "A", "US", "安捷伦", "Agilent Technologies"),
    InstrumentLite("IT.US", "IT", "US", name_en="Gartner, Inc."),
    InstrumentLite("BRK.B.US", "BRK.B", "US", "伯克希尔", "Berkshire Hathaway"),
)


def news(title: str, **overrides) -> RawNews:
    values = {
        "id": "example",
        "title": title,
        "summary": "",
        "source_name": "一般媒体",
        "published_at": NOW,
    }
    values.update(overrides)
    return RawNews(**values)


def test_entity_names_aliases_and_market_codes():
    matcher = EntityMatcher(UNIVERSE)
    item = news("腾讯、600519发布公告", summary="Jensen Huang和Berkshire Hathaway也将出席")
    refs = {ref.instrument_id: ref.relevance for ref in matcher.extract(item)}
    assert set(refs) == {"00700.HK", "600519.SH", "NVDA.US", "BRK.B.US"}
    assert refs["00700.HK"] > refs["NVDA.US"]
    item = news("0700、00700、NVDA、BRK.B")
    assert [ref.instrument_id for ref in matcher.extract(item)] == ["00700.HK", "NVDA.US", "BRK.B.US"]
    assert [ref.instrument_id for ref in matcher.extract(news("nvidia、茅台"))] == ["NVDA.US", "600519.SH"]


def test_ticker_boundaries_and_ambiguous_short_symbols():
    matcher = EntityMatcher(UNIVERSE)
    item = news("nvda NVDA2 xNVDA ticker_NVDA A IT 700 6005197 100700 0007001")
    assert matcher.extract(item) == []
    item = news("$A NYSE: IT A.US 英伟达NVDA")
    assert {ref.instrument_id for ref in matcher.extract(item)} == {"A.US", "IT.US", "NVDA.US"}


def test_unmentioned_hints_are_supplemental_and_hk_hints_require_the_allowlist():
    matcher = EntityMatcher(UNIVERSE)
    item = news("无正文线索", instrument_hints=["aapl.us", "NVDA.US", "aapl.us", "00999.HK", "00700.HK"])
    assert matcher.extract(item) == []
    assert [candidate.id for candidate in matcher.candidates([matcher.associate(item)])] == ["NVDA.US", "00700.HK"]

    item.title = "腾讯公布年度业绩"
    assert [(ref.instrument_id, ref.relevance) for ref in matcher.extract(item)] == [
        ("00700.HK", 0.95),
    ]


def test_candidates_rank_mentions_first_and_limit_batch_universe():
    instruments = [InstrumentLite(f"{index:06d}.SH", f"{index:06d}", "A", "样本公司") for index in range(89)]
    instruments.append(InstrumentLite("600001.SH", "600001", "A", "提示公司"))
    item = news("样本公司有新进展", instrument_hints=[instruments[-1].id])
    matcher = EntityMatcher(instruments)
    candidates = matcher.candidates([matcher.associate(item)], limit=90)
    assert len(candidates) == 80
    assert instruments[-1] not in candidates


@pytest.mark.parametrize(
    ("title", "source_name", "source_type", "source_url", "verification", "credibility"),
    [
        ("公司公告", "某企业", "official", None, "official", 0.95),
        ("事项披露", "深圳证券交易所", "media", None, "official", 0.95),
        ("披露回购", "某公司公告", "media", None, "official", 0.95),
        ("New filing", "US SEC Filings", "media", None, "official", 0.95),
        ("New filing", "SEC News Digest", "media", None, "news", 0.6),
        ("公司发布新产品", "Reuters", "media", None, "news", 0.8),
        ("公司发布新产品", "财联社", "media", None, "news", 0.8),
        ("Nvidia unveils new product - Bloomberg", "Google News", "aggregator", None, "news", 0.8),
        ("Nvidia unveils new product", "Google News / Reuters", "aggregator", None, "news", 0.8),
        ("公司发布新产品", "Google News", "aggregator", "https://hkexnews.hk/example", "official", 0.95),
        ("公司发布新产品", "Google News", "aggregator", "https://notreuters.com", "news", 0.6),
        ("公司发布新产品", "一般媒体", "media", None, "news", 0.6),
    ],
)
def test_source_credibility_table(title, source_name, source_type, source_url, verification, credibility):
    item = news(title, source_name=source_name, source_type=source_type, source_url=source_url)
    assert source_assessment(item) == (False, verification, None, credibility)


@pytest.mark.parametrize(
    ("title", "summary", "source_name", "source_type", "credibility"),
    [
        ("CEO returns", "", "Reddit", "media", 20),
        ("CEO returns", "", "普通来源", "social", 20),
        ("网传将回购", "另有两家来源报道", "普通来源", "media", 40),
        ("据多位知情人士称 CEO 将回归", "另有 99 家来源报道", "证券时报", "media", 55),
        ("Nvidia reportedly cuts guidance", "Also reported by 2 other sources", "Reuters", "media", 50),
        ("CEO returns, sources said", "", "Reuters", "media", 40),
    ],
)
def test_rumor_credibility_and_conditional_language(title, summary, source_name, source_type, credibility):
    item = news(title, summary=summary, source_name=source_name, source_type=source_type)
    score = evaluate(item, EntityMatcher(UNIVERSE), [], NOW)
    assert score.title_zh == title
    assert score.is_rumor and score.verification_status == "unverified"
    assert score.credibility == credibility
    assert score.breakdown.source_cred == credibility / 100
    assert "证实" in score.analysis and "不确定性" in score.analysis
    assert len(score.reason) <= 40


@pytest.mark.parametrize(
    ("title", "signal"),
    [
        ("腾讯预增超预期，宣布回购", "利好"),
        ("茅台获批新项目并中标", "利好"),
        ("Nvidia beats expectations and raises guidance", "利好"),
        ("Nvidia wins a contract and gets approval", "利好"),
        ("FDA approves Nvidia technology for use in new devices", "利好"),
        ("公司预亏遭立案，重要股东减持", "利空"),
        ("苹果不获批新产品", "利空"),
        ("Nvidia misses expectations and cuts guidance", "利空"),
        ("Executive resigns after lawsuits and recalls", "利空"),
        ("Nvidia did not beat expectations", "利空"),
        ("Nvidia not only beat expectations but also upgraded guidance", "利好"),
        ("公司无明显下滑", "利好"),
        ("腾讯披露下次股东会召开日期", "观望"),
    ],
)
def test_sentiment_dictionary(title, signal):
    result = evaluate(news(title), EntityMatcher(UNIVERSE), [], NOW)
    assert result.signal == signal
    assert result.breakdown.sentiment_strength == abs(result.sentiment)
    assert result.reason and len(result.reason) <= 40
    assert "不确定性" in result.analysis


def test_sentiment_degree_and_conflicting_signals():
    matcher = EntityMatcher(UNIVERSE)
    slight = evaluate(news("公司小幅下滑"), matcher, [], NOW)
    sharp = evaluate(news("公司大幅下滑"), matcher, [], NOW)
    assert sharp.sentiment < slight.sentiment < 0
    mixed = evaluate(news("Nvidia beats expectations but cuts guidance"), matcher, [], NOW)
    assert mixed.signal == "观望"


@pytest.mark.parametrize(
    ("title", "sentiment"),
    [
        ("NVIDIA beats profit expectations", 0.78),
        ("NVIDIA BEATS QUARTERLY EARNINGS ESTIMATES", 0.78),
        ("Nvidia misses quarterly earnings estimates", -0.76),
    ],
)
def test_earnings_expectations_with_modifiers(title, sentiment):
    result = evaluate(news(title), EntityMatcher(UNIVERSE), [], NOW)
    assert result.sentiment == pytest.approx(sentiment)


def test_novelty_and_recency():
    assert novelty_score("ABC！", ["ABD"]) == pytest.approx(2 / 3)
    assert novelty_score("腾讯 宣布 回购。", ["英伟达新品", "腾讯宣布回购"]) == 0.0
    assert novelty_score("茅台", ["英伟达"]) == 1.0
    item = news("腾讯宣布回购", published_at=NOW - timedelta(hours=6))
    result = evaluate(item, EntityMatcher(UNIVERSE), [item.title], NOW)
    assert result.breakdown.novelty == 0
    assert result.breakdown.recency == pytest.approx(0.5)


def test_no_instrument_discount_also_applies_to_macro():
    matcher = EntityMatcher(UNIVERSE)
    unlinked = evaluate(news("公司举行例会"), matcher, [], NOW)
    linked = evaluate(news("腾讯举行例会"), matcher, [], NOW)
    macro = evaluate(news("欧洲央行宣布维持利率不变，强调仍关注通胀"), matcher, [], NOW)
    assert unlinked.impact_score == pytest.approx(linked.impact_score * 0.6, abs=0.1)
    assert macro.event_type == "macro" and macro.instruments == []
    assert macro.impact_score == unlinked.impact_score


def _ids(matcher, title):
    return [ref.instrument_id for ref in matcher.extract(news(title))]


def test_common_word_company_names_do_not_match_ordinary_phrases():
    matcher = EntityMatcher((
        *UNIVERSE,
        InstrumentLite("TGT.US", "TGT", "US", "塔吉特", "Target Corporation"),
        InstrumentLite("META.US", "META", "US", "Meta", "Meta Platforms, Inc."),
    ))
    assert _ids(matcher, "Analysts raise Nvidia price target to $200") == ["NVDA.US"]
    assert _ids(matcher, "Nvidia Price Targets Raised") == ["NVDA.US"]
    assert _ids(matcher, "we missed the target again") == []
    assert _ids(matcher, "Target reports earnings") == ["TGT.US"]
    assert _ids(matcher, "Meta announces layoffs") == ["META.US"]
    assert _ids(matcher, "META and Meta Platforms") == ["META.US"]
    assert _ids(matcher, "a meta analysis of studies") == []


def test_four_digit_hk_codes_need_context_so_years_and_index_levels_do_not_match():
    matcher = EntityMatcher((
        InstrumentLite("02020.HK", "02020", "HK", "安踏体育"),
        InstrumentLite("03690.HK", "3690", "HK", "美团"),
        InstrumentLite("00700.HK", "00700", "HK", "腾讯控股"),
    ))
    for title in ("2020年以来营收增长", "沪指涨至3690点", "股价2020元", "In 2020, sales rose", "收盘3690"):
        assert _ids(matcher, title) == [], title
    for title in ("2020.HK公告", "港股2020", "股票代码：3690", "(HK 3690)", "3690 HK Equity", "0700、02020"):
        assert _ids(matcher, title), title


@pytest.mark.parametrize("title", [
    "Apple in talks to buy X, sources familiar with the matter said",
    "A source familiar with the matter says the deal is near",
    "Company said to be weighing a sale",
    "Executive may leave, according to people with knowledge of the matter",
    "According to two unnamed sources, the company will restructure",
    "Citing sources, the firm plans layoffs",
    "Company allegedly hid losses",
    "据熟悉相关情况的人士透露，公司将重组",
    "据接近交易的人士称，公司将被收购",
    "市场传言公司将回购",
    "市场消息：某公司正在谈判",
    "市場消息:某公司正在談判",
    "据称某公司将重组",
    "爆料称新机将发布",
    "知情者透露高管将离职",
])
def test_anonymous_sourcing_is_labeled_as_rumor(title):
    assert source_assessment(news(title, source_name="证券时报"))[0:2] == (True, "unverified")


@pytest.mark.parametrize("title", [
    "据路透社报道，公司将增发",
    "据公司称，产品将于下月发布",
    "Fed rate cut speculation grows",
    "The company said it will buy back shares",
    "Analyst says guidance looks conservative",
])
def test_named_attribution_is_not_a_rumor(title):
    assert source_assessment(news(title, source_name="证券时报"))[0] is False


@pytest.mark.parametrize(
    ("title", "signal"),
    [
        ("公司终止回购", "利空"),
        ("公司取消增持计划", "利空"),
        ("公司回购股份失败", "利空"),
        ("Apple cancels its share buyback", "利空"),
        ("公司撤销立案", "利好"),
        ("SEC closes probe into Apple", "利好"),
        ("Apple wins lawsuit", "利好"),
        ("Apple wins patent lawsuit against Samsung", "利好"),
        ("公司胜诉", "利好"),
        ("Apple loses lawsuit", "利空"),
        ("公司净利润同比增长18%", "利好"),
        ("公司营收增长30%", "利好"),
        ("公司营收增长放缓", "利空"),
        ("公司利润下降20%", "利空"),
        ("公司亏损扩大", "利空"),
        ("公司申请破产", "利空"),
        ("Profit jumps 30%", "利好"),
        ("Shares surge on record profit", "利好"),
        ("Revenue plunges 40%", "利空"),
        ("Stock tumbles after warning", "利空"),
        ("公司业绩未下滑", "利好"),
    ],
)
def test_cancellations_dismissals_and_common_growth_phrases(title, signal):
    assert evaluate(news(title), EntityMatcher(UNIVERSE), [], NOW).signal == signal


@pytest.mark.parametrize("title", [
    "公司预计未来三年利润增长",
    "非洲市场净利润同比增长",
    "无锡某公司业绩预增",
    "无人机龙头营收增长30%",
    "非常强劲的业绩预增",
    "无论外部环境如何，公司业绩预增",
])
def test_negation_characters_inside_ordinary_words_do_not_flip_polarity(title):
    assert evaluate(news(title), EntityMatcher(UNIVERSE), [], NOW).signal == "利好"


@pytest.mark.parametrize("title", ["公司无意减持", "公司未减持", "公司不会下调评级"])
def test_real_negations_still_reverse_polarity(title):
    assert evaluate(news(title), EntityMatcher(UNIVERSE), [], NOW).signal == "利好"
