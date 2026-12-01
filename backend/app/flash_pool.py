from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, wait
from functools import partial
from threading import Lock, Thread
from time import monotonic

import httpx
from stocknews_scoring import RawNews

from .eastmoney import EastmoneyClient, transport_timeout

logger = logging.getLogger(__name__)


def _submit(name: str, call: Callable[[], list[RawNews]]) -> tuple[Thread, Future]:
    future = Future()

    def run():
        try:
            future.set_result(call())
        except BaseException as exc:
            future.set_exception(exc)

    thread = Thread(target=run, name=f"flash-source-{name}", daemon=True)
    try:
        thread.start()
    except RuntimeError as exc:
        future.set_exception(exc)
    return thread, future


class FlashBatch:
    """The polling thread owns the provider reservations until completion or timeout."""

    def __init__(self, deadline: float, clock: Callable[[], float]):
        self.deadline = deadline
        self.clock = clock
        self.jobs: dict[Future, tuple[str, EastmoneyClient]] = {}

    def collect(self) -> tuple[dict[str, list[RawNews]], dict[str, Exception]]:
        results: dict[str, list[RawNews]] = {}
        failures: dict[str, Exception] = {}
        try:
            while self.jobs:
                done, _ = wait(self.jobs, timeout=max(0, self.deadline - self.clock()), return_when=FIRST_COMPLETED)
                if not done:
                    break
                for future in done:
                    name, client = self.jobs.pop(future)
                    try:
                        results[name] = future.result()
                    except Exception as exc:
                        failures[name] = exc
                        error = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
                        logger.warning("Flash source %s failed (%s)", name, error)
                    finally:
                        client.finish(failed=transport_timeout(failures.get(name)))
        finally:
            for name, client in self.jobs.values():
                client.finish(failed=True)
                failures[name] = TimeoutError()
                logger.warning("Flash source %s exceeded its collection deadline", name)
            self.jobs.clear()
        return results, failures


class FlashPool:
    def __init__(self, timeout: float = 35, clock: Callable[[], float] = monotonic):
        self.timeout = timeout
        self.clock = clock
        self._threads: dict[str, list[Thread]] = {}
        self._lock = Lock()

    def _fetch(self, name, client, fetch, deadline):
        client.spacing.wait()
        if self.clock() >= deadline:
            raise TimeoutError("Flash request expired while waiting for its start slot")
        items = fetch(name)
        if self.clock() >= deadline:
            raise TimeoutError("Flash source exceeded its deadline")
        return items

    def start(self, clients: dict[str, EastmoneyClient], fetch: Callable[[str], list[RawNews]],
              eligible: set[str] | None = None) -> FlashBatch:
        with self._lock:
            now = self.clock()
            deadline = now + self.timeout
            batch = FlashBatch(deadline, self.clock)
            for name, client in clients.items():
                threads = self._threads[name] = [t for t in self._threads.get(name, ()) if t.is_alive()]
                # Allow one recovery probe alongside one expired call. Wait for an
                # actual thread to exit before reusing either slot.
                if len(threads) >= 2 or (eligible is not None and name not in eligible):
                    continue
                if not client.acquire(blocking=False):
                    continue
                call = partial(self._fetch, name, client, fetch, deadline)
                thread, future = _submit(name, call)
                threads.append(thread)
                batch.jobs[future] = name, client
            return batch
