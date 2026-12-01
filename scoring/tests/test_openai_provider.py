import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from stocknews_scoring import RawNews, llm_cli, openai_api, openai_usage
from stocknews_scoring import scorer as scorer_module
from stocknews_scoring.scorer import Scorer


@pytest.fixture(autouse=True)
def _isolated_openai(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_USAGE_LOG", str(tmp_path / "usage.jsonl"))
    monkeypatch.setattr(openai_usage.limiter, "wait", lambda **_: None)


def _completion(text, prompt_tokens=100, completion_tokens=50, cached=0):
    usage = SimpleNamespace(
        input_tokens=prompt_tokens,
        output_tokens=completion_tokens,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        input_tokens_details=SimpleNamespace(cached_tokens=cached),
    )
    response = SimpleNamespace(output_text=text, usage=usage)
    return response


def test_openai_is_default_preferred_provider():
    assert Scorer().active_provider == "openai"
    assert Scorer().llm == "openai"
    assert "codex" in Scorer()._provider_chain
    assert "kimi" not in Scorer()._provider_chain
    # Kimi remains available when explicitly selected.
    assert Scorer(llm="kimi").active_provider == "kimi"
    assert "kimi" in Scorer(llm="kimi")._provider_chain
    assert "openai" not in Scorer(llm="kimi")._provider_chain


@pytest.mark.parametrize(("value", "expected"), [
    ("https://api.deepseek.com/v1", "https://api.deepseek.com/v1"),
    ("  http://127.0.0.1:11434/v1\t", "http://127.0.0.1:11434/v1"),
])
def test_make_client_passes_configured_base_url(monkeypatch, value, expected):
    import openai

    constructor = Mock()
    monkeypatch.setattr(openai, "OpenAI", constructor)
    monkeypatch.setenv("OPENAI_BASE_URL", value)

    assert openai_api._make_client("test-placeholder", 30) is constructor.return_value
    constructor.assert_called_once_with(
        api_key="test-placeholder", timeout=30, max_retries=0, base_url=expected,
    )


def test_make_client_uses_sdk_default_when_base_url_is_unset(monkeypatch):
    import openai

    constructor = Mock()
    monkeypatch.setattr(openai, "OpenAI", constructor)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)

    assert openai_api._make_client("test-placeholder", 30) is constructor.return_value
    constructor.assert_called_once_with(api_key="test-placeholder", timeout=30, max_retries=0)


@pytest.mark.parametrize("value", ["", "   ", " \t\n "])
def test_make_client_uses_official_endpoint_when_base_url_is_blank(monkeypatch, value):
    monkeypatch.setenv("OPENAI_BASE_URL", value)

    with openai_api._make_client("test-placeholder", 30) as client:
        assert str(client.base_url) == "https://api.openai.com/v1/"


def test_run_openai_parses_json_and_logs_usage(monkeypatch, tmp_path):
    log = tmp_path / "usage.jsonl"
    monkeypatch.setenv("OPENAI_USAGE_LOG", str(log))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-placeholder")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-5.4-mini")
    monkeypatch.setenv("OPENAI_MONTHLY_BUDGET_USD", "40")

    payload = [{
        "id": "one", "title_zh": "英伟达上调营收指引", "signal": "利好", "sentiment": 0.65,
        "reason": "上调营收指引改善预期", "analysis": "公司上调营收指引。还需要跟踪收入能否兑现。",
        "claim": "", "status": "unverified", "evidence_quote": "", "evidence_source_type": "other", "confidence": 0,
        "is_rumor": False, "credibility": None, "event_type": "earnings", "instruments": [],
        "sentiment_strength": 0.65, "novelty": 0.8,
    }]
    text = "<<<JSON\n" + json.dumps(payload, ensure_ascii=False) + "\nJSON>>>"

    class FakeClient:
        def __init__(self, *args, **kwargs):
            assert kwargs.get("api_key") == "test-key-placeholder"
            self.responses = self
        def create(self, **kwargs):
            assert kwargs["model"] == "gpt-5.4-mini"
            return _completion(text, 1200, 400, 100)

    monkeypatch.setattr(openai_api, "_make_client", lambda api_key, timeout: FakeClient(api_key=api_key))

    output = llm_cli.run_llm("openai", "score these news", 30)
    rows = llm_cli.parse_response(output)
    assert rows[0]["id"] == "one"
    logged = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    assert logged["model"] == "gpt-5.4-mini"
    assert logged["input_tokens"] == 1200
    assert logged["output_tokens"] == 400
    assert logged["cached_tokens"] == 100
    assert "test-key-placeholder" not in log.read_text(encoding="utf-8")
    assert logged["usd"] > 0


