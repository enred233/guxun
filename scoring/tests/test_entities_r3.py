from __future__ import annotations

import json
from datetime import datetime, timezone

from stocknews_scoring import InstrumentLite, RawNews, Scorer, llm_cli
from stocknews_scoring.heuristic import EntityMatcher


def us(symbol: str, name: str = "") -> InstrumentLite:
    return InstrumentLite(f"{symbol}.US", symbol, "US", name_en=name)


def news(title: str, summary: str = "", hints: list[str] | None = None) -> RawNews:
    return RawNews(
        "audit", title, summary, "Yahoo Finance NVDA/AAPL", datetime.now(timezone.utc),
        instrument_hints=hints or [],
    )


def test_model_cannot_omit_secondary_direct_entities_or_downgrade_their_evidence(monkeypatch):
    def run(_provider, prompt, _timeout):
        payload = json.loads(prompt.rsplit("\n", 1)[-1])
        assert payload["news"][0]["instrument_candidates"]["mentioned"] == [
            "MU.US", "SNDK.US", "COHR.US", "INTC.US",
        ]
        assert payload["news"][0]["instrument_candidates"]["hints"] == []
        return json.dumps([{
            "id": "audit", "title_zh": "美光股价回落", "signal": "利空", "reason": "市场预期转弱",
            "analysis": "市场预期转弱。后续盈利仍存在不确定性。",
            "instruments": [{"instrument_id": "MU.US", "relevance": 0.01}],
            "is_rumor": False, "credibility": None, "sentiment": -0.4,
            "claim": "", "status": "unverified", "evidence_quote": "", "evidence_source_type": "other", "confidence": 0,
            "sentiment_strength": 0.4, "novelty": 1, "event_type": "other",
        }])

    monkeypatch.setattr(llm_cli, "run_llm", run)
    scorer = Scorer("codex")
    scorer.set_universe([us(symbol) for symbol in ("NVDA", "AAPL", "MU", "SNDK", "COHR", "INTC")])
    item = news("美光股价回落", "Sandisk、Coherent 和英特尔也走低", ["NVDA.US", "AAPL.US"])
    [result] = scorer.score_batch([item])
    assert result.model_version.startswith("codex-")
    assert [ref.instrument_id for ref in result.instruments] == ["MU.US", "SNDK.US", "COHR.US", "INTC.US"]
    assert result.instruments[0].relevance == 0.95


def test_catalog_scope_for_aliased_companies_and_subscription_channels():
    universe = [us(symbol) for symbol in ("NVDA", "AAPL", "RIVN", "CBRS", "UBER")]
    universe.append(InstrumentLite("00325.HK", "00325", "HK", name_zh="布鲁可", name_en="BLOKS"))
    item = news("Power Integrations (POWI) stock falls", "Lucid moved lower", ["NVDA.US"])
    assert EntityMatcher(universe).extract(item) == []
    matcher = EntityMatcher([*universe, us("POWI"), us("LCID")])
    assert [ref.instrument_id for ref in matcher.extract(item)] == ["POWI.US", "LCID.US"]
    assert matcher.extract(news("市场平稳", hints=["AAPL.US", "NVDA.US"])) == []
    mentions = matcher.extract(news("Bloks Group and Rivian", "优步及 Cerebras 公布消息"))
    assert [ref.instrument_id for ref in mentions] == ["00325.HK", "RIVN.US", "UBER.US", "CBRS.US"]


def test_generic_index_and_news_words_do_not_reference_listed_companies():
    matcher = EntityMatcher([
        us("DOW", "Dow Inc. Common Stock"), us("NDAQ", "Nasdaq Inc. Common Stock"),
        us("NWS", "News Corporation Class B Common Stock"),
        us("NWSA", "News Corporation Class A Common Stock"), us("NVDA"),
    ])
    item = news("Dow Dips, Nasdaq Skids as Nvidia Dives", "There was no company-specific news.")
    assert [ref.instrument_id for ref in matcher.extract(item)] == ["NVDA.US"]
    item = news("Dow Inc. and Nasdaq shares rise", "News Corporation results and $NWSA")
    assert {ref.instrument_id for ref in matcher.extract(item)} == {"DOW.US", "NDAQ.US", "NWS.US", "NWSA.US"}
