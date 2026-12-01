from __future__ import annotations

import json
import logging
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, DecimalException, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from stocknews_scoring import InstrumentLite
from stocknews_scoring.claims import normalize_claim
from stocknews_scoring.entity_aliases import HEADLINE_ALIASES
from stocknews_scoring.heuristic import EntityMatcher
from stocknews_scoring.models import UNVERIFIED_RSS_TYPES
from stocknews_scoring.scorer import is_current_model_version

from .flash_titles import cluster_body, scoring_summary
from .migration_rows import valid_news_rows
from .timeutil import isoformat, parse_datetime, utc_now

_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?\s*(?:%|％|亿美元|亿港元|亿人民币|亿元|万元|美元|港元|人民币|元|亿|万|点)?", re.IGNORECASE)
_LATIN = re.compile(r"[a-z][a-z0-9.-]{2,}", re.IGNORECASE)
_COMPANY = re.compile(r"[\u3400-\u9fffA-Za-z0-9·]{2,24}(?:公司|集团|银行|控股|股份|证券|科技|汽车|能源)")
_TOPICS = (
    "贵州茅台", "宁德时代", "平安银行", "腾讯控股", "腾讯", "阿里巴巴", "阿里", "美团", "小米集团", "小米",
    "英伟达", "苹果", "特斯拉", "微软", "谷歌", "亚马逊", "京东", "百度", "拼多多", "蔚来",
    "纽约期银", "现货白银", "白银", "期银", "纽约期金", "现货黄金", "黄金", "期金", "铜价", "伦铜", "沪铜", "铜",
    "天然气", "原油期货", "布伦特原油", "WTI原油", "原油", "美元指数", "美元", "人民币", "港元",
    "上证指数", "深证成指", "创业板指", "恒生指数", "恒生科技", "纳斯达克", "道琼斯", "标普500",
    "美联储", "欧洲央行", "中国人民银行", "央行", "财政部", "证监会", "港交所", "上交所", "深交所",
    "美国", "纽约", "伦敦", "欧洲", "中国", "香港", "日本", "LME", "COMEX", "NYMEX",
)
_STOP_WORDS = {
    "about", "after", "announces", "announcement", "amid", "been", "before", "could", "from", "have", "into",
    "market", "markets", "news", "over", "report", "reports", "says", "shares", "stock", "stocks", "that", "their",
    "this", "through", "today", "under", "updates", "with", "would", "最低", "以来", "上涨", "下跌", "涨幅", "跌幅",
}
_SOURCE_RANK = {
    "财联社电报": 92,
    "东方财富": 88,
    "东方财富全球快讯": 88,
    "东方财富个股新闻": 86,
    "东方财富公告": 100,
    "新浪全球快讯": 82,
    "Google News": 72,
}
_SOURCE_PREFIX = re.compile(
    r"^(?:(?:财联社|財聯社)\s*\d{1,2}月\d{1,2}日电[\s,，:：]*|"
    r"新浪(?:财经|全球快讯)?[\s:：]+|东方财富(?:全球快讯)?[\s:：]+)", re.I,
)
_QUOTE = re.compile(
    r"报价|收涨|收跌|下跌|下挫|涨幅|跌幅|失守|[涨跌][至超逾]|报[至于]|上涨|走[高低]|现报|"
    r"[涨跌]\s*\d|\b(?:surges?|tumbles?|sinks?|slides?|jumps?|falls?|drops?|climbs?|"
    r"rall(?:y|ies)|slips?|dips?|gains?|rises?|prices? at|(?:stock|shares) (?:is |are )?(?:up|down))\b",
    re.I,
)
_EQUITY_QUOTE_LABEL = re.compile(r"股价|股價|股票|盘中|盘前|\b(?:stocks?|shares?)\b|\d+(?:\.\d+)?\s*%", re.I)
_QUOTE_LEDE_END = re.compile(r"\s+(?:as|amid|after|even as|since|because)\s+|;|；|。", re.I)
_QUOTE_WEEKDAY = re.compile(r"\bon (monday|tuesday|wednesday|thursday|friday)\b|\b(yesterday)\b|昨日|昨天", re.I)
_CLOSE = re.compile(r"收盘|收涨|收跌|收高|收低|\b(?:close[ds]?|closing|finish(?:es|ed)?)\b", re.I)
_EUROPE_INDEX = re.compile(
    r"欧洲(?:三大|主要)?(?:股指|股市)|欧元区\s*stoxx|(?<![a-z0-9])(?:european stocks|dax|stoxx)(?![a-z0-9])", re.I,
)
_CHINA_NIGHT_CLOSE = re.compile(r"(?:夜盘期货|期货夜盘)收盘|沪铜.*夜盘收[涨跌]", re.I)
_METALS = re.compile(r"沪铜|国际铜|沪铝|沪镍|沪镁|沪锡|沪锌|沪铅|不锈钢|氧化铝")
_CONTRACT_MONTH = re.compile(
    r"\b(?:ng|gc|si|hg|cl|bz)[fghjkmnquvxz]\d{1,4}\b|(?:\d{4}年)?\d{1,2}月(?:交割|合约)", re.I,
)

