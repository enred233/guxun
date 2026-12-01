import json
from pathlib import Path

import pytest

from stocknews_scoring.backtest import run_backtest


@pytest.fixture
def dataset():
    example = Path(__file__).resolve().parents[1] / "examples" / "backtest.json"
    return json.loads(example.read_text(encoding="utf-8"))


def test_backtest_returns_and_directional_denominators(dataset):
    report = run_backtest(dataset)
    assert report["event_count"] == 4
    positive, negative, neutral, missing_bar = report["results"]

    assert positive["entry_date"] == "2025-01-06"
    assert positive["horizons"]["1"]["excess_return_pct"] == pytest.approx(3.0)
    assert positive["horizons"]["3"]["excess_return_pct"] == pytest.approx(5.0)
    assert positive["horizons"]["1"]["hit"] is True

    # The event timestamp equals the Jan 6 close expressed in another time zone.
    assert negative["entry_date"] == "2025-01-07"
    assert negative["horizons"]["1"]["excess_return_pct"] == pytest.approx(-4.00990099)
    assert negative["horizons"]["3"]["hit"] is True

    assert neutral["horizons"]["1"]["hit"] is None
    assert neutral["horizons"]["3"]["excluded"] == "no_exit_session"
    assert missing_bar["horizons"]["1"] == {
        "exit_date": "2025-01-08", "excluded": "missing_instrument_close",
    }
    assert missing_bar["horizons"]["3"]["exit_date"] == "2025-01-10"
    assert missing_bar["horizons"]["3"]["hit"] is False

    first, third = report["horizons"]["1"], report["horizons"]["3"]
    assert first["observations"] == 3
    assert first["directional_observations"] == 2
    assert first["hit_rate"] == 1.0
    assert third["hit_rate"] == pytest.approx(2 / 3)


def test_excludes_incomplete_calendar_and_keeps_missing_sessions(dataset):
    dataset["events"] = [
        {"instrument_id": "DEMO1.SH", "signal": "利好", "published_at": "2024-12-01T12:00:00Z"},
        {"instrument_id": "DEMO1.SH", "signal": "利好", "published_at": "2025-01-10T07:00:00Z"},
        {"instrument_id": "UNKNOWN", "signal": "利好", "published_at": "2025-01-05T12:00:00Z"},
        dataset["events"][0],
    ]
    dataset["benchmark_closes"]["DEMO_INDEX"]["2025-01-07T15:00:00+08:00"] = None
    report = run_backtest(dataset)
    assert report["horizons"]["1"]["excluded"] == {
        "publication_before_calendar": 1,
        "no_entry_session": 1,
        "missing_benchmark_calendar": 1,
        "missing_benchmark_close": 1,
    }
    assert report["horizons"]["1"]["hit_rate"] is None
    assert report["results"][3]["horizons"]["3"]["exit_date"] == "2025-01-09"


def test_zero_excess_return_is_a_miss(dataset):
    dataset["events"] = dataset["events"][:1]
    dataset["instrument_closes"]["DEMO1.SH"]["2025-01-07"] = 101
    report = run_backtest(dataset)
    assert report["horizons"]["1"]["mean_excess_return_pct"] == 0
    assert report["horizons"]["1"]["hit_rate"] == 0


def test_requires_timezone_in_publication(dataset):
    dataset["events"][0]["published_at"] = "2025-01-05T12:00:00"
    with pytest.raises(ValueError, match="needs a UTC offset"):
        run_backtest(dataset)
