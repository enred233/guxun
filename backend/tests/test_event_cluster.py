from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from itertools import combinations
from pathlib import Path

import pytest

from stocknews_scoring import RawNews, Scorer
from stocknews_scoring.heuristic import HEURISTIC_VERSION

from app.db import Database
from app.event_cluster import EventMatcher, corroborating_source_count, migrate_duplicate_rows, normalize_title, same_event
from app.news_store import NewsStore
from app.timeutil import isoformat, parse_datetime, utc_now


_AUDIT_TIME = datetime(2026, 11, 24, 16, tzinfo=timezone.utc)


def news(news_id: str, title: str, source: str, hours_ago: float, source_type: str = "media") -> RawNews:
    return RawNews(
        id=news_id, title=title, summary="公开快讯", source_name=source,
        source_url=f"https://example.com/{news_id}", published_at=_AUDIT_TIME - timedelta(hours=hours_ago),
        source_type=source_type, instrument_hints=["600519.SH"],
    )


def test_rolling_quote_keeps_latest_and_source_history(db: Database) -> None:
    store = NewsStore(db)
    sina = news("sina", "美国天然气期货上涨 5%", "新浪全球快讯", 1)
    cls = news("cls", "美国天然气价格走高 5.7%，能源市场波动", "财联社电报", 2)
    assert same_event(sina.title, cls.title, sina.published_at, cls.published_at)

    added, duplicates = store.add_many([sina, cls])

    assert (added, duplicates) == (1, 1)
    pending = store.unscored()
    assert [item.id for item in pending] == ["sina"]
    assert store.add_many([cls]) == (0, 1)
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM news").fetchone()
        assert row["dup_count"] == 1
        serialized = store.serialize(dict(row))
        assert serialized["related_sources"] == [{
            "source_name": "财联社电报", "source_type": "media",
            "source_url": "https://example.com/cls",
            "published_at": cls.published_at.isoformat().replace("+00:00", "Z"),
        }]
        assert store.raw_from_row(row).corroborating_sources == 1


def test_bare_price_can_match_rewritten_event() -> None:
    first = news("price-a", "LME 铜价跌至 9500", "新浪全球快讯", 2)
    second = news("price-b", "LME 伦铜报价 9500.0", "财联社电报", 1)
    assert same_event(first.title, second.title, first.published_at, second.published_at)


def test_cluster_rescore_includes_supplement_after_dateline_cleanup(db):
    store = NewsStore(db)
    now = utc_now()
    primary = replace(news("europe", "欧洲三大股指集体收跌", "财联社电报", 1),
                      published_at=now, summary="财联社11月25日电，主要指数收低。")
    peer = replace(news("dax", "德国DAX 30指数初步收跌1.46%", "新浪全球快讯", 1),
                   published_at=now - timedelta(seconds=1), summary="收盘报24966.94点。")
    store.add_many([primary])
    first, = store.unscored()
    store.save_score(Scorer(llm="heuristic").score_batch([first])[0], source_item=first)
    assert store.add_many([peer]) == (0, 1)
    updated, = store.unscored()
    assert updated.id == primary.id
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM news").fetchone()
        assert row["summary_original"] == primary.summary
        assert "财联社11月25日电" not in row["summary"] and primary.summary in updated.summary
        for fact in ("1.46%", "24966.94"):
            assert fact in row["summary"] and fact in updated.summary


