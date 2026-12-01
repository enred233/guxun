"""Validate inputs to historical migrations and the live news feed."""
import json
import logging
import math

from stocknews_scoring.claims import ClaimAssessment

from .timeutil import parse_datetime

logger = logging.getLogger(__name__)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def instrument_refs(raw):
    refs = json.loads(raw)
    if not isinstance(refs, list) or not all(
        isinstance(ref, dict) and ref.keys() == {"instrument_id", "relevance"}
        and isinstance(ref["instrument_id"], str) and ref["instrument_id"]
        and _number(ref["relevance"]) and 0 <= ref["relevance"] <= 1 for ref in refs
    ):
        raise ValueError("instruments_json")
    return refs


def _validate_breakdown(raw):
    if raw is None:
        return  # Pre-breakdown scores, and news awaiting its first score.
    parts = json.loads(raw)
    if not isinstance(parts, dict):
        raise ValueError("score_breakdown_json")
    for key in ("novelty", "source_cred", "recency", "sentiment_strength", "reaction"):
        if key == "reaction" and parts.get(key) is None:
            continue
        if key in parts and not _number(parts[key]):
            raise ValueError(key)
    for key in ("quote_only", "low_information_qa", "direct_fundamental"):
        # Older SQLite json_set migrations stored their booleans as 0/1.
        if key in parts and not (type(parts[key]) in (bool, int) and parts[key] in (0, 1)):
            raise ValueError(key)


def valid_news_row(row, *, for_feed=False):
    try:
        for field in ("id", "title", "source_name", "source_type", "summary", "lang"):
            if not isinstance(row[field], str):
                raise ValueError(field)
        for field in ("title_original", "title_zh", "summary_original", "cluster_scoring_summary", "rumor_claim",
                      "author", "source_url", "reason", "analysis", "event_type", "model_version"):
            if row[field] is not None and not isinstance(row[field], str):
                raise ValueError(field)
        if not row["title"] or (row["rumor_status"] == "unverified" and not row["rumor_claim"]):
            raise ValueError("missing tracked claim or headline")
        parse_datetime(row["published_at"])
        parse_datetime(row["created_at"])
        for field in ("rumor_started_at", "rumor_status_at", "scored_at", "reaction_at"):
            if row[field] is not None:
                parse_datetime(row[field])
        if not isinstance(row["dup_count"], int) or (row["impact_score"] is not None and not _number(row["impact_score"])):
            raise ValueError("invalid count or score")
        _validate_breakdown(row["score_breakdown_json"])
        instrument_refs(row["instruments_json"])
        for field in ("instrument_hints_json", "filing_issuer_ids_json"):
            if field == "filing_issuer_ids_json" and row[field] is None:
                continue
            hints = json.loads(row[field])
            if not isinstance(hints, list) or not all(isinstance(x, str) for x in hints):
                raise ValueError(field)
        sources = json.loads(row["related_sources_json"])
        if not isinstance(sources, list):
            raise ValueError("related_sources_json")
        for source in sources:
            if (not isinstance(source, dict) or not isinstance(source.get("source_name"), str)
                    or not isinstance(source.get("source_url"), (str, type(None)))):
                raise ValueError("related_sources_json")
            parse_datetime(source["published_at"])
        if row["rumor_assessment_json"] is not None:
            ClaimAssessment.parse(json.loads(row["rumor_assessment_json"]))
        if for_feed and row["scored_at"] is not None:
            if (row["signal"] not in ("利好", "利空", "观望") or row["reason"] is None
                    or row["verification_status"] not in ("unverified", "news", "official")
                    or row["rumor_status"] not in (None, "unverified", "confirmed", "denied")
                    or row["lang"] not in ("zh", "en") or not 0 <= row["impact_score"] <= 100
                    or (row["credibility"] is not None and not (
                        isinstance(row["credibility"], int) and 0 <= row["credibility"] <= 100))):
                raise ValueError("invalid scored news")
            if row["rumor_alert_at"] is not None:
                parse_datetime(row["rumor_alert_at"])
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, RecursionError) as exc:
        logger.warning("Skipping invalid news row %s (%s)", row["id"], type(exc).__name__)
        return False
    return True


def valid_news_rows(rows):
    return (row for row in rows if valid_news_row(row))


def refresh_news_validity(conn):
    # Materialize before updating the partial index that supplies this scan.
    changes = [(valid_news_row(row, for_feed=True), row["id"])
               for row in conn.execute("SELECT * FROM news WHERE row_valid IS NULL")]
    conn.executemany("UPDATE news SET row_valid=? WHERE id=?", changes)
