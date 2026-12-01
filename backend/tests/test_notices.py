from __future__ import annotations

import pandas as pd

from app.collectors import parse_notice_payload, parse_stock_notices


def test_individual_notice_parse_is_official_and_tagged() -> None:
    frame = pd.DataFrame([{
        "代码": "600519",
        "名称": "贵州茅台",
        "公告标题": "贵州茅台2026年第三季度报告",
        "公告类型": "财务报告",
        "公告日期": "2026-11-24",
        "网址": "https://data.eastmoney.com/notices/detail/600519/test.html",
    }])

    items = parse_stock_notices(frame, "600519.SH")

    assert len(items) == 1
    item = items[0]
    assert item.source_type == "official"
    assert item.source_name == "东方财富公告"
    assert item.title == "贵州茅台2026年第三季度报告"
    assert item.summary == "贵州茅台；财务报告；贵州茅台2026年第三季度报告"
    assert item.instrument_hints == ["600519.SH"]
    assert item.published_at.isoformat() == "2026-11-23T16:00:00+00:00"
    assert item.source_url.endswith("test.html")


def test_notice_api_payload_and_empty_result() -> None:
    assert parse_notice_payload({"data": {"list": []}}, "600519", "600519.SH") == []
    payload = {
        "data": {"list": [{
            "art_code": "AN20261124",
            "notice_date": "2026-11-24 00:00:00",
            "title": "贵州茅台:贵州茅台利润分配公告",
            "codes": [{"stock_code": "600519", "short_name": "贵州茅台"}],
            "columns": [{"column_name": "重大事项"}],
        }]},
    }
    items = parse_notice_payload(payload, "600519", "600519.SH")
    assert len(items) == 1
    assert items[0].source_type == "official"
    assert items[0].source_url == "https://data.eastmoney.com/notices/detail/600519/AN20261124.html"
    assert items[0].summary.startswith("贵州茅台；重大事项")
