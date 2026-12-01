import json
from dataclasses import replace
from datetime import timedelta

import pytest
from stocknews_scoring import InstrumentRef, RawNews, Scorer
from stocknews_scoring.heuristic import source_assessment

from claim_cases import DEAL, decision, use_scorer

from app.db import Database
from app.timeutil import isoformat, utc_now


@pytest.fixture(autouse=True)
def enable_verdict_alerts(monkeypatch):
    monkeypatch.setenv("RUMOR_VERDICT_ALERTS", "1")


def report(key, title, hours, source, source_type):
    return RawNews(key, title, "", source, utc_now() - timedelta(hours=hours),
                   source_type=source_type, source_url="https://example.org/" + key)


def score(store):
    for result in Scorer(llm="heuristic").score_batch(store.unscored()):
        assert store.save_score(replace(result, instruments=[InstrumentRef("600519.SH", 1)], impact_score=45))


@pytest.mark.parametrize(("source", "kind", "title", "status"), [
    ("公司公告", "official", "腾讯公告确认收购星云科技", "confirmed"),
    ("Reuters", "media", "腾讯收购星云科技", None),
    ("交易所披露", "official", "腾讯澄清：收购星云科技的传闻不实", "denied"),
    ("公司公告", "official", "腾讯未筹划收购星云科技", "denied"),
    ("财联社电报", "media", "腾讯否认收购星云科技", None),
    ("财联社电报", "media", "消息人士否认腾讯收购星云科技", None),
    ("Reuters", "media", "腾讯收购其他科技", None),
    ("市场转载", "media", "腾讯收购星云科技", None),
])
def test_followup_with_delayed_collection(client, monkeypatch, source, kind, title, status):
    use_scorer(client, monkeypatch, {"post": decision(DEAL), "followup":
               decision(DEAL, status or "unverified", title, "official" if kind == "official" else "news", 95)})
    store = client.app.state.news
    origin = report("post", "传闻：腾讯拟收购星云科技", 50, "讨论区", "social")
    store.add_many([origin])
    client.app.state.ingestion.score_pending()
    first = client.get("/v1/news/post").json()
    assert (first["rumor_status"], first["rumor_status_at"]) == ("unverified", isoformat(origin.published_at))
    followup = report("followup", title, 20, source, kind)
    store.add_many([followup])
    since = isoformat(utc_now())
    client.app.state.ingestion.score_pending()
    alerts = client.get("/v1/news/alerts", params={"since": since, "min_impact": 95}).json()["items"]
    if status is None:
        assert client.get("/v1/news/post").json()["rumor_status"] == "unverified"
        assert alerts == []
    else:
        [item] = alerts
        assert (item["id"], item["rumor_status"], item["alert_reason"]) == ("followup", status, "rumor_" + status)
        assert item["rumor_status_at"] == isoformat(followup.published_at) and not item["is_rumor"]
        assert len(item["related_sources"]) == 1
        raw = store.raw_from_row(store.get_news("followup"))
        assert raw.rumor_resolution == status and not source_assessment(raw, model_rumor=True)[0]
        assert client.get("/v1/news/alerts", params={"since": isoformat(utc_now())}).json()["items"] == []


def test_backfill_from_related_source_runs_once(client, db):
    store = client.app.state.news
    claim = report("post", "传闻：腾讯拟收购星云科技", 4, "讨论区", "social")
    result = report("company", "腾讯收购星云科技", 2, "公司公告", "official")
    ordinary = report("ordinary", "季度消费数据发布", 1, "Reuters", "media")
    store.add_many([result, ordinary])
    store.add_many([claim])  # late arrival of the original claim
    score(store)
    with db.connect() as conn:
        conn.execute("UPDATE news SET rumor_status=NULL,rumor_started_at=NULL,rumor_claim=NULL,rumor_status_at=NULL,rumor_alert_at=NULL")
        conn.execute("""UPDATE news SET related_sources_json=? WHERE id='company'""",
                     (json.dumps([{"source_name": "讨论区", "source_type": "social",
                                   "published_at": isoformat(claim.published_at)}]),))
        conn.execute("DELETE FROM meta WHERE key='news_rumor_status_r10'")
    for _ in range(2):
        Database(db.path)
        assert store.get_news("company")["rumor_status_at"] == isoformat(claim.published_at)
        assert store.get_news("company")["rumor_status"] == "unverified"
        assert store.get_news("ordinary")["rumor_status"] is None


