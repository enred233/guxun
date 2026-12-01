import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timezone
from io import BytesIO

import pytest

from stocknews_scoring.daily_prices import DailyPrices
from stocknews_scoring.event_study import evaluate_snapshot


@pytest.fixture
def snapshot(tmp_path):
    path = tmp_path / "snapshot.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("""
            CREATE TABLE instruments (id TEXT, symbol TEXT, market TEXT, name_zh TEXT, name_en TEXT,
                                      aliases_json TEXT, tradable_for_mainland INTEGER);
            INSERT INTO instruments VALUES
                ('AAPL.US', 'AAPL', 'US', '苹果公司', 'Apple Inc.', '[]', 1),
                ('NVDA.US', 'NVDA', 'US', '英伟达', 'Nvidia', '[]', 1);
            CREATE TABLE news (id TEXT, title TEXT, title_original TEXT, summary TEXT, source_name TEXT,
                               published_at TEXT, created_at TEXT, scored_at TEXT, reaction_at TEXT,
                               signal TEXT, impact_score REAL, model_version TEXT, instruments_json TEXT);
        """)
        rows = [
            ("first", "Apple publishes earnings", "17:00", "17:10", None, "利好", "AAPL.US"),
            ("repeat", "Apple reports results", "17:01", "17:09", None, "观望", "AAPL.US"),
            ("late", "Nvidia gets an export restriction", "17:00", "17:10", "21:05", "利空", "NVDA.US"),
            ("hint", "Industrial production falls", "17:00", "17:10", None, "利空", "NVDA.US"),
        ]
        for news_id, title, published, scored, reaction, signal, instrument in rows:
            conn.execute("INSERT INTO news VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                news_id, title, None, "", "Yahoo Finance NVDA", f"2026-11-24T{published}:00Z",
                f"2026-11-24T{published}:00Z", f"2026-11-24T{scored}:00Z",
                f"2026-11-24T{reaction}:00Z" if reaction else None, signal, 60, "test-score",
                json.dumps([{"instrument_id": instrument, "relevance": 0.95}]),
            ))
        conn.commit()
    return path


class StubPrices:
    def closes(self, key, market, start, end):
        # Simulate a missing intermediate calendar quote. T+3 still lands Nov 30.
        bars = {
            "SPY": {"2026-11-24": 100, "2026-11-25": 101, "2026-11-30": 102, "2026-12-01": 103},
            "QQQ": {"2026-11-24": 100, "2026-11-25": 104, "2026-11-30": 102, "2026-12-01": 103},
            "AAPL.US": {"2026-11-24": 100, "2026-11-25": 103, "2026-11-30": 105},
            "NVDA.US": {"2026-11-25": 100, "2026-11-27": 96, "2026-12-01": 94},
        }
        return bars.get(key, {}), "fixture"


def test_known_scores_session_alignment_and_costs(snapshot):
    report = evaluate_snapshot(snapshot, datetime.fromisoformat("2026-12-01T22:00:00Z"), StubPrices())
    assert report["selection_exclusions"] == {"not_one_clear_direct_instrument": 1}
    publication = report["publication"]
    assert publication["planning_exclusions"] == {
        "same_instrument_entry_day": 1, "score_unavailable_before_publication_entry": 1,
    }
    result, = publication["results"]
    assert result["news_id"] == "first"
    assert result["horizons"]["1"]["excess_return_pct"] == pytest.approx(2)
    assert result["horizons"]["1"]["net_directional_return_pct"] == pytest.approx(1.95)
    assert result["horizons"]["3"]["exit_date"] == "2026-11-30"
    assert publication["signals"]["利好"]["horizons"]["1"]["directional_hit_rate"] == 1
    assert publication["us_qqq_sensitivity"]["total"]["horizons"]["1"]["directional_hit_rate"] == 0
    neutral, late = report["score_ready"]["results"]
    assert neutral["news_id"] == "repeat"
    assert neutral["horizons"]["1"]["hit"] is None
    assert "net_directional_return_pct" not in neutral["horizons"]["1"]
    assert late["entry_date"] == "2026-11-25"
    assert late["horizons"]["1"]["excluded"] == "missing_benchmark_close"
    assert late["horizons"]["1"]["exit_date"] == "2026-11-27"
    assert late["horizons"]["3"]["hit"] is True


def test_excludes_scores_and_sessions_after_cutoff(snapshot):
    report = evaluate_snapshot(snapshot, datetime.fromisoformat("2026-11-24T17:30:00Z"), StubPrices())
    assert report["selection_exclusions"]["stored_score_after_cutoff"] == 1
    for horizon in report["publication"]["total"]["horizons"].values():
        assert horizon["exclusions"] == {"exit_after_cutoff": 1}
        assert horizon["mean_excess_return_pct"] is None
        assert horizon["net_hit_rate"] is None


def test_daily_retry_adjusted_closes_and_disk_cache(tmp_path, monkeypatch):
    requests = []
    dates = [datetime(2026, 11, day, 14, 30, tzinfo=timezone.utc) for day in (23, 24, 25)]
    payload = {"chart": {"result": [{"timestamp": [stamp.timestamp() for stamp in dates], "indicators": {
        "quote": [{"close": [9.0, 10.0, 12.0]}], "adjclose": [{"adjclose": [8.0, 9.0, 11.0]}],
    }}]}}

    def open_request(request, timeout):
        requests.append(request.full_url)
        if len(requests) == 1:
            raise TimeoutError("provider timed out")
        return BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr("stocknews_scoring.daily_prices.urlopen", open_request)
    monkeypatch.setattr("stocknews_scoring.daily_prices.sleep", lambda seconds: None)
    service = DailyPrices(tmp_path)
    result = service.closes("AAPL.US", "US", date(2026, 11, 23), date(2026, 11, 25))
    assert result == ({"2026-11-23": 8.0, "2026-11-24": 9.0}, "Yahoo Finance")
    assert service.closes("AAPL.US", "US", date(2026, 11, 23), date(2026, 11, 25)) == result
    assert len(requests) == 2