def test_budget_guard_fails_over_to_codex(monkeypatch, tmp_path):
    log = tmp_path / "usage.jsonl"
    monkeypatch.setenv("OPENAI_USAGE_LOG", str(log))
    monkeypatch.setenv("OPENAI_MONTHLY_BUDGET_USD", "0.01")
    # Pretend the month has already spent the budget.
    log.write_text(json.dumps({
        "ts": "2099-01-01T00:00:00+0800",  # wrong month; write current month below
        "usd": 0,
    }) + "\n", encoding="utf-8")
    from datetime import datetime
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    log.write_text(json.dumps({
        "ts": now.strftime("%Y-%m-%dT00:00:00+0800"),
        "model": "gpt-5.4-mini", "input_tokens": 0, "output_tokens": 0, "usd": 0.01,
    }) + "\n", encoding="utf-8")

    called = []
    real_run = llm_cli.run_llm

    def run(provider, prompt, timeout, **kwargs):
        called.append(provider)
        if provider == "openai":
            return real_run(provider, prompt, timeout)
        return json.dumps([{
            "id": "one", "title_zh": "英伟达上调营收指引", "signal": "利好", "sentiment": 0.65,
            "reason": "上调营收指引改善预期", "analysis": "公司上调营收指引。还需要跟踪收入能否兑现。",
            "claim": "", "status": "unverified", "evidence_quote": "", "evidence_source_type": "other", "confidence": 0,
            "is_rumor": False, "credibility": None, "event_type": "earnings", "instruments": [],
            "sentiment_strength": 0.65, "novelty": 0.8,
        }])

    monkeypatch.setenv("OPENAI_API_KEY", "test-key-placeholder")
    monkeypatch.setattr(llm_cli, "run_llm", run)
    item = RawNews("one", "英伟达上调营收指引", "", "Reuters", datetime.now(timezone.utc))
    result = Scorer(llm="openai", cooldown_seconds=60).score_batch([item])[0]
    assert "openai" in called and "codex" in called
    assert result.model_version.startswith("codex-")


def _rate_limit_error(code, headers=None, message="429 too many requests"):
    from openai import RateLimitError
    from unittest.mock import Mock
    resp = Mock()
    resp.request = Mock()
    resp.status_code = 429
    resp.headers = headers or {}
    return RateLimitError(message, response=resp, body={"error": {"code": code, "type": code, "message": message}})