@pytest.mark.parametrize("arrival", ["sina-first", "sina-last", "old-db"])
@pytest.mark.parametrize(("headline", "source"), [
    ("思泉新材：高性能导热散热产品建设项目（二期）用地成功摘牌", "东方财富全球快讯"),
    ("创业板引入做市商制度在即 券商积极筹备技术、业务准备", "财联社电报"),
])
def test_wrapped_flash_and_plain_headline_keep_both_sources(db, arrival, headline, source):
    plain = news("plain", headline, source, 1)
    wrapped = news("wrapped", f"【{headline}】记者获悉，有关方面已披露项目详情。" + "项目情况详见今日披露的正式公告。", "新浪全球快讯", 1.03)
    store = NewsStore(db)
    if arrival == "old-db":
        with db.connect() as conn:
            for item in (plain, wrapped):
                conn.execute(
                    """INSERT INTO news(id,title,title_norm,summary,source_name,source_type,source_url,published_at,created_at,lang)
                       VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (item.id, item.title, normalize_title(item.title), item.summary, item.source_name, "media",
                     item.source_url, isoformat(item.published_at), isoformat(item.published_at), "zh"),
                )
            conn.execute("DELETE FROM meta WHERE key='news_flash_reprints_r7'")
        db.init()
        db.init()
        assert db.get_meta("news_flash_reprints_r7") == "1"
    else:
        first, second = (wrapped, plain) if arrival == "sina-first" else (plain, wrapped)
        assert store.add_many([first]) == (1, 0)
        assert store.add_many([second]) == (0, 1)
    with db.connect() as conn:
        row, = conn.execute("SELECT * FROM news").fetchall()
    links = {row["source_url"], *(s["source_url"] for s in store.serialize(dict(row))["related_sources"])}
    assert links == {wrapped.source_url, plain.source_url}


@pytest.mark.parametrize(("wrapper", "body", "peer", "minutes"), [
    ("财经要闻", "工厂完成审批", "财经要闻", 1),
    ("益诺思通过日本PMDA全面系统GLP检查", "消息有待澄清", "益诺思通过日本PMDA全面系统GLP检查", 1),
    ("思泉新材二期项目预计投资+15亿元", "披露详情", "思泉新材二期项目预计投资-15亿元", 1),
    ("益诺思通过日本PMDA全面系统GLP检查", "披露详情", "益诺思通过日本PMDA全面系统GLP检查", 11),
])
def test_flash_reprint_rejects_labels_corrections_different_claims_and_old_reports(db, wrapper, body, peer, minutes):
    store = NewsStore(db)
    first = news("wrapped", f"【{wrapper}】{body}。" + "记者今日从公司了解了事情的相关经过，全文见公司发布的情况说明。", "新浪全球快讯", 1)
    second = replace(news("plain", peer, "财联社电报", 1), published_at=first.published_at + timedelta(minutes=minutes))
    store.add_many([first, second])
    assert db.count("news") == 2


def test_rolling_quotes_use_exchange_session_boundary() -> None:
    before_open = datetime(2026, 11, 24, 22, 59, tzinfo=timezone.utc)
    after_open = before_open + timedelta(minutes=1)
    next_morning = after_open + timedelta(hours=12)
    first_title, other_title = "纽约期银下跌 6%", "纽约白银价格下挫 2.0%"
    assert not same_event(first_title, other_title, before_open, after_open)
    assert same_event(first_title, other_title, after_open, next_morning)


def test_official_announcement_wins_over_media(db: Database) -> None:
    store = NewsStore(db)
    store.add_many([
        news("media", "贵州茅台发布年度利润分配公告", "东方财富全球快讯", 2),
        news("official", "贵州茅台：年度利润分配公告", "东方财富公告", 1, "official"),
    ])
    assert [item.id for item in store.unscored()] == ["official"]


def test_existing_rows_are_migrated_and_merged(db: Database) -> None:
    first = news("first", "美国天然气期货上涨 5%", "新浪全球快讯", 2)
    second = news("second", "美国天然气价格走高 5.0%", "财联社电报", 1)
    with db.connect() as conn:
        for item in (first, second):
            conn.execute(
                """INSERT INTO news
                (id,title,title_norm,summary,source_name,source_type,source_url,published_at,created_at,lang)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    item.id, item.title, item.title, item.summary, item.source_name, item.source_type,
                    item.source_url, item.published_at.isoformat(), item.published_at.isoformat(), "zh",
                ),
            )
        removed = migrate_duplicate_rows(conn)
        rows = conn.execute("SELECT * FROM news").fetchall()
    assert removed == 1
    assert len(rows) == 1
    assert rows[0]["id"] == "second"
    assert rows[0]["dup_count"] == 1


