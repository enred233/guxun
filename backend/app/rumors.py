"""Persist LLM claim assessments and reconcile reports with earlier tracked claims."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import timedelta

from stocknews_scoring.claims import ClaimAssessment, ClaimSubject, issuer_aliases, mentions_claim, normalize_claim
from stocknews_scoring.llm_cli import is_llm_verdict_version
from stocknews_scoring.models import ScoreResult

from .event_cluster import merge_cluster
from .migration_rows import valid_news_rows
from .timeutil import isoformat, parse_datetime


def reset_legacy_claims(conn: sqlite3.Connection) -> None:
    rows = conn.execute("SELECT * FROM news WHERE rumor_status IS NOT NULL AND rumor_assessment_json IS NULL")
    for row in valid_news_rows(rows):
        if row["rumor_status"] != "unverified" or not row["is_rumor"]:
            conn.execute("""UPDATE news SET rumor_status='unverified',rumor_alert_at=NULL,
                rumor_claim=coalesce(nullif(rumor_claim,''),title),rumor_started_at=coalesce(rumor_started_at,published_at),
                rumor_status_at=coalesce(rumor_started_at,published_at),scored_at=NULL WHERE id=?""", (row["id"],))


def _original(row: sqlite3.Row) -> tuple[str, str]:
    summary = row["summary_original"]
    return row["title"], summary if summary is not None else row["summary"] or ""


def recheck_stored_claims(conn: sqlite3.Connection) -> None:
    # Both main and the first r16v2 release can have prefixed indexed claims.
    for row in valid_news_rows(conn.execute("SELECT * FROM news WHERE rumor_claim IS NOT NULL")):
        claim = normalize_claim(row["rumor_claim"])
        if claim and claim != row["rumor_claim"]:
            conn.execute("UPDATE news SET rumor_claim=? WHERE id=?", (claim, row["id"]))
        if row["rumor_status"] in ("confirmed", "denied") and _stored_verdict(conn, row) != row["rumor_status"]:
            conn.execute("""UPDATE news SET rumor_status='unverified',rumor_status_at=coalesce(rumor_started_at,published_at),
                         rumor_started_at=coalesce(rumor_started_at,published_at),rumor_alert_at=NULL,
                         rumor_assessment_json=NULL,scored_at=NULL WHERE id=?""", (row["id"],))


def _issuer_catalog(conn, ids):
    issuers = conn.execute("""SELECT id,name_zh,name_en,aliases_json FROM instruments
                              WHERE id IN (SELECT value FROM json_each(?))""", (json.dumps(ids),))
    return issuer_aliases((i["id"], (i["name_zh"], i["name_en"], *json.loads(i["aliases_json"]))) for i in issuers)


def _filing_verdict(assessment, row, names, filing_hints):
    if row["filing_issuer_ids_json"] is None and not row["author"]:
        return None  # Legacy cluster with no attributable issuer metadata.
    return assessment.resolution(row["source_type"], *_original(row), filing_hints, names,
                                 source_name=row["source_name"], author=row["author"])


def checked_assessment(
    conn: sqlite3.Connection, result: ScoreResult, row: sqlite3.Row,
) -> tuple[ClaimAssessment | None, str | None, set[str]]:
    if not is_llm_verdict_version(result.model_version) or not isinstance(result.claim_assessment, ClaimAssessment):
        return None, None, set()
    try:
        assessment = ClaimAssessment.parse(asdict(result.claim_assessment))
    except (ValueError, TypeError):
        return None, None, set()
    if not assessment.claim:
        return None, None, set()
    title, summary = _original(row)
    hints = json.loads(row["instrument_hints_json"])
    names = _issuer_catalog(conn, hints + [ref.instrument_id for ref in result.instruments])
    subject = ClaimSubject.from_claim(assessment.claim, names)
    source_hints = json.loads(row["filing_issuer_ids_json"] or "[]")
    if not mentions_claim(assessment.claim, title + "\n" + summary,
                          source_hints if row["source_type"] == "official" else hints, subject, row["author"]):
        return None, None, set()
    verdict = _filing_verdict(assessment, row, names, source_hints)
    if verdict and result.is_rumor:
        return None, None, set()
    variants = subject.variants()
    if row["rumor_started_at"] and normalize_claim(row["rumor_claim"] or "") not in variants:
        # A legacy representative can have a different headline from the rumor it
        # absorbed. A new assessment cannot silently replace that earlier claim.
        if row["rumor_assessment_json"] or row["rumor_started_at"] < row["published_at"] or verdict:
            return None, None, set()
    return assessment, verdict, variants


def _stored_verdict(conn, row):
    if (row["source_type"] != "official" or row["is_rumor"] or not row["rumor_assessment_json"]
            or not is_llm_verdict_version(row["model_version"])):
        return None
    assessment = ClaimAssessment.parse(json.loads(row["rumor_assessment_json"]))
    if assessment.claim != normalize_claim(row["rumor_claim"] or ""):
        return None
    hints = json.loads(row["instrument_hints_json"])
    names = _issuer_catalog(conn, hints + [ref["instrument_id"] for ref in json.loads(row["instruments_json"])])
    return _filing_verdict(assessment, row, names, json.loads(row["filing_issuer_ids_json"] or "[]"))


def _compatible_issuer(row: sqlite3.Row, hints: set[str]) -> bool:
    tagged = json.loads(row["instrument_hints_json"])
    return not tagged or not hints or not hints.isdisjoint(tagged)


def save_claim(conn: sqlite3.Connection, row: sqlite3.Row, assessment: ClaimAssessment | None,
               verdict: str | None, variants: set[str], is_rumor: bool, now: str, *, verdict_alerts: bool) -> str:
    claim = assessment.claim if assessment else row["rumor_claim"] or row["title"]
    tracked = bool(row["rumor_started_at"] or is_rumor or (assessment and not verdict))
    started = row["rumor_started_at"] or (row["published_at"] if tracked else None)
    status = "unverified" if tracked else None
    alert_at = None
    new_alert_at = now if verdict_alerts else None
    if verdict and row["rumor_started_at"]:
        status = verdict
        alert_at = row["rumor_alert_at"] if row["rumor_status"] == status else new_alert_at
    conn.execute("""UPDATE news SET rumor_claim=?,rumor_started_at=?,rumor_status=?,rumor_status_at=?,
        rumor_alert_at=?,rumor_assessment_json=? WHERE id=?""", (
        claim if tracked or assessment else None, started, status,
        row["published_at"] if status in ("confirmed", "denied") else started, alert_at,
        json.dumps(asdict(assessment), ensure_ascii=False) if assessment else None, row["id"],
    ))
    if assessment is None:
        return row["id"]

    # Either the original or the report may be collected/scored first. Only the
    # official report can supply the verdict. All lookups use the complete claim.
    at = parse_datetime(row["published_at"])
    candidates = conn.execute("""SELECT * FROM news WHERE rumor_claim IN (SELECT value FROM json_each(?)) AND published_at BETWEEN ? AND ?
        AND scored_at IS NOT NULL ORDER BY published_at,id""",
        (json.dumps(sorted(variants)), isoformat(at - timedelta(days=7)), isoformat(at + timedelta(days=7))))
    peers = list(valid_news_rows(candidates))
    reports = []
    for peer in peers:
        decision = _stored_verdict(conn, peer)
        if decision:
            reports.append((peer, decision))
    if not reports:
        return row["id"]
    evidence, decision = reports[-1]
    evidence_hints = set(json.loads(evidence["filing_issuer_ids_json"] or "[]"))
    earliest = isoformat(parse_datetime(evidence["published_at"]) - timedelta(days=7))
    origins = [peer for peer in peers if peer["rumor_started_at"]
               and earliest <= peer["rumor_started_at"] < evidence["published_at"]
               and peer["published_at"] <= evidence["published_at"] and _compatible_issuer(peer, evidence_hints)]
    if not origins:
        return row["id"]
    members = {peer["id"]: peer for peer in origins}
    started = min(peer["rumor_started_at"] for peer in origins)
    for report, _ in reports:
        if started < report["published_at"] and _compatible_issuer(report, evidence_hints):
            members[report["id"]] = report
    if row["id"] not in members or len(members) == 1:
        return row["id"]
    resolved = [peer for peer in origins if peer["rumor_status"] in ("confirmed", "denied")]
    previous = max(resolved or origins, key=lambda peer: peer["rumor_status_at"] or "")
    alert = previous["rumor_alert_at"] if previous["rumor_status"] == decision else new_alert_at
    return merge_cluster(conn, list(members.values()), rescore=False,
                         evidence=evidence, verdict=decision, alert_at=alert)
