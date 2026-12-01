import json
import subprocess
from datetime import timedelta

from stocknews_scoring import RawNews, Scorer, llm_cli

from app.timeutil import isoformat, utc_now


LOSS = "腾讯全年业绩预亏"
DEAL = "腾讯收购星云科技"
NOTICE = "腾讯公告确认全年业绩预亏"


def article(key, title, hours, kind="official", summary="", **extra):
    source = {"official": "公司公告", "social": "讨论区", "media": "Reuters"}[kind]
    return RawNews(key, title, summary, source, utc_now() - timedelta(hours=hours),
                   source_type=kind, source_url="https://example.org/" + key, **extra)


def decision(claim="", status="unverified", quote="", source="other", confidence=0):
    return dict(claim=claim, status=status, evidence_quote=quote, evidence_source_type=source, confidence=confidence)


def use_scorer(client, monkeypatch, answers, mode="kimi"):
    seen = {}
    def run(provider, prompt, timeout):
        if mode == "timeout":
            raise subprocess.TimeoutExpired(provider, timeout)
        assert mode in ("kimi", "codex")
        result = []
        for item in json.loads(prompt.rsplit("\n", 1)[-1])["news"]:
            seen[item["id"]] = item
            fields = answers[item["id"]]
            unresolved = fields.get("status") == "unverified" and bool(fields.get("claim"))
            result.append(dict(id=item["id"], title_zh=item["title"], reason="盈利预期可能调整",
                               analysis="盈利预期可能调整。实际影响仍待观察。", instruments=[],
                               signal="利空", sentiment=-0.6, sentiment_strength=0.6, novelty=1,
                               is_rumor=unresolved, credibility=30 if unresolved else None,
                               event_type="earnings") | fields)
        return json.dumps(result, ensure_ascii=False)
    monkeypatch.setattr(llm_cli, "run_llm", run)
    client.app.state.ingestion._scorer = Scorer(llm="kimi" if mode == "timeout" else mode)
    client.app.state.ingestion._universe_loaded = False
    return seen


def ingest(client, *items):
    client.app.state.news.add_many(items)
    return client.app.state.ingestion.score_pending()


def detail(client, key):
    response = client.get("/v1/news/" + key)
    assert response.status_code == 200
    return response.json()


def alerts(client, since):
    items = client.get("/v1/news/alerts", params={"since": since, "min_impact": 99, "watchlist_only": False}).json()["items"]
    return [(row["id"], row["alert_reason"]) for row in items if row["alert_reason"].startswith("rumor_")]
