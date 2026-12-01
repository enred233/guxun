import json
from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock

from stocknews_scoring import RawNews, Scorer, llm_cli
from stocknews_scoring import scorer as scorer_module

from app.news_store import NewsStore
from app.pipeline import IngestionService
from app.timeutil import utc_now
from conftest import settings_for


def test_impact_ranking_demotes_untranslated_english_and_uses_chinese_title(client, db):
    store = NewsStore(db)
    english = RawNews("english", "FBI director answers questions at hearing", "", "Reuters", utc_now(), lang="en")
    mislabeled = RawNews("mislabeled", "U.S. chipmakers announce expansion", "", "Reuters", utc_now())
    chinese = RawNews("chinese", "腾讯公布季度财报", "", "新华社", utc_now() - timedelta(hours=1))
    store.add_many([english, mislabeled, chinese])
    for result in Scorer(llm="heuristic").score_batch([english, mislabeled, chinese]):
        if result.news_id == "english":
            result = replace(result, title_zh=f"传闻：{result.title_zh}", is_rumor=True)
        store.save_score(replace(result, impact_score=1 if result.news_id == "chinese" else 99))

    impact = client.get("/v1/news").json()["items"]
    assert impact[0]["id"] == "chinese"
    assert impact[0]["title"] == chinese.title
    assert impact[0]["scored_at"]
    assert store.translation_count() == 2
    timed = client.get("/v1/news", params={"sort": "time"}).json()["items"]
    assert timed[-1]["id"] == chinese.id
    for item, title in ((english, "传闻：英文新闻，中文标题待翻译"), (mislabeled, "英文新闻，中文标题待翻译")):
        detail = client.get(f"/v1/news/{item.id}").json()
        assert detail["title"] == title
        assert detail["title_original"] == item.title
        assert detail["impact_score"] == 99


def test_recovered_scorer_translates_backlog_before_new_scoring(db, tmp_path, monkeypatch):
    settings = replace(settings_for(tmp_path), scorer="kimi", scorer_cooldown_minutes=1)
    quotes = Mock()
    quotes.get_quotes.return_value = []
    service = IngestionService(db, quotes, settings)
    # A quota backlog may outlast the separate 48-hour old-version rescore window.
    english = RawNews("earnings", "NVIDIA raises guidance", "New earnings report", "Reuters",
                      utc_now() - timedelta(days=3), lang="en")
    service.news.add_many([english])
    clock = [100.0]
    calls = []

    def run(provider, prompt, timeout, **options):
        calls.append((provider, options))
        if clock[0] < 160:
            raise llm_cli.QuotaError("429")
        if options:
            assert timeout == 45
            assert options == {"reasoning_effort": "low"}
            payload = json.loads(prompt.rsplit("\n", 1)[-1])
            assert len(payload) == 1
            assert payload[0]["id"] == english.id
            assert payload[0]["title"] == english.title
            assert set(payload[0]) == {"id", "title", "reason"}
            return json.dumps([{
                "id": english.id, "title_zh": "英伟达上调指引", "reason": "指引变动可能影响营收预期。等待实际数据。",
            }])
        if english.id in prompt.rsplit("\n", 1)[-1]:
            return json.dumps([{
                "id": english.id, "title_zh": "英伟达上调指引", "signal": "利好", "sentiment": 0.65,
                "reason": "指引变动可能影响营收预期", "analysis": "公司上调指引。等待实际数据。",
                "is_rumor": False, "credibility": None, "event_type": "earnings", "instruments": [],
                "claim": "", "status": "unverified", "evidence_quote": "", "evidence_source_type": "other", "confidence": 0,
                "sentiment_strength": 0.65, "novelty": 0.8,
            }])
        return "[]"

    monkeypatch.setattr(scorer_module, "monotonic", lambda: clock[0])
    monkeypatch.setattr(llm_cli, "run_llm", run)
    assert service.score_pending() == 1
    before = service.news.get_news(english.id)
    assert service.scorer_status() == ("heuristic", 60)
    assert service.translate_pending() == 0
    assert service.news.rescore_count(include_llm_pending=True) == 1
    assert service.rescore_stale() == 0
    assert calls == [("kimi", {}), ("codex", {})]

    service.news.add_many([RawNews("fresh", "宁德时代发布年报", "", "新华社", utc_now())])
    clock[0] = 160
    service.process_scores()
    assert calls[2:] == [("kimi", {"reasoning_effort": "low"}), ("kimi", {}), ("kimi", {})]
    assert service.scorer_status() == ("kimi", 0)
    assert service.news.translation_count() == 0
    after = service.news.get_news(english.id)
    assert after["title_zh"] == "英伟达上调指引"
    assert after["reason"] == "指引变动可能影响营收预期"
    assert before["model_version"] == "heuristic-v3"
    assert after["model_version"] == llm_cli.MODEL_VERSIONS["kimi"]
    assert after["scored_at"] > before["scored_at"]
    assert service.news.rescore_count(include_llm_pending=True) == 0


def test_translation_retry_moves_behind_unattempted_and_survives_rescoring(db):
    store = NewsStore(db)
    english = RawNews("one", "NVIDIA raises guidance", "", "Reuters", utc_now(), lang="en")
    other = RawNews("two", "Ford rolls out driver assistance update", "", "Reuters", utc_now(), lang="en")
    store.add_many([english, other])
    first_score, second_score = Scorer(llm="heuristic").score_batch([english, other])
    store.save_score(replace(first_score, impact_score=95))
    store.save_score(replace(second_score, impact_score=25))

    first_batch = store.pending_translations(limit=1)
    assert [row["id"] for row in first_batch] == [english.id]
    assert store.apply_translations(first_batch, {english.id: ("传闻：NVIDIA raises guidance", "影响营收预期")}) == 0
    assert [row["id"] for row in store.pending_translations(limit=1)] == [other.id]
    assert store.apply_translations(first_batch, {english.id: ("英伟达上调指引", "影响营收预期")}) == 1
    assert store.save_score(first_score)
    assert store.get_news(english.id)["title_zh"] == "英伟达上调指引"
    assert store.translation_count() == 1


def test_translation_preserves_community_rumor_reason(db):
    store = NewsStore(db)
    title = "Nvidia will launch a new AI chip"
    first = RawNews("post", title, "", "讨论一", utc_now(), source_type="social", lang="en")
    other = replace(first, id="echo", source_name="讨论二", published_at=first.published_at + timedelta(seconds=1))
    store.add_many([first, other])
    raw, = store.unscored()
    result, = Scorer(llm="heuristic").score_batch([raw])
    assert result.reason == "多处讨论，尚未证实"
    assert store.save_score(result, source_item=raw)

    assert store.apply_translations(store.pending_translations(), {first.id: ("英伟达将推出新款芯片", "新产品带动市场情绪")}) == 1
    translated = store.get_news(first.id)
    assert translated["title_zh"] == "传闻：英伟达将推出新款芯片"
    assert translated["reason"] == "多处讨论，尚未证实"