def test_rate_limit_is_short_backoff_not_quota(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-placeholder")
    monkeypatch.setenv("OPENAI_MONTHLY_BUDGET_USD", "40")
    slept = []
    monkeypatch.setattr(openai_api.time, "sleep", slept.append)

    class FakeClient:
        def __init__(self, *args, **kwargs):
            self.responses = self
            self.calls = 0
        def create(self, **kwargs):
            self.calls += 1
            raise _rate_limit_error(
                "rate_limit_exceeded",
                headers={"Retry-After": "2", "x-ratelimit-reset-requests": "2s"},
            )

    monkeypatch.setattr(openai_api, "_make_client", lambda api_key, timeout: FakeClient())
    with pytest.raises(openai_usage.RateLimited) as raised:
        llm_cli.run_llm("openai", "prompt", 30)
    assert slept and slept[0] == 2
    assert raised.value.retry_after == 2
    # Must not be persisted as a 60-minute quota cooldown by run_llm.
    assert not isinstance(raised.value, llm_cli.QuotaError)


def test_rate_limit_retries_then_succeeds(monkeypatch, tmp_path):
    log = tmp_path / "usage.jsonl"
    monkeypatch.setenv("OPENAI_USAGE_LOG", str(log))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-placeholder")
    monkeypatch.setenv("OPENAI_MONTHLY_BUDGET_USD", "40")
    monkeypatch.setattr(openai_api.time, "sleep", lambda _seconds: None)
    calls = {"n": 0}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            self.responses = self
        def create(self, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise _rate_limit_error("rate_limit_exceeded", headers={"Retry-After": "1"})
            return _completion("<<<JSON\n[]\nJSON>>>", 10, 10)

    monkeypatch.setattr(openai_api, "_make_client", lambda api_key, timeout: FakeClient())
    assert llm_cli.run_llm("openai", "prompt", 30) == "<<<JSON\n[]\nJSON>>>"
    assert calls["n"] == 2


def test_insufficient_quota_is_still_quota_error(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-placeholder")
    monkeypatch.setenv("OPENAI_MONTHLY_BUDGET_USD", "40")

    class FakeClient:
        def __init__(self, *args, **kwargs):
            self.responses = self
        def create(self, **kwargs):
            raise _rate_limit_error(
                "insufficient_quota",
                message="You exceeded your current quota, please check your plan and billing details.",
            )

    monkeypatch.setattr(openai_api, "_make_client", lambda api_key, timeout: FakeClient())
    with pytest.raises(llm_cli.QuotaError):
        llm_cli.run_llm("openai", "prompt", 10)


def test_billing_not_active_is_quota_error(monkeypatch):
    from openai import APIStatusError
    from unittest.mock import Mock
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-placeholder")
    monkeypatch.setenv("OPENAI_MONTHLY_BUDGET_USD", "40")

    class FakeClient:
        def __init__(self, *args, **kwargs):
            self.responses = self
        def create(self, **kwargs):
            resp = Mock()
            resp.request = Mock()
            resp.status_code = 400
            resp.headers = {}
            raise APIStatusError(
                "billing_not_active",
                response=resp,
                body={"error": {"type": "billing_not_active", "code": "billing_not_active",
                                "message": "Billing not active"}},
            )

    monkeypatch.setattr(openai_api, "_make_client", lambda api_key, timeout: FakeClient())
    with pytest.raises(llm_cli.QuotaError):
        llm_cli.run_llm("openai", "prompt", 10)


def test_api_error_fails_over_to_codex(monkeypatch):
    called = []

    def run(provider, prompt, timeout, **kwargs):
        called.append(provider)
        if provider == "openai":
            raise RuntimeError("OpenAI API error: 401 unauthorized")
        return json.dumps([{
            "id": "one", "title_zh": "英伟达上调营收指引", "signal": "利好", "sentiment": 0.65,
            "reason": "上调营收指引改善预期", "analysis": "公司上调营收指引。还需要跟踪收入能否兑现。",
            "claim": "", "status": "unverified", "evidence_quote": "", "evidence_source_type": "other", "confidence": 0,
            "is_rumor": False, "credibility": None, "event_type": "earnings", "instruments": [],
            "sentiment_strength": 0.65, "novelty": 0.8,
        }])

    monkeypatch.setattr(llm_cli, "run_llm", run)
    item = RawNews("one", "英伟达上调营收指引", "", "Reuters", datetime.now(timezone.utc))
    result = Scorer(llm="openai", cooldown_seconds=60).score_batch([item])[0]
    assert called == ["openai", "codex"]
    assert result.model_version.startswith("codex-")


def test_snapshot_model_is_treated_as_current_llm_version():
    from stocknews_scoring.scorer import is_current_model_version
    snapshot = "openai-gpt-5.4-mini-2026-03-17/prompt-v4"
    assert llm_cli.is_llm_verdict_version(snapshot)
    assert is_current_model_version(snapshot)
    assert llm_cli.is_llm_verdict_version(llm_cli.version_for("openai"))
    assert not llm_cli.is_llm_verdict_version("heuristic-v3")
    assert is_current_model_version("heuristic-v3")


def test_unreadable_usage_log_fails_closed(monkeypatch, tmp_path):
    missing = tmp_path / "missing-dir" / "usage.jsonl"
    monkeypatch.setenv("OPENAI_USAGE_LOG", str(missing))
    monkeypatch.setenv("OPENAI_MONTHLY_BUDGET_USD", "40")
    openai_usage._UNRECORDED.update({k: 0.0 for k in openai_usage._UNRECORDED})
    assert openai_usage.month_spend_usd() == 0.0

    log = tmp_path / "usage.jsonl"
    log.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("OPENAI_USAGE_LOG", str(log))

    original = Path.read_text

    def boom(self, *args, **kwargs):
        if self == log:
            raise OSError("permission denied")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", boom)
    with pytest.raises(openai_usage.BudgetExceeded):
        openai_usage.check_budget("gpt-5.4-mini", 100, 1500)


def test_max_output_tokens_is_capped(monkeypatch, tmp_path):
    log = tmp_path / "usage.jsonl"
    monkeypatch.setenv("OPENAI_USAGE_LOG", str(log))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-placeholder")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-5.4-mini")
    monkeypatch.setenv("OPENAI_MONTHLY_BUDGET_USD", "40")
    seen = {}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            self.responses = self
        def create(self, **kwargs):
            seen.update(kwargs)
            payload = [{"id": "one", "title_zh": "t", "signal": "观望", "sentiment": 0,
                        "reason": "暂无明确影响", "analysis": "信息有限。还需观察后续披露。",
                        "claim": "", "status": "unverified", "evidence_quote": "",
                        "evidence_source_type": "other", "confidence": 0, "is_rumor": False,
                        "credibility": None, "event_type": "other", "instruments": [],
                        "sentiment_strength": 0, "novelty": 0.1}]
            return _completion("<<<JSON\n" + json.dumps(payload) + "\nJSON>>>", 10, 10)

    monkeypatch.setattr(openai_api, "_make_client", lambda api_key, timeout: FakeClient())
    llm_cli.run_llm("openai", "score these news", 30)
    assert seen.get("max_output_tokens") == openai_api.DEFAULT_MAX_OUTPUT_TOKENS


def test_rescore_budget_is_separate_from_live_spend(monkeypatch, tmp_path):
    log = tmp_path / "usage.jsonl"
    monkeypatch.setenv("OPENAI_USAGE_LOG", str(log))
    monkeypatch.setenv("OPENAI_MONTHLY_BUDGET_USD", "40")
    monkeypatch.setenv("OPENAI_RESCORE_MONTHLY_BUDGET_USD", "0.01")
    openai_usage._UNRECORDED.update({k: 0.0 for k in openai_usage._UNRECORDED})
    from datetime import datetime
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    log.write_text(json.dumps({
        "ts": now.strftime("%Y-%m-%dT00:00:00+0800"),
        "model": "gpt-5.4-mini", "usd": 0.01, "purpose": "rescore",
    }) + "\n", encoding="utf-8")
    with pytest.raises(openai_usage.BudgetExceeded, match="rescore"):
        openai_usage.ensure_rescore_budget("gpt-5.4-mini", 100, 1500)
    # Live scoring still has headroom under the $40 monthly cap.
    openai_usage.check_budget("gpt-5.4-mini", 100, 1500)


def test_truncated_buyback_json_is_not_quota_error():
    # Regression: a 200 OK truncated at max_output_tokens, containing financial
    # wording such as "回购额度", was misread as a provider quota outage.
    text = (
        "<<<JSON\n"
        '[{"id":"one","title_zh":"拟回购股份","signal":"观望","sentiment":0,'
        '"reason":"回购额度已获通过","analysis":"公司拟使用回购额度回购股份，将择机实施。'
    )
    with pytest.raises(ValueError, match="JSON array"):
        scorer_module._parse_model_response(text)
    assert not llm_cli.quota_error(text)
    assert llm_cli.looks_like_json_answer(text)


def test_truncated_model_output_does_not_cooldown_openai(monkeypatch):
    called = []

    def run(provider, prompt, timeout, **kwargs):
        called.append(provider)
        if provider == "openai":
            return (
                "<<<JSON\n"
                '[{"id":"one","title_zh":"拟回购股份","analysis":"回购额度已获通过，继续观察。'
            )
        raise AssertionError("Codex should not be required after a parse failure")

    monkeypatch.setattr(llm_cli, "run_llm", run)
    item = RawNews("one", "公司拟回购股份", "", "上海证券报", datetime.now(timezone.utc))
    scorer = Scorer(llm="openai", cooldown_seconds=3600)
    result = scorer.score_batch([item])[0]
    assert called == ["openai"]
    assert result.model_version == "heuristic-v3"
    provider, remaining = scorer.provider_status()
    assert provider == "openai"
    assert remaining == 0


def _mock_scoring_responses(monkeypatch, reply):
    def create(*, input, **kwargs):
        payload = json.loads(input[input.index('{"news":'):])
        return reply(tuple(item["id"] for item in payload["news"]))

    monkeypatch.setenv("OPENAI_API_KEY", "test-placeholder")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    monkeypatch.setenv("OPENAI_MONTHLY_BUDGET_USD", "40")
    monkeypatch.setenv("OPENAI_TIMEOUT_SEC", "60")
    limiter = Mock()
    # Each attempt reserves an RPM slot, including retries on smaller batches.
    monkeypatch.setattr(openai_usage.limiter, "wait", limiter)
    client = SimpleNamespace(responses=SimpleNamespace(create=create))
    monkeypatch.setattr(openai_api, "_make_client", Mock(return_value=client))
    return limiter


def _news_batch():
    now = datetime.now(timezone.utc)
    return [RawNews(str(index), "英伟达上调营收指引", "", "Reuters", now) for index in range(4)]


def _scored_batch(ids):
    return _completion(json.dumps([{
        "id": news_id, "title_zh": "英伟达上调营收指引", "signal": "利好", "sentiment": 0.65,
        "reason": "上调营收指引改善预期", "analysis": "公司上调营收指引。还需要跟踪收入能否兑现。",
        "claim": "", "status": "unverified", "evidence_quote": "", "evidence_source_type": "other", "confidence": 0,
        "is_rumor": False, "credibility": None, "event_type": "earnings", "instruments": [],
        "sentiment_strength": 0.65, "novelty": 0.8,
    } for news_id in ids], ensure_ascii=False))


@pytest.mark.parametrize("problem", ["truncated", "malformed", "empty"])
def test_openai_splits_bad_batch_and_scores_both_halves(monkeypatch, problem):
    calls = []

    def reply(ids):
        calls.append(ids)
        if len(ids) != 4:
            return _scored_batch(ids)
        if problem == "truncated":
            # Even a parseable array may be incomplete when the API reports truncation.
            response = _scored_batch(ids[:1])
            response.status = "incomplete"
            response.incomplete_details = SimpleNamespace(reason="max_output_tokens")
            return response
        return _completion('[{"id": "0"' if problem == "malformed" else "")

    limiter = _mock_scoring_responses(monkeypatch, reply)
    scorer = Scorer()
    results = scorer.score_batch(_news_batch())

    assert calls == [("0", "1", "2", "3"), ("0", "1"), ("2", "3")]
    assert limiter.call_count == len(calls)
    assert [result.news_id for result in results] == ["0", "1", "2", "3"]
    assert [result.model_version for result in results] == [llm_cli.version_for("openai")] * 4
    assert scorer.provider_status() == ("openai", 0)
    assert len(openai_usage.usage_log_path().read_text(encoding="utf-8").splitlines()) == len(calls)


@pytest.mark.parametrize("all_fail", [False, True])
def test_openai_splits_again_and_falls_back_only_for_bad_singletons(monkeypatch, all_fail):
    calls = []

    def reply(ids):
        calls.append(ids)
        if all_fail or ids in [("0", "1", "2", "3"), ("0", "1"), ("1",)]:
            return _completion("A change to the company's quota limit")
        return _scored_batch(ids)

    _mock_scoring_responses(monkeypatch, reply)
    scorer = Scorer()
    results = scorer.score_batch(_news_batch())

    model = llm_cli.version_for("openai")
    expected_calls = [("0", "1", "2", "3"), ("0", "1"), ("0",), ("1",), ("2", "3")]
    expected_models = [model, "heuristic-v3", model, model]
    if all_fail:
        expected_calls.extend([("2",), ("3",)])
        expected_models = ["heuristic-v3"] * 4
    assert calls == expected_calls
    assert [result.model_version for result in results] == expected_models
    assert scorer.provider_status() == ("openai", 0)


def test_chat_completions_reports_truncated_output(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-placeholder")
    monkeypatch.setenv("OPENAI_MONTHLY_BUDGET_USD", "40")
    monkeypatch.setenv("OPENAI_REASONING_EFFORT", "default")
    responses = Mock(side_effect=RuntimeError("Responses API unavailable"))
    choice = SimpleNamespace(message=SimpleNamespace(content="[]"), finish_reason="length")
    chat = Mock(return_value=SimpleNamespace(choices=[choice], usage=None))
    client = SimpleNamespace(
        responses=SimpleNamespace(create=responses), chat=SimpleNamespace(completions=SimpleNamespace(create=chat)),
    )
    monkeypatch.setattr(openai_api, "_make_client", Mock(return_value=client))

    with pytest.raises(openai_api.OutputTruncated):
        llm_cli.run_llm("openai", "prompt", 10)

    responses.assert_called_once()
    chat.assert_called_once()


@pytest.mark.parametrize(("job", "limited_purpose", "cap"), [("score", None, 40.0), ("rescore", "rescore", 15.0)])
def test_split_stops_when_budget_cannot_cover_remaining_items(monkeypatch, job, limited_purpose, cap):
    calls = []

    def reply(ids):
        calls.append(ids)
        return _completion("[") if len(ids) == 4 else _scored_batch(ids)

    limiter = _mock_scoring_responses(monkeypatch, reply)
    monkeypatch.setenv("OPENAI_RESCORE_MONTHLY_BUDGET_USD", "15")
    spent = openai_usage.month_spend_usd

    def month_spend(now=None, purpose=None):
        if len(calls) == 2 and purpose == limited_purpose:
            return cap
        return spent(now, purpose)

    monkeypatch.setattr(openai_usage, "month_spend_usd", month_spend)
    scorer = Scorer(cooldown_seconds=60)
    with openai_usage.purpose(job):
        results = scorer.score_batch(_news_batch())

    model = llm_cli.version_for("openai")
    assert calls == [("0", "1", "2", "3"), ("0", "1")]
    assert limiter.call_count == 2
    assert [result.model_version for result in results] == [model, model, "heuristic-v3", "heuristic-v3"]
    assert scorer.provider_status() == ("codex", 60)


def test_split_deadline_includes_prompt_building_and_preserves_successes(monkeypatch):
    clock = [100.0]
    calls = []

    def reply(ids):
        calls.append(ids)
        return _completion("[") if len(ids) == 4 else _scored_batch(ids)

    def build_prompt(*args, **kwargs):
        clock[0] += 2
        return original_build(*args, **kwargs)

    limiter = _mock_scoring_responses(monkeypatch, reply)
    original_build = scorer_module.build_prompt
    monkeypatch.setattr(scorer_module, "monotonic", lambda: clock[0])
    monkeypatch.setattr(scorer_module, "build_prompt", build_prompt)
    spy = Mock(wraps=llm_cli.run_llm)
    monkeypatch.setattr(llm_cli, "run_llm", spy)
    scorer = Scorer(timeout=6)

    results = scorer.score_batch(_news_batch())

    assert calls == [("0", "1", "2", "3"), ("0", "1")]
    assert [call.args[2] for call in spy.call_args_list] == [4.0, 2.0]
    assert limiter.call_count == 2
    model = llm_cli.version_for("openai")
    assert [result.model_version for result in results] == [model, model, "heuristic-v3", "heuristic-v3"]
    assert scorer.provider_status() == ("openai", 0)


def test_split_skips_remaining_requests_during_cooldown(monkeypatch):
    calls = []
    scorer = Scorer()

    def reply(ids):
        calls.append(ids)
        if len(ids) == 4:
            return _completion("[")
        scorer._cool_down("openai", seconds=8)
        return _scored_batch(ids)

    _mock_scoring_responses(monkeypatch, reply)
    results = scorer.score_batch(_news_batch())

    assert calls == [("0", "1", "2", "3"), ("0", "1")]
    model = llm_cli.version_for("openai")
    assert [result.model_version for result in results] == [model, model, "heuristic-v3", "heuristic-v3"]


@pytest.mark.parametrize("code", ["insufficient_quota", "billing_not_active"])
@pytest.mark.parametrize("during_split", [False, True])
def test_billing_quota_starts_long_cooldown_without_more_split_calls(monkeypatch, code, during_split):
    calls = []
    persisted = []

    def reply(ids):
        calls.append(ids)
        if during_split and len(ids) == 4:
            return _completion("[")
        raise _rate_limit_error(code)

    _mock_scoring_responses(monkeypatch, reply)
    scorer = Scorer(
        initial_cooldowns={"codex": 3600}, on_quota_cooldown=lambda *args: persisted.append(args),
    )
    results = scorer.score_batch(_news_batch())

    expected = [("0", "1", "2", "3")]
    if during_split:
        expected.append(("0", "1"))
    assert calls == expected
    assert [result.model_version for result in results] == ["heuristic-v3"] * 4
    assert scorer.provider_status() == ("heuristic", 3600)
    assert persisted == [("openai", 3600)]


def test_openai_does_not_wait_or_send_after_rpm_deadline(monkeypatch):
    api_call = Mock()
    _mock_scoring_responses(monkeypatch, api_call)
    monkeypatch.setenv("OPENAI_MAX_REQUESTS_PER_MINUTE", "1")
    limiter = openai_usage.RateLimiter()
    limiter.wait()
    monkeypatch.setattr(openai_usage, "limiter", limiter)
    sleep = Mock()
    monkeypatch.setattr(openai_usage.time, "sleep", sleep)

    with pytest.raises(openai_usage.RateLimited, match="rate limiter") as limited:
        llm_cli.run_llm("openai", "prompt", 10)

    assert 1 <= limited.value.retry_after <= 60
    sleep.assert_not_called()
    api_call.assert_not_called()


def test_rate_limited_failover_uses_short_cooldown(monkeypatch):
    called = []

    def run(provider, prompt, timeout, **kwargs):
        called.append(provider)
        if provider == "openai":
            raise openai_usage.RateLimited("429 rate_limit_exceeded", retry_after=8)
        return json.dumps([{
            "id": "one", "title_zh": "英伟达上调营收指引", "signal": "利好", "sentiment": 0.65,
            "reason": "上调营收指引改善预期", "analysis": "公司上调营收指引。还需要跟踪收入能否兑现。",
            "claim": "", "status": "unverified", "evidence_quote": "", "evidence_source_type": "other", "confidence": 0,
            "is_rumor": False, "credibility": None, "event_type": "earnings", "instruments": [],
            "sentiment_strength": 0.65, "novelty": 0.8,
        }])

    monkeypatch.setattr(llm_cli, "run_llm", run)
    item = RawNews("one", "英伟达上调营收指引", "", "Reuters", datetime.now(timezone.utc))
    scorer = Scorer(llm="openai", cooldown_seconds=3600)
    persisted = []
    scorer._on_quota_cooldown = lambda provider, seconds: persisted.append((provider, seconds))
    result = scorer.score_batch([item])[0]
    assert called == ["openai", "codex"]
    assert result.model_version.startswith("codex-")
    provider, remaining = scorer.provider_status()
    assert provider == "codex"
    assert 7 <= remaining <= 8
    assert persisted == []


def test_openai_default_batch_size_is_capped_below_generic():
    assert Scorer(llm="openai").batch_size == scorer_module._OPENAI_BATCH_SIZE
    assert Scorer(llm="codex").batch_size == scorer_module._DEFAULT_BATCH_SIZE
    assert Scorer(llm="openai", batch_size=12).batch_size == 12
