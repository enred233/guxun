import logging
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import date
from math import isfinite
from threading import Lock
from time import monotonic

from .history import HistoryService, downsample
from .indices import get_index_instrument
from .markets import latest_opened_session
from .timeutil import utc_now

logger = logging.getLogger(__name__)
BATCH_TIMEOUT = 6.0
MAX_INFLIGHT = 30


def _item(instrument_id: str, points=(), prev_close=None) -> dict:
    valid = sorted((p for p in points if isfinite(p["p"]) and p["p"] > 0), key=lambda p: p["t"])
    try:
        prev_close = float(prev_close)
    except (TypeError, ValueError):
        prev_close = None
    return {"instrument_id": instrument_id, "points": [p["p"] for p in downsample(valid, 60)],
            "prev_close": prev_close if valid and prev_close and prev_close > 0 and isfinite(prev_close) else None,
            "as_of": valid[-1]["t"] if valid else None}


class SparklineService:
    def __init__(self, history: HistoryService):
        self.history = history
        self.cache: OrderedDict[tuple[str, date], tuple[float, dict]] = OrderedDict()
        self.lock = Lock()
        self.loading: dict[tuple[str, date], Future] = {}
        self.workers = ThreadPoolExecutor(max_workers=6, thread_name_prefix="sparkline")

    def close(self) -> None:
        self.workers.shutdown(wait=True)

    def _load(self, instrument: dict, session: date) -> dict:
        key = (instrument["id"], session)
        try:
            item = _item(key[0], *self.history.get_session_history(instrument, session))
        except Exception as exc:
            logger.warning("sparkline failed for %s (%s)", key[0], type(exc).__name__)
            item = _item(key[0])
        with self.lock:
            self.loading.pop(key)
            self.cache[key] = (monotonic() + 60, item)
            self.cache.move_to_end(key)
            if len(self.cache) > 512:
                self.cache.popitem(last=False)
        return item

    def get(self, ids: list[str]) -> dict:
        deadline = monotonic() + BATCH_TIMEOUT
        now = utc_now()
        instruments = self.history.db.get_instruments(ids)
        futures = {}
        fallback = []
        items = {i: _item(i) for i in ids}
        for i in ids:
            instrument = instruments.get(i) or get_index_instrument(i)
            if not instrument:
                continue
            try:
                session = latest_opened_session(instrument["market"], now)
            except (KeyError, ValueError) as exc:
                logger.warning("sparkline session unavailable for %s (%s)", i, type(exc).__name__)
                continue
            key = (i, session)
            with self.lock:
                cached = self.cache.get(key)
                if cached:
                    items[i] = cached[1]
                    self.cache.move_to_end(key)
                    if cached[0] > monotonic():
                        continue
                future = self.loading.get(key)
                if future is None and len(self.loading) < MAX_INFLIGHT and monotonic() < deadline:
                    future = self.loading[key] = self.workers.submit(self._load, instrument, session)
                if future is not None:
                    futures[i] = future
            if not items[i]["points"]:
                fallback.append((i, instrument, session))
        # Submit the entire batch before looking up same-session disk fallbacks.
        for i, instrument, session in fallback:
            if i not in futures or not futures[i].done():
                try:
                    items[i] = _item(i, *self.history.cached_session(instrument, session))
                except Exception as exc:
                    logger.warning("cached sparkline failed for %s (%s)", i, type(exc).__name__)
        if futures:
            done, _ = wait(futures.values(), timeout=max(0, deadline - monotonic()))
            items.update((i, f.result()) for i, f in futures.items() if f in done)
        return {"items": [items[i] for i in ids]}
