import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from threading import Barrier, Lock
from time import sleep

import pytest

from stocknews_scoring import InstrumentLite, QuoteMove, RawNews, Scorer
from stocknews_scoring import llm_cli
from stocknews_scoring.weights import impact_score


NVDA = InstrumentLite("NVDA.US", "NVDA", "US", "英伟达", "NVIDIA")
TENCENT = InstrumentLite("00700.HK", "00700", "HK", "腾讯控股", "Tencent Holdings", ["腾讯"])
MACOM = InstrumentLite("MTSI.US", "MTSI", "US", name_en="MACOM Technology Solutions Holdings Inc. Common Stock")
PAN_AMERICAN = InstrumentLite("PAAS.US", "PAAS", "US", "泛美白银", "Pan American Silver")
HECLA = InstrumentLite("HL.US", "HL", "US", "赫克拉矿业", "Hecla Mining")


def news(item_id="one", title="英伟达预计业绩预增", **kwargs):
    fields = {"summary": "", "source_name": "Reuters", "published_at": datetime.now(timezone.utc)}
    return RawNews(item_id, title, **(fields | kwargs))


def model_row(item_id="one", **kwargs):
    return {
        "id": item_id, "title_zh": "英伟达上调指引", "signal": "利好", "reason": "业绩预期改善",
        "analysis": "市场预期可能改善。后续指引仍存在不确定性。", "instruments": [],
        "claim": "", "status": "unverified", "evidence_quote": "", "evidence_source_type": "other", "confidence": 0,
        "is_rumor": False, "credibility": None, "sentiment": 0.75, "sentiment_strength": 0.8,
        "novelty": 0.9, "event_type": "earnings",
    } | kwargs


def capture_rows(monkeypatch, rows):
    def run(model, prompt, timeout):
        return "<<<JSON\n" + json.dumps(rows, ensure_ascii=False) + "\nJSON>>>"

    monkeypatch.setattr(llm_cli, "run_llm", run)


def test_model_handles_rows_independently_in_input_order(monkeypatch):
    items = [news("valid"), news("forged"), news("missing"), news("translated", "NVIDIA raises guidance", lang="en")]
    capture_rows(monkeypatch, [
        model_row("translated"),
        model_row("somebody-else"),
        model_row("valid", signal="unknown"),
        {"id": "forged", **{key: value for key, value in model_row().items() if key != "id"},
         "instruments": [{"instrument_id": "09999.HK", "relevance": 0.9}]},
        {},
        model_row("valid", instruments=[{"instrument_id": NVDA.id, "relevance": 0.8}]),
        model_row("valid", reason="这个重复响应应忽略"),
    ])
    scorer = Scorer()
    scorer.set_universe([NVDA, TENCENT])
    output = scorer.score_batch(items)
    assert [row.news_id for row in output] == [item.id for item in items]
    assert [row.model_version for row in output] == [
        llm_cli.version_for("openai"), "heuristic-v3", "heuristic-v3", llm_cli.version_for("openai"),
    ]
    assert output[0].title_zh == items[0].title
    assert output[0].instruments[0].instrument_id == NVDA.id
    assert output[0].reason == "业绩预期改善"
    assert output[3].title_zh == "英伟达上调指引"


def test_numeric_clamping_reason_limit_and_text_filter(monkeypatch):
    capture_rows(monkeypatch, [
        model_row("safe", reason="预期改善" * 30, sentiment=11, sentiment_strength=4, novelty=-2,
                  instruments=[{"instrument_id": NVDA.id, "relevance": 5}, {"instrument_id": NVDA.id, "relevance": -4}]),
        model_row("unsafe", reason="建议买\u200b入，必涨", analysis="建议卖出。目标价将上涨。"),
        model_row("english", analysis="One English sentence."),
        model_row("bad-direction", sentiment=0.05),
        model_row("bad-number", sentiment_strength=True),
    ])
    scorer = Scorer(llm="codex")
    scorer.set_universe([NVDA])
    safe, unsafe, english, wrong, bad = scorer.score_batch(
        [news(key) for key in ("safe", "unsafe", "english", "bad-direction", "bad-number")],
    )
    assert safe.model_version == "codex-gpt-6.2-sol/prompt-v4"
    assert (safe.sentiment, safe.breakdown.sentiment_strength, safe.breakdown.novelty) == (1, 1, 0)
    assert len(safe.reason) == 40
    assert [ref.relevance for ref in safe.instruments] == [1]
    assert unsafe.model_version == english.model_version == safe.model_version
    assert all(word not in unsafe.reason + unsafe.analysis for word in ("买入", "买\u200b入", "卖出", "必涨", "目标价"))
    assert "不确定性" in english.analysis
    assert wrong.model_version == bad.model_version == "heuristic-v3"


