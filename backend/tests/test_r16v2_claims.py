import json
from dataclasses import replace
from itertools import permutations

import pytest
from stocknews_scoring import Scorer

from app.db import Database
from app.timeutil import isoformat, utc_now
from claim_cases import DEAL, LOSS, NOTICE, alerts, article, decision, detail, ingest, use_scorer


@pytest.fixture(autouse=True)
def use_test_catalog(monkeypatch):
    # The db fixture already provides the named issuers and their real aliases.
    monkeypatch.setattr("app.main.load_seed", lambda db: 0)
    monkeypatch.setenv("RUMOR_VERDICT_ALERTS", "1")


@pytest.mark.parametrize("mode", ["kimi", "heuristic", "timeout"])
@pytest.mark.parametrize(("title", "summary", "kind", "assessment", "expected"), [
    (NOTICE + "，同时否认收购星云科技", "", "official", decision(LOSS, "confirmed", NOTICE, "official", 80), "confirmed"),
    (NOTICE, "同时否认收购星云科技", "official", decision(LOSS, "confirmed", NOTICE, "official", 98), "confirmed"),
    (NOTICE, NOTICE + "但否认收购星云科技。", "official", decision(LOSS, "confirmed", NOTICE, "official", 98), "confirmed"),
    (NOTICE, "公司回应不属实，指的是收购星云科技的消息；全年业绩预亏已获确认。",
     "official", decision(LOSS, "confirmed", NOTICE, "official", 98), "confirmed"),
    (LOSS + "，公司回应不属实", "", "official", decision(LOSS, "denied", LOSS + "，公司回应不属实", "official", 98), "denied"),
    *[(LOSS, response, "official", decision(LOSS, "denied", LOSS + "\n" + response, "official", 98), "denied")
      for response in ("公司回应：不属实。", "公司回应：“不属实”。", "公司回应称不属实。")],
    *[(title, "腾讯公告确认全年业绩预亏。", "official", decision(LOSS, "confirmed", NOTICE + "。", "official", 95), "confirmed")
      for title in ("腾讯发布全年业绩预告", "腾讯控股发布全年业绩预告")],
    ("腾讯控股发布全年业绩预告", "腾讯控股全年业绩预亏获确认。", "official",
     decision("腾讯控股全年业绩预亏", "confirmed", "腾讯控股全年业绩预亏获确认。", "official", 95), "confirmed"),
    (LOSS + "？交易所发函要求公司核实", "", "media", decision(LOSS), None),
    (LOSS + "，交易所要求公司核实并及时披露", "", "official", decision(LOSS), None),
    *[(LOSS, inquiry, "official", decision(LOSS), None) for inquiry in
      ("交易所要求公司核实并及时披露。", "交易所发出问询函，要求公司核实并及时披露。", "公司被要求核实。", "公司回应：还有待核实。")],
    (NOTICE, "公司回应：不便确认。", "official", decision(LOSS), None),
    ("腾讯发布全年业绩预告", "市场此前传闻腾讯全年业绩预亏，公司尚未回应。", "official", decision(LOSS), None),
    (LOSS, "腾讯公司否认收购星云科技。", "official", decision(LOSS, "denied", "腾讯公司否认收购星云科技。", "official", 99), None),
    ("腾讯发布全年业绩预告", "阿里巴巴公告确认全年业绩预亏。", "official",
     decision(LOSS, "confirmed", "阿里巴巴公告确认全年业绩预亏。", "official", 99), None),
    ("腾讯公告确认全年业绩预盈", "", "official", decision("腾讯全年业绩预盈", "confirmed", "腾讯公告确认全年业绩预盈", "official", 99), None),
    (NOTICE, "", "official", decision(LOSS, "confirmed", NOTICE, "official", 79), None),
    (NOTICE, "", "official", decision(LOSS, "confirmed", NOTICE, "news", 99), None),
    (NOTICE, "", "media", decision(LOSS, "confirmed", NOTICE, "official", 99), None),
    (LOSS, "公司回应：“不属实”。", "media", decision(LOSS, "denied", LOSS + "\n公司回应：“不属实”。", "news", 99), None),
    (LOSS, "", "official", decision(LOSS, "confirmed", NOTICE, "official", 99), None),
    (LOSS + "？交易所要求核实", "", "official", decision(LOSS, "confirmed", LOSS, "official", 99), None),
    (LOSS, "交易所要求核实并及时披露。", "official", decision(LOSS, "confirmed", LOSS, "official", 99), None),
    ("腾讯发布全年业绩预告", "消息人士称腾讯公告确认全年业绩预亏。", "media", decision(LOSS), None),
    (LOSS, "", "media", decision(LOSS), None),
])
def test_followup_from_collection_to_alert(client, monkeypatch, mode, title, summary, kind, assessment, expected):
    answers = {"post": decision(LOSS), "report": assessment}
    use_scorer(client, monkeypatch, answers, mode)
    assert ingest(client, article("post", "传闻：" + LOSS, 8, "social")) == 1
    since = isoformat(utc_now())
    assert ingest(client, article("report", title, 1, kind, summary)) == 1
    rows = client.get("/v1/news", params={"sort": "time"}).json()["items"]
    if expected and mode == "kimi":
        assert [(r["id"], r["rumor_status"]) for r in rows] == [("report", expected)]
        assert detail(client, "report")["related_sources"][0]["source_url"].endswith("/post")
        assert alerts(client, since) == [("report", "rumor_" + expected)]
    else:
        assert detail(client, "post")["rumor_status"] == "unverified"
        assert all(r["rumor_status"] in ("unverified", None) for r in rows)
        assert alerts(client, since) == []


