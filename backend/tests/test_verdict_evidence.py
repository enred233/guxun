from dataclasses import replace

import pytest

from app.collectors import parse_stock_notices
from app.db import Database
from app.timeutil import isoformat, utc_now
from claim_cases import LOSS, article, decision, detail, ingest, use_scorer


@pytest.fixture(params=[False, True], ids=["default-off", "enabled"])
def verdict_client(request, monkeypatch):
    if request.param:
        monkeypatch.setenv("RUMOR_VERDICT_ALERTS", "1")
    else:
        monkeypatch.delenv("RUMOR_VERDICT_ALERTS", raising=False)
    monkeypatch.setattr("app.main.load_seed", lambda db: 0)
    return request.getfixturevalue("client"), request.param


def alert_reasons(client, since, threshold):
    response = client.get("/v1/news/alerts", params={"since": since, "min_impact": threshold, "watchlist_only": False})
    assert response.status_code == 200
    return [(r["id"], r["alert_reason"]) for r in response.json()["items"]]


def notice(company, code, category, title):
    item, = parse_stock_notices([{"名称": company, "公告类型": category, "公告标题": title}], code)
    return replace(item, id="report", published_at=article("report", title, 1).published_at)


@pytest.mark.parametrize(("status", "predicate"), [("confirmed", "正式确认"), ("denied", "明确否认")])
def test_verdict_alert_switch_preserves_card_and_impact_alert(verdict_client, monkeypatch, status, predicate):
    client, enabled = verdict_client
    quote = "CATL" + predicate + "全年业绩预亏。"
    claim = "宁德全年业绩预亏"
    use_scorer(client, monkeypatch, {"post": decision(claim), "report": decision(claim, status, quote, "official", 96)})
    ingest(client, article("post", "传闻：" + claim, 8, "social"))
    since = isoformat(utc_now())
    ingest(client, article("report", "（更新）宁德时代发布年度业绩预告", 1, summary=quote, author="宁德时代",
                           instrument_hints=["300750.SZ"]))
    report = detail(client, "report")
    assert report["rumor_status"] == status
    assert [(r["id"], r["rumor_status"]) for r in client.get("/v1/news").json()["items"]] == [("report", status)]
    assert 80 <= report["impact_score"] < 99
    for threshold in (99, 80):
        expected = [("report", "rumor_" + status)] if enabled else ([("report", "new")] if threshold == 80 else [])
        assert alert_reasons(client, since, threshold) == expected
    if not enabled:
        assert client.app.state.news.get_news("report")["rumor_alert_at"] is None
        # A disabled reader must also suppress events left by an enabled writer.
        with client.app.state.db.connect() as conn:
            conn.execute("UPDATE news SET rumor_alert_at=? WHERE id='report'", (isoformat(utc_now()).rstrip("Z"),))
        assert alert_reasons(client, since, 99) == []
        assert alert_reasons(client, since, 80) == [("report", "new")]


@pytest.mark.parametrize("case", ["quoted-confirmation", "quoted-denial", "notice-category", "request-to-verify",
                                  "quote-before-reply", "quoted-reply-heading", "nested-quoted-reply",
                                  "reporter-attribution", "stock-news",
                                  "media-with-official-type", "conflicting-author", "unknown-filer"])
def test_untrusted_verdict_keeps_original_and_no_alert(verdict_client, monkeypatch, case):
    client, _ = verdict_client
    claim = "贵州茅台全年业绩预亏" if case == "notice-category" else LOSS
    status = "denied" if case == "quoted-denial" else "confirmed"
    issuer = claim.removesuffix("全年业绩预亏")
    quote = issuer + ("明确否认" if status == "denied" else "正式确认") + "全年业绩预亏。"
    report = article("report", issuer + "关于收到问询函的公告", 1,
                     summary="交易所来函摘录如下。" + quote + ("请核实上述说法，公司尚未答复。" if status == "denied"
                                                  else "请公司核实上述媒体报道是否属实并说明依据。"))
    if case == "notice-category":
        report = notice(issuer, "600519.SH", "问询函", "有关业绩报道。" + quote)
    elif case == "request-to-verify":
        report = replace(report, title=issuer + "发布公告", summary="来函摘录如下。" + quote + "请核实。")
    elif case == "quote-before-reply":
        report = replace(report, title=issuer + "关于问询函的回复公告",
                         summary="来函摘录如下。" + quote + "公司回复如下。上述报道与事实不符。")
    elif case == "quoted-reply-heading":
        report = replace(report, summary="来函摘录如下。公司回复如下。" + quote + "请核实上述报道，公司尚未答复。")
    elif case == "nested-quoted-reply":
        report = replace(report, title=issuer + "关于问询函的回复公告",
                         summary="来函摘录如下。公司回复如下。" + quote + "请核实上述媒体报道。公司回复如下。报道有误。")
    elif case == "reporter-attribution":
        report = replace(report, title=issuer + "发布公告", summary="以下为记者转述。" + quote)
    elif case == "stock-news":
        report = replace(report, title=quote, summary=quote, source_name="东方财富个股新闻", source_type="media")
    elif case == "media-with-official-type":
        report = replace(report, title=quote, summary=quote, source_name="东方财富个股新闻")
    elif case == "conflicting-author":
        report = replace(report, title=quote, summary="", author="平安银行", instrument_hints=["00700.HK"])
    elif case == "unknown-filer":
        report = replace(report, title="关于客户经营事项的公告", summary=quote)
    use_scorer(client, monkeypatch, {"post": decision(claim), "report": decision(claim, status, quote, "official", 96)})
    since = isoformat(utc_now())
    ingest(client, article("post", "传闻：" + claim, 8, "social"))
    ingest(client, report)
    assert detail(client, "post")["rumor_status"] == "unverified"
    assert detail(client, "report")["rumor_status"] == "unverified"
    for threshold in (99, 80):
        assert all(reason in {"new", "score_up"} for _, reason in alert_reasons(client, since, threshold))


