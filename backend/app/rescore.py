"""Recompute stale scores in an explicitly selected SQLite database."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path

from .config import get_settings
from .db import Database
from .pipeline import IngestionService
from .quotes import QuoteService


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="Path to an existing backend news database")
    parser.add_argument("--heuristic", action="store_true", help="Drain the 48-hour window with local rules")
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("--db must point to an existing file")
    settings = replace(get_settings(), db_path=args.db.resolve())
    db = Database(settings.db_path, custom_feeds=settings.custom_rss_feeds)
    quotes = QuoteService(db, finnhub_api_key=settings.finnhub_api_key)
    try:
        ingestion = IngestionService(db, quotes, settings)
        translated = 0 if args.heuristic else ingestion.translate_pending()
        count = ingestion.rescore_stale(heuristic_only=args.heuristic)
        provider = "heuristic" if args.heuristic else ingestion.active_scorer
        print(
            f"rescored={count} translated={translated} active_scorer={provider} "
            f"pending_rescore={ingestion.news.rescore_count()} pending_translation={ingestion.news.translation_count()}"
        )
    finally:
        quotes.close()


if __name__ == "__main__":
    main()