@pytest.mark.parametrize("order", list(permutations(("h1", "h2", "report"))))
@pytest.mark.parametrize("comparison", ["", "，上半年亦亏"])
@pytest.mark.parametrize("mode", ["kimi", "heuristic"])
def test_report_periods_survive_all_arrival_orders(client, monkeypatch, order, comparison, mode):
    h1, h2 = (f"腾讯控股{period}经营业绩预计亏损" for period in ("上半年", "下半年"))
    first, second = (4, 3) if comparison else (23, 14)
    items = {"h1": article("h1", h1, first, "social"), "h2": article("h2", h2 + comparison, second, "social"),
             "report": article("report", h1, 1, summary="腾讯控股公告确认上半年经营业绩预计亏损。")}
    use_scorer(client, monkeypatch, {"h1": decision(h1), "h2": decision(h2),
                                    "report": decision(h1, "confirmed", h1 + "\n" + items["report"].summary, "official", 90)}, mode)
    since = isoformat(utc_now())
    for key in order:
        assert ingest(client, items[key]) == 1
    cards = client.get("/v1/news").json()["items"]
    if mode == "heuristic":
        assert {r["id"]: r["rumor_status"] for r in cards} == {"h1": "unverified", "h2": "unverified", "report": None}
        assert alerts(client, since) == []
        return
    assert {r["id"]: r["rumor_status"] for r in cards} == {"report": "confirmed", "h2": "unverified"}
    assert [s["source_url"] for s in detail(client, "report")["related_sources"]] == [items["h1"].source_url]
    assert detail(client, "h2")["is_rumor"]
    assert alerts(client, since) == [("report", "rumor_confirmed")]


@pytest.mark.parametrize("mode", ["kimi", "heuristic", "timeout"])
def test_background_and_undecided_offer_preserve_second_claim(client, monkeypatch, mode):
    claim = DEAL + "20%股权"
    items = [article("loss", "传闻：" + LOSS, 8, "social"), article("deal", "据传" + claim, 7, "social"),
             article("report", NOTICE, 2, summary="有关腾讯收购星云科技，双方均未回应媒体问询。"),
             article("inquiry", "关于收购星云科技20%股权的公告", 1, instrument_hints=["00700.HK"],
                     summary="公司尚未决定是否收购星云科技20%股权，目前仅在就此征求意见。")]
    use_scorer(client, monkeypatch, {"loss": decision(LOSS), "deal": decision(claim),
                                    "report": decision(LOSS, "confirmed", NOTICE, "official", 90),
                                    "inquiry": decision(claim)}, mode)
    since = isoformat(utc_now())
    for item in items:
        ingest(client, item)
    assert detail(client, "deal")["rumor_status"] == "unverified"
    assert alerts(client, since) == ([("report", "rumor_confirmed")] if mode == "kimi" else [])

