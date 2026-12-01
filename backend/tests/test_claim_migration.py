import pytest
from fastapi.testclient import TestClient

from app.db import Database
from app.main import create_app
from app.timeutil import isoformat, utc_now
from claim_cases import LOSS, alerts, article, ingest
from conftest import settings_for


def write_legacy_text(db, field, value):
    with db.connect() as conn:
        conn.execute(f"UPDATE news SET {field}=CAST(? AS TEXT) WHERE id='legacy'", (value,))
        stored = conn.execute(f"SELECT typeof({field}), hex({field}) FROM news WHERE id='legacy'").fetchone()
        assert tuple(stored) == ("text", value.hex().upper())


def check_legacy_reads(client, since):
    for sort in ("time", "impact"):
        response = client.get("/v1/news", params={"sort": sort})
        assert response.status_code == 200
        assert "neighbor" in {r["id"] for r in response.json()["items"]}
    assert client.get("/v1/news/neighbor").status_code == 200
    response = client.get("/v1/news/alerts", params={"since": since, "min_impact": 0, "watchlist_only": False})
    assert response.status_code == 200
    assert "neighbor" in {r["id"] for r in response.json()["items"]}


@pytest.mark.parametrize("baseline", ["49fdd3e", "cff7c06"])
def test_gbk_text_survives_two_legacy_upgrades(client, db, tmp_path, monkeypatch, baseline):
    since = isoformat(utc_now())
    ingest(client, article("legacy", "行业调研", 1), article("neighbor", "腾讯发布年度报告", 2))
    with db.connect() as conn:
        # Both schemas predate cached row validation. Main also predates LLM assessments.
        conn.execute("DROP TRIGGER news_validate_changes")
        conn.execute("DROP INDEX idx_news_unchecked")
        conn.execute("DROP INDEX idx_news_unscored_valid")
        for trigger in ("rank_publish", "rank_external_writer", "rank_expired_rows",
                        "rank_news_insert", "rank_news_update", "rank_news_delete"):
            conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
        conn.execute("DROP VIEW IF EXISTS rank_input")
        conn.execute("ALTER TABLE news DROP COLUMN row_valid")
        if "filing_issuer_ids_json" in {r["name"] for r in conn.execute("PRAGMA table_info(news)")}:
            conn.execute("ALTER TABLE news DROP COLUMN filing_issuer_ids_json")
        conn.execute("DELETE FROM meta WHERE key='news_claim_evidence_r16v2'")
        if baseline == "49fdd3e":
            conn.execute("ALTER TABLE news DROP COLUMN rumor_assessment_json")
            conn.execute("DELETE FROM meta WHERE key='news_llm_claims_r16v2'")
    write_legacy_text(db, "summary", "旧稿".encode("gbk"))
    monkeypatch.setattr("app.main.load_seed", lambda db: 0)
    for _ in range(2):
        with TestClient(create_app(settings_for(tmp_path), enable_background=False)) as reopened:
            check_legacy_reads(reopened, since)


@pytest.mark.parametrize(("field", "encoded", "expected"), [
    ("summary", "旧稿".encode("gbk"), "旧稿"), ("title", "旧稿".encode("gbk"), "旧稿"),
    ("source_name", "旧报".encode("gbk"), "旧报"),
    ("summary", b"\xff", "\ufffd"),
])
def test_live_legacy_text_preserves_neighbor_and_restart(client, db, field, encoded, expected):
    since = isoformat(utc_now())
    ingest(client, article("legacy", "行业调研", 1), article("neighbor", "腾讯发布年度报告", 2))
    write_legacy_text(db, field, encoded)
    check_legacy_reads(client, since)
    with db.connect() as conn:
        assert conn.execute(f"SELECT {field} FROM news WHERE id='legacy'").fetchone()[0] == expected
    Database(db.path)
    check_legacy_reads(client, since)


