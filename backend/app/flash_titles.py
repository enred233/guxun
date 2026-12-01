"""Keep feed headlines separate from flash bodies without changing article identity."""

import re
import unicodedata
from sqlite3 import Connection

from stocknews_scoring.heuristic import clean_title
from stocknews_scoring.models import FLASH_SOURCES

from .migration_rows import valid_news_rows

_BRACKETED = re.compile(r"^【([^【】]+)】(.*)$", re.S)
_SENTENCE_END = re.compile(r"[。！？；]")
_SUMMARY_END = re.compile(r"[。！？；!?\n]|\.(?=\s|$)")
_DATE = r"(?:\d{4}年)?\d{1,2}月\d{1,2}日"
_DATELINE = re.compile(
    rf"^(?:财联社\s*(?:{_DATE}\s*[电讯]|[电讯](?=[\s，,：:]))|新浪财经\s*(?:{_DATE})?\s*讯(?!息)|"
    rf"东方财富(?:网|资讯)?\s*(?:{_DATE})?\s*(?:讯(?!息)|电(?!报))|"
    rf"智通财经\s*(?:APP)?\s*获悉|格隆汇\s*(?:{_DATE})?\s*(?:[丨｜|]|电(?!报)|讯(?!息)))[\s，,：:、｜|]*", re.I
)


def _same_headline(title: str, candidate: str) -> bool:
    def key(text: str) -> str:
        text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
        return text.rstrip("。!?").replace("公布了", "公布")

    left = key(title)
    return bool(left) and left == key(candidate)


def clean_summary(title: str, summary: str) -> str:
    """Remove only complete leading headlines and anchored wire-service datelines."""
    # Older rows can still have the whole bracketed bulletin in their title.
    headline = _BRACKETED.match(title)
    if headline:
        title = headline[1]
    body = summary.lstrip()
    while body:
        bracket = _BRACKETED.match(body)
        if bracket and _same_headline(title, bracket[1]):
            body = bracket[2].lstrip()
            continue
        end = _SUMMARY_END.search(body)
        if not end and _same_headline(title, body):
            return ""
        if end and _same_headline(title, body[:end.start()]):
            body = body[end.end():].lstrip()
            continue
        lead = _DATELINE.match(body)
        if not lead:
            break
        body = body[lead.end():]
    return body


def migrate_summaries(conn: Connection) -> int:
    changed = 0
    rows = conn.execute("SELECT * FROM news WHERE lang='zh' AND source_type<>'social' AND summary<>''")
    for row in valid_news_rows(rows):
        summary = clean_summary(row["title"], row["summary"])
        if summary != row["summary"]:
            conn.execute("UPDATE news SET summary=?,summary_original=COALESCE(summary_original,summary) WHERE id=?",
                         (summary, row["id"]))
            changed += 1
    return changed


def restore_summaries(conn: Connection) -> int:
    changed = 0
    rows = conn.execute("""SELECT * FROM news WHERE lang='zh' AND source_type<>'social' AND summary_original IS NOT NULL""")
    for row in valid_news_rows(rows):
        original, current = row["summary_original"], row["summary"]
        restored = clean_summary(row["title"], original)
        if row["dup_count"] and current and restored != current:
            # The old cleaner only removed prefixes. Cluster details were appended on new lines.
            prefix = current
            while prefix and not original.endswith(prefix):
                prefix = prefix.rpartition("\n")[0]
            details = current[len(prefix):].lstrip("\n")
            if details and details not in restored:
                restored = full_flash_body(restored, details)
        if restored != current:
            conn.execute("UPDATE news SET summary=? WHERE id=?", (restored, row["id"]))
            changed += 1
    return changed


def split_flash_title(original: str, summary: str) -> tuple[str, str]:
    match = _BRACKETED.match(original)
    if match:
        headline, body = (part.strip() for part in match.groups())
        if headline and (len(original) > 60 or len(body) > 30):
            return headline, summary if summary.strip() and summary != original else body
    elif len(original) > 80:
        end = _SENTENCE_END.search(original, 0, 100)
        headline = original[:end.start()].strip() if end and end.start() else original[:100].rstrip()
        if not end:
            headline += "…"
        return headline, full_flash_body(original, summary)
    return original, summary


def full_flash_body(body: str, summary: str) -> str:
    """Include details from the upstream title even if a separate abstract exists."""
    if not body or body in summary:
        return summary
    if not summary.strip() or summary in body:
        return body
    return body + "\n" + summary


def scoring_summary(original: str | None, title: str, summary: str) -> str:
    if original and title != original:
        match = _BRACKETED.match(original)
        return full_flash_body(match[2].strip() if match else original, summary)
    return summary


def cluster_body(original: str, display: str) -> str:
    """Keep the primary copy intact and add any lines contributed by other reports."""
    body = original
    for line in display.splitlines():
        if line and line not in body:
            body = f"{body}\n{line}".lstrip("\n")
    return body


def migrate_flash_titles(conn: Connection) -> int:
    changed = 0
    for source in FLASH_SOURCES:
        rows = conn.execute("SELECT * FROM news WHERE source_type='media' AND source_name=? AND lang='zh'",
                            (source,)).fetchall()
        for row in valid_news_rows(rows):
            original, summary = row["title"], row["summary"]
            # The former collector truncated titles at 500 even when the feed supplied the full text.
            if len(original) == 500 and summary.startswith(original):
                original = summary
            title, summary = split_flash_title(original, summary)
            if title != original:
                conn.execute("UPDATE news SET title=?,title_original=?,summary=?,title_zh=? WHERE id=?",
                             (title, original, summary, clean_title(title) if row["title_zh"] else None, row["id"]))
                changed += 1
    return changed
