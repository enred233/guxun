"""The model supplies the meaning. Local checks bind its decision to a source and a claim."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .entity_aliases import HEADLINE_ALIASES


_UPDATE = r"(?:（更新）|\(更新\))"
_PREFIX = re.compile(rf"^(?:(?:传闻|傳聞|网传|網傳|据传|據傳|据称|據稱|据报道|據報道|据知情人士|據知情人士)\s*[:：]\s*|{_UPDATE}\s*)+")
_OPEN_QUESTION = re.compile(r"[?？]|问询|詢問|询问|要求.{0,8}核实|待核实|是否属实")
_FILING_SOURCES = frozenset({
    "公司公告", "官方公告", "东方财富公告", "东财公告", "交易所", "交易所披露", "交易所公告",
    "上交所", "深交所", "北交所", "上交所公告", "深交所公告", "北交所公告",
    "上海证券交易所", "深圳证券交易所", "北京证券交易所", "港交所", "港交所公告", "港交所披露易",
    "香港交易所", "披露易", "hkex", "hkexnews", "巨潮", "巨潮资讯", "巨潮资讯网", "cninfo",
    "公司ir", "公司 ir", "公司投资者关系", "投资者关系", "investor relations",
})
_INQUIRY = re.compile(r"问询|問詢|询问|詢問|来函|來函|(?:要求|请|請).{0,12}(?:核实|核實)|"
                      r"尚未(?:答复|回复)|记者转述|記者轉述|媒体(?:报道|说法)摘录")
_MEDIA_QUESTIONS = re.compile(r"(?:媒体问询|媒體問詢)(?!函)")
_REPLY_FILING = re.compile(r"(?:问询函?|询问|来函)(?:的|之)?(?:答复|回复)|(?:答复|回复).{0,16}(?:问询函?|来函)")
_ISSUER_REPLY = re.compile(r"(?:^|(?<=[。；;！？\n]))\s*(?:本?公司|发行人)(?:答复|回复)(?:如下)?[：:。]\s*")
_NEXT_QUESTION = re.compile(r"(?:^|(?<=[。；;！？\n]))\s*(?:问题|提问|问)[一二三四五六七八九十\d]*[：:]")
# Catalog entries also associate people and brands with stocks for scoring.
# They cannot stand in for the legal issuer of a disclosure.
_RELATED_NAMES = {"曾毓群", "马化腾", "王兴", "雷军", "黄仁勋", "黃仁勳", "Jensen Huang",
                  "Tim Cook", "库克", "马斯克", "Elon Musk", "Temu"}


def normalize_claim(text: str) -> str:
    return _PREFIX.sub("", text.strip()).rstrip("。").strip()


def issuer_aliases(instruments=()):
    names = {key: set(values) - _RELATED_NAMES for key, values in HEADLINE_ALIASES.items()}
    for instrument_id, aliases in instruments:
        names.setdefault(instrument_id, set()).update(name for name in aliases if name and name not in _RELATED_NAMES)
    return names


@dataclass(frozen=True)
class ClaimSubject:
    ids: frozenset[str]
    names: frozenset[str]
    action: str

    @classmethod
    def from_claim(cls, claim, catalog):
        claim = normalize_claim(claim)
        prefix = max((name for names in catalog.values() for name in names if claim.startswith(name)),
                     default="", key=len)
        issuers = frozenset(key for key, names in catalog.items() if prefix in names)
        names = frozenset(name for key in issuers for name in catalog[key])
        return cls(issuers, names, claim[len(prefix):].strip())

    def variants(self):
        return {name + self.action for name in self.names} or {self.action}

    def subjects(self, hints, author=None):
        if (len(hints) == 1 and hints[0] in self.ids) or author in self.names:
            return self.names | {"本公司"}
        return self.names


def mentions_claim(claim: str, text: str, hints, subject: ClaimSubject, author=None) -> bool:
    """Require literal assertion terms, preserving their order, period, amount and object."""
    if not claim:
        return False
    if normalize_claim(claim) in text:
        return True
    return bool(subject.action and any(
        re.search(re.escape(name) + r"[^，,；;。！？!?\n]{0,24}" + re.escape(subject.action), text)
        for name in subject.subjects(hints, author)))


def _evidence_passages(title: str, summary: str):
    article = title + "\n" + summary
    if not _INQUIRY.search(article):
        yield article
    elif not _INQUIRY.search(title) and not _INQUIRY.search(_MEDIA_QUESTIONS.sub("", summary)):
        # An independent filing headline can precede background on press questions.
        yield title
    elif _REPLY_FILING.search(title) and not re.search(r"(?:^|[；;])\s*问询函\s*[；;]", summary):
        # A response may quote the incoming letter. Search only the issuer's
        # explicitly marked answer, up to the next question or attribution.
        for section in _ISSUER_REPLY.split(summary)[1:]:
            answer = _NEXT_QUESTION.split(section, maxsplit=1)[0]
            if not _INQUIRY.search(answer):
                yield answer


def _supports_verdict(quote: str, subject: ClaimSubject, hints, status: str, author) -> bool:
    """Check the scope of the supplied verdict. Ambiguous phrasing stays open."""
    if not subject.names or not subject.action or (hints and subject.ids.isdisjoint(hints)):
        return False
    issuer = "(?:" + "|".join(re.escape(name) for name in subject.subjects(hints, author)) + ")"
    action = re.escape(subject.action)
    # Keep issuer, predicate and complete object together. In particular an
    # arbitrary gap here could contain a different issuer, period or negation.
    attribution = rf"(?:{_UPDATE}\s*)?(?:公告显示[：:]?)?"
    filing = r"(?:公告|披露|声明|澄清)?[：:]?"
    if status == "confirmed":
        assertion = rf"{issuer}{filing}(?:正式|明确|已)?(?:确认|证实)?{action}(?:已?获(?:得)?(?:确认|证实))?"
    else:
        negative = r"(?:不属实|不实|不符合事实)"
        assertion = (rf"{issuer}{filing}(?:(?:正式|明确)?(?:否认|未筹划){action}|"
                     rf"{action}(?:的(?:传闻|消息))?{negative}|"
                     rf"{action}[，,\n]\s*(?:本?公司)?(?:回应|澄清)(?:称|[：:])?[“「\"]?{negative}[”」\"]?)")
    pattern = attribution + assertion + r"[。.]?"
    # A title and lede sometimes repeat the assertion. Keep the full quote for
    # a title answered by the lede, and accept a repeated, self-contained lede.
    if re.fullmatch(pattern, quote.strip()):
        return True
    headline, newline, lede = quote.partition("\n")
    return bool(newline and headline.rstrip("。.") in subject.variants() and re.fullmatch(pattern, lede.strip()))


@dataclass(frozen=True)
class ClaimAssessment:
    claim: str
    status: str
    evidence_quote: str
    evidence_source_type: str
    confidence: int

    @classmethod
    def parse(cls, row: dict) -> ClaimAssessment:
        claim, quote = row["claim"], row["evidence_quote"]
        status, source, confidence = row["status"], row["evidence_source_type"], row["confidence"]
        if (not isinstance(claim, str) or len(claim) > 240 or not isinstance(quote, str)
                or status not in ("unverified", "confirmed", "denied") or source not in ("official", "news", "other")
                or type(confidence) is not int or not 0 <= confidence <= 100
                or (status != "unverified" and not claim.strip())):
            raise ValueError("Invalid claim assessment")
        return cls(normalize_claim(claim), status, quote.strip(), source, confidence)

    def resolution(self, source_type: str, title: str, summary: str, hints=(), catalog=None, *,
                   source_name: str, author: str | None) -> str | None:
        if (self.status == "unverified" or self.confidence < 80 or source_type != "official"
                or source_name.strip().casefold() not in _FILING_SOURCES
                or self.evidence_source_type != "official" or not self.evidence_quote):
            return None
        quote = self.evidence_quote
        catalog = catalog if catalog is not None else issuer_aliases()
        subject = ClaimSubject.from_claim(self.claim, catalog)
        headline_issuer = ClaimSubject.from_claim(title, catalog)
        if (hints and (len(hints) != 1 or hints[0] not in subject.ids)
                or author and author.strip() not in subject.names
                or headline_issuer.ids and subject.ids.isdisjoint(headline_issuer.ids)
                or not (author or hints or headline_issuer.ids)):
            return None
        article = title + "\n" + summary
        bare_headline = normalize_claim(quote) == normalize_claim(title) and summary.strip()
        if normalize_claim(quote).rstrip(".") in subject.variants() and (
                self.status == "denied" or bare_headline or _OPEN_QUESTION.search(article)):
            return None
        # A substring cut out of an attribution or question is not a quotation of
        # that assertion. Retain the surrounding sentence's scope and punctuation.
        boundary = r"(?:^|(?<=[\n。！？!?；;]))"
        end = r"(?=$|[\n。；;]|[，,](?:同时|另外|并且))" if quote[-1] not in "。！？!?；;" else ""
        pattern = re.compile(boundary + re.escape(quote) + end)
        if _supports_verdict(quote, subject, hints, self.status, author) and any(
                pattern.search(passage) for passage in _evidence_passages(title, summary)):
            return self.status
        return None