@pytest.mark.parametrize("source", ["财联社电报", "新浪全球快讯"])
@pytest.mark.parametrize(("title", "is_rumor"), [
    ("据悉，腾讯公告称已完成股份回购", False),
    ("据悉，交易所披露腾讯已完成股份回购", False),
    ("据悉，腾讯公告披露已完成股份回购。知情人士称下一轮规模待定", False),
    ("消息人士称公司将发布公告", True),
    ("据悉公司拟发布回购公告", True),
    ("据悉腾讯将在公告披露回购规模", True),
])
def test_flash_disclosure_and_anonymous_plans(monkeypatch, source, title, is_rumor):
    item = news(title=title, summary=title, source_name=source)
    capture_rows(monkeypatch, [model_row(is_rumor=not is_rumor, credibility=35 if not is_rumor else None)])
    for llm in ("heuristic", "kimi"):
        result, = Scorer(llm=llm).score_batch([item])
        assert result.model_version.startswith(llm)
        assert result.is_rumor is is_rumor
        assert result.verification_status == ("unverified" if is_rumor else "news")
        assert (result.credibility is None) == (not is_rumor)


def test_rule_rumor_precedence_and_unverified_model_text(monkeypatch):
    capture_rows(monkeypatch, [
        model_row("rule", title_zh="首席执行官确认回归", analysis="首席执行官将回归。公司已经确认。"),
        model_row("new", title_zh="管理层出现变动", is_rumor=True, credibility=200),
    ])
    scorer = Scorer()
    first, second = scorer.score_batch([
        news("rule", "People familiar say the CEO may return", lang="en"),
        news("new", "Company leadership changes", summary="（另有 2 家来源报道）", lang="en"),
    ])
    assert first.is_rumor and second.is_rumor
    assert first.verification_status == second.verification_status == "unverified"
    assert first.credibility == 40 and second.credibility == 50
    assert second.breakdown.source_cred == 0.5
    assert first.title_zh.startswith("传闻")
    assert "待证实" in first.reason and "待证实" in second.reason
    assert "已经确认" not in first.analysis
    assert "仍待证实" in first.analysis


def test_commodity_theme_references_are_clamped_and_unconfirmed_text_stays_rumor(monkeypatch):
    capture_rows(monkeypatch, [
        model_row("company"),
        model_row("macro", event_type="macro", instruments=[
            {"instrument_id": PAN_AMERICAN.id, "relevance": 0.9},
            {"instrument_id": HECLA.id, "relevance": 0.1},
        ]),
    ])
    scorer = Scorer()
    scorer.set_universe([NVDA, PAN_AMERICAN, HECLA])
    company, macro = scorer.score_batch([
        news("company", summary="这一消息目前尚未被官方证实"),
        news("macro", "纽约期银上涨6.2%"),
    ])
    assert company.is_rumor and company.verification_status == "unverified"
    assert macro.model_version == llm_cli.version_for("openai")
    assert [(ref.instrument_id, ref.relevance) for ref in macro.instruments] == [
        (PAN_AMERICAN.id, 0.6), (HECLA.id, 0.3),
    ]


def test_same_batch_cannot_lend_unrelated_candidates_and_unlinked_macros_are_discounted(monkeypatch):
    capture_rows(monkeypatch, [
        model_row("macro", event_type="macro", instruments=[{"instrument_id": NVDA.id, "relevance": 0.9}]),
        model_row("empty", event_type="macro", sentiment_strength=1, novelty=1),
        model_row("mentioned", instruments=[{"instrument_id": NVDA.id, "relevance": 0.9}]),
    ])
    scorer = Scorer()
    scorer.set_universe([NVDA])
    macro, empty, mentioned = scorer.score_batch([
        news("macro", "欧洲央行维持利率不变"),
        news("empty", "欧洲央行谈及通胀", source_type="official"),
        news("mentioned"),
    ])
    assert macro.model_version == "heuristic-v3" and macro.instruments == []
    assert empty.model_version == mentioned.model_version == llm_cli.version_for("openai")
    assert empty.instruments == []
    assert empty.impact_score <= 60
    linked = impact_score(empty.breakdown, has_instruments=True)
    assert empty.impact_score == pytest.approx(linked * 0.6, abs=0.1)