# The exchanges and physical spot markets have distinct quote series.
_CONTRACTS = tuple((key, re.compile(pattern, re.I), zone, start) for key, pattern, zone, start in (
    ("lme-copper", r"(?:伦敦金属交易所|\blme\b).*铜|伦铜|倫銅|\blme\s+copper\b", "Europe/London", None),
    ("lme-tin", r"(?:伦敦金属交易所|\blme\b).*锡|伦锡|\blme\s+tin\b", "Europe/London", None),
    ("shfe-copper", r"沪铜|国际铜|\bshfe\s+copper\b", "Asia/Shanghai", 21),
    ("shfe-aluminum", r"沪铝|\bshfe\s+alu(?:minum|minium)\b", "Asia/Shanghai", 21),
    ("shfe-tin", r"(?:锡连续主力|沪锡)|\bshfe\s+tin\b", "Asia/Shanghai", 21),
    ("shfe-silver", r"白银连续主力|沪银|\bshfe\s+silver\b", "Asia/Shanghai", 21),
    ("comex-silver", r"纽约期银|纽约白银(?:期货|价格)|\b(?:comex silver|silver futures)\b", "America/New_York", 18),
    ("comex-gold", r"纽约期金|纽约黄金期货|\b(?:comex gold|gold futures)\b", "America/New_York", 18),
    ("spot-silver", r"现货白银|\b(?:spot silver|xagusd)\b", "America/New_York", None),
    ("spot-gold", r"现货黄金|现货金|\b(?:spot gold|xauusd)\b", "America/New_York", None),
    ("nymex-natural-gas", r"美国天然气|亨利港天然气|天然气期货|\b(?:u\.?s\.? natural gas|natural gas futures|henry hub)\b", "America/New_York", 18),
    ("wti-oil", r"\bwti\b|纽约原油|\bnymex crude\b", "America/New_York", 18),
    ("brent-oil", r"布伦特原油|\bbrent(?: crude)?\b", "Europe/London", None),
    ("nasdaq-100", r"纳斯达克\s*100|\bnasdaq[\s-]*100\b", "America/New_York", None),
    ("nasdaq-composite", r"纳斯达克(?:综合)?指数|\bnasdaq composite\b", "America/New_York", None),
    ("sp-500", r"标普\s*500|\bs\s*&\s*p\s*500\b", "America/New_York", None),
    ("dow", r"道琼斯|道指|\bdow(?=\s+(?:jones|dips?|drops?|climbs?|falls?|gains?|rises?)\b)", "America/New_York", None),
    ("philadelphia-semiconductor", r"费城半导体指数|\b(?:philadelphia|phlx) semiconductor index\b", "America/New_York", None),
    ("hang-seng-tech", r"恒生科技指数|\bhang seng tech\b", "Asia/Hong_Kong", None),
    ("hang-seng", r"恒生指数|恒指|\bhang seng index\b", "Asia/Hong_Kong", None),
    ("shanghai-composite", r"上证(?:综合)?指数|上证综指|沪指|\bshanghai composite\b", "Asia/Shanghai", None),
    ("csi-300", r"沪深\s*300|\bcsi[\s-]*300\b", "Asia/Shanghai", None),
))
_NON_QUOTE = tuple((kind, re.compile(pattern, re.I)) for kind, pattern in (
    ("regulatory", r"监管|立案|裁决|起诉|列入实体清单|出口管制|最低门槛|借贷规则|"
     r"\b(?:sues?|lawsuit|investigation|export controls?|entity list|blacklists?|regulation|tariffs?)\b"),
    ("m&a", r"并购|合并|收购|私有化|\b(?:merger|acquisition|takeover|acquires?|agrees to buy)\b"),
    ("earnings", r"财报|业绩预告|利润率指引|净利润|盈利指引|发布业绩|\b(?:earnings|raises? guidance|cuts? guidance|profit forecast)\b"),
    ("capex", r"拟投建|扩产|建厂|资本开支|\b(?:capex|capital expenditur(?:e|es)|new factory|builds? a plant)\b"),
    ("equity-financing", r"增发|配股|\b(?:filing|registers?|registered)\b.{0,45}\b(?:resale|stock offering|share issuance)\b"),
    ("product", r"发布新产品|启动测试|开始测试|\b(?:begins? testing|launches? a product|starts? testing|"
     r"(?:new|major|upgraded) self[- ]driving (?:software|upgrade)|enters? the self[- ]driving race)\b"),
    ("sales", r"\b(?:registrations|shipments|deliveries) (?:jump|rise|fall|drop|decline|grow)\w*\b"),
    ("fund-flows", r"(?:杠杆|槓桿)(?:基金|产品|產品)|\b(?:leveraged|leveraged short) (?:funds?|etfs?)\b"),
    ("outlook", r"盈利[预預][测測]|拖累利润|拖累利潤|\bprofit estimates?\b"),
    ("distribution", r"分红|派息|利润分配|\b(?:dividend|cash distribution)\b"),
    ("management", r"首席执行官|高管|董事长|\b(?:ceo|chief executive|chairman)\b"),
))
_SPOT = re.compile(r"现货|\bspot\b", re.I)
_FUTURE = re.compile(r"期货|\bfutures?\b", re.I)
CLUSTER_WINDOW = timedelta(hours=26)
_COMMUNITY_REPEAT_WINDOW = timedelta(hours=2)
_COMMUNITY_PREFIX = re.compile(r"^(?:(?:传闻|傳聞|网传|網傳|据传|據傳|rumou?r)\s*[:：]\s*)+", re.I)
_DENIAL = re.compile(
    r"否认|否認|辟谣|闢謠|不实传闻|不實傳聞|\b(?:den(?:y|ies|ied)|refut(?:es?|ed)|debunk(?:s|ed)?|false rumor)\b",
    re.I,
)
_NEGATED_CLAIM = re.compile(
    r"不会|不會|没有|沒有|并未|並未|尚未|取消|\b(?:not|never|no longer|won['’]t|doesn['’]t|cancel(?:s|led|ed)?)\b",
    re.I,
)
_HYPOTHETICAL = re.compile(r"假如|如果|会不会|會不會|是否|能否|或将|或將|可能|有望|\b(?:what if|could|might|may)\b", re.I)
_JENSEN_HUANG = re.compile(r"黄仁勋|黃仁勳|\bjensen\s+huang\b", re.I)
_JENSEN_ROLE_RETURN = re.compile(
    r"复职|復職|(?:重新|再次)(?:出任|[担擔]任)\s*(?:英[伟偉][达達]\s*)?(?:CEO|首席[执執]行[官長])|"
    r"(?:重回|重返|回[归歸])\s*英[伟偉][达達]|"
    r"\b(?:reinstat(?:es|ed|ement)|reappoint(?:s|ed))\b.{0,40}\b(?:ceo|chief executive|nvidia)\b|"
    r"\b(?:returns?|returned|returning|back)\b.{0,30}\b(?:as ceo|as chief executive|to nvidia|to his role)\b",
    re.I,
)
_CLAIM_WEEKDAY = re.compile(
    r"(?:[周週]|星期|[礼禮]拜)([一二三四五六日天])|"
    r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.I,
)
_WEEKDAYS = dict(zip(("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"), "一二三四五六日"))
_WEEKDAYS["天"] = "日"
_AMOUNT = re.compile(
    r"(?<![A-Za-z0-9.,])(?P<symbol>US\$|HK\$|CNY?¥|[$¥€£])?\s*"
    r"(?P<value>[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*"
    r"(?P<scale>[万萬][亿億]|[亿億万萬]|\b(?:trillion|billion|million|thousand)\b)?\s*"
    r"(?P<unit>美元|美金|港元|港[币幣]|人民[币幣]|元|[欧歐]元|英[镑鎊]|%|"
    r"[个個]百分[点點]|股(?![票价價东東])|\b(?:usd|hkd|rmb|cny|eur|gbp|dollars?|shares?)\b)?",
    re.I,
)
_AMOUNT_SCALES = {
    "万亿": 10**12, "亿": 10**8, "万": 10**4,
    "trillion": 10**12, "billion": 10**9, "million": 10**6, "thousand": 10**3,
}
_AMOUNT_UNITS = {
    **dict.fromkeys(("us$", "$", "美元", "美金", "dollar", "dollars", "usd"), "USD"),
    **dict.fromkeys(("hk$", "港元", "港币", "港幣", "hkd"), "HKD"),
    **dict.fromkeys(("cn¥", "cny¥", "¥", "人民币", "人民幣", "元", "rmb", "cny"), "CNY"),
    **dict.fromkeys(("€", "欧元", "歐元", "eur"), "EUR"),
    **dict.fromkeys(("£", "英镑", "英鎊", "gbp"), "GBP"),
    **dict.fromkeys(("个百分点", "個百分點", "个百分點", "個百分点"), "percentage points"),
    **dict.fromkeys(("股", "share", "shares"), "shares"),
    "%": "%",
}
_TRADITIONAL_SCALE = str.maketrans({"萬": "万", "億": "亿"})
_QUOTE_UP = re.compile(r"上涨|涨幅|涨超|走高|收涨|\b(?:up|gains?|rises?|surges?|jumps?|climbs?)\b", re.I)
_QUOTE_DOWN = re.compile(r"下跌|跌幅|跌超|走低|收跌|\b(?:down|falls?|drops?|slips?|tumbles?|sinks?)\b", re.I)
_JOINT_VENTURE = re.compile(r"(?:合[资資]|[参參]股)公司")
_LIQUIDATION = re.compile(r"解散|清算")
_VENTURE_NAME = re.compile(r"(?:合[资資]|[参參]股)公司[（(“\s]*([\u3400-\u9fff]{2,28}有限公司)")
_VENTURE_NAME_BEFORE = re.compile(r"([\u3400-\u9fff]{2,28}有限公司)\s*[（(]\s*(?:合[资資]|[参參]股)公司")
_ANOTHER_VENTURE = re.compile(r"另(?:一|1)[家間间]|另一(?:个|個)")
_YOUYI_VENTURE = re.compile(r"(?:北京)?友[谊誼]使者")
_PAYOUT = re.compile(r"分得|分配|可[获獲]得")
_OWNERSHIP = re.compile(r"持有|持股")
_OWNERSHIP_SHARE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*%\s*(?=的?(?:股[权權份]|参股公司|持股比例))")
_VENTURE_WINDOW = timedelta(hours=48)
_ACQUISITION_WINDOW = timedelta(hours=24)
_ACQUISITION = re.compile(
    r"收[购購]|并[购購]|\b(?:to buy|acquir(?:e|es|ed|ing)|buys|bought|takeover of|acquisition of)\b", re.I,
)
_ACQUISITION_CLAUSE = re.compile(r"\s+(?:after|as|amid)\s+|;|；|。|\.\s+", re.I)
_DEAL_REACTION = re.compile(r"\s+(?:after|as|amid)\s+", re.I)
_BUYER_REFERENCE = re.compile(r"^(?:it|the (?:[a-z-]+ ){0,3}(?:drugmaker|company|firm|group))\s", re.I)
_UNCONFIRMED_DEAL = re.compile(
    r"酝酿|傳聞|传闻|洽谈|考虑|\b(?:weighs?|consider(?:s|ing)|in talks|rumou?rs?)\b", re.I,
)
_DEAL_TERMINATED = re.compile(r"终止|終止|撤回|流产|流產|\b(?:abandons?|terminat(?:es|ed)|withdraws?)\b", re.I)
_PARTIAL_STAKE = re.compile(
    r"少数股[权權]|\bminority stake\b|\b(\d{1,2}(?:\.\d+)?)\s*%\s+stake\b|"
    r"收[购購]\s*(?:其)?(\d{1,2}(?:\.\d+)?)\s*%", re.I,
)


