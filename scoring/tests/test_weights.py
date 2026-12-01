from dataclasses import replace

import pytest

from stocknews_scoring.models import ScoreBreakdown
from stocknews_scoring.weights import (
    corroborated_source_cred,
    corroboration_count,
    impact_score,
    without_corroboration,
)


@pytest.mark.parametrize(
    ("breakdown", "low", "high"),
    [
        pytest.param(ScoreBreakdown(0.0, 0.72, 0.60, None, 0.65), 20, 50, id="ordinary-update"),
        pytest.param(ScoreBreakdown(0.05, 1.00, 0.80, None, 1.00), 20, 50, id="fresh-trusted-brief"),
        pytest.param(ScoreBreakdown(0.72, 0.86, 0.80, None, 0.90), 60, 80, id="important-earnings"),
        pytest.param(ScoreBreakdown(0.83, 0.84, 0.80, 1.00, 0.95), 85, 100, id="large-market-move"),
    ],
)
def test_impact_bands(breakdown, low, high):
    assert low <= impact_score(breakdown, has_instruments=True) <= high


def test_source_corroboration_can_raise_a_major_event_above_85():
    single_source = ScoreBreakdown(0.84, 0.90, 0.80, None, 0.90)
    counts = (0, 1, 2, 3, 99)
    source_scores = [corroborated_source_cred(single_source.source_cred, count) for count in counts]
    assert source_scores == [0.80, 0.85, 0.90, 0.95, 0.95]
    impacts = [
        impact_score(replace(single_source, source_cred=source_cred), has_instruments=True)
        for source_cred in source_scores
    ]
    assert impacts[0] < impacts[1] < impacts[2] < 85 <= impacts[3] == impacts[4]
    assert corroborated_source_cred(0.95, 3) == 1


def test_unlinked_discount_applies_to_the_calibrated_score_and_caps_at_60():
    breakdown = ScoreBreakdown(0.72, 0.86, 0.80, None, 0.90)
    linked = impact_score(breakdown, has_instruments=True)
    assert impact_score(breakdown, has_instruments=False) == pytest.approx(linked * 0.6, abs=0.1)
    maximum = ScoreBreakdown(1, 1, 1, 1, 1)
    assert impact_score(maximum, has_instruments=True) == 100
    assert impact_score(maximum, has_instruments=False) == 60
    assert impact_score(ScoreBreakdown(0, 0, 0, 0, 0), has_instruments=True) == 0


@pytest.mark.parametrize(
    ("summary", "count", "cleaned"),
    [
        ("指数涨逾1%（另有 2 家来源报道）", 2, "指数涨逾1%"),
        ("业绩与指引（另有兩家媒體報導。）", 2, "业绩与指引"),
        ("出货量增长。（另有二十三家信源报道）", 23, "出货量增长。"),
        ("New outlook. Also reported by 2 other sources.", 2, "New outlook."),
        ("Output rose (reported by ３ additional outlets).", 3, "Output rose."),
        ("另有00010家来源报道", 10, ""),
        ("  English and 中文。\n", 0, "  English and 中文。\n"),
    ],
)
def test_corroboration_annotations(summary, count, cleaned):
    assert corroboration_count(summary) == count
    assert without_corroboration(summary) == cleaned