@pytest.mark.parametrize(("field", "bad"), [
    ("claim", None), ("status", "refuted"), ("evidence_quote", []), ("evidence_source_type", "Official"),
    ("confidence", True), ("confidence", "99"), ("confidence", 80.0), ("confidence", 101), ("confidence", -1),
])
def test_invalid_or_missing_field_cannot_resolve(client, monkeypatch, field, bad):
    malformed = decision(LOSS, "confirmed", NOTICE, "official", 95)
    missing = dict(malformed)
    del missing[field]
    malformed[field] = bad
    answers = {"post": decision(LOSS), "report": malformed}
    use_scorer(client, monkeypatch, answers)
    since = isoformat(utc_now())
    ingest(client, article("post", "传闻：" + LOSS, 7, "social"))
    ingest(client, article("report", NOTICE, 1))
    assert detail(client, "report")["model_version"].startswith("heuristic")
    answers["report"] = missing
    store = client.app.state.news
    raw = store.raw_from_row(store.get_news("report"))
    assert store.save_score(Scorer().score_batch([raw])[0])
    assert detail(client, "report")["model_version"].startswith("heuristic")
    assert detail(client, "post")["rumor_status"] == "unverified" and alerts(client, since) == []


def test_forged_heuristic_result_cannot_write_a_verdict(client, monkeypatch):
    store = client.app.state.news
    use_scorer(client, monkeypatch, {"post": decision(LOSS), "report": decision(LOSS, "confirmed", NOTICE, "official", 99)})
    ingest(client, article("post", "传闻：" + LOSS, 6, "social"))
    store.add_many([article("report", NOTICE, 2)])
    raw, = store.unscored()
    llm, = Scorer().score_batch([raw])
    assert llm.claim_assessment.status == "confirmed"
    since = isoformat(utc_now())
    assert store.save_score(replace(llm, model_version="heuristic-v3"), source_item=raw)
    assert detail(client, "post")["rumor_status"] == "unverified" and alerts(client, since) == []


def test_model_rumor_survives_rule_rescore_filters_and_old_cursor(client, db, monkeypatch):
    store = client.app.state.news
    use_scorer(client, monkeypatch, {"primary": decision(), "a": decision(), "b": decision()})
    ingest(client, article("primary", LOSS, 2, "media"), article("a", "电力供需报告", 1, "media"),
           article("b", "商品消费调查", 4, "media"))
    with db.connect() as conn:
        conn.execute("UPDATE news SET impact_score=CASE id WHEN 'a' THEN 99 WHEN 'primary' THEN 75 ELSE 15 END")
    query = {"include_rumors": False, "limit": 1}
    page = client.get("/v1/news", params=query).json()
    cursor = page["next_cursor"]
    assert [r["id"] for r in page["items"]] == ["a"] and cursor
    use_scorer(client, monkeypatch, {"primary": decision(LOSS)})
    raw = store.raw_from_row(store.get_news("primary"))
    assert store.save_score(Scorer().score_batch([raw])[0])
    client.app.state.ingestion._scorer = Scorer("heuristic")
    assert ingest(client, replace(article("repeat", "传闻：" + LOSS, 1, "media"), source_name="普通媒体")) == 1
    row = detail(client, "primary")
    assert row["model_version"].startswith("heuristic")
    assert row["rumor_status"] == row["verification_status"] == "unverified" and row["is_rumor"]
    assert 0 < row["credibility"] <= 50 and row["score_breakdown"]["source_cred"] == pytest.approx(row["credibility"] / 100)
    for sort in ("impact", "time"):
        assert all(r["id"] != "primary" for r in client.get("/v1/news", params={"include_rumors": False, "sort": sort}).json()["items"])
    assert [r["id"] for r in client.get("/v1/news", params=query | {"cursor": cursor}).json()["items"]] == ["b"]