def _strip_source(title: str) -> str:
    return _SOURCE_PREFIX.sub("", unicodedata.normalize("NFKC", title).strip())


def normalize_title(title: str) -> str:
    normalized = _strip_source(title).lower()
    return "".join(char for char in normalized if char.isalnum())


def _bigrams(value: str) -> set[str]:
    if len(value) < 2:
        return {value} if value else set()
    return {value[index:index + 2] for index in range(len(value) - 1)}


def bigram_jaccard(left: str, right: str) -> float:
    left_set, right_set = _bigrams(normalize_title(left)), _bigrams(normalize_title(right))
    if not left_set or not right_set:
        return 0.0
    return len(left_set & right_set) / len(left_set | right_set)


def _claim_details(title: str) -> dict[str, set[str | Decimal]]:
    details: dict[str, set[str | Decimal]] = defaultdict(set)
    for match in _CLAIM_WEEKDAY.finditer(title):
        day = (match[1] or match[2]).casefold()
        details["weekday"].add(_WEEKDAYS.get(day, day))
    for match in _AMOUNT.finditer(title):
        unit = match["unit"] or match["symbol"]
        scale = (match["scale"] or "").casefold().translate(_TRADITIONAL_SCALE)
        if not unit and not scale:
            continue
        kind = _AMOUNT_UNITS.get(unit.casefold()) if unit else "count"
        if kind is None:
            continue
        try:
            amount = Decimal(match["value"].replace(",", "")) * _AMOUNT_SCALES.get(scale, 1)
        except DecimalException:
            continue
        details[kind].add(amount)
    return details


def _conflicting_claim(left: str, right: str) -> bool:
    left_details, right_details = _claim_details(left), _claim_details(right)
    return any(left_details[kind].isdisjoint(right_details[kind]) for kind in left_details.keys() & right_details.keys())


def key_numbers(title: str) -> set[str]:
    normalized = unicodedata.normalize("NFKC", title)
    result = set()
    for match in _NUMBER.finditer(normalized):
        token = match.group(0).replace(" ", "")
        number = re.match(r"-?\d+(?:\.\d+)?", token)
        if not number:
            continue
        suffix = token[number.end():].lower()
        if not suffix:
            following = normalized[match.end():]
            has_price_context = bool(re.search(r"价格|价|报价|报至|报于|跌至|涨至|\bprice\b|\bto\b", normalized, re.IGNORECASE))
            if not has_price_context or following.startswith(("年", "月", "日", "时", "分")):
                continue
            suffix = "price"
        try:
            value = format(Decimal(number.group(0)).normalize(), "f")
        except InvalidOperation:
            continue
        result.add(value + suffix)
    return result


def event_keywords(title: str) -> set[str]:
    normalized = unicodedata.normalize("NFKC", title).lower()
    keywords = {topic.lower() for topic in _TOPICS if topic.lower() in normalized}
    keywords.update(match.group(0) for match in _COMPANY.finditer(normalized))
    keywords.update(
        match.group(0).lower() for match in _LATIN.finditer(normalized)
        if match.group(0).lower() not in _STOP_WORDS
    )
    aliases = {
        "伦铜": "铜", "铜价": "铜", "沪铜": "铜", "期银": "白银", "纽约期银": "白银", "现货白银": "白银",
        "期金": "黄金", "纽约期金": "黄金", "现货黄金": "黄金", "布伦特原油": "原油", "wti原油": "原油",
        "腾讯控股": "腾讯", "阿里巴巴": "阿里", "小米集团": "小米",
    }
    for alias, canonical in aliases.items():
        if alias in keywords:
            keywords.add(canonical)
    return keywords


def _trading_day(published_at: datetime, zone: str, evening_start: int | None = None) -> date:
    local = published_at.astimezone(ZoneInfo(zone))
    day = local.date()
    if evening_start is not None:
        if local.hour >= evening_start:
            day += timedelta(days=1)
        if day.weekday() >= 5:
            day += timedelta(days=7 - day.weekday())
    return day


def _subject_zone(subject: str) -> str:
    suffix = subject.rsplit(".", 1)[-1]
    return {
        "SH": "Asia/Shanghai", "SZ": "Asia/Shanghai", "BJ": "Asia/Shanghai",
        "HK": "Asia/Hong_Kong", "US": "America/New_York",
    }.get(suffix, "UTC")


def _equity_quote_day(title: str, day: date) -> date:
    lede = _QUOTE_LEDE_END.split(title, maxsplit=1)[0]
    weekday = _QUOTE_WEEKDAY.search(lede)
    if not weekday:
        return day
    if weekday[1]:
        name = weekday[1].casefold()
        target = ("monday", "tuesday", "wednesday", "thursday", "friday").index(name)
        return day - timedelta(days=(day.weekday() - target) % 7)
    yesterday = day - timedelta(days=1)
    return yesterday - timedelta(days=max(0, yesterday.weekday() - 4))


