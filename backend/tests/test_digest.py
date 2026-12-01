from datetime import datetime, timedelta

import pytest

from app import digest
from app.timeutil import isoformat


@pytest.fixture
def edition(client, monkeypatch):
    now = [datetime.fromisoformat("2026-11-25T08:30:00+08:00")]
    ticks = [10.]
    monkeypatch.setattr(digest, "utc_now", lambda: now[0])
    monkeypatch.setattr(digest, "monotonic", lambda: ticks[0])
    return now, ticks, lambda kind: client.get("/v1/digest", params={"kind": kind, "market": "A"})


def add(db, key, at, score, rumor=False, signal="利好"):
    with db.connect() as conn:
        conn.execute("""INSERT INTO news(id,title,title_norm,source_name,source_type,published_at,created_at,scored_at,
            signal,impact_score,is_rumor,rumor_status) VALUES(?,?,?,'媒体','media',?,?,?,?,?,?,?)""",
                     (key, "新闻" + key, key, isoformat(at), isoformat(at), isoformat(at),
                      signal, score, int(rumor), "unverified" if rumor else None))


def test_morning_window_top_five_cache_and_completed_us_sessions(db, edition, monkeypatch):
    now, ticks, get = edition
    start = (now[0] - timedelta(days=1)).replace(hour=15, minute=0)
    add(db, "early", start - timedelta(microseconds=1), 99)
    add(db, "start", start, 95, True)
    add(db, "future", now[0] + timedelta(microseconds=1), 100)
    for ix in range(6):
        add(db, str(ix), start + timedelta(hours=ix + 1), 60 + ix)
    calls = []

    def history(self, index, window):
        assert window == "1m"
        calls.append(index["id"])
        bars = [{"t": f"2026-11-{day}T14:30:00Z", "p": price} for day, price in [(23, 100), (24, 102), (25, 98)]]
        return {"points": bars if index["id"] != "SPX.US" else bars[:1]}

    monkeypatch.setattr(digest.HistoryService, "get_history", history)
    data = get("morning").json()
    assert [r["news_id"] for r in data["items"]] == ["start", "5", "4", "3", "2"]
    assert data["items"][0]["is_rumor"] and data["items"][0]["rumor_status"] == "unverified"
    assert [m["change_pct"] for m in data["markets"]] == [2, None, 2]
    assert len(data["headline"]) <= 40
    ticks[0] += 299
    assert data == get("morning").json() and len(calls) == 3
    ticks[0] += 1
    get("morning")
    assert len(calls) == 6


def test_close_uses_today_for_mood_and_three_markets(db, client, edition, monkeypatch):
    now, _, get = edition
    now[0] = now[0].replace(hour=15, minute=0)
    midnight = now[0].replace(hour=0)
    add(db, "old", midnight - timedelta(seconds=1), 99, signal="利空")
    add(db, "today", midnight, 60)
    monkeypatch.setattr(client.app.state.quotes, "get_quotes", lambda indices: [])
    data = get("close").json()
    assert data["kind"] == "close" and [r["news_id"] for r in data["items"]] == ["today"]
    assert [m["market"] for m in data["markets"]] == ["A", "HK", "US"]
    assert "偏多" in data["headline"] and len(data["headline"]) <= 40


@pytest.mark.parametrize(("kind", "stamp"), [
    ("morning", "2026-11-25T08:29:59"), ("close", "2026-11-25T14:59:59"),
    ("close", "2026-11-28T16:00:00"), ("morning", "2026-10-01T10:00:00"),
])
def test_unavailable_editions(edition, kind, stamp):
    now, _, get = edition
    now[0] = datetime.fromisoformat(stamp + "+08:00")
    response = get(kind)
    assert response.status_code == 404 and response.json()["error"] == "digest_unavailable"


def test_digest_validates_parameters(client):
    for query in ("", "?kind=noon", "?kind=morning&market=US"):
        assert client.get("/v1/digest" + query).status_code == 422
