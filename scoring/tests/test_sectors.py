import re

import pytest

from stocknews_scoring.sectors import THEMES, matching_themes


@pytest.mark.parametrize(("name", "chinese_text", "english_text"), [
    ("黄金", "现货金升破关键价位", "Gold hits a new high"),
    ("白银", "纽约期银跌6.2%", "COMEX silver falls 6.2%"),
    ("铜", "LME 铜价跌 5.5%", "LME copper falls 5.5%"),
    ("铝", "电解铝库存累积", "Aluminium inventories build"),
    ("锂", "碳酸锂现货连续上涨", "Lithium supply tightens"),
    ("原油", "国际油价冲高回落", "WTI crude reverses early gains"),
    ("天然气", "美国天然气涨5%", "U.S. natural gas jumps 5%"),
    ("煤炭", "动力煤库存回落", "Coal inventories decline"),
    ("钢铁", "螺纹钢供给收缩", "Steel output declines"),
    ("半导体/芯片", "晶圆厂提高稼动率", "Semiconductor demand picks up"),
    ("AI 算力", "智算中心新增服务器订单", "AI-infrastructure orders accelerate"),
    ("消费电子", "消费电子零部件需求复苏", "Smartphone shipments pick up"),
    ("新能源车", "电动汽车销量同比增长", "Electric vehicles gain share"),
    ("光伏", "光伏组件价格继续探底", "Photovoltaic installations increase"),
    ("电池", "动力电池装车量增长", "Battery installations rise"),
    ("医药/创新药", "创新药纳入医保谈判", "FDA approval lifts pharma shares"),
    ("白酒", "白酒渠道库存下降", "Baijiu makers report lower inventories"),
    ("银行", "央行宣布全面降准", "Banks see pressure on net interest margin"),
    ("保险", "险企保费收入增长", "Insurers see premiums rise"),
    ("券商", "券商融资融券余额上升", "Broker-dealer trading activity picks up"),
    ("地产", "核心城市楼市成交回暖", "Homebuilders see orders recover"),
    ("航空", "国内航班数量增加", "Airline traffic rises"),
    ("航运", "集装箱运价反弹", "Container shipping prices rise"),
    ("军工", "新一轮国防采购计划出炉", "Defense spending increases"),
    ("互联网平台", "互联网平台加快出海", "Digital advertising sales rise"),
    ("游戏", "新一批游戏版号获批", "Mobile game sales pick up"),
    ("美元/人民币汇率", "美元兑人民币走低", "USD/CNH moves lower"),
    ("美联储利率", "美联储维持利率不变", "Fed rate decision leaves policy unchanged"),
])
def test_theme_matches_both_languages(name, chinese_text, english_text):
    for passage in (chinese_text, english_text):
        assert name in {theme.name for theme in matching_themes(passage)}


def test_representatives_cover_each_market():
    assert len({theme.name for theme in THEMES}) == len(THEMES)
    for theme in THEMES:
        assert len(set(theme.instrument_ids)) == len(theme.instrument_ids)
        for ids, pattern in (
            (theme.a_shares, r"\d{6}\.(?:SH|SZ)"),
            (theme.southbound, r"\d{5}\.HK"),
            (theme.us, r"[A-Z]+(?:\.[A-Z]+)?\.US"),
        ):
            assert 2 <= len(ids) <= 4
            assert all(re.fullmatch(pattern, instrument_id) for instrument_id in ids)


def test_theme_matching_uses_english_boundaries_and_normalizes_text():
    assert matching_themes("Goldman added Chipotle shares and ordered silverware") == ()
    assert matching_themes("新品发布延期，北区订单改期") == ()
    matched = matching_themes("纽约期银与白银期货回落，ＬＭＥ 铜随后走低、欧洲ＧＰＵ需求增长")
    assert tuple(theme.name for theme in matched) == ("白银", "铜", "AI 算力")