def _named_event(title: str) -> tuple[str, str] | None:
    """Specific cross-language events whose rewrites have little lexical overlap."""
    if re.search(r"消费者信心|\bconsumer confidence\b", title, re.I) and re.search(
        r"美国|密歇根|\bu\.?s\.?\b|\bamerican\b|\bdemocrats?\b|conference board|michigan", title, re.I,
    ):
        subject = "michigan-us" if re.search(r"密歇根|michigan", title, re.I) else "conference-board-us"
        return subject, "consumer-confidence"
    if re.search(r"Pimco|品浩", title, re.I) and re.search(r"债券|\bbonds?\b", title, re.I) and re.search(
        r"AI|人工智能", title, re.I,
    ):
        return "pimco-us", "ai-disruption-bond-demand"
    if re.search(r"特朗普|\btrump\b", title, re.I) and re.search(r"伊朗|\biran\b", title, re.I) and re.search(
        r"尚未[^，。;；]{0,40}(?:决定|决策)|未[^，。;；]{0,40}最终决定|"
        r"\b(?:no (?:final )?decision|not (?:yet )?decided)\b", title, re.I,
    ):
        return "us-iran", "decision-pending"
    return None


def _management_event(title: str) -> str | None:
    if re.search(r"全员会议|全体员工大会|\ball[- ]hands\b|\btown hall\b", title, re.I):
        return "all-hands"
    if re.search(r"多元化|\bdiversif\w*", title, re.I) and re.search(
        r"(?:ai|人工智能)\s*芯片|\bai\s+chips?\b", title, re.I,
    ) and re.search(r"客户|\bcustomers?\b", title, re.I):
        return "customer-ai-chip-diversification"
    return None


def _contract(title: str) -> tuple[int, str, str, int | None] | None:
    matches = []
    for contract, pattern, zone, evening_start in _CONTRACTS:
        match = pattern.search(title)
        if match:
            matches.append((match.start(), contract, zone, evening_start))
    if not matches:
        return None
    position, name, zone, evening_start = min(matches)
    month = _CONTRACT_MONTH.search(title)
    if month:
        name += f":{month.group().casefold()}"
    if name == "nymex-natural-gas" and _SPOT.search(title):
        return position, "spot-us-natural-gas", zone, None
    if name in {"nasdaq-100", "nasdaq-composite", "sp-500", "dow"} and _FUTURE.search(title):
        name += ":futures"
        evening_start = 18
    return position, name, zone, evening_start


_EventKey = tuple[str, str, date]
_EXACT_GROUPS = frozenset({
    "quote", "europe-index-close", "china-night-close", "consumer-confidence",
    "ai-disruption-bond-demand", "decision-pending", "all-hands", "customer-ai-chip-diversification",
})
_LATEST_GROUPS = frozenset({"quote", "europe-index-close", "china-night-close"})


@dataclass(frozen=True)
class _BusinessEvent:
    kind: str
    parties: tuple[str, ...]
    amounts: frozenset[tuple[str, Decimal]]
    venture_name: str | None = None
    ownership_shares: frozenset[Decimal] = frozenset()
    deal_stage: str = ""
    partial_stake: bool = False

    @property
    def window(self) -> timedelta:
        return _VENTURE_WINDOW if self.kind == "liquidation" else _ACQUISITION_WINDOW

    def compatible(self, other: _BusinessEvent) -> bool:
        if (self.kind, self.parties, self.deal_stage, self.partial_stake) != (
            other.kind, other.parties, other.deal_stage, other.partial_stake
        ):
            return False
        if self.amounts and other.amounts and not self.amounts & other.amounts:
            return False
        if self.venture_name and other.venture_name and self.venture_name != other.venture_name:
            return False
        if self.kind == "m&a" and self.ownership_shares and other.ownership_shares:
            return self.ownership_shares == other.ownership_shares
        return not (len(self.ownership_shares) >= 2 and len(other.ownership_shares) >= 2
                    and not self.ownership_shares & other.ownership_shares)

    def matches(self, other: _BusinessEvent) -> bool:
        if not self.compatible(other):
            return False
        if self.kind == "m&a":
            return True
        same_venture = bool(self.venture_name and self.venture_name == other.venture_name)
        return bool(self.amounts & other.amounts) or len(self.ownership_shares & other.ownership_shares) >= 2 or (
            same_venture and bool(self.ownership_shares & other.ownership_shares)
        )

    def as_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind, "parties": list(self.parties), "deal_stage": self.deal_stage,
            "partial_stake": self.partial_stake, "venture_name": self.venture_name,
            "amounts": [[currency, str(value)] for currency, value in sorted(self.amounts)],
            "ownership_shares": [str(value) for value in sorted(self.ownership_shares)],
        }

    @classmethod
    def from_json(cls, record: dict[str, Any]) -> _BusinessEvent:
        return cls(
            kind=record["kind"], parties=tuple(record["parties"]), venture_name=record["venture_name"],
            deal_stage=record["deal_stage"], partial_stake=record["partial_stake"],
            amounts=frozenset((currency, Decimal(value)) for currency, value in record["amounts"]),
            ownership_shares=frozenset(map(Decimal, record["ownership_shares"])),
        )


def _money(text: str, *, default_cny: bool = False) -> frozenset[tuple[str, Decimal]]:
    return frozenset(
        ("CNY" if currency == "count" else currency, amount)
        for currency, amounts in _claim_details(text).items()
        if currency in {"CNY", "USD", "HKD", "EUR", "GBP"} or (default_cny and currency == "count")
        for amount in amounts
    )