@pytest.mark.parametrize(("title", "summary", "reason"), [
    ("财联社：瑞银预计标普500指数在明年年底前升至7500点", "", "瑞银预计标普500指数明年底升至7500点"),
    ("财联社：瑞银分析师称：预计标普500指数在明年年底前升至7500点", "", "瑞银分析师预计标普500指数明年底升至7500点"),
    ("瑞银称欧洲股市的企业业绩与估值仍缺乏结构性增长动力", "", "瑞银认为盈利和估值的增长动力不足"),
    ("Nutanix盘前下跌10.7%，公司将于明日公布财报", "", "财报将于明日披露，盈利仍待观察"),
    *[("腾讯拟收购星云科技股权", context + "本次收购完成后，腾讯将首次把星云科技计入集团合并报表。",
       "取得控制权后首次并表，将增加腾讯合并收入") for context in
      ("上年合并范围不变。", "标的公司自身合并范围不变。", "上季度合并范围不变。")],
    ("腾讯拟收购星云科技股权", "本次收购完成后，腾讯合并范围不变。星云科技此前已纳入合并范围。", "标的已纳入腾讯合并范围"),
])
def test_model_reason_preserves_speaker_timing_and_consolidation(client, monkeypatch, title, summary, reason):
    use_scorer(client, monkeypatch, {"story": decision() | {"reason": reason}})
    ingest(client, article("story", title, 1, "media", summary))
    row = detail(client, "story")
    assert row["model_version"].startswith("kimi")
    store = client.app.state.news
    if store.score_from_row(store.get_news("story")).breakdown.quote_only:
        assert "财报公布后" not in row["reason"] and "看好" not in row["reason"]
    else:
        assert row["reason"] == reason


def test_codex_evidence_rescore_and_late_origin_do_not_duplicate_alert(client, monkeypatch):
    answers = {"post": decision(LOSS), "report": decision(LOSS, "confirmed", NOTICE, "official", 80),
               "late": decision(LOSS)}
    use_scorer(client, monkeypatch, answers, "codex")
    ingest(client, article("post", "传闻：" + LOSS, 20, "social"))
    since = isoformat(utc_now())
    ingest(client, article("report", NOTICE, 1))
    assert alerts(client, since) == [("report", "rumor_confirmed")]
    since = isoformat(utc_now())
    store = client.app.state.news
    raw = store.raw_from_row(store.get_news("report"))
    assert store.save_score(Scorer("codex").score_batch([raw])[0])
    ingest(client, article("late", LOSS, 10, "social"))
    assert detail(client, "report")["rumor_status"] == "confirmed"
    assert alerts(client, since) == []

@pytest.mark.parametrize("late", [False, True])
def test_tracked_media_origin_preserves_history_without_corroborating_official_score(client, db, monkeypatch, late):
    items = [article("post", "传闻：" + LOSS, 5, "media"), article("report", NOTICE, 1)]
    use_scorer(client, monkeypatch, {"post": decision(LOSS), "report": decision(LOSS, "confirmed", NOTICE, "official", 90)})
    for item in reversed(items) if late else items:
        ingest(client, item)
    store = client.app.state.news
    row = store.get_news("report")
    assert row["rumor_status"] == "confirmed" and "另有" not in store.raw_from_row(row).summary
    with db.connect() as conn:
        history = conn.execute("SELECT after_score FROM news_impact_changes WHERE news_id='report' ORDER BY seq").fetchall()
        assert len(history) == 2 and history[-1]["after_score"] == row["impact_score"]
    assert detail(client, "report")["related_sources"][0]["source_url"] == items[0].source_url


def test_reassessment_cannot_replace_unrelated_claim_on_legacy_representative(client, db, monkeypatch):
    use_scorer(client, monkeypatch, {"report": decision(LOSS, "confirmed", NOTICE, "official", 99)})
    store = client.app.state.news
    store.add_many([article("report", NOTICE, 1)])
    with db.connect() as conn:
        conn.execute("""UPDATE news SET rumor_claim=?,rumor_status='unverified',
                        rumor_started_at='2026-01-01T00:00:00Z' WHERE id='report'""", (DEAL,))
    since = isoformat(utc_now())
    client.app.state.ingestion.score_pending()
    raw = store.raw_from_row(store.get_news("report"))
    assert store.save_score(Scorer().score_batch([raw])[0])
    row = store.get_news("report")
    assert (row["rumor_status"], row["rumor_claim"], row["is_rumor"]) == ("unverified", DEAL, 1)
    assert alerts(client, since) == []