@pytest.mark.parametrize("titles", [
    pytest.param((
        "夜盘期货收盘：沪铜跌超5% 沪铝跌超2%",
        "【夜盘期货收盘】国际铜夜盘收跌6.08%，沪铜收跌5.29%，沪铝收跌2.34%",
    ), id="china-metals-night-close"),
    pytest.param((
        "欧洲三大股指集体收跌",
        "欧洲STOXX 600指数初步收跌0.78%，报632.03点",
        "德国DAX 30指数初步收跌1.46%，报24966.94点",
    ), id="europe-index-close"),
    pytest.param((
        "美国天然气期货涨超5.00%，现报3.700美元/百万英热",
        "财联社11月25日电，美国天然气期货上涨5%，至每百万英热单位3.349美元",
        "美国天然气期货在期权到期前大涨 6%",
    ), id="us-natural-gas"),
    pytest.param((
        "财联社11月25日电，伦敦金属交易所（LME）铜价下跌5.5%，跌至3月23日以来最低",
        "财联社11月24日电，LME伦铜跌幅扩大，现跌5.04%，最新报11859.5美元/吨",
    ), id="lme-copper"),
    pytest.param((
        "财联社11月24日电，慧与科技CEO表示，随着时间推移，客户实现AI芯片多元化是自然而然的",
        "慧与（HPE）首席执行官：长期来看，客户实现 AI 芯片多元化属于自然趋势",
    ), id="hpe-ai-chip-diversification"),
    pytest.param((
        "美国11月消费者信心指数升至103.3 高于所有预期",
        "美国消费者信心升至近两年最高 对经济和就业市场更乐观",
        "Consumer confidence shoots up after Democrats' midterm victories — though inflation worries persist",
    ), id="us-conference-board-confidence"),
    # Three more contemporaneous groups from the audit-period database snapshot.
    pytest.param((
        "财联社11月25日电，英伟达CEO黄仁勋将于今日太平洋时间下午12:30（北京时间凌晨4:30）举行全员会议",
        "英伟达黄仁勋将于太平洋时间周二中午12:30召开全体员工大会",
    ), id="nvidia-all-hands"),
    pytest.param((
        "Pimco称AI带来的颠覆性风险提升债券吸引力",
        "【Pimco首席投资官称AI带来的颠覆性风险提升债券吸引力】Pimco(品浩)的Daniel Ivascyn表示",
    ), id="pimco-ai-credit-outlook"),
    pytest.param((
        "财联社11月25日电，据报道，特朗普尚未就对伊朗战争的下一步行动做出最终决定",
        "市场消息：美国总统特朗普总统尚未就对伊朗战争的下一步行动做出最终决定",
    ), id="us-iran-decision"),
])
def test_audit_duplicate_groups(titles: tuple[str, ...]) -> None:
    matcher = EventMatcher()
    for left, right in combinations(titles, 2):
        assert matcher.same_event(left, right, _AUDIT_TIME, _AUDIT_TIME + timedelta(minutes=2))


@pytest.mark.parametrize("titles", [
    pytest.param((
        "Why Avnet (AVT) Stock Is Down Today: Semiconductor Sector Selloff",
        "Why Diodes (DIOD) Stock Is Down Today: Semiconductor Sector Selloff",
        "Why Lattice Semiconductor (LSCC) Stock Is Down Today: Semiconductor Sector Selloff",
    ), id="avnet-diodes-lattice"),
    pytest.param((
        "Sandisk Sinks 14% as Memory Stocks Give Back Nvidia’s Huang Rally",
        "IREN Sinks 14% as AI Stocks Give Back Nvidia’s Huang Rally",
        "CoreWeave Sinks 14% as AI Stocks Give Back Nvidia’s Huang Rally",
        "Nebius Sinks 14% as AI Stocks Give Back Nvidia’s Huang Rally",
    ), id="sandisk-iren-coreweave-nebius"),
])
def test_audit_different_primary_entities(titles: tuple[str, ...]) -> None:
    for left, right in combinations(titles, 2):
        assert not same_event(left, right, _AUDIT_TIME, _AUDIT_TIME)


@pytest.mark.parametrize(("left", "right"), [
    ("纽约期银跌5%", "现货白银跌5%"),
    ("LME 铜价下跌 5%", "沪铜价格下跌 5%"),
    ("天然气期货 NGF27 涨5%", "天然气期货 NGG27 涨5%"),
    ("纳斯达克100指数期货下跌 2%", "纳斯达克100指数下跌 2%"),
    ("NVIDIA Shares Drop After Nasdaq Composite Slips", "AMD Shares Drop After Nasdaq Composite Slips"),
    ("Tesla stock falls 4%", "Why Did Tesla Stock Fall On Friday?"),
    ("Tesla stock gains 4%", "Tesla shares gain on new self-driving software"),
    ("国内部分商品期货夜盘收盘 主力合约大面积飘红", "夜盘期货收盘：沪铜跌超5% 沪铝跌超2%"),
    ("LME 伦铜报价 9500", "LME 伦铜借贷规则最低门槛下调"),
    ("密歇根大学消费者信心指数升至 55", "美国消费者信心指数升至 103.3"),
    ("慧与（HPE）首席执行官：AI需求具备持续性", "慧与（HPE）首席执行官：客户实现AI芯片多元化"),
])
def test_distinct_contracts_and_event_types_stay_separate(left: str, right: str) -> None:
    assert not same_event(left, right, _AUDIT_TIME, _AUDIT_TIME)