class EventMatcher:
    def __init__(self, instruments: list[InstrumentLite] | None = None):
        # The headline alias list also identifies event subjects that the user's catalog omits.
        catalog = {instrument.id: instrument for instrument in instruments or []}
        for instrument_id in HEADLINE_ALIASES.keys() - catalog.keys():
            symbol, suffix = instrument_id.rsplit(".", 1)
            market = suffix if suffix in {"US", "HK"} else "A"
            catalog[instrument_id] = InstrumentLite(instrument_id, symbol, market)
        self._entities = EntityMatcher(list(catalog.values()))
        self._keys: dict[tuple[str, datetime, str], _EventKey] = {}
        self._business_events: dict[tuple[str, str], _BusinessEvent | None] = {}

    @classmethod
    def from_connection(cls, conn: Any) -> EventMatcher:
        instruments = [
            InstrumentLite(row["id"], row["symbol"], row["market"], row["name_zh"], row["name_en"],
                           json.loads(row["aliases_json"] or "[]"))
            for row in conn.execute(
                "SELECT * FROM instruments WHERE market != 'HK' OR hk_stock_connect = 1"
            )
        ]
        return cls(instruments)

    def _liquidation(self, headline: str, summary: str) -> _BusinessEvent | None:
        parties = self._entities.mentioned_ids(headline)
        if len(parties) == 1:
            for clause in re.split(r"[，,。；;]", summary):
                ownership = _OWNERSHIP.search(clause)
                if ownership and _OWNERSHIP_SHARE.search(clause):
                    parties.update(self._entities.mentioned_ids(clause[:ownership.start()]))
        if len(parties) != 2:
            return None
        text = f"{headline}。{summary}"
        amounts = frozenset(
            amount for match in _PAYOUT.finditer(text)
            for amount in _money(re.split(r"[，,。；;]", text[match.end():match.end() + 24], maxsplit=1)[0],
                                 default_cny=True)
        )
        shares = {Decimal(share) for share in _OWNERSHIP_SHARE.findall(text)}
        if re.search(r"三七[分开開]", text):
            shares.update((Decimal(30), Decimal(70)))
        if not amounts and not shares:
            return None
        name = _VENTURE_NAME.search(text) or _VENTURE_NAME_BEFORE.search(text)
        venture_name = name[1] if name else None
        if _YOUYI_VENTURE.search(venture_name or text):
            venture_name = "北京友谊使者"
        return _BusinessEvent("liquidation", tuple(sorted(parties)), amounts, venture_name, frozenset(shares))

    def _deal_parties(
        self, text: str, *, reacted: str | None = None, referred_buyer: str | None = None,
    ) -> _BusinessEvent | None:
        verb = _ACQUISITION.search(text)
        if verb is None:
            return None
        buyer_text = text[:verb.start()]
        buyer = self._entities.mentioned_ids(buyer_text)
        if not buyer and referred_buyer and _BUYER_REFERENCE.match(buyer_text):
            buyer = {referred_buyer}
        target = self._entities.mentioned_ids(text[verb.end():])
        if not target and reacted and re.match(r"\s+it\b", text[verb.end():], re.I):
            target = {reacted}
        if len(buyer) != 1 or len(target) != 1 or buyer == target or (reacted and target != {reacted}):
            return None
        if _DENIAL.search(text) or _NEGATED_CLAIM.search(text) or _DEAL_TERMINATED.search(text):
            stage = "terminated"
        elif _HYPOTHETICAL.search(text) or _UNCONFIRMED_DEAL.search(text):
            stage = "unconfirmed"
        else:
            stage = "reported"
        stake = _PARTIAL_STAKE.search(text)
        share = (stake[1] or stake[2]) if stake else None
        return _BusinessEvent(
            "m&a", (next(iter(buyer)), next(iter(target))), _money(text),
            ownership_shares=frozenset({Decimal(share)}) if share else frozenset(),
            deal_stage=stage, partial_stake=bool(stake),
        )

    def _acquisition(self, headline: str, summary: str) -> _BusinessEvent | None:
        lede, *context = _ACQUISITION_CLAUSE.split(headline, maxsplit=1)
        if _ACQUISITION.search(lede):
            event = self._deal_parties(lede)
            if event is not None:
                return event
            # A figurative acquisition headline can omit the target. Require its buyer
            # to agree with the explicit transaction in the first sentence of the summary.
            summary_lede = re.split(r"。|\.\s+", summary, maxsplit=1)[0]
            headline_buyers = self._entities.mentioned_ids(lede)
            buyer_context = None
            for clause in _ACQUISITION_CLAUSE.split(summary_lede):
                event = self._deal_parties(clause, referred_buyer=buyer_context)
                if event is not None and headline_buyers == {event.parties[0]}:
                    return event
                mentions = self._entities.mentioned_ids(clause)
                buyer_context = next(iter(mentions)) if len(mentions) == 1 and mentions == headline_buyers else None
        if context and _DEAL_REACTION.match(headline, len(lede)) and _QUOTE.search(lede) and _EQUITY_QUOTE_LABEL.search(lede):
            subject = self._entities.mentioned_ids(lede)
            if len(subject) == 1:
                return self._deal_parties(context[0], reacted=next(iter(subject)))
        return None

    def business_event(self, title: str, summary: str) -> _BusinessEvent | None:
        cache_key = (title, summary)
        if cache_key not in self._business_events:
            headline = _strip_source(title)
            summary = unicodedata.normalize("NFKC", summary)
            if _JOINT_VENTURE.search(headline) and _LIQUIDATION.search(headline):
                event = self._liquidation(headline, summary)
            else:
                event = self._acquisition(headline, summary)
            self._business_events[cache_key] = event
        return self._business_events[cache_key]

    def rows_match(self, left: Any, right: Any) -> bool:
        return self.same_event(
            cluster_title(left), cluster_title(right), parse_datetime(left["published_at"]), parse_datetime(right["published_at"]),
            left_summary=left["summary"] or "", right_summary=right["summary"] or "",
            community=(is_community_source(left["source_type"], left["source_name"])
                       or is_community_source(right["source_type"], right["source_name"])),
        )

    def business_rows_compatible(self, left: Any, right: Any) -> bool:
        first = self._business_claims(left)
        second = self._business_claims(right)
        if not first or not second:
            return self.rows_match(left, right)
        return all(
            abs(left_at - right_at) <= left_event.window and left_event.compatible(right_event)
            for left_at, left_event in first for right_at, right_event in second
        )

    def _business_claims(self, row: Any) -> list[tuple[datetime, _BusinessEvent]]:
        events = []
        event = self.business_event(cluster_title(row), row["summary"] or "")
        if event:
            events.append((parse_datetime(row["published_at"]), event))
        for source in _related(row):
            if "business_event" in source:
                try:
                    events.append((parse_datetime(source["published_at"]), _BusinessEvent.from_json(source["business_event"])))
                except (KeyError, TypeError, ValueError, AttributeError, DecimalException):
                    continue
        return events

    def _describe(self, title: str, summary: str) -> tuple[str, str, str, int | None]:
        headline = _strip_source(title)
        primary = self._entities.primary_mention(headline)
        night_close = _CHINA_NIGHT_CLOSE.search(headline)
        if night_close and (not primary or night_close.start() < primary[0]):
            subject = "china-metals" if _METALS.search(headline) else "china-commodities"
            return subject, "china-night-close", "Asia/Shanghai", 21
        european_index = _EUROPE_INDEX.search(headline)
        if european_index and _CLOSE.search(headline) and (not primary or european_index.start() < primary[0]):
            return "europe-equities", "europe-index-close", "Europe/Paris", None
        named = _named_event(headline) if not primary else None
        if named:
            return *named, "America/New_York", None

        kind = next((kind for kind, pattern in _NON_QUOTE if pattern.search(headline)), None)
        contract = _contract(headline)
        if contract and (not primary or contract[0] < primary[0]):
            _, name, zone, evening_start = contract
            return name, kind or ("quote" if _QUOTE.search(headline) else "other"), zone, evening_start
        lede = _QUOTE_LEDE_END.split(headline, maxsplit=1)[0]
        quote = _QUOTE.search(lede) if _EQUITY_QUOTE_LABEL.search(lede) else None
        if quote and (not primary or quote.start() < primary[0]):
            return "", kind or "other", "UTC", None
        primary = primary or self._entities.primary_mention(summary)
        if primary:
            subject = primary[1]
            special = _management_event(headline)
            return subject, special or kind or ("quote" if quote else "other"), _subject_zone(subject), None
        return "", kind or "other", "UTC", None

    def key(self, title: str, published_at: datetime, summary: str = "") -> _EventKey:
        cache_key = (title, published_at, summary)
        if cache_key not in self._keys:
            subject, kind, zone, evening_start = self._describe(title, summary)
            day = _trading_day(published_at, zone, evening_start)
            if kind == "quote" and subject.endswith((".US", ".HK", ".SH", ".SZ", ".BJ")):
                day = _equity_quote_day(title, day)
            self._keys[cache_key] = subject, kind, day
        return self._keys[cache_key]

    def same_event(
        self, left_title: str, right_title: str, left_at: datetime, right_at: datetime,
        *, left_summary: str = "", right_summary: str = "", community: bool = False,
    ) -> bool:
        left_title, right_title = normalize_claim(left_title), normalize_claim(right_title)
        if left_at.tzinfo is None:
            left_at = left_at.replace(tzinfo=timezone.utc)
        if right_at.tzinfo is None:
            right_at = right_at.replace(tzinfo=timezone.utc)
        interval = abs(left_at - right_at)
        if not community and interval <= _VENTURE_WINDOW:
            left_event = self.business_event(left_title, left_summary)
            right_event = self.business_event(right_title, right_summary)
            if left_event and right_event:
                if interval > left_event.window:
                    return False
                if normalize_title(left_title) == normalize_title(right_title):
                    return left_event.compatible(right_event)
                if left_event.kind == "liquidation" and (
                    (_ANOTHER_VENTURE.search(left_title) and not left_event.venture_name)
                    or (_ANOTHER_VENTURE.search(right_title) and not right_event.venture_name)
                ):
                    return False
                return left_event.matches(right_event)
        if interval > CLUSTER_WINDOW:
            return False
        if community:
            if (interval > timedelta(hours=6) or bool(_DENIAL.search(left_title)) != bool(_DENIAL.search(right_title))
                    or bool(_NEGATED_CLAIM.search(left_title)) != bool(_NEGATED_CLAIM.search(right_title))):
                return False
            left_title = _COMMUNITY_PREFIX.sub("", _strip_source(left_title))
            right_title = _COMMUNITY_PREFIX.sub("", _strip_source(right_title))
            # Bilingual match for the same named executive and return-to-role claim.
            if (_JENSEN_HUANG.search(left_title) and _JENSEN_HUANG.search(right_title)
                    and _JENSEN_ROLE_RETURN.search(left_title) and _JENSEN_ROLE_RETURN.search(right_title)):
                return not _conflicting_claim(left_title, right_title)
        left_key = self.key(left_title, left_at, left_summary)
        right_key = self.key(right_title, right_at, right_summary)
        if left_key != right_key:
            return False
        if community and _conflicting_claim(left_title, right_title):
            return False
        subject, kind, _ = left_key
        left_norm, right_norm = normalize_title(left_title), normalize_title(right_title)
        if not left_norm or not right_norm:
            return False
        if community and kind == "quote":
            if ((_QUOTE_UP.search(left_title) and _QUOTE_DOWN.search(right_title))
                    or (_QUOTE_DOWN.search(left_title) and _QUOTE_UP.search(right_title))):
                return False
            left_numbers, right_numbers = key_numbers(left_title), key_numbers(right_title)
            if left_numbers and right_numbers and not left_numbers & right_numbers:
                return False
        if subject and kind in _EXACT_GROUPS and not community:
            return True
        if interval > timedelta(hours=6):
            return False
        if left_norm == right_norm:
            return True
        if not subject:
            return False
        return bigram_jaccard(left_title, right_title) >= 0.5 or (
            not community and bool(key_numbers(left_title) & key_numbers(right_title))
            and len(event_keywords(left_title) & event_keywords(right_title)) >= 2
        )