@pytest.mark.parametrize(("claim", "quote", "summary", "status", "hints"), [
    (LOSS, "交易所发函询问腾讯全年业绩预亏是否属实？", "", "confirmed", []),
    (LOSS, "腾讯全年业绩预亏仍待核实，公司仅否认收购星云科技。", "", "denied", []),
    (LOSS, "腾讯披露子公司阅文集团全年业绩预亏。", "", "confirmed", []),
    ("腾讯下半年亏损", "腾讯下半年亏损？", "公司仅确认上半年亏损，下半年数据尚未披露。", "confirmed", []),
    (LOSS, "腾讯全年业绩预亏，交易所要求核实并及时披露。", "", "confirmed", []),
    (LOSS, "腾讯否认全年业绩预亏。", "", "confirmed", []),
    (LOSS, NOTICE, "", "denied", []),
    (LOSS, NOTICE, "", "confirmed", ["600519.SH"]),
    (LOSS, "腾讯控股全年业绩预亏。", "交易所发出问询函，要求核实。", "confirmed", []),
    (LOSS, "（更新）腾讯全年业绩预亏", "交易所要求核实。", "confirmed", []),
], ids=["exchange-inquiry", "denial-of-acquisition", "subsidiary", "wrong-period",
        "pending-verification", "denial-as-confirmation", "confirmation-as-denial", "wrong-filer",
        "bare-alias-inquiry", "bare-updated-inquiry"])
def test_unsupported_official_verdict_keeps_original(client, monkeypatch, claim, quote, summary, status, hints):
    use_scorer(client, monkeypatch, {"post": decision(claim), "official": decision(claim, status, quote, "official", 96)})
    since = isoformat(utc_now())
    assert ingest(client, article("post", "传闻：" + claim, 8, "social")) == 1
    assert ingest(client, article("official", quote, 1, summary=summary, instrument_hints=hints)) == 1
    assert detail(client, "official")["model_version"].startswith("kimi")
    assert detail(client, "post")["rumor_status"] == "unverified"
    assert detail(client, "official")["rumor_status"] == "unverified"
    assert alerts(client, since) == []


@pytest.mark.parametrize(("title", "lede"), [
    ("贵州茅台发布年度业绩公告", NOTICE),
    ("交易所就腾讯全年业绩预亏发出问询函", LOSS + "。"),
])
def test_filing_context_cannot_verify_an_unsupported_lede(client, monkeypatch, title, lede):
    use_scorer(client, monkeypatch, {"post": decision(LOSS), "other": decision(LOSS, "confirmed", lede, "official", 96)})
    since = isoformat(utc_now())
    assert ingest(client, article("post", "传闻：" + LOSS, 8, "social")) == 1
    assert ingest(client, article("other", title, 1, summary=lede)) == 1
    assert detail(client, "post")["rumor_status"] == "unverified"
    assert detail(client, "other")["rumor_status"] == "unverified"
    assert alerts(client, since) == []


@pytest.mark.parametrize("supported", [False, True])
def test_upgrade_rechecks_previously_stored_verdict(client, db, monkeypatch, supported):
    answers = {"post": decision(LOSS), "report": decision(LOSS, "confirmed", NOTICE, "official", 96)}
    use_scorer(client, monkeypatch, answers)
    since = isoformat(utc_now())
    assert ingest(client, article("post", "传闻：" + LOSS, 8, "social")) == 1
    assert ingest(client, article("report", NOTICE, 1)) == 1
    with db.connect() as conn:
        conn.execute("DELETE FROM meta WHERE key='news_claim_evidence_r16v2'")
        if not supported:
            question = "交易所发函询问腾讯全年业绩预亏是否属实？"
            answers["report"] = decision(LOSS, "confirmed", question, "official", 96)
            conn.execute("UPDATE news SET title=?,rumor_assessment_json=? WHERE id='report'",
                         (question, json.dumps(answers["report"])))
    for _ in range(2):
        Database(db.path)
        client.app.state.ingestion.score_pending()
        assert detail(client, "report")["rumor_status"] == ("confirmed" if supported else "unverified")
        assert alerts(client, since) == ([("report", "rumor_confirmed")] if supported else [])