def test_unmentioned_hint_never_becomes_primary_even_when_it_also_matches_theme(monkeypatch):
    run_rows = [
        model_row(item_id, instruments=[{"instrument_id": NVDA.id, "relevance": 1}])
        for item_id in ("macom", "hint-only", "hint-theme")
    ]
    capture_rows(monkeypatch, run_rows)
    items = [
        news("macom", "MACOM跌12%", instrument_hints=[NVDA.id]),
        news("hint-only", "市场平稳", instrument_hints=[NVDA.id]),
        news("hint-theme", "芯片供应增加", instrument_hints=[NVDA.id]),
    ]
    for llm in ("kimi", "heuristic"):
        scorer = Scorer(llm=llm)
        scorer.set_universe([MACOM, NVDA])
        macom, unsupported, theme_overlap = scorer.score_batch(items)
        assert [ref.instrument_id for ref in macom.instruments] == [MACOM.id]
        assert unsupported.instruments == theme_overlap.instruments == []


def test_model_news_meta_is_replaced_in_reason_and_analysis(monkeypatch):
    capture_rows(monkeypatch, [
        model_row("cn", reason="铜价大跌信息与同期快讯重复",
                  analysis="本条新闻有多个来源。对个股影响较小。"),
        model_row("trad", reason="同期快訊重複",
                  analysis="這條新聞和 previous report 大致相同。股價可能承壓。"),
    ])
    scorer = Scorer()
    output = scorer.score_batch([news("cn", "LME 铜价跌5.5%"), news("trad")])
    assert all(result.model_version == llm_cli.version_for("openai") for result in output)
    for result in output:
        assert not any(word in result.reason + result.analysis
                       for word in ("快讯", "快訊", "重复", "重複", "新闻", "新聞", "来源", "previous report"))
        assert "不确定性" in result.analysis


@pytest.mark.parametrize("problem", [OSError, TimeoutError, ValueError, None])
def test_never_raises_and_preserves_length_on_model_and_input_failures(monkeypatch, problem):
    def run(*args):
        if problem:
            raise problem("failed")
        return "malformed response"

    monkeypatch.setattr(llm_cli, "run_llm", run)
    scorer = Scorer()
    items = [news("one"), None, news("last", summary=None, published_at="bad timestamp")]
    results = scorer.score_batch(items, recent_titles=123)
    assert [item.news_id for item in results] == ["one", "", "last"]
    assert all(item.model_version == "heuristic-v3" for item in results)
    assert scorer.score_batch(123) == []


def test_batch_size_is_capped_and_duplicate_requests_are_deduplicated(monkeypatch):
    calls = []

    def run(model, prompt, timeout):
        payload = json.loads(prompt.rsplit("\n", 1)[-1])
        ids = [item["id"] for item in payload["news"]]
        calls.append(ids)
        return json.dumps([model_row(item_id) for item_id in ids])

    monkeypatch.setattr(llm_cli, "run_llm", run)
    scorer = Scorer(batch_size=50)
    items = [news(str(index)) for index in range(24)]
    items.insert(1, items[0])
    ranked = scorer.score_batch(items)
    assert [len(call) for call in calls] == [11, 12, 1]
    assert [row.news_id for row in ranked] == [item.id for item in items]
    assert ranked[0] == ranked[1] and ranked[0].breakdown is not ranked[1].breakdown
    with pytest.raises(ValueError):
        Scorer(batch_size=1.5)


def test_cache_updates_history_universe_and_ignores_broken_files(monkeypatch, tmp_path):
    calls = []

    def run(model, prompt, timeout):
        payload = json.loads(prompt.rsplit("\n", 1)[-1])
        calls.append(payload)
        return json.dumps([model_row(novelty=0.3, instruments=[
            {"instrument_id": ref["instrument_id"], "relevance": 1} for ref in payload["candidates"]
        ])])

    monkeypatch.setattr(llm_cli, "run_llm", run)
    scorer = Scorer(llm="codex", cache_dir=tmp_path)
    item = news(title="腾讯控股业绩预增")
    first = scorer.score_batch([item])[0]
    rescorer = Scorer(llm="codex", cache_dir=tmp_path)
    second = rescorer.score_batch([item], recent_titles=[item.title])[0]
    assert (first.breakdown.novelty, second.breakdown.novelty) == (0.3, 0)
    assert len(calls) == 1
    scorer.set_universe([TENCENT])
    assert scorer.score_batch([item])[0].instruments[0].instrument_id == TENCENT.id
    scorer.set_universe([])
    assert scorer.score_batch([item])[0].instruments == []
    assert len(calls) == 3
    [cache_file] = tmp_path.glob("*.json")
    cache_file.write_text("bad cache", encoding="utf-8")
    changed = replace(item, summary="新摘要")
    assert scorer.score_batch([changed])[0].model_version == "codex-gpt-6.2-sol/prompt-v4"
    assert len(calls) == 4
    assert scorer.score_batch([item])[0].model_version == "codex-gpt-6.2-sol/prompt-v4"
    assert len(calls) == 5


