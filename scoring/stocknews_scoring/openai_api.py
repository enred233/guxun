"""Call the OpenAI or a compatible API for scoring. Never log the API key."""
from __future__ import annotations

import logging
import os
import re
import time
from time import monotonic

from . import openai_usage
from .prompts import PROMPT_VERSION

logger = logging.getLogger(__name__)

DEFAULT_OPENAI_MODEL = "gpt-5.4-mini"
DEFAULT_MAX_OUTPUT_TOKENS = 3000


class OutputTruncated(ValueError):
    """The model reached its output token limit before completing the response."""


def openai_model() -> str:
    return os.getenv("OPENAI_MODEL", DEFAULT_OPENAI_MODEL).strip() or DEFAULT_OPENAI_MODEL


def version_label() -> str:
    return f"openai-{openai_model()}/{PROMPT_VERSION}"


def request_timeout() -> float:
    try:
        return max(5.0, float(os.getenv("OPENAI_TIMEOUT_SEC", "60") or "60"))
    except ValueError:
        return 60.0


def _max_retries() -> int:
    try:
        return max(0, int(os.getenv("OPENAI_MAX_RETRIES", "2") or "2"))
    except ValueError:
        return 2


def _reasoning_effort() -> str:
    return (os.getenv("OPENAI_REASONING_EFFORT", "none") or "none").strip() or "none"


def _api_key() -> str:
    key = os.getenv("OPENAI_API_KEY", "").strip()
    if not key:
        raise FileNotFoundError("OPENAI_API_KEY is not set")
    return key


def _redact(message: str, key: str) -> str:
    return message.replace(key, "[REDACTED]") if key else message


_BILLING_CODES = frozenset({
    "insufficient_quota",
    "billing_not_active",
    "billing_hard_limit_reached",
    "insufficient_credits",
    "account_deactivated",
})
_RATE_LIMIT_CODES = frozenset({"rate_limit_exceeded", "rate_limit"})
_RESET_UNITS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
_DURATION = re.compile(r"([0-9.]+)(ms|s|m|h)")


def _max_output_tokens() -> int:
    try:
        value = int(os.getenv("OPENAI_MAX_OUTPUT_TOKENS", str(DEFAULT_MAX_OUTPUT_TOKENS)) or DEFAULT_MAX_OUTPUT_TOKENS)
    except ValueError:
        value = DEFAULT_MAX_OUTPUT_TOKENS
    return max(256, min(value, 16_000))


def _error_details(exc: BaseException) -> dict:
    status = getattr(exc, "status_code", None)
    body = getattr(exc, "body", None)
    headers: dict[str, str] = {}
    response = getattr(exc, "response", None)
    if response is not None:
        status = status or getattr(response, "status_code", None)
        try:
            headers = {str(key).lower(): str(value) for key, value in dict(response.headers or {}).items()}
        except Exception:
            headers = {}
    err: dict = {}
    if isinstance(body, dict):
        maybe = body.get("error")
        err = maybe if isinstance(maybe, dict) else body
    return {
        "status": status,
        "code": str((err.get("code") if isinstance(err, dict) else None) or ""),
        "type": str((err.get("type") if isinstance(err, dict) else None) or ""),
        "message": str((err.get("message") if isinstance(err, dict) else None) or exc),
        "headers": headers,
    }


def _ratelimit_headers(headers: dict[str, str]) -> dict[str, str]:
    return {
        key: value for key, value in headers.items()
        if key.startswith("x-ratelimit-") or key == "retry-after"
    }


def _log_api_error(details: dict, key: str) -> None:
    logger.warning(
        "OpenAI API error status=%s type=%s code=%s ratelimit=%s message=%s",
        details.get("status"),
        details.get("type") or "-",
        details.get("code") or "-",
        _ratelimit_headers(details.get("headers") or {}),
        _redact(str(details.get("message") or ""), key)[:400],
    )


def _parse_reset_duration(raw: str) -> float | None:
    text = (raw or "").strip().lower()
    if not text:
        return None
    total = 0.0
    matched = False
    for value, unit in _DURATION.findall(text):
        try:
            total += float(value) * _RESET_UNITS[unit]
        except ValueError:
            return None
        matched = True
    if matched:
        return total
    try:
        return float(text)
    except ValueError:
        return None


