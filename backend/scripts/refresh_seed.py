from __future__ import annotations

import json
from datetime import datetime, timezone
from app.instruments import SEED_PATH, fetch_live_instruments


def main() -> None:
    catalog = fetch_live_instruments()
    items = catalog.items
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "stock_connect_as_of": catalog.stock_connect_as_of,
        "source_counts": catalog.source_counts,
        "items": items,
    }
    SEED_PATH.parent.mkdir(parents=True, exist_ok=True)
    SEED_PATH.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    counts = {market: sum(item["market"] == market for item in items) for market in ("A", "HK", "US")}
    print(f"wrote {len(items)} instruments to {SEED_PATH}: {counts}")


if __name__ == "__main__":
    main()
