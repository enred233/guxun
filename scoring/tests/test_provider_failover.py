import json
import subprocess
from datetime import datetime, timezone

from stocknews_scoring import RawNews, Scorer, llm_cli
from stocknews_scoring import scorer as scorer_module


def test_provider_cools_down_independently_and_returns_to_openai(monkeypatch):
    clock = [100.0]
    calls = []
    fail_kimi = True

    def run(provider, prompt, timeout):
        calls.append(provider)
        if provider == "openai" and fail_kimi:
            raise subprocess.CalledProcessError(1, provider, stderr="HTTP 429: 5-hour quota reached")
        if provider == "codex":
            return "You've hit your usage limit. Try again later."
        return json.dumps([{
            "id": "one", "title_zh": "英伟达上调营收指引", "signal": "利好", "sentiment": 0.65,
            "reason": "上调营收指引改善预期", "analysis": "公司上调营收指引。还需要跟踪收入能否兑现。",
            "claim": "", "status": "unverified", "evidence_quote": "", "evidence_source_type": "other", "confidence": 0,
            "is_rumor": False, "credibility": None, "event_type": "earnings", "instruments": [],
            "sentiment_strength": 0.65, "novelty": 0.8,
        }])

    monkeypatch.setattr(scorer_module, "monotonic", lambda: clock[0])
    monkeypatch.setattr(llm_cli, "run_llm", run)
    item = RawNews("one", "英伟达上调营收指引", "", "Reuters", datetime.now(timezone.utc))
    scorer = Scorer(cooldown_seconds=60)
    assert scorer.active_provider == "openai"
    assert scorer.score_batch([item])[0].model_version == "heuristic-v3"
    assert scorer.active_provider == "heuristic"
    clock[0] = 159
    scorer.score_batch([item])
    assert calls == ["openai", "codex"]
    clock[0] = 160
    fail_kimi = False
    assert scorer.active_provider == "openai"
    assert scorer.score_batch([item])[0].model_version == llm_cli.version_for("openai")
    assert calls == ["openai", "codex", "openai"]


def test_missing_backup_is_skipped_in_following_batches(monkeypatch):
    calls = []

    def run(provider, prompt, timeout):
        calls.append(provider)
        if provider == "openai":
            raise llm_cli.QuotaError("额度已用完")
        raise FileNotFoundError(provider)

    monkeypatch.setattr(llm_cli, "run_llm", run)
    scorer = Scorer(batch_size=1)
    now = datetime.now(timezone.utc)
    results = scorer.score_batch([RawNews(str(index), "市场动态", "", "Reuters", now) for index in range(4)])
    assert calls == ["openai", "codex"]
    assert len(results) == 4 and all(row.model_version == "heuristic-v3" for row in results)
    assert scorer.active_provider == "heuristic"


def test_status_reports_preferred_provider_timer_when_both_are_blocked(monkeypatch):
    clock = [100.0]

    def run(provider, prompt, timeout):
        if provider == "codex":
            clock[0] = 110
        raise llm_cli.QuotaError("429")

    monkeypatch.setattr(scorer_module, "monotonic", lambda: clock[0])
    monkeypatch.setattr(llm_cli, "run_llm", run)
    scorer = Scorer(cooldown_seconds=60)
    news = [RawNews("one", "市场动态", "", "Reuters", datetime.now(timezone.utc))]
    scorer.score_batch(news)
    assert scorer.provider_status() == ("heuristic", 50)
    clock[0] = 160
    scorer.score_batch(news)
    assert scorer.provider_status() == ("heuristic", 60)
    clock[0] = 170
    assert scorer.provider_status() == ("codex", 50)