def test_index_close_keeps_constituent_details_and_distinct_publishers(db: Database) -> None:
    store = NewsStore(db)
    items = [
        news("dax", "德国DAX 30指数初步收跌1.46%", "新浪全球快讯", 1.01),
        news("stoxx", "欧洲STOXX 600指数初步收跌0.78%", "新浪财经", 1.02),
        news("europe", "欧洲三大股指集体收跌", "财联社电报", 1),
    ]
    assert store.add_many(items) == (1, 2)
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM news").fetchone()
    assert row["id"] == "europe"
    assert "DAX" in row["summary"] and "STOXX" in row["summary"]
    assert row["dup_count"] == 2 and corroborating_source_count(row) == 1


def test_market_wrap_does_not_borrow_equity_identity_from_summary() -> None:
    assert not same_event(
        "Samsung Electronics Stocks Rise 6.7%", "Nvidia stock falls 7%", _AUDIT_TIME, _AUDIT_TIME,
        left_summary="The prior day's NVIDIA-led rally lifted technology companies.",
    )
    assert not same_event(
        "Stock Market Today: Dow Dips, Nasdaq Skids As Nvidia Dives", "Nvidia stock falls 7%",
        _AUDIT_TIME, _AUDIT_TIME,
    )


def test_only_new_independent_source_invalidates_a_recent_current_score(db: Database) -> None:
    store = NewsStore(db)
    item = replace(news("primary", "贵州茅台发布年度利润分配公告", "东方财富公告", 0, "official"),
                   published_at=utc_now())
    store.add_many([item])
    with db.connect() as conn:
        conn.execute("UPDATE news SET scored_at=?, model_version=?", (isoformat(item.published_at), HEURISTIC_VERSION))
    store.add_many([replace(item, id="same-publisher", source_name="东方财富全球快讯", source_url="https://example.com/same")])
    assert store.unscored() == []
    store.add_many([replace(item, id="other-publisher", source_name="财联社电报", source_url="https://example.com/other",
                            source_type="media")])
    assert [item.id for item in store.unscored()] == ["primary"]
    assert store.unscored()[0].corroborating_sources == 1


@pytest.mark.parametrize(("source_type", "verification"), [("media", "news"), ("official", "official")])
def test_community_discussion_rescores_and_rule_scored_report_stays_separate(
    db: Database, source_type: str, verification: str,
) -> None:
    store = NewsStore(db)
    scorer = Scorer(llm="heuristic")
    initial = replace(news(
        "first-post", "传闻：英伟达CEO黄仁勋将于周二复职", "市场讨论一", 0, "social",
    ), published_at=utc_now() - timedelta(hours=1), summary="论坛正文", author="example-user")
    store.add_many([initial])
    raw = store.unscored()[0]
    assert (raw.summary, raw.author, raw.community_discussions) == ("", None, 1)
    initial_result = scorer.score_batch([raw])[0]
    assert initial_result.is_rumor and initial_result.credibility <= 35
    assert store.save_score(initial_result, source_item=raw)

    repeated = replace(initial, id="repeated-post", source_name="市场讨论二", source_url="https://example.com/repeated")
    store.add_many([repeated])
    assert not store.save_score(initial_result, source_item=raw)
    raw = store.unscored()[0]
    assert raw.community_discussions == 2 and raw.summary == ""
    repeated_result = scorer.score_batch([raw])[0]
    assert repeated_result.breakdown.novelty > initial_result.breakdown.novelty
    assert repeated_result.impact_score > initial_result.impact_score
    assert repeated_result.credibility == initial_result.credibility
    assert repeated_result.reason == "多处讨论，尚未证实"
    assert store.save_score(repeated_result, source_item=raw)
    # The same feed entry reappears on subsequent polling rounds.
    store.add_many([replace(repeated, published_at=repeated.published_at + timedelta(minutes=1))])
    assert store.unscored() == []

    confirmed = news("confirmation", "英伟达CEO黄仁勋将于周二复职", "财联社电报", 0, source_type)
    confirmed = replace(confirmed, published_at=initial.published_at + timedelta(minutes=15))
    store.add_many([confirmed])
    raw = store.unscored()[0]
    assert raw.id == confirmed.id and "另有" not in raw.summary
    result = scorer.score_batch([raw])[0]
    assert (result.is_rumor, result.verification_status, result.credibility) == (False, verification, None)
    assert store.save_score(result, source_item=raw)
    row = store.get_news(confirmed.id)
    assert row is not None
    public = store.serialize(row)
    assert public["source_type"] == source_type
    assert public["related_sources"] == [] and public["rumor_status"] is None
    origin = store.serialize(store.get_news(initial.id))
    assert origin["rumor_status"] == "unverified"
    assert [source["source_url"] for source in origin["related_sources"]] == [repeated.source_url]


