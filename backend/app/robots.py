"""RFC 9309 path rules for a single crawler product token."""
import re
from dataclasses import dataclass
from string import ascii_letters, digits
from urllib.parse import urlsplit

_ESCAPE = re.compile(r"%([0-9a-fA-F]{2})")
_UNRESERVED = frozenset(ascii_letters + digits + "-._~")


def _decode_unreserved(value: str) -> str:
    def octet(match: re.Match[str]) -> str:
        char = chr(int(match[1], 16))
        return char if char in _UNRESERVED else match[0].upper()

    return _ESCAPE.sub(octet, value)


def _encode_reserved(value: str, keep: str) -> str:
    allowed = _UNRESERVED | frozenset(keep)
    encoded: list[str] = []
    for char in value:
        if char in allowed:
            encoded.append(char)
        else:
            encoded.extend(f"%{byte:02X}" for byte in char.encode("utf-8"))
    return "".join(encoded)


def _normalize(path: str) -> str:
    decoded = _decode_unreserved(path)
    path_part, separator, query = decoded.partition("?")
    # Keep path slashes and robots wildcards literal; encode remaining reserved octets,
    # including ":" and "/" inside the query so both Figure 4 forms compare equal.
    normalized = _encode_reserved(path_part, "/*%")
    if separator:
        normalized += "?" + _encode_reserved(query, "&=*%")
    return normalized


def _matches(pattern: str, target: str) -> bool:
    anchored = pattern.endswith("$")
    parts = pattern.removesuffix("$").split("*")
    first = parts[0]
    if len(parts) == 1:
        return target == first if anchored else target.startswith(first)
    if not target.startswith(first):
        return False

    # Reserve an anchored suffix, then find successive literal pieces without backtracking.
    start, end = len(first), len(target)
    if anchored:
        suffix = parts.pop()
        end -= len(suffix)
        if end < start or not target.endswith(suffix):
            return False
    for piece in parts[1:]:
        position = target.find(piece, start, end)
        if position < 0:
            return False
        start = position + len(piece)
    return True


@dataclass(frozen=True)
class RobotsRules:
    rules: tuple[tuple[str, bool], ...]

    @classmethod
    def parse(cls, text: str, user_agent: str) -> "RobotsRules":
        product = user_agent.partition("/")[0].lower()
        groups: dict[str, list[tuple[str, bool]]] = {}
        agents: set[str] = set()
        saw_rule = False
        for line in text.removeprefix("﻿").splitlines():
            field, separator, value = line.partition("#")[0].partition(":")
            if not separator:
                continue
            field, value = field.strip().lower(), value.strip()
            if field == "user-agent":
                if saw_rule:
                    agents.clear()
                    saw_rule = False
                agent = value.lower()
                if agent in {product, "*"}:
                    agents.add(agent)
                    groups.setdefault(agent, [])
            elif field in {"allow", "disallow"}:
                saw_rule = True
                if agents and value and (value.startswith("/") or value.startswith("*")):
                    pattern = _normalize(value.removesuffix("$").replace("$", "%24"))
                    rule = (pattern + ("$" if value.endswith("$") else ""), field == "allow")
                    for agent in agents:
                        groups[agent].append(rule)
        return cls(tuple(groups.get(product, groups.get("*", []))))

    def allows(self, url: str) -> bool:
        parsed = urlsplit(url)
        path = parsed.path or "/"
        if "?" in url.partition("#")[0]:
            path += "?" + parsed.query
        target = _normalize(path.replace("*", "%2A").replace("$", "%24"))
        if target == "/robots.txt":
            return True
        # Tuple ordering selects the longest matching rule, then Allow on a tie.
        matches = ((len(pattern), allow) for pattern, allow in self.rules if _matches(pattern, target))
        _, allowed = max(matches, default=(0, True))
        return allowed