@pytest.mark.parametrize("title", ["（更新）腾讯控股发布年度业绩预告", "(更新)腾讯控股发布年度业绩预告",
                                   "腾讯控股发布年度业绩预告（更新）", "腾讯控股发布年度业绩预告。"])
def test_updated_official_lede_reaches_model(client, monkeypatch, title):
    lede = "腾讯正式确认全年业绩预亏。"
    seen = use_scorer(client, monkeypatch, {"post": decision(LOSS), "first": decision(),
                                           "updated": decision(LOSS, "confirmed", lede, "official", 96)})
    assert ingest(client, article("post", "传闻：" + LOSS, 8, "social")) == 1
    assert ingest(client, article("first", "腾讯控股发布年度业绩预告", 2, summary="公司将在稍后公布具体数据。")) == 1
    since = isoformat(utc_now())
    assert ingest(client, article("updated", title, 1, summary=lede)) == 1
    assert seen["updated"]["summary"] == lede
    row = detail(client, "updated")
    assert row["rumor_status"] == "confirmed" and row["model_version"].startswith("kimi")
    assert row["summary"] == lede and detail(client, "first")["rumor_status"] is None
    assert alerts(client, since) == [("updated", "rumor_confirmed")]


@pytest.mark.parametrize("merged", [False, True], ids=["original", "merged-card"])
def test_prefixed_main_claim_survives_upgrade(client, db, monkeypatch, merged):
    post = article("post", "传闻：" + LOSS, 8, "social")
    report = article("report", NOTICE, 1)
    assert ingest(client, report if merged else post) == 1
    with db.connect() as conn:
        conn.execute("DELETE FROM meta WHERE key='news_llm_claims_r16v2'")
        conn.execute("""UPDATE news SET rumor_claim=?,rumor_started_at=?,rumor_status_at=published_at,
                        rumor_status=?,rumor_assessment_json=NULL""",
                     (post.title, isoformat(post.published_at), "confirmed" if merged else "unverified"))
    Database(db.path)
    since = isoformat(utc_now())
    use_scorer(client, monkeypatch, {"report": decision(LOSS, "confirmed", NOTICE, "official", 98)})
    if not merged:
        client.app.state.news.add_many([report])
    assert client.app.state.ingestion.score_pending() == 1
    assert [(r["id"], r["rumor_status"]) for r in client.get("/v1/news").json()["items"]] == [("report", "confirmed")]
    assert alerts(client, since) == [("report", "rumor_confirmed")]


@pytest.mark.parametrize(("post_name", "official_name"), [
    ("腾讯控股", "腾讯控股"), ("腾讯控股", "腾讯"), ("腾讯", "腾讯控股"),
    ("宁德时代", "宁德时代"), ("宁德", "宁德时代"), ("宁德时代", "CATL"),
])
@pytest.mark.parametrize("order", list(permutations(("post", "other", "report"))))
def test_official_lede_matches_catalog_issuer(client, monkeypatch, post_name, official_name, order):
    claim = post_name + "上半年经营业绩预计亏损"
    other = post_name + "下半年经营业绩预计亏损"
    quote = official_name + "正式确认上半年经营业绩预计亏损。"
    use_scorer(client, monkeypatch, {"post": decision(claim), "other": decision(other),
                                    "report": decision(official_name + "上半年经营业绩预计亏损", "confirmed", quote, "official", 97)})
    since = isoformat(utc_now())
    items = {"post": article("post", claim, 8, "social"), "other": article("other", other + "，上半年曾经亏损", 7, "social"),
             "report": article("report", official_name + "发布业绩预告", 1, summary=quote)}
    for key in order:
        assert ingest(client, items[key]) == 1
    assert detail(client, "report")["rumor_status"] == "confirmed"
    assert [s["source_url"] for s in detail(client, "report")["related_sources"]] == [items["post"].source_url]
    assert detail(client, "other")["rumor_status"] == "unverified"
    assert alerts(client, since) == [("report", "rumor_confirmed")]
