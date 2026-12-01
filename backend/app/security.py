from __future__ import annotations

import logging
import re
import secrets
from time import monotonic

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_TOKEN_QUERY = re.compile(r"(?i)([?&]token=)[^&\s]*")
_OUTGOING_QUERY = re.compile(r"(https?://[^?\s]+)\?\S+", re.I)


def _redact(value: str) -> str:
    return _TOKEN_QUERY.sub(r"\1***", value)


class SensitiveDataFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if record.name == "httpx":
            # HTTPX passes a URL object as a formatting argument. Subscription providers
            # choose their own query names, so redact the entire outgoing query.
            record.msg = _OUTGOING_QUERY.sub(r"\1?[redacted]", record.getMessage())
            record.args = ()
        if isinstance(record.msg, str):
            record.msg = _redact(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_redact(value) if isinstance(value, str) else value for value in record.args)
        elif isinstance(record.args, dict):
            record.args = {
                key: _redact(value) if isinstance(value, str) else value
                for key, value in record.args.items()
            }
        return True


class TokenAuthenticationMiddleware:
    def __init__(self, app: ASGIApp, token: str, cors_origins: tuple[str, ...] = ()) -> None:
        self.app = app
        self.token = token
        self.cors_origins = cors_origins

    def _is_cors_preflight(self, request: Request) -> bool:
        if request.method != "OPTIONS" or not self.cors_origins:
            return False
        origin = request.headers.get("origin")
        return bool(origin and request.headers.get("access-control-request-method", "").strip()
                    and (origin in self.cors_origins or "*" in self.cors_origins))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        root_path = scope.get("root_path", "").rstrip("/")
        if root_path and path.startswith(root_path + "/"):
            path = path[len(root_path):]
        public = path == "/v1/health" or (path == "/" and scope["method"] in {"GET", "HEAD"})
        requires_token = path in {"/v1/server-info", "/v1/diagnostics"} or (self.token and not public)
        if requires_token:
            request = Request(scope)
            if self._is_cors_preflight(request):
                await self.app(scope, receive, send)
                return
            supplied = request.headers.get("X-Api-Token") or request.query_params.get("token") or ""
            if not self.token or not secrets.compare_digest(supplied.encode("utf-8"), self.token.encode("utf-8")):
                response = JSONResponse(
                    status_code=401,
                    content={"error": "unauthorized", "message": "需要有效的 API Token"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


class RateLimitMiddleware:
    def __init__(self, app: ASGIApp, limit: int = 120, window_seconds: float = 60) -> None:
        self.app = app
        self.limit = limit
        self.window_seconds = window_seconds
        self._clients: dict[str, tuple[float, int]] = {}
        self._last_prune = monotonic()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        client_ip = client[0] if client else "unknown"
        now = monotonic()
        if now - self._last_prune >= self.window_seconds:
            self._clients = {
                ip: entry for ip, entry in self._clients.items()
                if now - entry[0] < self.window_seconds
            }
            self._last_prune = now
        started, count = self._clients.get(client_ip, (now, 0))
        if now - started >= self.window_seconds:
            started, count = now, 0
        count += 1
        self._clients[client_ip] = (started, count)
        if count > self.limit:
            retry_after = max(1, int(self.window_seconds - (now - started)) + 1)
            response = JSONResponse(
                status_code=429,
                content={"error": "rate_limited", "message": "请求过于频繁，请稍后重试"},
                headers={"Retry-After": str(retry_after)},
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


class RequestSizeLimitMiddleware:
    def __init__(self, app: ASGIApp, max_bytes: int = 16 * 1024) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers", []))
        content_length = headers.get(b"content-length")
        if content_length is not None:
            try:
                too_large = int(content_length) > self.max_bytes
            except ValueError:
                response = JSONResponse(
                    status_code=400,
                    content={"error": "bad_request", "message": "Content-Length 无效"},
                )
                await response(scope, receive, send)
                return
            if too_large:
                await self._reject(scope, receive, send)
                return

        messages: list[Message] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            messages.append(message)
            size += len(message.get("body", b""))
            if size > self.max_bytes:
                await self._reject(scope, receive, send)
                return
            if not message.get("more_body", False):
                break

        async def replay() -> Message:
            if messages:
                return messages.pop(0)
            return {"type": "http.request", "body": b"", "more_body": False}

        await self.app(scope, replay, send)

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = JSONResponse(
            status_code=413,
            content={"error": "request_too_large", "message": "请求体不能超过 16 KiB"},
        )
        await response(scope, receive, send)