def test_one_community_can_repeat_a_post_topic_within_two_hours(db: Database) -> None:
    store = NewsStore(db)
    first = news("p1", "传闻：腾讯控股将扩大股份回购", "市场讨论", 5, "social")
    late_repeat = replace(first, id="p2", source_url="https://example.com/p2",
                          published_at=first.published_at + timedelta(hours=3))
    clustered_repeat = replace(first, id="p3", source_url="https://example.com/p3",
                               published_at=late_repeat.published_at + timedelta(minutes=20))
    store.add_many([first, late_repeat])
    assert store.unscored()[0].community_discussions == 1
    store.add_many([clustered_repeat])
    assert store.unscored()[0].community_discussions == 2


def test_aggregation_or_denial_does_not_confirm_a_community_claim(db: Database) -> None:
    store = NewsStore(db)
    initial = news("post", "网传：英伟达CEO黄仁勋将于周二复职", "市场讨论", 2, "social")
    aggregator = news("aggregate", "英伟达CEO黄仁勋将于周二复职", "Google News", 1)
    denial = news("denial", "英伟达否认CEO黄仁勋将于周二复职", "财联社电报", 0)
    store.add_many([initial, aggregator])
    store.add_many([denial])
    results = Scorer(llm="heuristic").score_batch(store.unscored())
    assert {result.news_id for result in results} == {"post", "denial"}
    for result in results:
        assert store.save_score(result)
    assert store.get_news("post")["rumor_status"] == "unverified"
    assert store.get_news("denial")["rumor_alert_at"] is None


def test_rolling_quote_does_not_confirm_a_different_community_claim(db: Database) -> None:
    store = NewsStore(db)
    store.add_many([
        news("post", "传闻：美国天然气期货下跌 5%", "市场讨论", 2, "social"),
        news("news", "美国天然气期货上涨 5%", "财联社电报", 1),
    ])
    assert {item.id for item in store.unscored()} == {"post", "news"}


@pytest.mark.parametrize(("claim", "report"), [
    ("网传：腾讯宣布500亿元股份回购计划", "腾讯宣布50亿元股份回购计划"),
    ("Rumor: Nvidia to acquire Arm for $50 billion", "Nvidia to acquire Arm for $5 billion"),
    ("网传：黄仁勋将于周二复职", "Nvidia board reinstates Jensen Huang as CEO on Wednesday"),
])
def test_conflicting_community_amount_or_weekday_is_not_confirmed(db: Database, claim: str, report: str) -> None:
    store = NewsStore(db)
    store.add_many([
        news("post", claim, "市场讨论", 2, "social"),
        news("report", report, "财联社电报", 1),
    ])
    assert {item.id for item in store.unscored()} == {"post", "report"}


def test_equivalent_bilingual_weekdays_and_units_can_be_confirmed() -> None:
    matcher = EventMatcher()
    assert matcher.same_event(
        "网传：黄仁勋将于周二复职",
        "Nvidia board reinstates Jensen Huang as CEO on Tuesday",
        _AUDIT_TIME, _AUDIT_TIME, community=True,
    )
    assert matcher.same_event(
        "Rumor: Nvidia to acquire Arm for $50 billion", "Nvidia to acquire Arm for $50,000 million",
        _AUDIT_TIME, _AUDIT_TIME, community=True,
    )
    assert matcher.same_event(
        "传闻：腾讯宣布净利润增加5个百分點", "腾讯宣布净利润增加5个百分点",
        _AUDIT_TIME, _AUDIT_TIME, community=True,
    )