def same_event(
    left_title: str, right_title: str, left_at: datetime, right_at: datetime,
    *, left_summary: str = "", right_summary: str = "",
) -> bool:
    return EventMatcher().same_event(
        left_title, right_title, left_at, right_at, left_summary=left_summary, right_summary=right_summary,
    )


def source_credibility(source_type: str, source_name: str) -> int:
    if source_type in UNVERIFIED_RSS_TYPES:
        return 75
    if source_type == "official":
        return 100
    if source_type == "social":
        return 25
    if source_name in _SOURCE_RANK:
        return _SOURCE_RANK[source_name]
    if source_name.startswith("东方财富"):
        return 85
    if source_type == "aggregator":
        return 60
    return 75


def is_community_source(source_type: str | None, source_name: str | None) -> bool:
    return source_type == "social" or (source_type not in UNVERIFIED_RSS_TYPES and (source_name or "").casefold().startswith("reddit r/"))


def related_source(row: Any) -> dict[str, Any]:
    source = {
        "source_name": row["source_name"],
        "source_url": row["source_url"],
        "published_at": row["published_at"],
    }
    if is_community_source(row["source_type"], row["source_name"]):
        source["source_type"] = "social"
    elif row["source_type"] in UNVERIFIED_RSS_TYPES:
        source["source_type"] = row["source_type"]
    return source


def _related(row: Any) -> list[dict[str, Any]]:
    try:
        value = json.loads(row["related_sources_json"] or "[]")
        return [source for source in value if isinstance(source, dict)] if isinstance(value, list) else []
    except (KeyError, IndexError, TypeError, json.JSONDecodeError):
        return []


def public_related_sources(row: Any) -> list[dict[str, Any]]:
    return [
        {key: value for key, value in source.items() if key in {"source_name", "source_url", "published_at"}}
        for source in _related(row)
    ]


def _publisher(source_name: str) -> str:
    name = unicodedata.normalize("NFKC", source_name or "").strip().casefold()
    for publisher, label in (
        ("财联社", "财联社"), ("財聯社", "财联社"), ("新浪", "新浪"), ("东方财富", "东方财富"),
        ("yahoo finance", "yahoo finance"), ("google news", "google news"), ("cnbc", "cnbc"),
        ("reuters", "reuters"), ("路透", "reuters"), ("bloomberg", "bloomberg"), ("彭博", "bloomberg"),
    ):
        if name.startswith(publisher):
            return label
    return name


def _other_publishers(primary: Any, sources: list[dict[str, Any]]) -> set[str]:
    # An operator label cannot establish whether two reports have independent publishers.
    if primary["source_type"] in UNVERIFIED_RSS_TYPES:
        return set()
    publishers = {
        _publisher(source.get("source_name", "")) for source in sources
        if not source.get("rumor_origin") and source.get("source_type") not in UNVERIFIED_RSS_TYPES
        and not is_community_source(source.get("source_type"), source.get("source_name", ""))
    }
    return publishers - {_publisher(primary["source_name"]), ""}


def corroborating_source_count(row: Any) -> int:
    if is_community_source(row["source_type"], row["source_name"]):
        return 0
    return len(_other_publishers(row, _related(row)))


def _recent_community_posts(row: Any, sources: list[dict[str, Any]]) -> dict[tuple[str, str], datetime]:
    try:
        primary_at = parse_datetime(row["published_at"])
    except (AttributeError, TypeError, ValueError, OverflowError):
        logging.getLogger(__name__).warning("Skipping community counts for invalid publication date")
        return {}
    posts: dict[tuple[str, str], datetime] = {}
    for source in [related_source(row), *sources]:
        name = source.get("source_name", "")
        if not isinstance(name, str) or not name.strip() or not is_community_source(source.get("source_type"), name):
            continue
        stamp = source.get("published_at", "")
        try:
            published_at = parse_datetime(stamp)
        except (TypeError, ValueError, AttributeError):
            continue
        if abs(primary_at - published_at) > timedelta(hours=6):
            continue
        url = source.get("source_url")
        identity = (name.strip().casefold(), url if isinstance(url, str) and url else stamp)
        posts[identity] = min(published_at, posts.get(identity, published_at))
    return posts