@pytest.mark.parametrize(("kind", "status", "field", "value"), [
    ("official", "refuted", "published_at", "日期待补"),
    ("official", "denied", "published_at", "2026-02-30T10:00:00Z"),
    ("social", "unverified", "published_at", "2026-02-30T10:00:00Z"),
    ("social", "unverified", "rumor_claim", None),
    ("official", "confirmed", "score_breakdown_json", "[1]"),
    ("official", "denied", "related_sources_json", "{"),
    ("social", "unverified", "instruments_json", "[1]"),
    ("social", "unverified", "score_breakdown_json", '{"low_information_qa":true,"novelty":"待补"}'),
    ("official", "denied", "summary", b"\xff"),
])
def test_corrupt_row_does_not_roll_back_neighbor_or_replay_alert(client, db, caplog, kind, status, field, value):
    ingest(client, article("damaged", LOSS, 4, kind), article("neighbor", "腾讯否认收购星云科技", 2))
    since = isoformat(utc_now())
    with db.connect() as conn:
        # R15 had no model evidence column. Re-run the pending ranking backfill as well.
        conn.execute("ALTER TABLE news DROP COLUMN rumor_assessment_json")
        conn.execute("DELETE FROM meta WHERE key IN ('news_llm_claims_r16v2','news_feed_ranking_r10','news_qa_caps_r15')")
        conn.execute("""UPDATE news SET rumor_started_at=published_at,rumor_claim=title,rumor_status_at=published_at,
                     impact_score=95,rumor_alert_at='9999',rumor_status='refuted',feed_tier=NULL""")
        conn.execute(f"UPDATE news SET rumor_status=?,{field}=? WHERE id='damaged'", (status, value))
        if field == "summary":
            conn.execute("UPDATE news SET source_name='新浪全球快讯',summary_original=summary WHERE id='damaged'")
            conn.execute("DELETE FROM meta WHERE key IN ('news_flash_titles_r9','news_summaries_r11','news_summaries_r15')")
        if field == "score_breakdown_json" and '"novelty"' in value:
            conn.execute("UPDATE news SET impact_score=55 WHERE id='damaged'")
            conn.execute("DELETE FROM news_score_history WHERE news_id='damaged'")
        before = conn.execute("SELECT count(*) FROM news_score_history WHERE news_id='damaged'").fetchone()[0]
    for attempt in range(2):
        Database(db.path)
        with db.connect() as conn:
            bad = conn.execute("SELECT * FROM news WHERE id='damaged'").fetchone()
            assert (bad[field], bad["rumor_status"]) == (value, status)
            assert conn.execute("SELECT count(*) FROM news_score_history WHERE news_id='damaged'").fetchone()[0] == before
            neighbor = conn.execute("SELECT * FROM news WHERE id='neighbor'").fetchone()
            assert neighbor["rumor_status"] == "unverified" and neighbor["rumor_alert_at"] is None
            assert conn.execute("SELECT value FROM meta WHERE key='news_llm_claims_r16v2'").fetchone()
        if attempt == 0:
            assert neighbor["scored_at"] is None
            assert client.app.state.ingestion.score_pending() == 1
        else:
            assert neighbor["scored_at"] and neighbor["is_rumor"]
        page = client.get("/v1/news", params={"sort": "time", "limit": 1})
        assert page.status_code == 200
        assert [r["id"] for r in page.json()["items"]] == ["neighbor"]
        assert page.json()["next_cursor"] is None
        assert client.get("/v1/news/neighbor").status_code == 200
        assert client.get("/v1/news/damaged").status_code == 404
        assert alerts(client, since) == []
    assert any("damaged" in record.getMessage() and record.levelname == "WARNING" for record in caplog.records)
    assert alerts(client, since) == []


@pytest.mark.parametrize("broken", ["[1]", '["腾讯"]', "{"])
def test_invalid_instruments_cannot_break_live_news_reads(client, db, caplog, broken):
    since = isoformat(utc_now())
    ingest(client, article("neighbor", "腾讯发布年度报告", 2), article("bad-refs", "行业调研", 1))
    with db.connect() as conn:
        conn.execute("UPDATE news SET instruments_json=? WHERE id='bad-refs'", (broken,))
    for sort in ("time", "impact"):
        for extra in ({}, {"market": "HK"}, {"instrument_id": "00700.HK"}, {"watchlist_only": True}):
            page = client.get("/v1/news", params={"sort": sort, "limit": 1, **extra})
            assert page.status_code == 200
            assert [r["id"] for r in page.json()["items"]] == ["neighbor"]
            assert page.json()["next_cursor"] is None
    for only in (False, True):
        page = client.get("/v1/news/alerts", params={"since": since, "min_impact": 0, "watchlist_only": only})
        assert page.status_code == 200
        assert [r["id"] for r in page.json()["items"]] == ["neighbor"]
    assert client.get("/v1/news/bad-refs").status_code == 404
    assert "bad-refs" in caplog.text


def test_row_damaged_during_scoring_cannot_drop_its_batch(client, db, monkeypatch, caplog):
    service = client.app.state.ingestion
    score_batch = service._scorer.score_batch

    def score_with_concurrent_update(*args, **kwargs):
        results = score_batch(*args, **kwargs)
        with db.connect() as conn:
            conn.execute("UPDATE news SET published_at='日期待补' WHERE id='damaged-in-flight'")
        return results

    monkeypatch.setattr(service._scorer, "score_batch", score_with_concurrent_update)
    assert ingest(client, article("damaged-in-flight", "行业供需报告", 1), article("neighbor", "腾讯发布年度业绩", 2)) == 1
    assert client.get("/v1/news/neighbor").status_code == 200
    assert "damaged-in-flight" in caplog.text