def test_later_aggregator_preserves_separate_community_claim(db: Database) -> None:
    store = NewsStore(db)
    post = news("post", "传闻：美国天然气期货上涨 5%", "市场讨论", 2, "social")
    editorial = news("editorial", "美国天然气期货上涨 5%", "财联社电报", 1)
    store.add_many([post, editorial])
    assert {item.id for item in store.unscored()} == {"editorial", "post"}
    store.add_many([news("aggregate", "美国天然气期货上涨 6%", "Google News", 0)])
    assert {item.id for item in store.unscored()} == {"aggregate", "post"}
    assert next(item for item in store.unscored() if item.id == "post").rumor_resolution == "unverified"


@pytest.mark.parametrize("title", [
    "英伟达董事会宣布黄仁勋重新担任首席执行官",
    "Nvidia Board Reinstates Jensen Huang as CEO",
])
def test_named_executive_role_return_is_matched_across_languages(db: Database, title: str) -> None:
    store = NewsStore(db)
    initial = news("post", "他们为了套我，甚至让黄仁勋重回英伟达", "V2EX 投资社区", 2, "social")
    denial = news("denial", "Nvidia says Jensen Huang will not return to Nvidia", "Reuters", 1.5)
    official = news("role-return", title, "英伟达董事会公告", 1, "official")
    store.add_many([initial, denial, official])
    pending = {item.id: item for item in store.unscored()}
    assert set(pending) == {"role-return", "denial", "post"}
    assert pending["post"].community_discussions == 1
    assert pending["role-return"].community_discussions == 0


def test_legacy_community_author_and_body_are_scrubbed(db: Database) -> None:
    store = NewsStore(db)
    item = news("old-post", "网传：英伟达即将发布新产品", "Reddit r/stocks", 1, "social")
    store.add_many([item])
    with db.connect() as conn:
        conn.execute("DELETE FROM meta WHERE key='news_community_privacy_r5'")
        conn.execute("""UPDATE news SET author='example-user',summary='私人帖子正文',
            signal='观望',impact_score=40,scored_at=? WHERE id=?""", (isoformat(utc_now()), item.id))
    db.init()
    with db.connect() as conn:
        row = conn.execute("SELECT author,summary,scored_at FROM news WHERE id=?", (item.id,)).fetchone()
        assert tuple(row) == (None, "", None)
        version = conn.execute("SELECT summary FROM news_score_history WHERE news_id=?", (item.id,)).fetchone()
        assert tuple(version) == ("",)


@pytest.fixture
def business_reports() -> list[RawNews]:
    path = Path(__file__).with_name("fixtures") / "r6_event_reports.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    for row in rows:
        row["published_at"] = parse_datetime(row["published_at"])
    return [RawNews(**row) for row in rows]


