"""Scoring priors shared by the initial score and the market update."""

import re
from datetime import datetime, timezone
from math import exp
from unicodedata import normalize

from .models import ScoreBreakdown

SENTIMENT_WEIGHT = 0.30
NOVELTY_WEIGHT = 0.20
SOURCE_WEIGHT = 0.20
REACTION_WEIGHT = 0.20
RECENCY_WEIGHT = 0.10
UNKNOWN_REACTION = 0.50
UNRELATED_FACTOR = 0.60
UNRELATED_MAX_SCORE = 60.0
HALF_LIFE_HOURS = 6
NEUTRAL_SENTIMENT = 0.20
FULL_PRICE_MOVE_PCT = 5.0
NORMAL_VOLUME_RATIO = 1.0
FULL_VOLUME_RATIO = 3.0
PRICE_MOVE_WEIGHT = 0.60
QUOTE_MAX_STRENGTH = 0.45
REPEATED_QUOTE_MAX_SCORE = 45.0
QUOTE_MAX_SCORE = 50.0
INVESTOR_QA_MAX_SCORE = 55.0
FUNDAMENTAL_PRIORITY_POINTS = 16.0

_IMPACT_MIDPOINT = 0.64
_IMPACT_STEEPNESS = 5.0
_CORROBORATION_TEXT = (
    r"另有\s*([0-9０-９]+|[一二两兩三四五六七八九]?十[一二三四五六七八九]?|[一二两兩三四五六七八九])"
    r"\s*家\s*(?:来源|來源|信源|媒体|媒體)\s*[报報][道导導]"
    r"|\b(?:also reported by|reported by)\s+([0-9０-９]+)\s+(?:other|additional)\s+(?:sources|outlets)\b"
)
_CORROBORATION = re.compile(_CORROBORATION_TEXT, re.I)
_CORROBORATION_DISPLAY = re.compile(
    rf"[ \t]*[（(]\s*(?:{_CORROBORATION_TEXT})[。.!！]?\s*[）)]|(?:{_CORROBORATION_TEXT})[。.!！]?",
    re.I,
)
_CHINESE_DIGITS = {digit: value for value, digit in enumerate("一二三四五六七八九", start=1)}
_CHINESE_DIGITS.update({"两": 2, "兩": 2})


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(value, high))


def corroboration_count(summary: str) -> int:
    """Read the number of additional outlets when carried by the news summary."""
    report = _CORROBORATION.search(summary)
    if not report:
        return 0
    numeral = normalize("NFKC", report[1] or report[2])
    if numeral.isdecimal():
        digits = numeral.lstrip("0")
        # Bound conversion of arbitrary feed text. Scoring saturates far below this.
        return int(digits or "0") if len(digits) <= 4 else 9999
    tens, separator, units = numeral.partition("十")
    if separator:
        return 10 * _CHINESE_DIGITS.get(tens, 1) + _CHINESE_DIGITS.get(units, 0)
    return _CHINESE_DIGITS[numeral]


def without_corroboration(summary: str) -> str:
    """Remove source-count annotations from the news text shown to the model."""
    cleaned, count = _CORROBORATION_DISPLAY.subn("", summary)
    return cleaned.strip() if count else summary


def corroborated_source_cred(source_cred: float, dup_count: int) -> float:
    """Add up to 0.15 to the non-rumor source tier for additional outlets."""
    return round(clamp(source_cred + 0.05 * min(max(0, dup_count), 3)), 2)


def recency_score(published_at: datetime, now: datetime) -> float:
    if published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=timezone.utc)
    age_hours = max(0.0, (now - published_at).total_seconds() / 3600)
    return 2 ** (-age_hours / HALF_LIFE_HOURS)


def prior_reaction(breakdown: ScoreBreakdown) -> float:
    """Express the missing-reaction contribution on the reaction's 0–1 scale."""
    average = (
        breakdown.sentiment_strength + breakdown.novelty + breakdown.source_cred + breakdown.recency
    ) / 4
    return (UNKNOWN_REACTION + average) / 2


def _impact_curve(weighted: float) -> float:
    return 1 / (1 + exp(-_IMPACT_STEEPNESS * (weighted - _IMPACT_MIDPOINT)))


_IMPACT_MIN = _impact_curve(0.0)
_IMPACT_RANGE = _impact_curve(1.0) - _IMPACT_MIN


def impact_score(
    breakdown: ScoreBreakdown, *, has_instruments: bool,
    effective_reaction: float | None = None,
) -> float:
    reaction = breakdown.reaction
    weighted = (
        SENTIMENT_WEIGHT * breakdown.sentiment_strength
        + NOVELTY_WEIGHT * breakdown.novelty
        + SOURCE_WEIGHT * breakdown.source_cred
        + RECENCY_WEIGHT * breakdown.recency
    )
    if reaction is None:
        reaction = prior_reaction(breakdown)
    weighted += REACTION_WEIGHT * (reaction if effective_reaction is None else effective_reaction)
    calibrated = 100 * (_impact_curve(clamp(weighted)) - _IMPACT_MIN) / _IMPACT_RANGE
    if not has_instruments:
        calibrated = min(UNRELATED_MAX_SCORE, calibrated * UNRELATED_FACTOR)
    elif breakdown.direct_fundamental:
        calibrated += FUNDAMENTAL_PRIORITY_POINTS * breakdown.novelty
    if breakdown.quote_only:
        cap = REPEATED_QUOTE_MAX_SCORE if breakdown.novelty < 0.3 else QUOTE_MAX_SCORE
        calibrated = min(calibrated, cap)
    if breakdown.low_information_qa:
        calibrated = min(calibrated, INVESTOR_QA_MAX_SCORE)
    return round(min(calibrated, 100.0), 1)