def _discussion_count(row: Any, sources: list[dict[str, Any]]) -> int:
    posts = _recent_community_posts(row, sources)
    times = sorted(posts.values())
    start = 0
    repeated = 0
    for end, at in enumerate(times):
        while at - times[start] > _COMMUNITY_REPEAT_WINDOW:
            start += 1
        repeated = max(repeated, end - start + 1)
    return min(4, max(len({publisher for publisher, _ in posts}), repeated))


def community_discussion_count(row: Any) -> int:
    return _discussion_count(row, _related(row))


def community_discussion_source_count(row: Any) -> int:
    return len({publisher for publisher, _ in _recent_community_posts(row, _related(row))})


def cluster_title(row: Any) -> str:
    # Trimming a card headline must not hide conflicting claims or change the event key.
    return row["title_original"] or row["title"]


def can_cluster_before_scoring(left: Any, right: Any) -> bool:
    if left["id"] == right["id"]:
        return True
    if (left["source_type"] == right["source_type"] == "official"
            and (left["summary_original"] or left["summary"]) != (right["summary_original"] or right["summary"])):
        return False
    if not any(row["rumor_claim"] or row["rumor_status"] or row["source_type"] == "social" for row in (left, right)):
        return True
    # An official follow-up needs its own model assessment, even with an identical headline.
    # Community repetitions can still contribute discussion counts before scoring.
    if left["source_type"] != right["source_type"] or left["source_type"] == "official":
        return False
    if any(row["rumor_status"] in ("confirmed", "denied") for row in (left, right)):
        return False
    if (left["instrument_hints_json"] != "[]" and right["instrument_hints_json"] != "[]"
            and left["instrument_hints_json"] != right["instrument_hints_json"]):
        return False
    return left["summary"] == right["summary"] and (
        normalize_claim(left["title"]) == normalize_claim(right["title"])
        or bool(left["rumor_claim"] and left["rumor_claim"] == right["rumor_claim"]))


def backfill_rumor_status(conn: Any) -> None:
    # Historical copies and source links do not contain a structured model decision.
    conn.execute("""UPDATE news SET rumor_status='unverified',rumor_started_at=published_at,
        rumor_claim=title,rumor_status_at=published_at WHERE rumor_status IS NULL AND (is_rumor=1 OR source_type='social')""")
    archived = defaultdict(list)
    for row in conn.execute("""SELECT a.event_id,h.published_at,h.title FROM news_event_aliases a
        JOIN news_score_history h ON h.news_id=a.news_id WHERE h.is_rumor=1 AND a.event_id IS NOT NULL"""):
        archived[row["event_id"]].append((row["published_at"], row["title"]))
    for row in valid_news_rows(conn.execute("SELECT * FROM news WHERE related_sources_json<>'[]' AND rumor_status IS NULL")):
        origins = archived[row["id"]] + [(s["published_at"], row["title"]) for s in _related(row)
                                          if is_community_source(s.get("source_type"), s.get("source_name"))]
        if origins:
            start, claim = min(origins)
            conn.execute("""UPDATE news SET rumor_status='unverified',rumor_started_at=?,rumor_status_at=?,
                            rumor_claim=?,rumor_alert_at=NULL WHERE id=?""", (start, start, claim, row["id"]))


def merge_cluster(
    conn: Any, rows: list[Any], *, matcher: EventMatcher | None = None, rescore: bool = True,
    evidence: Any = None, verdict: str | None = None, alert_at: str | None = None,
) -> str:
    if len(rows) < 2:
        return rows[0]["id"]
    matcher = matcher or EventMatcher()
    anchor = rows[0]
    _, kind, _ = matcher.key(cluster_title(anchor), parse_datetime(anchor["published_at"]), anchor["summary"] or "")
    origins = [row for row in rows if row["rumor_started_at"]]
    status = started = claim = status_at = None
    primary_candidates = rows
    if origins:
        origin = min(origins, key=lambda row: row["rumor_started_at"])
        started, claim = origin["rumor_started_at"], origin["rumor_claim"]
        status, status_at = "unverified", started
        primary_candidates = origins
    if evidence is not None:
        primary_candidates = [evidence]
        claim, status, status_at = evidence["rumor_claim"], verdict, evidence["published_at"]
    if kind in _LATEST_GROUPS:
        primary = max(primary_candidates, key=lambda row: (
            parse_datetime(row["published_at"]), source_credibility(row["source_type"], row["source_name"]), row["id"],
        ))
    else:
        primary = min(primary_candidates, key=lambda row: (
            -source_credibility(row["source_type"], row["source_name"]), parse_datetime(row["published_at"]), row["id"],
        ))
    related: dict[tuple[str, str | None, str], dict[str, Any]] = {}
    hints: set[str] = set()
    legacy_duplicates = 0
    for row in rows:
        previous_sources = _related(row)
        legacy_duplicates += max(0, int(row["dup_count"] or 0) - len(previous_sources))
        try:
            hints.update(json.loads(row["instrument_hints_json"] or "[]"))
        except (TypeError, json.JSONDecodeError):
            pass
        for source in previous_sources:
            key = (source.get("source_name", ""), source.get("source_url"), source.get("published_at", ""))
            related[key] = source
        if row["id"] != primary["id"]:
            source = related_source(row)
            if evidence is not None and row["rumor_status"] == "unverified":
                source["rumor_origin"] = True
            if not is_community_source(row["source_type"], row["source_name"]):
                event = matcher.business_event(cluster_title(row), row["summary"] or "")
                if event:
                    source["business_event"] = event.as_json()
            key = (source["source_name"], source["source_url"], source["published_at"])
            related[key] = source
    related.pop((primary["source_name"], primary["source_url"], primary["published_at"]), None)
    sources = sorted(related.values(), key=lambda source: source.get("published_at", ""), reverse=True)
    summary = primary["summary"] or ""
    original = primary["summary_original"]
    scoring_text = primary["cluster_scoring_summary"]
    if kind in {"europe-index-close", "china-night-close"} and not is_community_source(
        primary["source_type"], primary["source_name"],
    ):
        if original is None:
            original = summary
        scoring_text = scoring_text or cluster_body(original, summary)
        details = sorted(rows, key=lambda row: parse_datetime(row["published_at"]), reverse=True)
        for row in details:
            if row["id"] == primary["id"] or is_community_source(row["source_type"], row["source_name"]):
                continue
            for detail in (_strip_source(row["title"]), row["summary"]):
                if detail and detail not in summary:
                    summary = f"{summary}\n{detail}".strip()[:4000]
            scoring_text = cluster_body(scoring_text, _strip_source(row["title"]))
            peer_body = row["cluster_scoring_summary"] or row["summary_original"] or row["summary"] or ""
            if row["lang"] == "zh":
                peer_body = scoring_summary(row["title_original"], row["title"], peer_body)
            scoring_text = cluster_body(scoring_text, peer_body)
    scored_at = primary["scored_at"]
    discussions = _discussion_count(primary, sources)
    if (scored_at and is_community_source(primary["source_type"], primary["source_name"])
            and discussions != community_discussion_count(primary)):
        scored_at = None
    if (rescore and scored_at and is_current_model_version(primary["model_version"])
            and utc_now() - parse_datetime(primary["published_at"]) <= timedelta(hours=48)):
        supported_by = len(_other_publishers(primary, sources))
        if (summary != (primary["summary"] or "") or scoring_text != primary["cluster_scoring_summary"]
                or supported_by != corroborating_source_count(primary)):
            scored_at = None
    conn.execute(
        """UPDATE news SET related_sources_json=?,dup_count=?,instrument_hints_json=?,summary=?,summary_original=?,
           cluster_scoring_summary=?,scored_at=?,
           rumor_status=?,rumor_status_at=?,rumor_started_at=?,rumor_claim=?,rumor_alert_at=? WHERE id=?""",
        (
            json.dumps(sources, ensure_ascii=False),
            legacy_duplicates + len(sources),
            json.dumps(sorted(hints), ensure_ascii=False),
            summary,
            original, scoring_text,
            scored_at,
            status, status_at, started, claim,
            alert_at,
            primary["id"],
        ),
    )
    removed_ids = [row["id"] for row in rows if row["id"] != primary["id"]]
    # A newly promoted primary inherits the visible event's score so republication alone cannot alert twice.
    if evidence is not None:
        # Score-time merges have two scored members. Retain their historical
        # timestamps and keep the representative's score as the trigger baseline.
        last = conn.execute("SELECT max(seq) FROM news_impact_changes WHERE news_id=?", (primary["id"],)).fetchone()[0]
        conn.executemany("UPDATE news_impact_changes SET news_id=? WHERE news_id=?",
                         [(primary["id"], member) for member in removed_ids])
        if last is not None:
            conn.execute("""UPDATE news_impact_changes SET seq=(SELECT max(seq)+1 FROM news_impact_changes)
                WHERE seq=? AND seq<(SELECT max(seq) FROM news_impact_changes WHERE news_id=?)""", (last, primary["id"]))
    elif not conn.execute("SELECT 1 FROM news_impact_changes WHERE news_id=? LIMIT 1", (primary["id"],)).fetchone():
        previous = conn.execute("""SELECT news_id FROM news_impact_changes WHERE news_id IN
            (SELECT value FROM json_each(?)) ORDER BY changed_at DESC,seq DESC LIMIT 1""",
                                (json.dumps(removed_ids),)).fetchone()
        if previous:
            conn.execute("UPDATE news_impact_changes SET news_id=? WHERE news_id=?", (primary["id"], previous[0]))
    # Preserve cluster membership after the hot feed is purged or its representative changes.
    for member in removed_ids:
        conn.execute("UPDATE news_event_aliases SET event_id=? WHERE event_id=?", (primary["id"], member))
        conn.execute("""INSERT INTO news_event_aliases(news_id,event_id) VALUES(?,?)
                        ON CONFLICT(news_id) DO UPDATE SET event_id=excluded.event_id""", (member, primary["id"]))
    conn.execute("DELETE FROM news_event_aliases WHERE news_id=?", (primary["id"],))
    conn.executemany(
        "DELETE FROM news WHERE id=?",
        [(member,) for member in removed_ids],
    )
    return primary["id"]