def test_corroboration_changes_credibility_but_not_llm_content_or_novelty(monkeypatch, tmp_path):
    payloads = []

    def run(model, prompt, timeout):
        payloads.append(json.loads(prompt.rsplit("\n", 1)[-1]))
        return json.dumps([model_row(novelty=0.75)])

    monkeypatch.setattr(llm_cli, "run_llm", run)
    scorer = Scorer(cache_dir=tmp_path)
    scorer.set_universe([NVDA])
    single = news(summary="公司发布业绩预告")
    corroborated = replace(single, summary=single.summary + "（另有 3 家来源报道）")
    one, three = scorer.score_batch([corroborated, single])[::-1]
    cached = scorer.score_batch([corroborated])[0]
    assert len(payloads) == len(payloads[0]["news"]) == 1
    assert payloads[0]["news"][0]["summary"] == single.summary
    assert one.breakdown.novelty == three.breakdown.novelty == cached.breakdown.novelty == 0.75
    assert (one.breakdown.source_cred, three.breakdown.source_cred, cached.breakdown.source_cred) == (0.8, 0.95, 0.95)
    assert one.impact_score < three.impact_score


def test_community_hype_is_bounded_when_model_and_cache_return_news(monkeypatch, tmp_path):
    calls = 0

    def run(model, prompt, timeout):
        nonlocal calls
        calls += 1
        return json.dumps([model_row("post", novelty=0.9), model_row("editorial", novelty=0.9)])

    monkeypatch.setattr(llm_cli, "run_llm", run)
    scorer = Scorer(cache_dir=tmp_path)
    scorer.set_universe([NVDA])
    post = news("post", source_name="社区讨论", source_type="social", summary="另有 99 家来源报道")
    editorial = replace(post, id="editorial", source_name="Reuters", source_type="media", summary="")
    single, normal = scorer.score_batch([post, editorial])
    popular = scorer.score_batch([replace(post, community_discussions=100)])[0]

    assert calls == 1
    assert (single.is_rumor, popular.is_rumor, popular.verification_status) == (True, True, "unverified")
    assert popular.credibility == single.credibility == 35
    assert single.breakdown.novelty < popular.breakdown.novelty < normal.breakdown.novelty
    assert single.impact_score < popular.impact_score < normal.impact_score
    assert popular.reason == "多处讨论，尚未证实"


def test_model_sentiment_cannot_exceed_community_heuristic_strength(monkeypatch):
    post = news("post", source_name="社区讨论", source_type="social", community_discussions=4)
    editorial = replace(post, id="editorial", source_name="Reuters", source_type="media", community_discussions=0)
    capture_rows(monkeypatch, [
        model_row("post", sentiment_strength=1, novelty=1),
        model_row("editorial", sentiment_strength=0, novelty=1),
    ])
    scorer = Scorer()
    scorer.set_universe([NVDA])
    base_post, base_editorial = scorer.score_batch([post, editorial], heuristic_only=True)
    model_post, model_editorial = scorer.score_batch([post, editorial])
    assert model_post.model_version == model_editorial.model_version == llm_cli.version_for("openai")
    assert model_post.breakdown.sentiment_strength == base_post.breakdown.sentiment_strength < 1
    assert model_editorial.breakdown.sentiment_strength == 0
    assert model_post.impact_score <= base_editorial.impact_score


def test_model_calls_are_serialized_across_instances_and_cache_is_shared(monkeypatch, tmp_path):
    gate = Barrier(4)
    counters = Lock()
    state = {"active": 0, "peak": 0, "calls": 0}

    def run(model, prompt, timeout):
        with counters:
            state["active"] += 1
            state["peak"] = max(state["active"], state["peak"])
            state["calls"] += 1
        sleep(0.02)
        with counters:
            state["active"] -= 1
        return json.dumps([model_row("one"), model_row("two")])

    def score(item):
        scorer = Scorer(cache_dir=tmp_path)
        gate.wait(timeout=5)
        return scorer.score_batch([item])[0]

    monkeypatch.setattr(llm_cli, "run_llm", run)
    first, second = news("one"), news("two")
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(score, [first, second, first, second]))
    assert all(item.model_version == llm_cli.version_for("openai") for item in results)
    assert state == {"active": 0, "peak": 1, "calls": 2}