@pytest.mark.parametrize("with_reprint", [False, True])
@pytest.mark.parametrize("author", ["平安银行", ""])
def test_identical_reprint_cannot_supply_filing_issuer(verdict_client, monkeypatch, with_reprint, author):
    client, _ = verdict_client
    claim = "贵州茅台获得五年期贷款"
    quote = "贵州茅台确认获得五年期贷款。"
    title = "关于客户贷款事项的公告。" + quote
    report = notice(author, "000001.SZ", "公司公告", title)
    reprint = replace(article("reprint", title, 2, "media", "记者转述该行公告。", instrument_hints=["600519.SH"]),
                      source_name="东方财富个股新闻")
    use_scorer(client, monkeypatch, {"post": decision(claim), "report": decision(claim, "confirmed", quote, "official", 96)})
    since = isoformat(utc_now())
    ingest(client, article("post", "传闻：" + claim, 8, "social"))
    assert client.app.state.news.add_many([report, reprint] if with_reprint else [report]) == (1, int(with_reprint))
    assert client.app.state.ingestion.score_pending() == 1
    assert detail(client, "post")["rumor_status"] == "unverified"
    assert detail(client, "report")["rumor_status"] == "unverified"
    assert alert_reasons(client, since, 99) == []


@pytest.mark.parametrize("source", ["交易所公告", "巨潮资讯", "CNINFO", "HKEX", "公司 IR"])
def test_issuer_reply_in_official_filing_can_resolve(verdict_client, monkeypatch, source):
    client, enabled = verdict_client
    quote = "腾讯明确否认全年业绩预亏。"
    use_scorer(client, monkeypatch, {"post": decision(LOSS), "report": decision(LOSS, "denied", quote, "official", 96)})
    since = isoformat(utc_now())
    ingest(client, article("post", "传闻：" + LOSS, 8, "social"))
    report = article("report", "关于交易所问询函的回复公告", 1, author="腾讯控股", instrument_hints=["00700.HK"],
                     summary="交易所问询：请核实全年业绩预亏的报道。公司回复如下。" + quote)
    ingest(client, replace(report, source_name=source))
    assert detail(client, "report")["rumor_status"] == "denied"
    assert alert_reasons(client, since, 99) == ([("report", "rumor_denied")] if enabled else [])


def test_reprint_cannot_hide_valid_first_person_filing(verdict_client, monkeypatch):
    client, enabled = verdict_client
    quote = "本公司正式确认获得五年期贷款。"
    claim = "平安银行获得五年期贷款"
    report = notice("平安银行", "000001.SZ", "公司公告", "关于贷款事项的公告。" + quote)
    reprint = article("reprint", report.title, 2, "media", "记者转述平安银行公告。", instrument_hints=["600519.SH"])
    use_scorer(client, monkeypatch, {"post": decision(claim), "report": decision(claim, "confirmed", quote, "official", 96)})
    since = isoformat(utc_now())
    ingest(client, article("post", "传闻：" + claim, 8, "social"))
    assert client.app.state.news.add_many([report, reprint]) == (1, 1)
    assert client.app.state.ingestion.score_pending() == 1
    assert detail(client, "report")["rumor_status"] == "confirmed"
    assert alert_reasons(client, since, 99) == ([("report", "rumor_confirmed")] if enabled else [])


@pytest.mark.parametrize("headline", ["关于客户贷款事项的公告。", ""])
def test_upgrade_rechecks_merged_legacy_issuer(verdict_client, db, monkeypatch, headline):
    client, _ = verdict_client
    claim = "贵州茅台获得五年期贷款"
    quote = "贵州茅台确认获得五年期贷款。"
    report = notice("贵州茅台", "600519.SH", "公司公告", headline + quote)
    use_scorer(client, monkeypatch, {"post": decision(claim), "report": decision(claim, "confirmed", quote, "official", 96)})
    since = isoformat(utc_now())
    ingest(client, article("post", "传闻：" + claim, 8, "social"))
    ingest(client, report)
    assert detail(client, "report")["rumor_status"] == "confirmed"
    with db.connect() as conn:
        # Reconstruct a previously resolved cluster. Its primary had no recorded
        # author or original code, only the union of codes from its members.
        conn.execute("""UPDATE news SET author=NULL, instrument_hints_json='["000001.SZ","600519.SH"]'
                        WHERE id='report'""")
        if "filing_issuer_ids_json" in {r["name"] for r in conn.execute("PRAGMA table_info(news)")}:
            conn.execute("ALTER TABLE news DROP COLUMN filing_issuer_ids_json")
    for _ in range(2):
        Database(db.path)
        client.app.state.ingestion.score_pending()
        assert detail(client, "report")["rumor_status"] == "unverified"
        assert alert_reasons(client, since, 99) == []


def test_filing_author_can_identify_first_person_statement(verdict_client, monkeypatch):
    client, enabled = verdict_client
    claim = "贵州茅台获得五年期贷款"
    quote = "本公司正式确认获得五年期贷款。"
    use_scorer(client, monkeypatch, {"post": decision(claim), "report": decision(claim, "confirmed", quote, "official", 96)})
    since = isoformat(utc_now())
    ingest(client, article("post", "传闻：" + claim, 8, "social"))
    ingest(client, article("report", "关于公司贷款事项的公告", 1, summary=quote, author="贵州茅台"))
    assert detail(client, "report")["rumor_status"] == "confirmed"
    assert alert_reasons(client, since, 99) == ([("report", "rumor_confirmed")] if enabled else [])