def retry_after_seconds(headers: dict[str, str] | None) -> float | None:
    """Honor Retry-After, then OpenAI reset headers. Returns seconds or None."""
    if not headers:
        return None
    lowered = {str(key).lower(): str(value) for key, value in headers.items()}
    raw = lowered.get("retry-after")
    if raw:
        parsed = _parse_reset_duration(raw)
        if parsed is not None:
            return max(0.05, parsed)
    for key in ("x-ratelimit-reset-requests", "x-ratelimit-reset-tokens"):
        parsed = _parse_reset_duration(lowered.get(key, ""))
        if parsed is not None:
            return max(0.05, parsed)
    return None


def is_billing_quota_error(details: dict) -> bool:
    code = str(details.get("code") or "").lower()
    typ = str(details.get("type") or "").lower()
    message = str(details.get("message") or "").lower()
    if code in _RATE_LIMIT_CODES or typ in _RATE_LIMIT_CODES:
        return False
    if code in _BILLING_CODES or typ in _BILLING_CODES:
        return True
    if "insufficient_quota" in message or "billing_not_active" in message:
        return True
    if "exceeded your current quota" in message or "buy more credits" in message:
        return True
    return False


def _make_client(api_key: str, timeout: float):
    from openai import OpenAI

    base_url = os.getenv("OPENAI_BASE_URL")
    if base_url is None:
        return OpenAI(api_key=api_key, timeout=timeout, max_retries=0)

    # The SDK reads the same env var when base_url is omitted, even if it is blank.
    return OpenAI(
        api_key=api_key,
        timeout=timeout,
        max_retries=0,
        base_url=base_url.strip() or "https://api.openai.com/v1",
    )