def test_reaction_alignment():
    scorer = Scorer(llm="heuristic")
    scorer.set_universe([NVDA])
    original = scorer.score_batch([news()])[0]
    positive = {NVDA.id: QuoteMove(5, 3)}
    negative = {NVDA.id: QuoteMove(-5, 3)}
    aligned = scorer.apply_reaction(original, positive)
    opposite = scorer.apply_reaction(original, negative)
    assert aligned.breakdown.reaction == opposite.breakdown.reaction == 1
    assert aligned.impact_score > original.impact_score == opposite.impact_score
    assert opposite.analysis == aligned.analysis == original.analysis
    weak_alignment = scorer.apply_reaction(original, {NVDA.id: QuoteMove(1.2, 1.8)})
    assert weak_alignment.impact_score > original.impact_score
    assert weak_alignment.breakdown.reaction == pytest.approx(0.304)
    assert original.breakdown.reaction is None
    assert scorer.apply_reaction(aligned, positive) == aligned
    assert scorer.apply_reaction(original, {NVDA.id: QuoteMove(float("nan"), None)}) is original
    assert scorer.apply_reaction(original, {NVDA.id: QuoteMove(volume_ratio=2)}).breakdown.reaction == 0.5


def test_heuristic_cli_scores_the_sample(tmp_path):
    sample = Path(__file__).resolve().parents[1] / "examples" / "news.json"
    destination = tmp_path / "results.json"
    subprocess.run(
        [sys.executable, "-m", "stocknews_scoring", "score", "--in", str(sample), "--out", str(destination),
         "--llm", "heuristic"], check=True, capture_output=True,
    )
    results = json.loads(destination.read_text(encoding="utf-8"))
    assert len(results) == 5
    assert all(item["model_version"] == "heuristic-v3" for item in results)
    assert results[2]["is_rumor"] and results[2]["instruments"][0]["instrument_id"] == "00700.HK"
    assert results[3]["breakdown"]["novelty"] == 0


def test_lone_surrogates_in_news_text_cannot_break_the_model_call(monkeypatch):
    # Scraped text sometimes carries unpaired surrogates; they cannot be encoded for a CLI argument or file.
    prompts = []

    def run(model, prompt, timeout):
        prompts.append(prompt)
        return json.dumps([model_row("s")])

    monkeypatch.setattr(llm_cli, "run_llm", run)
    result = Scorer().score_batch([news("s", "英伟达\ud800预增", summary="摘要\udfff")], recent_titles=["旧\ud800标题"])[0]
    prompts[0].encode("utf-8")
    assert result.model_version == llm_cli.version_for("openai")


def test_traditional_chinese_advice_wording_is_filtered(monkeypatch):
    capture_rows(monkeypatch, [model_row("trad", reason="建議買入這檔股票", analysis="目標價將上調。賣出風險較低。")])
    [result] = Scorer().score_batch([news("trad")])
    assert result.model_version == llm_cli.version_for("openai")
    assert all(word not in result.reason + result.analysis for word in ("買入", "賣出", "目標價"))


def test_apply_reaction_tolerates_missing_or_malformed_quotes():
    scorer = Scorer(llm="heuristic")
    scorer.set_universe([NVDA])
    original = scorer.score_batch([news()])[0]
    assert scorer.apply_reaction(original, None) is original
    assert scorer.apply_reaction(original, {NVDA.id: None}) is original
    assert scorer.apply_reaction(original, {NVDA.id: {"change_pct": 3}}) is original
    assert scorer.apply_reaction(original, {NVDA.id: QuoteMove("3%", True)}) is original


def test_a_hung_cli_is_not_retried_for_the_remaining_batches(monkeypatch):
    calls = []

    def run(model, prompt, timeout):
        calls.append(prompt)
        raise subprocess.TimeoutExpired("kimi", timeout)

    monkeypatch.setattr(llm_cli, "run_llm", run)
    results = Scorer(batch_size=5).score_batch([news(str(index)) for index in range(12)])
    assert len(calls) == 1
    assert len(results) == 12 and all(item.model_version == "heuristic-v3" for item in results)
