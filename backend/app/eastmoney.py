from __future__ import annotations

import threading
import time
from typing import Any, Callable, TypeVar

import httpx
from requests.exceptions import Timeout as RequestsTimeout

T = TypeVar("T")


def transport_timeout(error: BaseException | None) -> bool:
    return isinstance(error, (TimeoutError, httpx.TimeoutException, RequestsTimeout))


class EastmoneyCircuitOpen(RuntimeError):
    def __init__(self, retry_after: float):
        super().__init__(f"东方财富熔断中，{max(1, round(retry_after / 60))} 分钟后重试")
        self.retry_after = retry_after


class RequestSpacing:
    """Reserve request starts across AKShare callers and Eastmoney HTTP fallbacks."""

    def __init__(self, interval=3.0, clock=time.monotonic, sleeper=time.sleep):
        self.interval = max(3.0, interval)
        self.clock = clock
        self.sleeper = sleeper
        self.lock = threading.Lock()
        self.last_call: float | None = None

    def wait(self) -> None:
        with self.lock:
            if self.last_call is not None:
                self.sleeper(max(0.0, self.interval - (self.clock() - self.last_call)))
            self.last_call = self.clock()

    def try_start(self) -> bool:
        """The quote request path may use an available start slot without queuing."""
        if not self.lock.acquire(blocking=False):
            return False
        try:
            now = self.clock()
            if self.last_call is not None and now - self.last_call < self.interval:
                return False
            self.last_call = now
            return True
        finally:
            self.lock.release()


class EastmoneyClient:
    def __init__(
        self,
        min_interval: float = 3.0,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        spacing: RequestSpacing | None = None,
    ):
        self.clock = clock
        self.spacing = spacing or RequestSpacing(min_interval, clock, sleeper)
        self._lock = threading.Lock()
        self._failures = 0
        self._open_until = 0.0

    @property
    def failures(self) -> int:
        return self._failures

    @property
    def open_until(self) -> float:
        return self._open_until

    def acquire(self, *, blocking: bool = True) -> bool:
        """Reserve one provider call. A poll can skip busy or cooling providers."""
        if not self._lock.acquire(blocking=blocking):
            return False
        remaining = self._open_until - self.clock()
        if remaining > 0:
            self._lock.release()
            if blocking:
                raise EastmoneyCircuitOpen(remaining)
            return False
        return True

    def finish(self, *, failed: bool) -> None:
        if failed:
            self._failures += 1
            self._open_until = self.clock() + 600 * (2 ** min(2, self._failures - 1))
        else:
            self._failures = 0
            self._open_until = 0.0
        self._lock.release()

    def call(self, function: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        self.acquire()
        try:
            self.spacing.wait()
            result = function(*args, **kwargs)
        except BaseException as exc:
            self.finish(failed=transport_timeout(exc))
            raise
        self.finish(failed=False)
        return result

    def get(self, client: Any, url: str, **kwargs: Any) -> Any:
        def request() -> Any:
            response = client.get(url, **kwargs)
            response.raise_for_status()
            return response
        return self.call(request)


akshare_spacing = RequestSpacing()
eastmoney_client = EastmoneyClient(spacing=akshare_spacing)
