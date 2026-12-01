"""Themes and representative equity exposures, filtered by the caller's universe."""

from __future__ import annotations

import re
from dataclasses import dataclass
from unicodedata import normalize


@dataclass(frozen=True)
class SectorTheme:
    name: str
    chinese_keywords: tuple[str, ...]
    english_keywords: tuple[str, ...]
    a_shares: tuple[str, ...]
    southbound: tuple[str, ...]
    us: tuple[str, ...]

    @property
    def instrument_ids(self) -> tuple[str, ...]:
        return self.a_shares + self.southbound + self.us


# Representatives include producers and downstream companies. Their exposure
# differs by business and event. The configured universe controls eligibility.
THEMES = (
    SectorTheme(
        "黄金",
        ("黄金", "金价", "金價", "金矿", "金礦", "期金", "现货金", "現貨金"),
        ("gold", "bullion", "xauusd"),
        ("600547.SH", "601899.SH", "600489.SH"),
        ("02899.HK", "01787.HK", "02099.HK"),
        ("NEM.US", "AEM.US"),
    ),
    SectorTheme(
        "白银",
        ("白银", "白銀", "银价", "銀價", "银矿", "銀礦", "期银", "期銀"),
        ("silver", "xagusd"),
        ("000603.SZ", "002716.SZ"),
        ("02899.HK", "01208.HK"),  # Diversified miners with silver output.
        ("PAAS.US", "HL.US", "AG.US"),
    ),
    SectorTheme(
        "铜",
        (
            "铜价", "銅價", "期铜", "期銅", "沪铜", "倫銅", "伦铜", "铜矿", "銅礦",
            "阴极铜", "电解铜", "精炼铜", "铜期货", "铜库存", "现货铜", "铜精矿", "LME铜", "LME 铜",
        ),
        ("copper",),
        ("601899.SH", "600362.SH", "000630.SZ"),
        ("02899.HK", "01208.HK", "00358.HK"),
        ("FCX.US", "SCCO.US"),
    ),
    SectorTheme(
        "铝",
        ("铝价", "鋁價", "期铝", "沪铝", "伦铝", "铝土矿", "氧化铝", "电解铝", "铝期货", "铝库存", "原铝", "现货铝"),
        ("aluminum", "aluminium", "alumina", "bauxite"),
        ("601600.SH", "000807.SZ", "600219.SH"),
        ("02600.HK", "01378.HK"),
        ("AA.US", "CENX.US"),
    ),
    SectorTheme(
        "锂",
        ("锂", "鋰"),
        ("lithium", "spodumene"),
        ("002460.SZ", "002466.SZ"),
        ("01772.HK", "09696.HK"),
        ("ALB.US", "SQM.US"),
    ),
    SectorTheme(
        "原油",
        ("原油", "油价", "油價", "油田", "石油产量", "石油输出国", "欧佩克"),
        ("crude", "oil prices", "oil price", "oil futures", "oil production", "oil output", "oil demand", "oil supply", "wti", "brent crude", "opec"),
        ("600938.SH", "601857.SH", "600028.SH"),
        ("00883.HK", "00857.HK", "00386.HK"),
        ("XOM.US", "CVX.US", "COP.US"),
    ),
    SectorTheme(
        "天然气",
        ("天然气", "天然氣", "液化气", "亨利港", "气价", "氣價"),
        ("natural gas", "lng", "henry hub", "gas futures"),
        ("601857.SH", "600938.SH", "600803.SH"),
        ("00857.HK", "00883.HK", "00384.HK"),
        ("EQT.US", "LNG.US"),
    ),
    SectorTheme(
        "煤炭",
        ("煤炭", "煤价", "煤價", "煤矿", "煤礦", "动力煤", "焦煤", "期煤"),
        ("coal",),
        ("601088.SH", "600188.SH", "601225.SH"),
        ("01088.HK", "01171.HK", "01898.HK"),
        ("BTU.US", "CNR.US", "ARLP.US"),
    ),
    SectorTheme(
        "钢铁",
        ("钢铁", "鋼鐵", "钢价", "鋼價", "粗钢", "钢厂", "螺纹钢", "热轧卷板"),
        ("steel", "rebar", "hot rolled coil"),
        ("600019.SH", "000898.SZ", "000932.SZ"),
        ("00323.HK", "00347.HK"),
        ("NUE.US", "STLD.US", "CLF.US"),
    ),
    SectorTheme(
        "半导体/芯片",
        ("半导体", "半導體", "芯片", "晶片", "晶圆", "晶圓", "光刻机", "存储芯片"),
        ("semiconductor", "semiconductors", "chip", "chips", "chipmaker", "chipmakers", "wafer", "wafers", "lithography", "dram", "hbm"),
        ("688981.SH", "002371.SZ", "603986.SH"),
        ("00981.HK", "01347.HK"),
        ("NVDA.US", "TSM.US", "ASML.US", "AMD.US"),
    ),
    SectorTheme(
        "AI 算力",
        ("算力", "人工智能芯片", "智算", "数据中心", "資料中心", "液冷服务器"),
        ("ai infrastructure", "ai compute", "ai accelerator", "ai accelerators", "ai chip", "ai chips", "ai data center", "data center", "data centers", "datacenter", "datacenters", "gpu", "gpus"),
        ("603019.SH", "000977.SZ", "688256.SH"),
        ("00992.HK", "09988.HK", "00981.HK"),
        ("NVDA.US", "AMD.US", "AVGO.US", "SMCI.US"),
    ),
    SectorTheme(
        "消费电子",
        ("消费电子", "消費電子", "智能手机", "智慧型手機", "折叠屏", "可穿戴设备", "手机出货"),
        ("consumer electronics", "smartphone", "smartphones", "handset", "handsets", "iphone shipments", "wearable devices"),
        ("002475.SZ", "002241.SZ", "300433.SZ"),
        ("01810.HK", "02382.HK", "02018.HK"),
        ("AAPL.US", "SONY.US", "LOGI.US"),
    ),
    SectorTheme(
        "新能源车",
        ("新能源车", "新能源汽車", "新能源汽车", "电动车", "電動車", "电动汽车", "纯电动", "插电混动"),
        ("electric vehicle", "electric vehicles", "electric car", "electric cars", "ev", "evs", "plug in hybrid"),
        ("002594.SZ", "601127.SH", "600104.SH"),
        ("01211.HK", "09868.HK", "02015.HK"),
        ("TSLA.US", "RIVN.US", "GM.US"),
    ),
    SectorTheme(
        "光伏",
        ("光伏", "太阳能电池", "太陽能電池", "太阳能组件", "多晶硅", "单晶硅"),
        ("solar", "photovoltaic", "photovoltaics", "polysilicon"),
        ("601012.SH", "300274.SZ", "688599.SH"),
        ("00968.HK", "06865.HK", "03800.HK"),
        ("FSLR.US", "ENPH.US"),
    ),
    SectorTheme(
        "电池",
        ("电池", "電池", "储能", "儲能", "锂电", "鋰電"),
        ("battery", "batteries", "energy storage"),
        ("300750.SZ", "300014.SZ", "002074.SZ"),
        ("03750.HK", "03931.HK", "01211.HK"),
        ("TSLA.US", "FLNC.US"),
    ),
    SectorTheme(
        "医药/创新药",
        ("医药", "醫藥", "创新药", "創新藥", "新药", "新藥", "临床试验", "临床数据", "医保谈判", "药品集采"),
        ("pharma", "pharmaceutical", "pharmaceuticals", "biotech", "biotechnology", "new drug", "clinical trial", "clinical trials", "drug approval", "fda approval"),
        ("600276.SH", "688235.SH", "002422.SZ"),
        ("01801.HK", "06160.HK", "02269.HK"),
        ("LLY.US", "MRK.US", "ABBV.US"),
    ),
    SectorTheme(
        "白酒",
        ("白酒", "酱香酒", "濃香型", "浓香型", "飞天茅台", "飛天茅台"),
        ("baijiu", "chinese liquor", "chinese spirits"),
        ("600519.SH", "000858.SZ", "000568.SZ"),
        ("06979.HK", "00291.HK"),
        ("DEO.US", "BF.B.US"),  # International spirits counterparts.
    ),
    SectorTheme(
        "银行",
        ("银行", "銀行", "降准", "降準", "存款准备金率", "存款準備金率", "净息差", "淨息差"),
        ("bank", "banks", "banking", "reserve requirement ratio", "reserve ratio cut", "net interest margin"),
        ("600036.SH", "601398.SH", "601166.SH"),
        ("00005.HK", "03988.HK", "00939.HK"),
        ("JPM.US", "BAC.US", "WFC.US"),
    ),
    SectorTheme(
        "保险",
        ("保险", "保險", "险企", "險企", "保费", "保費", "偿付能力"),
        ("insurance", "insurer", "insurers", "reinsurance", "reinsurer", "reinsurers"),
        ("601318.SH", "601628.SH", "601601.SH"),
        ("02318.HK", "01299.HK", "02628.HK"),
        ("PGR.US", "CB.US", "AIG.US"),
    ),
    SectorTheme(
        "券商",
        ("券商", "证券公司", "證券公司", "证券经纪", "證券經紀", "融资融券"),
        ("stock brokerage", "stock broker", "brokerage", "brokerages", "broker dealer", "broker dealers", "securities firm", "securities firms"),
        ("600030.SH", "601688.SH", "300059.SZ"),
        ("06030.HK", "02611.HK", "03958.HK"),
        ("SCHW.US", "IBKR.US"),
    ),
    SectorTheme(
        "地产",
        ("房地产", "房地產", "地产业", "地產業", "楼市", "樓市", "房企", "住宅销售"),
        ("real estate", "property developer", "property developers", "home sales", "housing market", "homebuilder", "homebuilders"),
        ("001979.SZ", "600048.SH", "000002.SZ"),
        ("01109.HK", "00688.HK", "00960.HK"),
        ("DHI.US", "LEN.US", "PLD.US"),
    ),
    SectorTheme(
        "航空",
        ("航空公司", "民航", "航空业", "航空業", "机票", "機票", "航油", "航班", "航空客运"),
        ("airline", "airlines", "jet fuel", "air travel", "aviation"),
        ("601111.SH", "600115.SH", "600029.SH"),
        ("00753.HK", "00670.HK", "01055.HK"),
        ("DAL.US", "UAL.US", "AAL.US"),
    ),
    SectorTheme(
        "航运",
        ("航运", "航運", "海运", "海運", "集装箱运价", "集裝箱運價", "油轮", "油輪", "干散货"),
        ("ocean shipping", "marine shipping", "container shipping", "freight rates", "dry bulk", "crude tanker", "crude tankers", "shipping rates", "maritime"),
        ("601919.SH", "601872.SH"),
        ("01919.HK", "01138.HK", "00316.HK"),
        ("MATX.US", "GSL.US", "SBLK.US", "STNG.US"),
    ),
    SectorTheme(
        "军工",
        ("军工", "軍工", "国防采购", "國防採購", "国防预算", "國防預算", "军费", "軍費", "军舰", "战斗机"),
        ("defense spending", "defence spending", "military spending", "defense contract", "defense contracts", "defense industry", "defence industry", "military procurement", "fighter jet"),
        ("600893.SH", "600760.SH", "600150.SH"),
        ("02357.HK", "00317.HK"),
        ("LMT.US", "RTX.US", "NOC.US"),
    ),
    SectorTheme(
        "互联网平台",
        ("互联网平台", "互聯網平台", "平台经济", "平台經濟", "电商", "電商", "在线广告", "本地生活"),
        ("internet platform", "internet platforms", "e commerce", "ecommerce", "online marketplace", "online marketplaces", "digital advertising"),
        ("002315.SZ", "603000.SH"),
        ("00700.HK", "09988.HK", "03690.HK"),
        ("AMZN.US", "META.US", "GOOGL.US", "PDD.US"),
    ),
    SectorTheme(
        "游戏",
        ("游戏", "遊戲", "版号", "版號", "手游", "手遊", "电竞", "電競"),
        ("video game", "video games", "mobile game", "mobile games", "gaming", "game publisher", "game publishers", "esports"),
        ("002555.SZ", "002602.SZ", "300418.SZ"),
        ("00700.HK", "09999.HK", "02400.HK"),
        ("TTWO.US", "RBLX.US", "NTES.US"),
    ),
    SectorTheme(
        "美元/人民币汇率",
        (
            "汇率", "匯率", "人民币兑美元", "人民幣兌美元", "美元兑人民币", "美元兌人民幣",
            "美元指数", "美元指數", "美元走强", "美元走弱", "人民币升值", "人民币贬值", "人民币中间价",
        ),
        (
            "usd/cny", "usd/cnh", "exchange rate", "exchange rates", "dollar index", "stronger dollar", "weaker dollar",
            "dollar strengthens", "dollar weakens", "yuan strengthens", "yuan weakens", "forex",
        ),
        ("002475.SZ", "600690.SH", "600115.SH", "601111.SH"),
        ("00669.HK", "01919.HK", "00753.HK", "00670.HK"),
        ("AAPL.US", "NKE.US", "DAL.US", "UAL.US"),
    ),
    SectorTheme(
        "美联储利率",
        ("美联储", "美聯儲", "联储局", "聯儲局", "联邦基金利率", "聯邦基金利率", "美国利率", "美國利率"),
        ("federal reserve", "fomc", "fed rate", "fed rates", "fed cuts", "fed hikes", "fed holds", "fed interest rates", "federal funds rate"),
        ("300750.SZ", "600036.SH"),
        ("00700.HK", "00005.HK"),
        ("NVDA.US", "MSFT.US", "JPM.US", "BAC.US"),
    ),
)


def _compile_keywords(theme: SectorTheme) -> re.Pattern[str]:
    chinese = "|".join(map(re.escape, theme.chinese_keywords))
    english = "|".join(
        re.escape(term).replace(r"\ ", r"[\s-]+")
        for term in theme.english_keywords
    )
    return re.compile(rf"(?:{chinese})|(?<![a-z0-9_])(?:{english})(?![a-z0-9_])", re.IGNORECASE)


_THEME_PATTERNS = tuple((theme, _compile_keywords(theme)) for theme in THEMES)


def matching_themes(text: str) -> tuple[SectorTheme, ...]:
    """Return each matching theme once, in table order."""
    text = normalize("NFKC", text)
    return tuple(theme for theme, pattern in _THEME_PATTERNS if pattern.search(text))