def test_upgrade_keeps_separate_denial_without_model_evidence(client, db):
    store = client.app.state.news
    post = report("old", "传闻：腾讯拟收购星云科技", 45, "讨论区", "social")
    denial = report("denial", "腾讯否认收购星云科技", 12, "财联社电报", "media")
    store.add_many([post])
    score(store)
    with db.connect() as conn:
        conn.execute("UPDATE news SET rumor_status=NULL,rumor_started_at=NULL,rumor_claim=NULL,rumor_status_at=NULL")
    store.add_many([denial])
    score(store)
    assert store.get_news("old") and store.get_news("denial")
    with db.connect() as conn:
        conn.execute("DELETE FROM meta WHERE key='news_rumor_status_r10'")
    Database(db.path)
    assert store.get_news("old")["rumor_status"] == "unverified"
    assert store.get_news("denial")["rumor_status"] is None
    assert client.get("/v1/news/alerts", params={"since": isoformat(utc_now()), "min_impact": 90}).json()["items"] == []


def test_official_denial_can_recount_anonymous_background(client, monkeypatch):
    store = client.app.state.news
    post = report("post", "传闻：腾讯拟收购星云科技", 22, "讨论区", "social")
    denial = replace(report("denial", "腾讯公告：收购星云科技的传闻不实", 1, "公司公告", "official"),
                     summary="此前有消息人士称双方正在磋商。")
    use_scorer(client, monkeypatch, {"post": decision(DEAL), "denial": decision(DEAL, "denied", denial.title, "official", 99)})
    store.add_many([post, denial])
    client.app.state.ingestion.score_pending()
    item = store.get_news("denial")
    assert item["rumor_status"] == "denied" and not item["is_rumor"]


@pytest.mark.parametrize(("issuer", "resolved"), [("00700.HK", True), ("600519.SH", False)])
def test_generic_official_notice_requires_matching_issuer_and_action(client, monkeypatch, issuer, resolved):
    store = client.app.state.news
    claim = report("post", "传闻：腾讯拟收购星云科技", 30, "讨论区", "social")
    notice = replace(report("notice", "本公司澄清：未筹划收购星云科技", 1, "交易所披露", "official"),
                     instrument_hints=[issuer])
    use_scorer(client, monkeypatch, {"post": decision(DEAL), "notice": decision(DEAL, "denied", notice.title, "official", 99)})
    store.add_many([claim, notice])
    client.app.state.ingestion.score_pending()
    assert store.get_news("notice")["rumor_status"] == ("denied" if resolved else "unverified")


def test_republished_unverified_claim_does_not_become_historical_confirmation(client, db):
    store = client.app.state.news
    first = report("first", "传闻：腾讯拟收购星云科技", 10, "讨论区", "social")
    repeat = report("repeat", "腾讯收购星云科技", 8, "Reuters", "media")
    store.add_many([first, repeat])
    score(store)
    assert store.get_news("repeat")["rumor_status"] is None
    with db.connect() as conn:
        conn.execute("""UPDATE news SET rumor_status=NULL,rumor_claim=NULL,rumor_started_at=NULL,
            rumor_status_at=NULL,rumor_alert_at=NULL,is_rumor=1,verification_status='unverified'""")
        conn.execute("DELETE FROM meta WHERE key='news_rumor_status_r10'")
    Database(db.path)
    assert store.get_news("repeat")["rumor_status"] == "unverified"


def test_newer_authoritative_correction_survives_duplicate_and_rescore(client, monkeypatch):
    store = client.app.state.news
    post = report("post", "传闻：腾讯拟收购星云科技", 50, "讨论区", "social")
    denial = report("no", "腾讯否认收购星云科技", 25, "公司公告", "official")
    correction = report("yes", "腾讯公告确认收购星云科技", 2, "交易所", "official")
    use_scorer(client, monkeypatch, {"post": decision(DEAL), "no": decision(DEAL, "denied", denial.title, "official", 90),
                                    "yes": decision(DEAL, "confirmed", correction.title, "official", 95)})
    store.add_many([post, denial])
    client.app.state.ingestion.score_pending()
    assert store.get_news("no")["rumor_status"] == "denied"
    store.add_many([correction])
    client.app.state.ingestion.score_pending()
    assert store.get_news("yes")["rumor_status"] == "confirmed"
    previous = store.get_news("yes")["rumor_alert_at"]
    assert store.add_many([denial, post]) == (0, 2)
    assert store.get_news("yes")["rumor_alert_at"] == previous
