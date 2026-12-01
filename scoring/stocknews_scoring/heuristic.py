"""Offline entity, sentiment and source rules for the scoring pipeline."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from math import prod
import re
from unicodedata import category, normalize
from urllib.parse import urlsplit

from .entity_aliases import HEADLINE_ALIASES
from .models import (
    UNVERIFIED_RSS_TYPES,
    InstrumentLite,
    InstrumentRef,
    RawNews,
    ScoreBreakdown,
    ScoreResult,
    Signal,
    Verification,
)
from .sectors import matching_themes
from .weights import (
    NEUTRAL_SENTIMENT, QUOTE_MAX_STRENGTH, clamp, corroborated_source_cred, corroboration_count,
    impact_score, recency_score, without_corroboration,
)


SIGNALS = frozenset({"利好", "利空", "观望"})
EVENT_TYPES = frozenset({"earnings", "m&a", "policy", "management", "product", "macro", "rumor", "other"})
FORBIDDEN_WORDS = (
    "买入", "卖出", "目标价", "稳赚", "必涨", "必跌", "必赚", "包赚",
    "買入", "賣出", "目標價", "穩賺", "必賺",
)
HEURISTIC_VERSION = "heuristic-v3"
MAX_RUMOR_CREDIBILITY = 55
MAX_SINGLE_SOURCE_RUMOR_CREDIBILITY = 40
MAX_COMMUNITY_CREDIBILITY = 35
COMMUNITY_DISCUSSION_REASON = "多处讨论，尚未证实"
MAX_HINT_RELEVANCE = 0.35
MIN_THEME_RELEVANCE = 0.30
MAX_THEME_RELEVANCE = 0.60
_HEURISTIC_THEME_RELEVANCE = 0.40

_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_MENTION_START = re.compile(r"[a-z0-9]+|[^\W\da-z_]")
_ID_HINT = re.compile(r"(?:[0-9]{6}\.(?:SH|SZ|BJ)|[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)?\.US)")
_EXPLICIT_TICKER = re.compile(r"(?:\$|(?:NYSE|NASDAQ|AMEX|NYSEARCA)\s*:\s*)$", re.I)
_AMBIGUOUS_TICKERS = frozenset({"ALL", "ARE", "CAN", "CEO", "DOW", "GDP", "NEW", "NOW", "ONE", "OUT", "USA"})
# Company names that are also everyday English words: only the capitalized form names the company.
_COMMON_WORD_NAMES = frozenset({"target", "block", "gap", "snap", "square", "match", "zoom", "ally", "apple", "coherent", "intel", "diodes", "lattice"})
_PRICE_TARGET = re.compile(r"\b(?:price|profit|revenue|sales|earnings|growth|inflation)\s+$", re.I)
_COMPANY_CONTEXT = re.compile(r"(?:['’]s)?\s+(?:inc\b|corp\b|shares\b|stock\s+(?:rises?|falls?)|"
                              r"(?:quarterly\s+)?(?:earnings|sales|revenue|guidance)\b)", re.I)
# A bare four-digit HK code reads like a year, an index level or a price unless the text says it is a code.
_HK_CODE_BEFORE = re.compile(r"(?:\b(?:HK|HKEX|SEHK|ticker|stock code)|港股|代码|代號|代号|股票)[\s:：#$(（]*$", re.I)
_HK_CODE_AFTER = re.compile(r"\s*[.．]?\s*HK(?![A-Za-z$])", re.I)
_EN_LEGAL_SUFFIX = re.compile(
    r"(?:[\s,]+(?:incorporated|corporation|limited|company|corp|inc|ltd|plc|co|llc)\.?)$", re.I
)
_US_LISTING_SUFFIX = re.compile(
    r"\s+(?:class [a-z0-9]+\s+)?(?:common (?:stock|shares)|ordinary shares)\.?$", re.I
)
_ZH_LEGAL_SUFFIX = re.compile(r"(?:股份有限公司|有限责任公司|有限公司|股份公司|控股集团|控股|集团)$")


def _text(value: object) -> str:
    return normalize("NFKC", value) if isinstance(value, str) else ""


_TITLE_REWRITES = tuple(
    (re.compile(pattern, re.I), replacement)
    for pattern, replacement in (
        (r"(?:现在|目前)?(?:哪个|哪只|哪支|哪家公司)(?:股票)?(?:更|最)?(?:值得|应当|该|适合)?(?:买入|買入|卖出|賣出)[?？]?", "基本面比较"),
        (r"(?:是否|该不该|应不应该|值得|建议|推荐|推薦)(?:现在)?(?:买入|買入|卖出|賣出)", "投资观点"),
        (r"(?:(?:的)?(?:股价|股價)?(?:将|將|会|會|或|可能)?(?:达到|達到|触及|觸及|升至|跌至|来到|來到))?(?:这[一个]|這[一個]|该|該)(?:水平|价格|價格|价位|價位)(?![0-9])", "走势展望"),
        (r"(?:买入|買入)评级", "积极评级"),
        (r"(?:卖出|賣出)评级", "谨慎评级"),
        (r"买入|買入", "购入"),
        (r"卖出|賣出", "售出"),
        (r"目标价格?|目標價格?", "估值预期"),
        (r"稳赚|穩賺|必涨|必跌|必赚|必賺|包赚", "收益预期"),
        (r"\b(?:should (?:you|investors) buy|stocks? to buy|strong buy)\b", "investment outlook"),
        (r"\b(?:should (?:you|investors) sell|stocks? to sell|strong sell)\b", "investment outlook"),
        (r"\bhere['’]s (?:the )?better buy(?: now)?\b", "a comparison of fundamentals"),
        (r"\bwill (?:trade at|hit|reach) this (?:price|level)\b", "price outlook"),
        (r"\bprice targets?\b", "valuation estimates"),
        (r"\bguaranteed (?:profits?|returns?)\b", "return expectations"),
    )
)


def clean_title(title: str) -> str:
    visible = "".join(char for char in title if category(char) != "Cf")
    # Remove whitespace only inside Chinese phrases so symbols and prices retain their spacing.
    text = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", visible)
    for pattern, replacement in _TITLE_REWRITES:
        text = pattern.sub(replacement, text)
    return " ".join(text.split())[:400]


def _short_name(name: str) -> str:
    if re.search(r"[\u3400-\u9fff]", name):
        return _ZH_LEGAL_SUFFIX.sub("", name).strip()
    return _EN_LEGAL_SUFFIX.sub("", name).strip()


@dataclass(frozen=True)
class _Mention:
    instrument_id: str
    text: str
    relevance: float
    uppercase: bool
    explicit: bool
    capitalized: bool = False
    hk_code: bool = False


@dataclass
class ItemAssociations:
    mentioned: list[InstrumentRef]
    themes: dict[str, tuple[str, ...]]
    hints: list[InstrumentRef]
    mixed_market_moves: tuple[tuple[str, ...], tuple[str, ...]] | None = None

    def theme_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(instrument_id for ids in self.themes.values() for instrument_id in ids))

    def candidate_ids(self) -> set[str]:
        return set(self.theme_ids()) | {ref.instrument_id for ref in (*self.mentioned, *self.hints)}

    def references(self) -> list[InstrumentRef]:
        hint_ids = {ref.instrument_id for ref in self.hints}
        theme_ids = [instrument_id for instrument_id in self.theme_ids() if instrument_id not in hint_ids]
        refs = self.mentioned or [
            InstrumentRef(instrument_id, _HEURISTIC_THEME_RELEVANCE) for instrument_id in theme_ids[:2]
        ]
        return refs + self.hints if refs else []


class EntityMatcher:
    """Index names and symbols once per update to the instrument universe."""

    def __init__(self, universe: Sequence[InstrumentLite]):
        self._instruments = {item.id: item for item in universe}
        self._ids = {item.id.upper(): item.id for item in self._instruments.values()}
        self._mentions: dict[str, list[_Mention]] = {}
        for item in self._instruments.values():
            self._index(item)

    def _index(self, item: InstrumentLite) -> None:
        symbol = _text(item.symbol).strip().upper()
        names = [_text(name).strip() for name in (item.name_zh, item.name_en)]
        if item.market == "US":
            names.append(_US_LISTING_SUFFIX.sub("", names[1]))
        names.extend(HEADLINE_ALIASES.get(item.id, ()))
        surfaces = dict.fromkeys([item.id, symbol, *names, *map(_short_name, names), *(item.aliases or [])])
        code = item.id.partition(".")[0]
        if item.market == "A" and re.fullmatch(r"[0-9]{6}", code):
            surfaces[code] = None
        if item.market == "HK" and re.fullmatch(r"[0-9]{1,5}", code):
            padded = code.zfill(5)
            surfaces[padded] = None
            if padded.startswith("0"):
                surfaces[padded[1:]] = None
            if len(symbol) < 4:
                surfaces.pop(symbol, None)
        for surface in surfaces:
            value = _text(surface).strip()
            if not value or (len(value) == 1 and value.upper() != symbol):
                continue
            lookup = value.translate(_ASCII_LOWER)
            key = _MENTION_START.match(lookup)
            if key is None:
                continue
            same_as_symbol = item.market == "US" and value.upper() == symbol
            ticker = same_as_symbol and value == symbol
            ambiguous = ticker and ((len(symbol) <= 2 and symbol != "MU") or symbol in _AMBIGUOUS_TICKERS)
            uppercase = ticker or (item.market == "US" and value.upper() == item.id.upper())
            # A mixed-case name that spells the ticker ("Meta" for META) is still a name.
            capitalized = (same_as_symbol and not ticker) or lookup in _COMMON_WORD_NAMES
            hk_code = item.market == "HK" and re.fullmatch(r"[1-9][0-9]{3}", value) is not None
            relevance = 0.99 if value == item.id else 0.9 if value.upper() == symbol else 0.95
            mention = _Mention(item.id, lookup, relevance, uppercase, ambiguous, capitalized, hk_code)
            self._mentions.setdefault(key.group(), []).append(mention)

    def hints(self, news: RawNews) -> list[InstrumentRef]:
        """Accept explicit IDs, with HK membership checked against the universe."""
        hints = news.instrument_hints
        if isinstance(hints, str):
            hints = [hints]
        found = {}
        for hint in hints or []:
            canonical = _text(hint).strip().upper()
            instrument_id = self._ids.get(canonical)
            if instrument_id is None and _ID_HINT.fullmatch(canonical):
                instrument_id = canonical
            if instrument_id is not None:
                found[instrument_id] = InstrumentRef(instrument_id, MAX_HINT_RELEVANCE)
        return list(found.values())

    def _find(self, value: str) -> Iterator[tuple[int, _Mention]]:
        original = _text(value)
        text = original.translate(_ASCII_LOWER)
        covered_until = 0
        for match in _MENTION_START.finditer(text):
            start = match.start()
            if start < covered_until:
                continue
            if start and _ascii_word(text[start - 1]) and _ascii_word(text[start]):
                continue
            matches = []
            for mention in self._mentions.get(match.group(), ()):
                end = start + len(mention.text)
                if not text.startswith(mention.text, start):
                    continue
                if end < len(text) and _ascii_word(text[end]) and _ascii_word(text[end - 1]):
                    continue
                fragment = original[start:end]
                if mention.uppercase and fragment != fragment.upper():
                    continue
                if mention.explicit and not _EXPLICIT_TICKER.search(original[max(0, start - 32):start]):
                    continue
                if mention.capitalized and not fragment[:1].isupper():
                    continue
                if mention.text == "news" and mention.instrument_id in {"NWS.US", "NWSA.US"}:
                    continue
                if (mention.text, mention.instrument_id) in {("dow", "DOW.US"), ("nasdaq", "NDAQ.US")} and not (
                    _COMPANY_CONTEXT.match(original, end) or _EXPLICIT_TICKER.search(original[max(0, start - 32):start])
                ):
                    continue
                if mention.text == "target" and _PRICE_TARGET.search(original[max(0, start - 16):start]):
                    continue
                if mention.hk_code and not (
                    _HK_CODE_BEFORE.search(original[max(0, start - 16):start]) or _HK_CODE_AFTER.match(original, end)
                ):
                    continue
                matches.append(mention)
            if matches:
                longest = max(len(mention.text) for mention in matches)
                covered_until = start + longest
                yield from ((start, mention) for mention in matches if len(mention.text) == longest)

    def primary_mention(self, text: str) -> tuple[int, str] | None:
        match = next(self._find(text), None)
        return (match[0], match[1].instrument_id) if match else None

    def mentioned_ids(self, text: str) -> set[str]:
        return {mention.instrument_id for _, mention in self._find(text)}

    def _mixed_market_moves(self, title: str) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
        directions: dict[str, bool] = {}
        last_subject = None
        for clause in _MOVE_CLAUSES.split(_text(title)):
            previous_subject, last_subject = last_subject, None
            primary = _QUOTE_CONTEXT_START.split(clause, maxsplit=1)[0]
            if not (_QUOTE_LABEL.search(primary) or _QUOTE_NUMBER.search(primary) or _MARKET_MOVE_PHRASE.search(primary)):
                continue
            upward, downward = _QUOTE_UP.search(primary), _QUOTE_DOWN.search(primary)
            if bool(upward) == bool(downward):
                continue
            move = upward or downward
            subject_text = primary[:move.start()]
            mentions = list(self._find(subject_text))
            subjects = {mention.instrument_id for _, mention in mentions}
            if len(subjects) == 1:
                start, issuer = mentions[-1]
                if _MOVE_SUBJECT_TAIL.fullmatch(subject_text[start + len(issuer.text):]):
                    last_subject = issuer.instrument_id
            elif not subjects and _MOVE_CONTINUATION.fullmatch(subject_text):
                last_subject = previous_subject
            if last_subject is not None:
                directions[last_subject] = upward is not None
        if len(set(directions.values())) < 2:
            return None
        rising, falling = [], []
        for instrument_id, rose in directions.items():
            instrument = self._instruments[instrument_id]
            (rising if rose else falling).append(instrument.name_zh or instrument.symbol)
        return tuple(rising), tuple(falling)

    def associate(self, news: RawNews) -> ItemAssociations:
        summary = without_corroboration(news.summary)
        matches: dict[str, float] = {}
        for value, multiplier in ((news.title, 1.0), (summary, 0.8)):
            for _, match in self._find(value):
                relevance = round(match.relevance * multiplier, 2)
                matches[match.instrument_id] = max(matches.get(match.instrument_id, 0.0), relevance)
        mentioned = [InstrumentRef(instrument_id, relevance) for instrument_id, relevance in matches.items()]
        mentioned.sort(key=lambda ref: ref.relevance, reverse=True)
        themes: dict[str, tuple[str, ...]] = {}
        for value in (news.title, summary):
            for theme in matching_themes(value or ""):
                themes[theme.name] = tuple(i for i in theme.instrument_ids if i in self._instruments)
        themes = {name: ids for name, ids in themes.items() if ids}
        # Once the content names a company, subscription hints add no independent evidence.
        hints = self.hints(news) if not mentioned else []
        moves = self._mixed_market_moves(news.title) if len(mentioned) > 1 else None
        return ItemAssociations(mentioned, themes, hints, moves)

    def extract(self, news: RawNews) -> list[InstrumentRef]:
        return self.associate(news).references()

    def eligible_ids(self, links: ItemAssociations) -> set[str]:
        return self._instruments.keys() & links.candidate_ids()

    def candidates(self, batch_links: Sequence[ItemAssociations], limit: int = 80) -> list[InstrumentLite]:
        ranked: dict[str, tuple[int, float]] = {}
        for links in batch_links:
            item_ranks = {
                **{ref.instrument_id: (0, ref.relevance) for ref in links.hints},
                **{instrument_id: (1, -position) for position, instrument_id in enumerate(links.theme_ids())},
                **{ref.instrument_id: (2, ref.relevance) for ref in links.mentioned},
            }
            for instrument_id, rank in item_ranks.items():
                if instrument_id in self._instruments:
                    ranked[instrument_id] = max(ranked.get(instrument_id, rank), rank)
        ids = sorted(ranked, key=ranked.__getitem__, reverse=True)
        return [self._instruments[instrument_id] for instrument_id in ids[:max(0, min(limit, 80))]]


def _ascii_word(char: str) -> bool:
    return char.isascii() and (char.isalnum() or char == "_")


_OFFICIAL_SOURCE = re.compile(
    r"交易所|证监会|證監會|公司公告|官方公告|投资者关系|投資者關係|上交所|深交所|北交所|港交所|"
    r"港交所披露易|stock exchange|exchange filings?|press release|investor relations|"
    r"\b(?:securities and exchange commission|hkexnews)\b|"
    r"^(?:u\.?s\.?\s+)?sec(?:\s+(?:filings?|edgar|releases?|disclosures?))?$", re.I
)
_TRUSTED_SOURCE = re.compile(
    r"新华[社网]|新華[社網]|财联社|財聯社|证券时报|證券時報|路透社?|彭博社?|华尔街日报|華爾街日報|"
    r"\b(?:reuters|bloomberg|wall street journal|wsj|cnbc|xinhua)\b", re.I
)
_SOCIAL_SOURCE = re.compile(
    r"论坛|論壇|匿名|雪球|股吧|微博|社交平台|\b(?:reddit|anonymous|forum|twitter|discord|telegram)\b", re.I
)
_GOOGLE_NEWS = re.compile(r"google\s*(?:news|新闻|新聞)|谷歌新闻", re.I)
_OFFICIAL_DOMAINS = ("sse.com.cn", "szse.cn", "bse.cn", "csrc.gov.cn", "hkexnews.hk", "sec.gov")
_TRUSTED_DOMAINS = (
    "news.cn", "xinhuanet.com", "cls.cn", "stcn.com", "reuters.com", "bloomberg.com", "wsj.com", "cnbc.com",
)
_SOCIAL_DOMAINS = ("reddit.com", "x.com", "twitter.com", "weibo.com", "xueqiu.com")
_RUMOR = re.compile(
    r"据\s*(?:(?:多位|一位|两位|知情|熟悉此事的|接近\S{1,10}的)*人士|传)|"
    r"据\s*称|知情人士|知情者|消息人士|熟悉[^，。；、\s]{1,12}的?人士|匿名(?:人士|来源|信源)|不具名|要求匿名|"
    r"网传|傳聞|传闻|传言|爆料|(?:市场消息|市場消息)\s*[:：]|"
    r"未\s*(?:获|经|被|得到)?\s*(?:官方|公司)?\s*证实|"
    r"尚待(?:官方)?确认|(?:官方|公司)尚未(?:证实|确认)|"
    r"\b(?:reportedly|allegedly|rumou?rs?(?:ed)?|(?:people|person) familiar|"
    r"(?:sources?|people|persons?) (?:familiar|close to|with knowledge)|"
    r"sources? (?:say|says|said|claim|claimed|told)|(?:is|are|was|were) said to|"
    r"said to (?:be|have|weigh|plan|consider|explore|seek|hold|near|pursue|mull|prepare|buy|acquire|cut|lay)|"
    r"(?:according to|citing) (?:(?:a|an|two|three|several|multiple|some|unnamed|anonymous) ){0,2}(?:sources?|people)|"
    r"(?:unnamed|anonymous) (?:sources?|officials?)|"
    r"unconfirmed (?:[a-z]+ ){0,3}(?:reports?|prob(?:e|es)|investigations?|mergers?|claims?))\b", re.I
)
_FLASH_SOURCES = frozenset({"财联社电报", "新浪全球快讯"})
_FLASH_RUMOR = re.compile(r"据\s*悉|網傳|" + _RUMOR.pattern, _RUMOR.flags)
# Only strip the introductory hedge when the same clause cites a disclosure as its source.
_DISCLOSED_FLASH = re.compile(
    r"^\s*据\s*悉\s*[,，]?\s*(?="
    r"(?:(?!将|拟|或|计划|可能|预计|尚未|否认|如果|人士|网传|传闻)[\w·-]){0,24}"
    r"(?:公告(?:称|显示|披露)|交易所披露|官方通报称))"
)
_FLASH_ATTRIBUTED = re.compile(
    r"(?:据|根据|援引)[^，。；：\n]{0,24}(?:公告|官网|通报|(?:国防部|财政部|证监会|央行|交易所|公司|官方)消息)|"
    r"(?:公告|官方通报)(?:称|显示|披露|[:：])"
)
_FLASH_REBUTTAL = re.compile(
    r"(?:公司|官方|监管部门|交易所)[^。！？；\n]{0,12}(?:辟谣|否认)|"
    r"(?:公司|官方|监管部门|交易所)[^。！？；\n]{0,12}(?:回应|澄清)[^。！？；\n]{0,28}(?:不实|不属实|系谣言)"
)
_DENIAL_WORDS = re.compile(r"辟谣|否认|不(?:属)?实|未(?:曾)?筹划|纯属谣言|"
                           r"\b(?:denies|denied|refutes|refuted|no plans to)\b", re.I)
_DENIAL_SPEAKER = re.compile(r"公司|集团|董事会|交易所|官方|发言人|发布公告|公告称|"
                             r"\b(?:company|board|spokesperson|exchange)\b", re.I)
_NAMED_DENIAL = re.compile(
    "(?:" + "|".join(re.escape(alias) for aliases in HEADLINE_ALIASES.values() for alias in aliases)
    + r")\s*(?:公开|正式)?(?:否认|denies\b|denied\b)", re.I,
)
_AFFIRMED = re.compile(r"(?:公司|官方|公告|交易所)(?:正式)?(?:证实|确认)|(?:消息|传闻|传言)属实")
_HEARSAY = re.compile(r"消息人士|知情人士|知情者|匿名|据悉|据称|据传|外媒称|"
                      r"\b(?:sources?|reportedly|allegedly|people familiar)\b", re.I)
_UNCERTAIN_FOLLOWUP = re.compile(r"有待澄清|待澄清|拒绝(?:确认|置评)|尚待确认|尚未证实|尚未确认|"
                                 r"并未否认|未予否认|不予置评|是否|可能|或将|考虑|洽谈|"
                                 r"\b(?:could|might|may|in talks|weighs|declines? to comment)\b", re.I)


def _reported_denial(news: RawNews, base: float) -> bool:
    if news.source_type not in {"media", "official"} or base == 0.25:
        return False
    if _UNCERTAIN_FOLLOWUP.search(news.title) or news.title.rstrip().endswith(("?", "？")):
        return False
    # A named issuer's denial may be followed by background quoting an unnamed source.
    # Conversely an anonymous lead governs a denial it attributes to the issuer.
    text = news.title if _DENIAL_WORDS.search(news.title) else f"{news.title}\n{news.summary}"
    denial = _DENIAL_WORDS.search(text)
    if not denial:
        return False
    attribution = _HEARSAY.search(text)
    if attribution and attribution.start() < denial.start():
        return False
    return (base == 0.95 or bool(_DENIAL_SPEAKER.search(text[:denial.end()]))
            or (base >= 0.8 and bool(_NAMED_DENIAL.search(text))))


_QUOTE_LABEL = re.compile(
    r"股价|股價|股票|股指|指数|指數|标普|道指|纳指|沪指|恒指|恒生指|收盘|收盤|盘中|盤中|"
    r"板块|板塊|(?<![a-z])ETFs?(?![a-z])|期货|期貨|现货|現貨|外汇|汇率|黄金|[期白]银|[沪伦期]铜|[沪伦期]铝|[金铜油银铝]价|期金|"
    r"\b(?:shares?|stock|index|indexes|indices|futures?|spot prices?|brent|wti|lme|comex|nasdaq|"
    r"s&p\s*500|stoxx|dax|dow jones|hang seng)\b",
    re.I,
)
_QUOTE_DIRECTION = re.compile(
    r"(?:[涨跌漲]|下挫|上行|走低|走高|走强|走弱|收平|持平|回吐|下滑|回落|重挫|跳水|"
    r"\b(?:up|down|rises?|rose|rall(?:y|ies|ied)|falls?|fell|falling|rising|"
    r"gains?|gained|drop(?:s|ped)?|slide[sd]?|slid|dip(?:s|ped)?|"
    r"climb(?:s|ed)?|declin(?:e[sd]?|ing)|loses?|lost|"
    r"surges?|surged|soars?|soared|jumps?|jumped|sinks?|sank|"
    r"slumps?|slumped|tumbles?|tumbled|plunges?|plunged|"
    r"trade[sd]? flat|unchanged|sell[- ]?off)\b)",
    re.I,
)
_QUOTE_NUMBER = re.compile(r"(?<![0-9.])[0-9]+(?:\.[0-9]+)?\s*(?:%|个百分点|基点|点|美元|元|港元|bp\b)")
_QUOTE_CONTEXT = re.compile(
    r"跌至|涨至|收于|现报|現報|报[于收]|收跌|收涨|报价|報價|走[高低]|回吐涨幅|涨跌互现|"
    r"\b(?:trading at|traded at|closed at|settled at|market close|record high)\b",
    re.I,
)
_CLAUSE_BREAK = re.compile(r"[。！？；;\n]|\.(?=\s+[A-Z])|(?:不过|但|另外|与此同时)|\b(?:but|however|meanwhile)\b")
_FULL_STORY_UNCONFIRMED = re.compile(
    r"(?:该|該|这[一条则]?|這[一條則]?|上述)(?:消息|报道|報道|新闻|新聞).{0,12}(?:证实|證實|确认|確認)|"
    r"\bthis (?:report|news|story|claim) (?:has |is |was )?(?:not |yet |unconfirmed)\b", re.I
)
_POTENTIAL_DEAL = re.compile(
    r"潜在.{0,6}(?:合并|并购)|\b(?:potential|possible) (?:[a-z]+(?:-[a-z]+)? ){0,2}(?:merger|takeover|acquisition)\b",
    re.I,
)
_PUBLIC_QUOTE = re.compile(r"^[A-Z][a-z]+(?: [A-Z][a-z]+){0,2}:\s+.*[“”\"]")
_FUNDAMENTAL_EARNINGS = re.compile(
    r"(?:发布|公布|披露|发布了|公布了).{0,18}(?:财报|季报|年报|业绩报告|业绩)|"
    r"(?:预增|预亏|扭亏为盈|由盈转亏)|(?:业绩|营收|盈利|净利润|利润|每股收益).{0,12}(?:增长|下降|同比|环比|超预期|不及预期)|"
    r"\b(?:(?:reports?|reported|posts?|posted|releases?|released) (?:its |full[- ]year |quarterly )?"
    r"(?:earnings|results|revenue|profit|sales|EPS)|"
    r"(?:raises?|raised|lifts?|lifted|lowers?|lowered|cuts?|cut) (?:its |full[- ]year )?(?:guidance|outlook|forecast)|"
    r"(?:revenue|earnings|profit|sales|EPS) (?:rises?|rose|falls?|fell|grows?|grew|increas(?:es|ed)|declin(?:es|ed)|"
    r"jump(?:s|ed)|plung(?:es|ed)|beats?|miss(?:es|ed)))\b",
    re.I,
)
_FUNDAMENTAL_MA = re.compile(
    r"拟(?:以.{0,24})?(?:收购|合并)|要约收购|合并协议|宣布.{0,16}(?:收购|并购|合并)|"
    r"\b(?:agrees? to (?:acquire|buy|merge)|merger agreement|in talks to (?:acquire|buy|merge)|"
    r"(?:announces?|agreed|announced|completes?|completed) (?:\w+ ){0,3}(?:acquisition|merger|takeover))\b",
    re.I,
)
_FUNDAMENTAL_POLICY = re.compile(
    r"立案|罚款|监管调查|反垄断|实体清单|出口管制|出口禁令|制裁|法院裁决|胜诉|败诉|"
    r"\b(?:antitrust|entity list|export (?:controls?|restrictions?|bans?)|sanctions?|regulatory investigation|"
    r"(?:sec|regulator) (?:investigat\w+|prob\w+|fin\w+)|court ruling)\b",
    re.I,
)
_FUNDAMENTAL_CAPEX = re.compile(
    r"重大.{0,8}(?:投资|资本开支)|拟投建|投资.{0,20}(?:建厂|工厂|建设|项目)|"
    r"(?:投建|新建|扩建).{0,12}(?:项目|产能|工厂)|(?:工厂|建厂).{0,12}(?:谈判|洽谈)|"
    r"(?:谈判|洽谈).{0,24}(?:工厂|建厂)|"
    r"\b(?:capital expenditure|capex|invest(?:s|ed|ing)? .{0,40}(?:factory|plant|project|capacity)|"
    r"in talks .{0,45}(?:factory|plant)|(?:builds?|building|opens?|opening) (?:a |its )?(?:new )?(?:factory|plant))\b",
    re.I,
)
_NEW_FACTS = re.compile(
    r"新订单|签署|中标|业绩指引|上调指引|下调指引|获批|获准|暂停生产|减产|增产|供应中断|库存(?:大幅)?(?:增加|减少)|"
    r"(?:开始|启动).{0,12}(?:实测|试验|测试)|"
    r"(?:央行|监管部门|国务院).{0,14}(?:宣布|发布|降准|降息)|"
    r"(?:发布|推出).{0,10}(?:新产品|新政策|支持政策|补贴方案)|"
    r"(?:签下|签订|拿下|获[得取]).{0,16}(?:订单|合同|大单)|"
    r"(?:发布|公布|出台|上调|下调).{0,12}(?:补贴政策|关税|基准利率)|"
    r"\b(?:raises?|raised|lowers?|lowered) (?:its |the )?(?:sales |profit |annual )?(?:forecast|guidance)\b|"
    r"\b(?:sign(?:s|ed) (?:an? |the )?(?:deal|contract|agreement)|wins? (?:a |the )?contract|"
    r"approved?|production (?:cuts?|increases?)|supply (?:disruption|shortfall)|"
    r"inventor(?:y|ies) (?:rose|fell|increased|declined)|"
    r"(?:begins?|began|begun|starts?|started) (?:testing|(?:driverless|road) tests?)|"
    r"testing (?:with .{0,30} )?(?:begins?|began|starts?|started))\b",
    re.I,
)
_DIRECT_FUNDAMENTALS = (
    ("earnings", _FUNDAMENTAL_EARNINGS), ("m&a", _FUNDAMENTAL_MA),
    ("policy", _FUNDAMENTAL_POLICY), ("product", _FUNDAMENTAL_CAPEX),
)


def _quote_move(text: str, *, has_direct: bool = False) -> bool:
    labeled = _QUOTE_LABEL.search(text)
    move = _QUOTE_DIRECTION.search(text, labeled.end()) if labeled else None
    return bool(
        (labeled and (move or _QUOTE_CONTEXT.search(text)))
        or (has_direct and _QUOTE_NUMBER.search(text) and _QUOTE_DIRECTION.search(text))
    )


def _material_event(text: str) -> str | None:
    return next((kind for kind, pattern in _DIRECT_FUNDAMENTALS if pattern.search(text)), None)


def _rumor_pattern(news: RawNews) -> re.Pattern[str]:
    return _FLASH_RUMOR if news.source_type == "media" and news.source_name in _FLASH_SOURCES else _RUMOR


def _attribution_text(news: RawNews, value: str) -> str:
    text = _text(value)
    return _DISCLOSED_FLASH.sub("", text) if _rumor_pattern(news) is _FLASH_RUMOR else text


def partial_rumor(news: RawNews) -> str:
    """Return the uncertain context when the headline independently establishes an event."""
    title = _attribution_text(news, news.title)
    summary = without_corroboration(_attribution_text(news, news.summary))
    marker = _rumor_pattern(news)
    headline_rumor = marker.search(title)
    if headline_rumor:
        fact = title[:headline_rumor.start()]
        if _quote_move(fact, has_direct=True) or (marker is _FLASH_RUMOR and _FLASH_ATTRIBUTED.search(fact)):
            return title[headline_rumor.start():]
        return ""
    if _PUBLIC_QUOTE.search(title) and _POTENTIAL_DEAL.search(summary):
        return next((clause for clause in _CLAUSE_BREAK.split(summary) if _POTENTIAL_DEAL.search(clause)), "")
    if not marker.search(summary) or _FULL_STORY_UNCONFIRMED.search(summary):
        return ""
    if (_quote_move(title, has_direct=True) or _material_event(title) or _NEW_FACTS.search(title)
            or (marker is _FLASH_RUMOR and _FLASH_ATTRIBUTED.search(title))):
        return next((clause for clause in _CLAUSE_BREAK.split(summary) if marker.search(clause)), "")
    return ""


def partial_rumor_sentence(context: str) -> str:
    if _FUNDAMENTAL_POLICY.search(context) or re.search(r"调查|調查|\binvestigat\w*\b", context, re.I):
        return "如果提到的监管调查得到证实，才需要评估对经营的影响。"
    if _FUNDAMENTAL_MA.search(context) or re.search(r"合并|合併|并购|\bmerger\b", context, re.I):
        return "提到的并购仍待证实，如果成行才会影响后续判断。"
    return "报道中的未证实内容仍需核实，如果属实才应纳入后续判断。"


def _fact_clauses(news: RawNews) -> tuple[str, ...]:
    title = _attribution_text(news, news.title)
    summary = without_corroboration(_attribution_text(news, news.summary))
    secondary_rumor = partial_rumor(news)
    if secondary_rumor and secondary_rumor in title:
        title = title[:title.index(secondary_rumor)]
    marker = _rumor_pattern(news)
    return (title, *(clause for clause in _CLAUSE_BREAK.split(summary)
                     if clause != secondary_rumor and not marker.search(clause)))


def market_context(news: RawNews, *, has_direct: bool) -> tuple[bool, str | None]:
    title, *summary = _fact_clauses(news)
    quote = _quote_move(title, has_direct=has_direct)
    if quote and (rumor := _rumor_pattern(news).search(title)):
        title = title[:rumor.start()]
    facts = (title, *summary)
    material = next((kind for clause in facts if (kind := _material_event(clause))), None)
    quote_only = quote and not (material or any(_NEW_FACTS.search(clause) for clause in facts))
    return quote_only, material


_INVESTOR_PLATFORM = re.compile(r"有投资者[^。！？\n]{0,60}提问|投资者互动|互动平台|(?<!点金)互动易|[eE]互动|董秘(?:回复|答复)")
_REPLY = re.compile(
    r"(?:回答表示|答复称|回应称|回复称|公司(?:回答|表示|称|回复|答复)|"
    r"董秘(?:回答|回复|答复)|(?:互动平台|互动易|[eE]互动)(?:上)?(?:表示|回复)|(?:回复|答复)[，,：:]|答[：:])"
)
_REPLY_PROGRESS = re.compile(
    r"(?:签订|签署|签下|获得|已获|取得|收到|中标|拿下|新增).{0,16}(?:合同|订单|中标通知|协议|批复|注册证|许可)|"
    r"(?:订单|合同).{0,8}(?:落地|生效|签订|增长|翻倍)|(?:获批|获准|审批通过|未获批准|被否决|审批未通过|中标)|"
    r"(?:实现|进入|完成|开始|正式|已向|已经|启动|首次).{0,12}(?:量产|投产|供货|试用|交[付货]|试产|批量销售|临床试验)|"
    r"推出.{0,28}(?:工艺路线|新产品)|已(?:经)?(?:应用于|落地于)|完成(?:工商变更|股权交割)|已流拍|"
    r"(?:获得|取得|通过).{0,18}(?:证书|认证|审批)|业绩预[增减亏]|(?:上调|下调).{0,8}(?:指引|预期)"
)
_PERFORMANCE = r"(?:营收|营业收入|净利润|销量|销售额|业绩|毛利率|产量)"
_REPLY_FIGURE = re.compile(
    r"(?:\d[\d.]*|[一二两三四五六七八九十百千]+)\s*(?:[万亿千百]+(?:美|港|欧)?元|[美港欧]?元|万台|万吨)|"
    + _PERFORMANCE + r".{0,16}(?:增长|下滑|下降|翻倍|亏损|扭亏|[\d.]+%)|扭亏为盈"
)
_EARNINGS_CAUSE = re.compile(r"原因|主要[系因受由]|系受|受.{1,30}影响|由于|导致|所致|归因于|得益于")
_FORECAST = re.compile(r"预计|预测|预告|指引")
_FORECAST_PERIOD = re.compile(r"下(?:一)?(?:季度|季|月|半年|年度)|明年|未来|本(?:季度|年度)|全年|[一二三四1-4]季度")
_PERFORMANCE_VALUE = re.compile(_PERFORMANCE + r".{0,16}(?:\d|翻倍|[零一二两三四五六七八九十]+成)")
_NONFACT = re.compile(r"请问|是否|能否|有望|力争|争取|希望|(?:尚未|暂未|暂无)(?:签|获|收|新增)|若能|如果")
_QUESTION_START = re.compile(r"有投资者|请问|提问[：:,，]")


def low_information_qa(title: str, summary: str) -> bool:
    text = title + "\n" + summary
    if not _INVESTOR_PLATFORM.search(text):
        return False
    # Prefer the actual answer. Amounts, tickers and trial identifiers in the question are not disclosures.
    reply = _REPLY.search(summary) or _REPLY.search(text)
    if reply:
        answer = reply.string[reply.end():]
    else:
        # Some feeds carry the answer only in a bracketed headline above the investor's question.
        headline = title.removeprefix("【").split("】", 1)[0]
        if _QUESTION_START.search(text):
            answer = _QUESTION_START.split(headline, maxsplit=1)[0]
            if re.search("[?？]", summary or title):
                answer += "\n" + re.split("[?？]", summary or title)[-1]
            elif summary and not _QUESTION_START.search(summary):
                answer += "\n" + summary
        else:
            answer = text
    answer = re.split(r"有投资者|请问", answer, maxsplit=1)[0]
    for sentence in re.split(r"(?<=[。！？?；;])|\n|此外|另外|同时", answer):
        if sentence.endswith(("？", "?")):
            continue
        explains_results = re.search(_PERFORMANCE, sentence) and _EARNINGS_CAUSE.search(sentence)
        forecast_start = None
        for part in re.finditer(r"[^，,]+", sentence):
            clause = part[0]
            if _NONFACT.search(clause):
                forecast_start = None
                continue
            if _REPLY_PROGRESS.search(clause):
                return False
            forecast = _FORECAST.search(clause)
            if forecast:
                forecast_start = part.start() + forecast.start()
            if _REPLY_FIGURE.search(clause) and (not explains_results or forecast):
                return False
            if (forecast_start is not None and _PERFORMANCE_VALUE.search(clause)
                    and _FORECAST_PERIOD.search(sentence, forecast_start, part.end())
                    and not re.search(r"上(?:一)?季|去年|上年|此前|历史", clause)):
                return False
    return True


def _source_by_name(name: str) -> float | None:
    name = name.strip(" \t-/|:()[]")
    if _SOCIAL_SOURCE.search(name) or name.casefold().strip() == "x":
        return 0.25
    if _OFFICIAL_SOURCE.search(name):
        return 0.95
    if _TRUSTED_SOURCE.search(name):
        return 0.8
    return None


def _source_by_url(source_url: str | None) -> float | None:
    try:
        host = urlsplit(source_url or "").hostname or ""
    except ValueError:
        return None
    for domains, credibility in ((_OFFICIAL_DOMAINS, 0.95), (_TRUSTED_DOMAINS, 0.8), (_SOCIAL_DOMAINS, 0.25)):
        if any(host == domain or host.endswith("." + domain) for domain in domains):
            return credibility
    return None


def _source_base(news: RawNews) -> float:
    if news.source_type in UNVERIFIED_RSS_TYPES:
        return 0.6
    if news.source_type == "social":
        return 0.25
    source = _text(news.source_name)
    if _GOOGLE_NEWS.search(source):
        title_parts = re.split(r"\s+[-–—|]\s+", _text(news.title))
        publisher = title_parts[-1] if len(title_parts) > 1 else ""
        for name in (_GOOGLE_NEWS.sub("", source), _text(news.author), publisher):
            credibility = _source_by_name(name)
            if credibility is not None:
                return credibility
        return _source_by_url(news.source_url) or 0.6
    credibility = _source_by_name(source)
    if credibility == 0.25:
        return credibility
    if news.source_type == "official":
        return 0.95
    return credibility or 0.6


def source_assessment(news: RawNews, *, model_rumor: bool = False) -> tuple[bool, Verification, int | None, float]:
    base = _source_base(news)
    title = _attribution_text(news, news.title)
    text = f"{title}\n{_attribution_text(news, news.summary)}"
    count = corroboration_count(news.summary)
    marker = _rumor_pattern(news)
    attribution = marker.search(text)
    rebuttal = _FLASH_REBUTTAL.search(title) if marker is _FLASH_RUMOR else None
    reported_rebuttal = (rebuttal and (attribution is None or rebuttal.start() <= attribution.start())
                         or (attribution or model_rumor) and _reported_denial(news, base))
    if base >= 0.8 and _AFFIRMED.search(title) and not _HEARSAY.search(title):
        reported_rebuttal = True
    is_rumor = base == 0.25 or (
        (attribution or (model_rumor and not news.rumor_resolution and title == _text(news.title)))
        and not reported_rebuttal and not partial_rumor(news)
    )
    if news.rumor_resolution:
        is_rumor = news.rumor_resolution == "unverified"
    if not is_rumor:
        return False, "official" if base == 0.95 else "news", None, corroborated_source_cred(base, count)
    baseline = {0.25: 20, 0.6: 30, 0.8: 40, 0.95: 45}[base]
    cap = MAX_RUMOR_CREDIBILITY if count else MAX_SINGLE_SOURCE_RUMOR_CREDIBILITY
    if base == 0.25 or news.community_discussions:
        cap = min(cap, MAX_COMMUNITY_CREDIBILITY)
    credibility = min(cap, baseline + 5 * count)
    return True, "unverified", credibility, credibility / 100


def _bigrams(title: str) -> set[str]:
    normalized = re.sub(r"[\W_]+", "", _text(title).casefold())
    if len(normalized) < 2:
        return {normalized} if normalized else set()
    return {normalized[index:index + 2] for index in range(len(normalized) - 1)}


def novelty_score(title: str, recent_titles: Sequence[str] | None) -> float:
    grams = _bigrams(title)
    if not grams:
        return 1.0
    if isinstance(recent_titles, str):
        recent_titles = [recent_titles]
    similarity = 0.0
    for recent in recent_titles or ():
        other = _bigrams(recent)
        similarity = max(similarity, len(grams & other) / len(grams | other))
        if similarity == 1.0:
            break
    return 1.0 - similarity


_EVENT_PATTERNS = (
    ("macro", r"降准|加息|降息|关税战|货币政策|利率决议|维持(?:政策)?利率|通胀|居民消费价格指数|非农就业|经济衰退|国内生产总值|金融危机|"
              r"\b(?:CPI|GDP|nonfarm payrolls|inflation|recession|financial crisis|tariff war|"
              r"interest rates?|rate (?:hikes?|cuts?)|monetary policy)\b"),
    ("m&a", r"并购|併購|兼并|要约收购|拟收购|收购|合并协议|"
            r"\b(?:merger|merges?|acquir(?:e[ds]?|ing)|acquisition|takeover)\b"),
    ("management", r"首席执行官|董事长|高管|换帅|回归|任命|辞职|离任|免职|大规模裁员|"
                    r"\b(?:CEO|CFO|COO|executive|resigns?|resigned|layoffs?|steps down|step down)\b"),
    ("policy", r"新规|新政|监管政策|立案|处罚|罚款|制裁|反垄断|"
               r"\b(?:regulations?|sanctions?|antitrust|probe[ds]?|penalties|fines?)\b"),
    ("product", r"新产品|新品|新药|临床试验|召回|获批|中标|发布会|"
                r"\b(?:new products?|product launch|clinical trials?|FDA|recalls?|regulatory approval|wins? (?:a |the )?(?:bid|contract))\b"),
    ("earnings", r"财报|财务报告|业绩|营收|利润|净利|预增|预亏|盈利|亏损|超预期|回购|增持|减持|"
                 r"\b(?:earnings|profits?|revenue|sales|guidance|buybacks?|EPS)\b"),
)
_EVENT_REGEX = tuple((kind, re.compile(pattern, re.I)) for kind, pattern in _EVENT_PATTERNS)
_MACRO = _EVENT_REGEX[0][1]
_SYSTEMIC = re.compile(
    r"(?:美联储|联储|欧洲央行|人民银行|央行|非农就业|全球金融|全国|"
    r"\b(?:fed|federal reserve|ecb|pboc|central bank|nonfarm payrolls|economy)\b)", re.I
)


def is_major_macro(news: RawNews) -> bool:
    title, summary = _text(news.title), _text(news.summary)
    return bool(_MACRO.search(title) or (_SYSTEMIC.search(title) and _MACRO.search(summary)))


def _event_type(news: RawNews, is_rumor: bool) -> str:
    if is_major_macro(news):
        return "macro"
    for text in (_text(news.title), _text(news.summary)):
        for kind, pattern in _EVENT_REGEX[1:]:
            if pattern.search(text):
                return kind
    return "rumor" if is_rumor else "other"


@dataclass(frozen=True)
class _SentimentRule:
    pattern: re.Pattern[str]
    value: float
    phrase: str
    topic: str


_EXPECTATIONS = (
    r"(?:(?:analysts?['’]?|wall street|market|consensus|quarterly|annual|earnings|revenue|profit|eps) ){0,4}"
    r"(?:expectations|estimates|forecasts)\b"
)
_SENTIMENT_RULES = tuple(
    _SentimentRule(re.compile(pattern, re.I), value, phrase, topic)
    for pattern, value, phrase, topic in (
        (r"预增|扭亏为盈|"
         r"(?:营收|收入|营业收入|销售额|出货量|订单|净?利润|净利|盈利)(?:预计)?(?:同比|环比)?(?:大幅|显著|明显|持续)?"
         r"(?:增长|增加|上升|攀升|大增)(?!放缓|趋缓|减缓|乏力)|"
         r"\b(?:profit|earnings|revenue|sales) (?:rose|grows?|increased|jumps?|jumped|soars?|soared|surges?|surged)\b",
         0.72, "公司业绩预期改善", "业绩"),
        (r"超预期|高于预期|\b(?:beats?|beating|tops?|exceeds?) " + _EXPECTATIONS + r"|"
         r"\b(?:earnings|revenue) beats?\b", 0.78, "业绩表现好于预期", "业绩"),
        (r"上调(?:业绩|盈利|收入|营收|全年)?(?:预期|指引)|\b(?:raises?|raised|lifting|lifts?) (?:its |full-year )?(?:guidance|outlook|forecast)\b",
         0.78, "公司提高业绩预期", "业绩预期"),
        (r"回购|\bbuybacks?\b|\bshare repurchases?\b", 0.57, "回购计划可能提振市场情绪", "回购计划"),
        (r"增持|\bincreases? (?:its )?stake\b", 0.56, "增持消息可能提振市场情绪", "股权变动"),
        (r"中标|拿下订单|\bw(?:ins?|on) (?:a |the )?(?:bid|contract)\b", 0.65, "拿到订单可能带来更多收入", "订单"),
        (r"获批|获准|批准上市|\b(?:approvals?|gets? approved|grants? approval|(?:fda|regulators?) approv(?:es?|ed))\b",
         0.56, "获批消息让相关计划更进一步", "审批进展"),
        (r"上调评级|评级上调|\bupgrad(?:e[ds]?|ing)\b", 0.56, "评级上调可能改善市场预期", "评级变化"),
        (r"预亏|由盈转亏|转为亏损|\b(?:forecasts?|expects?) (?:a )?(?:net )?loss\b",
         -0.79, "公司预计出现亏损", "业绩"),
        (r"(?:营收|收入|营业收入|销售额|出货量|订单|净?利润|净利|盈利)(?:预计)?(?:同比|环比)?(?:大幅|显著|明显)?"
         r"(?:下降|减少|缩水|萎缩)|亏损(?:扩大|加大|增加|加剧)|\bnet loss(?:es)? (?:widen\w*|grew|rose)\b",
         -0.62, "业绩走弱可能影响市场预期", "业绩"),
        (r"增速(?:放缓|下降|回落)|(?:增长|增速)(?:放缓|趋缓|减缓|乏力)",
         -0.45, "增长势头放缓可能削弱预期", "增长势头"),
        (r"破产|违约|退市|\b(?:bankruptcy|bankrupt|defaulted on|defaults on|delist(?:s|ed|ing)?)\b",
         -0.75, "出现破产或违约风险，不确定性大", "信用风险"),
        (r"暴跌|大跌|重挫|跳水|崩盘|闪崩|\b(?:plunges?|plunged|tumbles?|tumbled|slumps?|slumped|plummets?|plummeted|crash(?:es|ed))\b",
         -0.55, "股价大幅走低，市场情绪转弱", "股价走势"),
        (r"下滑|下跌|回落|\b(?:declines?|declined|shrinks?|shrank|fell|falls?)\b",
         -0.44, "下滑迹象可能影响市场预期", "下滑情况"),
        (r"不及预期|低于预期|\b(?:miss(?:es|ed|ing)?|below) " + _EXPECTATIONS + r"|"
         r"\b(?:earnings|revenue) miss(?:es|ed)?\b", -0.76, "业绩表现弱于预期", "业绩"),
        (r"下调(?:业绩|盈利|收入|营收|全年)?(?:预期|指引)|\b(?:cuts?|cutting|lowers?|lowered|slashed) (?:its |full-year )?(?:guidance|outlook|forecast)\b",
         -0.78, "公司降低业绩预期", "业绩预期"),
        (r"减持|\breduces? (?:its )?stake\b", -0.55, "减持消息可能影响市场情绪", "股权变动"),
        (r"胜诉|赢得(?:诉讼|官司)|诉讼获胜|"
         r"\b(?:wins?|won|prevails? in) (?:the |a |an |its )?(?:\w+ ){0,2}(?:lawsuit|case|appeal|ruling)\b|"
         r"\b(?:lawsuit|case|probe|investigation) (?:was |is |gets? )?(?:dismissed|dropped|closed)\b|"
         r"\b(?:dismiss(?:es|ed)|clos(?:es|ed|ing)|drops?|dropped) (?:the |a |an |its )?(?:\w+ )?(?:lawsuit|probe|investigation)\b",
         0.5, "官司或调查结果对公司有利", "诉讼或调查结果"),
        (r"暴涨|大涨|涨停|飙升|\b(?:surges?|surged|soars?|soared|jumps?|jumped)\b|"
         r"\brecord (?:profit|revenue|sales)s?\b",
         0.5, "股价明显走强，市场情绪升温", "股价走势"),
        (r"立案|调查|处罚|罚款|诉讼|\b(?:probe[ds]?|investigation|penalt(?:y|ies)|lawsuits?)\b",
         -0.67, "调查或纠纷增加了经营不确定性", "调查或纠纷"),
        (r"召回|\brecalls?\b", -0.65, "召回可能增加成本并影响销售", "召回"),
        (r"下调评级|评级下调|下调|\bdowngrad(?:e[ds]?|ing)\b", -0.58, "预期下调可能给市场情绪带来压力", "预期变化"),
        (r"辞职|离任|离职|\b(?:resigns?|resigned|resignation|steps? down|stepped down)\b",
         -0.43, "管理层变动带来短期不确定性", "管理层变动"),
        (r"裁员|\b(?:layoffs?|lays? off|laid off|laying off)\b",
         -0.55, "裁员消息可能反映经营压力", "人员调整"),
        (r"\bbeat\b", 0.57, "表现超出预期可能改善市场情绪", "预期变化"),
        (r"\bmiss(?:es|ed)?\b", -0.57, "落空的预期可能影响市场情绪", "预期变化"),
    )
)
_CONTEXT_ENDS = re.compile(r"[，。！？；：,.!?;:\n]|(?:但(?:是)?|然而|并且|同时)|\b(?:but|although|however|while)\b", re.I)
_ZH_NEGATION = re.compile(
    r"终止|取消|暂停|中止|撤回|撤销|搁置|落空|被否|"
    r"并非|并未|不曾|不再|不太|尚未|未能|没有|否认|不会|未(?!来)|无(?![人线锡限论疑])|非(?![常洲农凡法])|"
    r"不(?=$|\s|大幅|明显|显著|获|预|下|上|减|增|偏)"
)
_EN_NEGATION = re.compile(r"\b(?:not(?! only\b)|never|no|denies|denied|without|fails? to|failed to|cannot|can['’]t)\b", re.I)
_ZH_FAILED_AFTER = re.compile(r"^(?:股份|计划|方案|提案|事项|项目|订单|申请)?(?:失败|落空|告吹|被否|被拒|未获通过)")
# Cancelling or withdrawing an event flips its meaning ("cancels buyback"), but only when adjacent to it.
_EN_CANCEL = re.compile(
    r"\b(?:cancel(?:s|led|ed)?|terminat(?:es|ed)|halts?|halted|suspend(?:s|ed)|scrap(?:s|ped)|abandon(?:s|ed)|"
    r"withdr(?:aws?|ew)|shelv(?:es|ed))\b", re.I
)
_BOOST = re.compile(r"大幅|明显|显著|远超|远低于|强劲|\b(?:sharply|significantly|substantially|strongly|widely)\b", re.I)
_SOFTEN = re.compile(r"小幅|略微|稍微|轻微|\b(?:slightly|modestly|marginally|mildly)\b", re.I)


def _context_weight(text: str, start: int, end: int) -> tuple[float, bool]:
    before = _CONTEXT_ENDS.split(text[max(0, start - 45):start])[-1]
    after = _CONTEXT_ENDS.split(text[end:end + 25], maxsplit=1)[0]
    english_before = " ".join(before.split()[-4:])
    negations = (
        len(_ZH_NEGATION.findall(before[-8:])) + len(_EN_NEGATION.findall(english_before))
        + len(_EN_CANCEL.findall(" ".join(before.split()[-3:])))
        + bool(_ZH_FAILED_AFTER.match(text[end:end + 8]))
    )
    reversed_polarity = negations % 2 == 1
    context = before[-12:] + " " + after[:12]
    degree = 1.23 if _BOOST.search(context) else 0.65 if _SOFTEN.search(context) else 1.0
    return (-0.65 if reversed_polarity else 1.0) * degree, reversed_polarity


def _sentiment(news: RawNews) -> tuple[float, str]:
    evidence: dict[tuple[int, bool], tuple[float, str]] = {}
    for value, weight in ((news.title, 1.0), (news.summary, 0.7)):
        text = _text(value)
        covered: set[int] = set()
        for index, rule in enumerate(_SENTIMENT_RULES):
            for match in rule.pattern.finditer(text):
                positions = range(*match.span())
                if not covered.isdisjoint(positions):
                    continue
                covered.update(positions)
                multiplier, reversed_polarity = _context_weight(text, *match.span())
                strength = clamp(rule.value * multiplier * weight, -0.95, 0.95)
                phrase = f"{rule.topic}的变化可能影响市场预期" if reversed_polarity else rule.phrase
                key = index, reversed_polarity
                if abs(strength) > abs(evidence.get(key, (0.0, ""))[0]):
                    evidence[key] = strength, phrase
    positive = 1.0 - prod(1.0 - score for score, _ in evidence.values() if score > 0.0)
    negative = 1.0 - prod(1.0 + score for score, _ in evidence.values() if score < 0.0)
    sentiment = round(positive - negative, 4)
    phrases = [(abs(score), phrase) for score, phrase in evidence.values() if score * sentiment > 0.0]
    return sentiment, max(phrases, default=(0.0, ""))[1]


_TOPICS = {
    "earnings": "业绩变化",
    "management": "管理层变动",
    "product": "产品或项目进展",
    "policy": "政策或监管进展",
    "m&a": "并购进展",
    "macro": "宏观经济消息",
}


def community_novelty(novelty: float, discussions: int) -> float:
    # Leave headroom for repeat discussions even when the headline is entirely new.
    return novelty * (0.75 + 0.05 * min(3, max(0, discussions - 1)))


def rumor_text(
    signal: Signal, event_type: str | None = None, *, community_discussions: int = 0,
) -> tuple[str, str]:
    topic = _TOPICS.get(event_type, "相关消息")
    direction = {"利好": "市场情绪可能转好", "利空": "市场情绪可能承压", "观望": "市场情绪的变化仍不明确"}[signal]
    if community_discussions > 1:
        reason = COMMUNITY_DISCUSSION_REASON
    else:
        reason = f"{topic}仍待证实" if signal == "观望" else f"传闻仍待证实，若属实，{direction}"
    analysis = (
        f"目前关于{topic}的说法仍待证实。"
        f"如果后续得到证实，{direction}。"
        "实际影响范围仍有不确定性，可关注正式披露。"
    )
    return reason, analysis


def uncertain_impact_text() -> tuple[str, str]:
    return (
        "股票影响方向仍不明确",
        "对股价和公司盈利的影响仍有不确定性。可关注后续经营数据和股价表现。",
    )


_QUOTE_UP = re.compile(
    r"涨|漲|走高|走强|上行|\b(?:up|rises?|rose|gain\w*|rall\w*|climb\w*|surge\w*|soar\w*|jump\w*|edges? higher)\b",
    re.I,
)
_QUOTE_DOWN = re.compile(
    r"跌|走低|走弱|下挫|下滑|回落|回吐|重挫|跳水|"
    r"\b(?:down|fall\w*|fell|lost|drop\w*|slid\w*|dip\w*|declin\w*|sink\w*|sank|slump\w*|tumble\w*|"
    r"plunge\w*|sell[- ]?off|edges? lower)\b",
    re.I,
)
_EXPORT_RESTRICTIONS = re.compile(
    r"出口(?:管制|限制|禁令|禁运)|实体清单|\b(?:export (?:controls?|restrictions?|bans?)|entity list)\b", re.I
)
_CHIP_EXPORT_CONTEXT = re.compile(
    r"芯片|晶片|半导体|英伟达|\b(?:chips?|semiconductors?|nvidia|nvda|h100|h200|h20|b200)\b", re.I
)
_DOMESTIC_SUBSTITUTION = re.compile(
    r"国产替代|國產替代|本土替代|\b(?:domestic|chinese|local) (?:substitutes?|alternatives?|chipmakers?)\b", re.I
)
_CHIP_ALTERNATIVES = frozenset({
    "688981.SH", "00981.HK", "002371.SZ", "603986.SH", "01347.HK",
    "688256.SH", "603019.SH", "000977.SZ",
})
_DILUTIVE_GRANT = re.compile(
    r"每股\s*(?:0\.01\s*(?:美元|元)?|[一1]\s*美分)|"
    r"\b(?:(?:\$0\.01|(?:1|one)[- ]cent) (?:a|per) share|for a penny each)\b",
    re.I,
)
_SHARE_GRANT = re.compile(
    r"(?:万|萬|亿|億)股|\b(?:million|billion) (?:[a-z][a-z0-9.-]* ){0,2}shares\b", re.I
)
_EQUITY_OUTLOOK = re.compile(
    r"(?:股价|股價).{0,10}(?:这一水平|這一水平|这个价格|這個價格)|"
    r"\bwill (?:trade at|hit|reach) this (?:price|level)\b",
    re.I,
)
_QUOTE_CONTEXT_START = re.compile(r"\s+(?:as|amid|after|on the heels of)\s+|之际|之下", re.I)
_QUOTE_LATEST = re.compile(r",?\s+\bthen\b\s+|随后|隨後|接着|接著", re.I)
_MOVE_CLAUSES = re.compile(r"[;；。!?！？]|[，,](?![0-9])|\s+\b(?:while|whereas)\b\s+|而(?=[\u3400-\u9fff])", re.I)
_MARKET_MOVE_PHRASE = re.compile(r"\b(?:edges? (?:higher|lower)|double[- ]digits)\b|涨停|跌停|走高|走低", re.I)
_MOVE_SUBJECT_TAIL = re.compile(
    r"(?:[\s.)）'’]|(?:shares?|stock|is|are|was|were|also|s)\b|股价|股價|股票|盘中|盤中)*", re.I
)
_MOVE_CONTINUATION = re.compile(r"\s*(?:then|随后|隨後|接着|接著)\s*", re.I)
_MIXED_POSITIVE = re.compile(r"受益|利好|获益|\b(?:benefits?|beneficiaries|tailwinds?)\b", re.I)
_MIXED_NEGATIVE = re.compile(r"利空|承压|受损|\b(?:headwinds?|adversely affects?|adverse impact)\b", re.I)


def _quote_sentiment(news: RawNews) -> tuple[float, str]:
    title, *_ = _fact_clauses(news)
    if _EQUITY_OUTLOOK.search(title):
        return 0.0, "股价展望取决于后续公司业绩"
    primary = _QUOTE_CONTEXT_START.split(title, maxsplit=1)[0]
    latest = _QUOTE_LATEST.split(primary)[-1]
    up, down = _QUOTE_UP.search(latest), _QUOTE_DOWN.search(latest)
    # A roundup of mixed moves has no single direction.
    if bool(up) == bool(down):
        return 0.0, "报价变动对基本面的影响尚不明确"
    if up:
        return 0.32, "报价走高，基本面影响仍需观察"
    return -0.32, "报价走低，基本面影响仍需观察"


def directional_override(
    news: RawNews, refs: list[InstrumentRef], links: ItemAssociations,
    *, quote_only: bool = False,
) -> tuple[list[InstrumentRef], Signal, float, str, str] | None:
    if links.mixed_market_moves:
        rising, falling = map("、".join, links.mixed_market_moves)
        return (
            refs, "观望", 0.0, "报道涉及的公司股价涨跌不一",
            f"报道中{rising}股价走高，{falling}股价走低。对各家公司经营的影响仍有不确定性。",
        )
    if quote_only:
        return None
    title, summary = _text(news.title), _text(news.summary)
    text = f"{title} {summary}"
    if refs and _DILUTIVE_GRANT.search(text) and _SHARE_GRANT.search(text):
        return (
            refs, "观望", 0.0, "极低价大额股权安排存在摊薄风险",
            "如果相关股权按条件归属，现有股东可能被摊薄。客户合作也可能增加收入，净影响取决于归属条件和订单兑现。",
        )
    if not (_EXPORT_RESTRICTIONS.search(text) and _CHIP_EXPORT_CONTEXT.search(text)):
        if len(links.mentioned) > 1 and _MIXED_POSITIVE.search(text) and _MIXED_NEGATIVE.search(text):
            return (
                refs, "观望", 0.0, "消息对不同公司的影响方向不同",
                "相关新闻中有公司可能受益，也有公司可能承压。实际影响取决于各自的业务敞口和事件后续进展。",
            )
        return None
    direct = {ref.instrument_id for ref in links.mentioned}
    inferred_alternatives = set(links.theme_ids()) & _CHIP_ALTERNATIVES
    kept = [ref for ref in refs if ref.instrument_id in direct or ref.instrument_id not in inferred_alternatives]
    if not kept:
        if "NVDA.US" in links.theme_ids():
            kept = [InstrumentRef("NVDA.US", _HEURISTIC_THEME_RELEVANCE)]
    alternatives = direct & _CHIP_ALTERNATIVES
    if _DOMESTIC_SUBSTITUTION.search(text) and direct - alternatives and alternatives:
        return (
            kept, "观望", 0.0, "出口受限与国产替代的影响方向不同",
            "出口受限可能压缩相关供应商的销售。国产替代厂商可能获得新增订单，仍取决于政策范围和实际供货能力。",
        )
    if (not alternatives and any(ref.instrument_id == "NVDA.US" for ref in kept)):
        return (
            kept, "利空", -0.55, "出口限制可能压缩相关芯片销售",
            "相关客户如被纳入管制，芯片供应商可能失去部分订单。实际影响取决于限制范围、执行时间和替代销售能力。",
        )
    return kept, "观望", 0.0, *uncertain_impact_text()


def evaluate(
    news: RawNews,
    matcher: EntityMatcher,
    recent_titles: Sequence[str] | None,
    now: datetime,
) -> ScoreResult:
    links = matcher.associate(news)
    refs = links.references()
    is_rumor, verification, credibility, source_cred = source_assessment(news)
    quote_only, material = market_context(news, has_direct=bool(links.mentioned))
    event_type = "other" if quote_only else material or _event_type(news, is_rumor)
    sentiment, phrase = _quote_sentiment(news) if quote_only else _sentiment(news)
    signal: Signal = "利好" if sentiment >= NEUTRAL_SENTIMENT else (
        "利空" if sentiment <= -NEUTRAL_SENTIMENT else "观望"
    )
    override = directional_override(news, refs, links, quote_only=quote_only)
    if override is not None:
        refs, signal, sentiment, reason, analysis = override
    elif signal == "观望":
        reason, analysis = uncertain_impact_text()
    elif quote_only:
        reason = phrase
        analysis = f"{phrase}。价格波动的延续性仍有不确定性，可关注后续公司披露。"
    elif not links.mentioned and refs:
        reason = "相关公司的盈利预期可能受影响"
        analysis = "变化可能影响相关公司的收入或成本。实际影响取决于相关业务占比和变化能否持续，仍有不确定性。"
    else:
        reason = phrase
        analysis = f"{phrase}。实际影响仍有不确定性，可关注后续披露和市场反应。"
    novelty = novelty_score(news.title, recent_titles)
    if is_rumor:
        reason, analysis = rumor_text(signal, event_type, community_discussions=news.community_discussions)
        if news.source_type == "social" or news.community_discussions:
            novelty = community_novelty(novelty, news.community_discussions)
    elif secondary_rumor := partial_rumor(news):
        analysis += partial_rumor_sentence(secondary_rumor)
    breakdown = ScoreBreakdown(
        sentiment_strength=min(abs(sentiment), QUOTE_MAX_STRENGTH) if quote_only else abs(sentiment),
        novelty=novelty,
        source_cred=source_cred,
        reaction=None,
        recency=recency_score(news.published_at, now),
        quote_only=quote_only,
        direct_fundamental=bool(links.mentioned and material and not is_rumor),
        low_information_qa=low_information_qa(news.title, news.summary),
    )
    return ScoreResult(
        news_id=news.id,
        title_zh=clean_title(news.title),
        signal=signal,
        reason=reason,
        analysis=analysis,
        instruments=refs,
        is_rumor=is_rumor,
        verification_status=verification,
        credibility=credibility,
        sentiment=sentiment,
        breakdown=breakdown,
        impact_score=impact_score(breakdown, has_instruments=bool(refs)),
        model_version=HEURISTIC_VERSION,
        event_type=event_type,
    )