def run_openai(prompt: str, timeout: float) -> str:
    """Return the model text (JSON array or <<<JSON ... JSON>>> wrapper)."""
    started = monotonic()
    from openai import APIStatusError, APITimeoutError, RateLimitError

    key = _api_key()
    model = openai_model()
    budget_timeout = min(timeout, request_timeout())
    max_out = _max_output_tokens()
    # Rough pre-flight estimate: ~1 token / 2 chars of prompt, modest reserved output.
    est_input = max(1, len(prompt) // 2)
    if openai_usage.current_purpose() == "rescore":
        openai_usage.ensure_rescore_budget(model, est_input, max_out)
    else:
        openai_usage.check_budget(model, est_input, max_out)

    client = _make_client(key, budget_timeout)
    last_error: Exception | None = None
    for attempt in range(_max_retries() + 1):
        remaining = budget_timeout - (monotonic() - started)
        if remaining <= 1:
            break
        try:
            text, usage, truncated = _invoke(client, model, prompt, started + budget_timeout)
            latency_ms = (monotonic() - started) * 1000
            input_tokens = int(getattr(usage, "input_tokens", None) or getattr(usage, "prompt_tokens", 0) or 0)
            output_tokens = int(getattr(usage, "output_tokens", None) or getattr(usage, "completion_tokens", 0) or 0)
            details = getattr(usage, "input_tokens_details", None)
            cached = int(getattr(details, "cached_tokens", 0) or 0) if details is not None else 0
            openai_usage.record_usage(model, input_tokens, output_tokens, cached, latency_ms)
            if truncated:
                raise OutputTruncated("OpenAI response reached its output token limit")
            return text
        except RateLimitError as exc:
            details = _error_details(exc)
            _log_api_error(details, key)
            if is_billing_quota_error(details):
                raise openai_usage.ProviderQuota(_redact(str(exc), key)) from exc
            delay = retry_after_seconds(details["headers"]) or 1.0
            leftover = budget_timeout - (monotonic() - started)
            if attempt < _max_retries() and leftover > delay + 1:
                logger.warning("OpenAI rate limit; backing off %.2fs attempt=%d", delay, attempt + 1)
                time.sleep(min(delay, leftover - 1))
                continue
            raise openai_usage.RateLimited(_redact(str(exc), key), retry_after=delay) from exc
        except APITimeoutError as exc:
            last_error = exc
            logger.warning("OpenAI timeout attempt=%d", attempt + 1)
        except APIStatusError as exc:
            details = _error_details(exc)
            _log_api_error(details, key)
            status = details.get("status")
            if is_billing_quota_error(details):
                raise openai_usage.ProviderQuota(_redact(str(exc), key)) from exc
            if status == 429:
                delay = retry_after_seconds(details["headers"]) or 1.0
                leftover = budget_timeout - (monotonic() - started)
                if attempt < _max_retries() and leftover > delay + 1:
                    logger.warning("OpenAI HTTP 429; backing off %.2fs attempt=%d", delay, attempt + 1)
                    time.sleep(min(delay, leftover - 1))
                    continue
                raise openai_usage.RateLimited(_redact(str(exc), key), retry_after=delay) from exc
            last_error = exc
            if status and 500 <= int(status) < 600 and attempt < _max_retries():
                logger.warning("OpenAI HTTP %s attempt=%d", status, attempt + 1)
                continue
            raise RuntimeError(_redact(f"OpenAI API error: {exc}", key)) from exc
        except (OutputTruncated, TimeoutError, openai_usage.ProviderQuota, openai_usage.RateLimited,
                openai_usage.BudgetExceeded):
            raise
        except Exception as exc:
            raise RuntimeError(_redact(f"OpenAI request failed: {type(exc).__name__}: {exc}", key)) from exc
    if last_error is not None:
        raise last_error
    raise TimeoutError("OpenAI request timed out")


def _invoke(client, model: str, prompt: str, deadline: float):
    """Prefer the Responses API; fall back to Chat Completions. Share one deadline."""
    from openai import APIStatusError, APITimeoutError

    effort = _reasoning_effort()
    max_out = _max_output_tokens()
    kwargs = {
        "model": model,
        "input": prompt,
        "instructions": (
            "Follow the user instructions exactly. Return only the requested JSON array, "
            "wrapped with <<<JSON and JSON>>>. Do not call tools or write files."
        ),
        "max_output_tokens": max_out,
    }
    if effort and effort != "default":
        kwargs["reasoning"] = {"effort": effort}

    def is_terminal(exc: Exception) -> bool:
        return isinstance(exc, (TimeoutError, APITimeoutError, openai_usage.RateLimited)) or (
            isinstance(exc, APIStatusError)
            and (exc.status_code == 429 or is_billing_quota_error(_error_details(exc)))
        )

    def reserve_request() -> float:
        if deadline - monotonic() <= 1:
            raise TimeoutError("OpenAI request timed out")
        openai_usage.limiter.wait(deadline=deadline - 1)
        remaining = deadline - monotonic()
        if remaining <= 1:
            raise TimeoutError("OpenAI request timed out")
        return remaining

    def call_responses(payload: dict):
        response = client.responses.create(**payload, timeout=reserve_request())
        text = (getattr(response, "output_text", None) or "").strip()
        status = getattr(response, "status", None)
        reason = None
        if status and status != "completed":
            incomplete = getattr(response, "incomplete_details", None)
            reason = getattr(incomplete, "reason", None)
            logger.warning("OpenAI Responses status=%s incomplete_reason=%s chars=%d", status, reason or "-", len(text))
        return text, getattr(response, "usage", None), reason == "max_output_tokens"

    try:
        return call_responses(kwargs)
    except Exception as exc:
        if is_terminal(exc):
            raise
        first = exc

    if "reasoning" in kwargs:
        kwargs.pop("reasoning", None)
        try:
            return call_responses(kwargs)
        except Exception as exc:
            if is_terminal(exc):
                raise

    messages = [
        {
            "role": "system",
            "content": (
                "Follow the user instructions exactly. Return only the requested JSON array, "
                "wrapped with <<<JSON and JSON>>>."
            ),
        },
        {"role": "user", "content": prompt},
    ]
    try:
        completion = client.chat.completions.create(
            model=model, messages=messages, timeout=reserve_request(),
            max_completion_tokens=max_out,
        )
    except Exception as exc:
        if is_terminal(exc):
            raise
        raise first from exc
    usage = getattr(completion, "usage", None)
    if not completion.choices:
        return "", usage, False
    choice = completion.choices[0]
    return (choice.message.content or "").strip(), usage, getattr(choice, "finish_reason", None) == "length"