@pytest.mark.parametrize("migrate", [False, True], ids=["ingestion", "startup"])
def test_production_business_reports_merge_and_keep_primary(
    db: Database, business_reports: list[RawNews], migrate: bool,
) -> None:
    store = NewsStore(db)
    if migrate:
        with db.connect() as conn:
            conn.execute("DELETE FROM meta WHERE key='news_business_cluster_r6'")
            for item in business_reports:
                conn.execute(
                    """INSERT INTO news (id,title,title_norm,summary,source_name,source_type,source_url,
                        published_at,created_at,lang,scored_at,impact_score,model_version)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (item.id, item.title, item.title, item.summary, item.source_name, item.source_type, item.source_url,
                     isoformat(item.published_at), isoformat(item.published_at), item.lang,
                     isoformat(utc_now()), 96.8 if item.source_name == "CNBC Top News" else 78.6, HEURISTIC_VERSION),
                )
        db.init()
        db.init()
    else:
        assert store.add_many(reversed(business_reports)) == (2, 6)
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM news ORDER BY published_at").fetchall()
        assert [row["id"] for row in rows] == [business_reports[0].id, business_reports[6].id]
        for row, related in zip(rows, (business_reports[1:6], business_reports[7:])):
            assert {source["source_url"] for source in store.serialize(row)["related_sources"]} == {
                item.source_url for item in related
            }
            assert row["dup_count"] == len(related)
        if migrate:
            assert rows[1]["scored_at"]
            assert rows[1]["impact_score"] == 96.8
            assert conn.execute("SELECT value FROM meta WHERE key='news_business_cluster_r6'").fetchone()[0] == "6"


def test_liquidation_window_and_distinct_company_or_amount(business_reports: list[RawNews]) -> None:
    matcher = EventMatcher()
    primary, rewrite = business_reports[0], business_reports[2]

    def matches(title: str, interval: timedelta, summary: str = rewrite.summary) -> bool:
        return matcher.same_event(
            primary.title, title, primary.published_at, primary.published_at + interval,
            left_summary=primary.summary, right_summary=summary,
        )

    assert matches(rewrite.title, timedelta(hours=48))
    assert not matches(rewrite.title, timedelta(hours=48, seconds=1))
    assert not matches(rewrite.title.replace("1.16", "2.16"), timedelta(hours=2))
    assert not matches(
        rewrite.title, timedelta(hours=2),
        rewrite.summary.replace("北京友谊使者商贸有限公司", "广州友诚商贸有限公司")
        .replace("北京友谊使者公司", "广州友诚公司"),
    )
    assert not matches("三七分！永辉与腾讯合资公司解散清算，永辉分得1.16亿", timedelta(hours=2), "")
    assert not matches("永辉与茅台合资公司宣布分红1.16亿元", timedelta(hours=2), rewrite.summary)


@pytest.mark.parametrize("title", [
    "Sanofi agrees to buy Nvidia for $41 billion",
    "Nvidia agrees to buy Insmed for $41 billion",
    "Sanofi weighs takeover of Insmed",
    "Sanofi will not acquire Insmed",
    "Sanofi acquires 5% stake in Insmed",
    "Insmed shares rally 14%",
    "Top Midday Stories: Tesla Stock Falls; Sanofi to Buy Insmed",
])
def test_different_acquisition_claims_stay_separate(business_reports: list[RawNews], title: str) -> None:
    cnbc = business_reports[6]
    assert not same_event(cnbc.title, title, cnbc.published_at, cnbc.published_at, left_summary=cnbc.summary)


def test_acquisition_window_and_conflicting_transaction_price(business_reports: list[RawNews]) -> None:
    original = business_reports[-1]
    at = original.published_at
    rewritten = "赛诺菲宣布以410亿美元收购Insmed"
    assert same_event(original.title, rewritten, at, at + timedelta(hours=24), left_summary=original.summary)
    assert not same_event(original.title, rewritten, at, at + timedelta(hours=24, seconds=1),
                          left_summary=original.summary)
    assert not same_event(original.title, rewritten.replace("410", "400"), at, at, left_summary=original.summary)


def test_followup_cannot_conflict_with_a_merged_acquisition_price(db: Database) -> None:
    first = news("first", "Sanofi agrees to buy Insmed for $41 billion", "Yahoo Finance NVDA", 2)
    primary = news("primary", "Sanofi acquires Insmed", "财联社电报", 1)
    conflicting = news("conflict", "Insmed shares rally 14% after Sanofi agrees to buy it for $42 billion", "CNBC Top News", 0)
    store = NewsStore(db)
    assert store.add_many([first, primary]) == (1, 1)
    assert store.add_many([conflicting]) == (1, 0)
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM news WHERE id='primary'").fetchone()
        source = store.serialize(row)["related_sources"][0]
        assert source["source_url"] == first.source_url
        assert set(source) == {"source_name", "source_url", "published_at", "source_type"}


def test_joint_venture_rejects_other_named_and_unnamed_ventures() -> None:
    same_event_time = (_AUDIT_TIME, _AUDIT_TIME)
    base = "永辉与茅台合资公司宣布解散，清算所得三七分"
    other = "永辉与茅台另一家合资公司也将解散，清算款同样三七分"
    assert not same_event(base, other, *same_event_time)
    base = "永辉与茅台旗下友诚贸易有限公司（合资公司）解散，永辉分得1.16亿元"
    assert not same_event(base, base.replace("友诚", "同心"), *same_event_time)
    partial = "永辉与茅台合资公司进入解散清算阶段，永辉持有30%股权"
    assert same_event(partial, partial, *same_event_time)
