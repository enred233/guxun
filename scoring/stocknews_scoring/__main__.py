"""Score a local JSON file using the public scoring API."""

import argparse
import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from . import InstrumentLite, RawNews, Scorer


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m stocknews_scoring")
    commands = parser.add_subparsers(dest="command", required=True)
    score = commands.add_parser("score", help="score a JSON news array or an object with items and universe")
    score.add_argument("--in", dest="input_path", type=Path, required=True)
    score.add_argument("--out", dest="output_path", type=Path, required=True)
    score.add_argument("--llm", choices=("heuristic", "kimi", "codex"), default="heuristic")
    score.add_argument("--cache-dir", type=Path)
    args = parser.parse_args()

    try:
        data = json.loads(args.input_path.read_text(encoding="utf-8-sig"))
        if isinstance(data, list):
            data = {"items": data}
        items = [RawNews(**{**item, "published_at": datetime.fromisoformat(item["published_at"])})
                 for item in data["items"]]
        scorer = Scorer(llm=args.llm, cache_dir=args.cache_dir)
        scorer.set_universe([InstrumentLite(**item) for item in data.get("universe", [])])
        results = scorer.score_batch(items, recent_titles=data.get("recent_titles"))
        args.output_path.write_text(
            json.dumps([asdict(result) for result in results], ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
    except (KeyError, OSError, TypeError, ValueError) as error:
        score.error(str(error))


if __name__ == "__main__":
    main()