_FLASH_HEADLINE = re.compile(r"^【([^【】\n]{12,100})】(?=\S)")
_PLAIN_FLASH_SOURCES = ("财联社电报", "东方财富全球快讯")
_REPRINT_WINDOW = timedelta(minutes=10)


def flash_reprint(conn: Any, row: Any, matcher: EventMatcher) -> Any | None:
    """Find an exact cross-feed headline when Sina supplies the body in its title field."""
    if row["source_type"] != "media":
        return None
    title = cluster_title(row)
    if row["source_name"] == "新浪全球快讯":
        match = _FLASH_HEADLINE.match(title)
        if not match:
            return None
        headline = match[1]
        where = "source_name IN (?,?) AND title_norm=? AND title=?"
        params = (*_PLAIN_FLASH_SOURCES, normalize_title(headline), headline)
    elif row["source_name"] in _PLAIN_FLASH_SOURCES and 12 <= len(title) <= 100 and "【" not in title:
        where = ("source_name='新浪全球快讯' AND instr(coalesce(title_original,title),?)=1 "
                 "AND length(coalesce(title_original,title))>?")
        params = (f"【{title}】", len(title) + 2)
    else:
        return None
    published = parse_datetime(row["published_at"])
    matches = conn.execute(
        f"SELECT * FROM news WHERE source_type='media' AND {where} AND published_at BETWEEN ? AND ? LIMIT 2",
        (*params, isoformat(published - _REPRINT_WINDOW), isoformat(published + _REPRINT_WINDOW)),
    ).fetchall()
    if len(matches) != 1:
        return None
    peer = matches[0]
    if row["scored_at"] and peer["scored_at"] and row["is_rumor"] != peer["is_rumor"]:
        return None
    if any(matcher.business_event(cluster_title(item), item["summary"] or "") for item in (row, peer)):
        return None
    texts = [f"{cluster_title(item)}\n{item['summary'] or ''}" for item in (row, peer)]
    if (any(_DENIAL.search(text) or re.search("更正|澄清|不实", text) for text in texts)
            or _conflicting_claim(*texts)):
        return None
    return peer


def migrate_flash_reprints(conn: Any) -> int:
    wrapped = conn.execute(
        "SELECT * FROM news WHERE source_type='media' AND source_name='新浪全球快讯' AND title LIKE '【%】%'"
    ).fetchall()
    if not wrapped:
        return 0
    matcher = EventMatcher.from_connection(conn)
    removed = 0
    for row in valid_news_rows(wrapped):
        peer = flash_reprint(conn, row, matcher)
        if peer is not None and next(valid_news_rows([peer]), None) is not None and can_cluster_before_scoring(row, peer) and bool(row["scored_at"]) == bool(peer["scored_at"]):
            merge_cluster(conn, [row, peer], matcher=matcher, rescore=False)
            removed += 1
    return removed


def migrate_duplicate_rows(conn: Any, *, business_only: bool = False) -> int:
    rows = conn.execute("SELECT * FROM news ORDER BY published_at,id").fetchall()
    if len(rows) < 2:
        return 0
    matcher = EventMatcher.from_connection(conn)
    groups: dict[_EventKey | tuple[str, tuple[str, ...]], list[list[Any]]] = defaultdict(list)
    for row in valid_news_rows(rows):
        summary = row["summary"] or ""
        if business_only:
            if is_community_source(row["source_type"], row["source_name"]):
                continue
            event = matcher.business_event(row["title"], summary)
            if event is None:
                continue
            key = event.kind, event.parties
        else:
            key = matcher.key(row["title"], parse_datetime(row["published_at"]), summary)
        clusters = groups[key]
        for cluster in clusters:
            if all(can_cluster_before_scoring(row, peer) for peer in cluster) and matcher.rows_match(row, cluster[0]) and (
                not business_only or all(matcher.business_rows_compatible(row, member) for member in cluster)
            ):
                cluster.append(row)
                break
        else:
            clusters.append([row])
    merged = 0
    for clusters in groups.values():
        for cluster in clusters:
            if len(cluster) > 1:
                merge_cluster(conn, cluster, matcher=matcher, rescore=not business_only)
                merged += len(cluster) - 1
    return merged
