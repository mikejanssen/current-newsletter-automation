from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import hashlib
import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Iterable
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from .state import RunState, load_state, save_state
from .slack import post_to_slack, SlackMessage, SlackPostError


USER_AGENT = "Mozilla/5.0 (compatible; CurrentRSSWatch/1.0; +https://current.org)"
SLACK_BATCH_CHARS = 3900
TRACKING_QUERY_KEYS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "gclid",
    "fbclid",
    "mc_cid",
    "mc_eid",
}

CORE_KEYWORDS = [
    "public broadcasting",
    "public media",
    "public television",
    "public radio",
]

WEAK_BRAND_KEYWORDS = [
    "pbs",
    "npr",
    "oeta",
]

CORE_KEYWORDS.extend(WEAK_BRAND_KEYWORDS)

HIGH_SIGNAL_TERMS = [
    "license renewal",
    "station sale",
    "merger",
    "merge",
    "layoff",
    "cuts",
    "funding",
    "federal funding",
    "defund",
    "ceo",
    "gm",
    "general manager",
    "board",
    "board chair",
    "publicly funded broadcasting",
    "veto",
    "vetoes",
    "vetoed",
]

OWNERSHIP_DISPOSITION_TERMS = [
    "sale",
    "sell",
    "selling",
    "buyer",
    "acquire",
    "acquisition",
    "assign license",
    "assignment of license",
    "license transfer",
    "transfer the license",
    "transfer of control",
]

COMMENTARY_TERMS = [
    "commentary",
    "opinion",
    "analysis",
    "editorial",
    "column",
    "argue",
    "argues",
    "case for",
    "case against",
]

PUBLIC_MEDIA_POLICY_TERMS = [
    "editorial independence",
    "local journalism",
    "local news",
    "public service media",
    "federal funding",
    "state funding",
    "public funding",
    "publicly funded broadcasting",
    "funding cuts",
    "rescission",
    "license",
    "fcc",
    "board",
    "governance",
]

PUBLIC_MEDIA_LEGAL_DISPUTE_TERMS = [
    "lawsuit",
    "sue",
    "sues",
    "sued",
    "suing",
    "filed suit",
    "files suit",
    "legal action",
    "court filing",
    "station claims",
    "station alleges",
]

# Temporary reporting priorities for the active WOUB/Mark Brewer records story.
# Keep these narrow so routine WOUB programming, sports, and culture posts retain
# their normal scores.
ACTIVE_REPORTING_WOUB_TERMS = PUBLIC_MEDIA_LEGAL_DISPUTE_TERMS + [
    "sexual harassment",
    "sexual misconduct",
    "harassment",
    "misconduct",
    "resign",
    "resigns",
    "resigned",
    "resignation",
    "general manager",
]

PUBLIC_MEDIA_OPERATOR_SELECTION_TERMS = [
    "franchise",
    "take over",
    "takes over",
    "run",
    "operate",
    "operator",
    "compete",
    "competes",
    "competing",
    "competitive bidding",
    "bidding process",
    "proposal",
    "proposals",
    "bid",
    "bids",
    "rfp",
]

PUBLIC_MEDIA_RESCUE_GOVERNANCE_TERMS = [
    "save",
    "saves",
    "saved",
    "rescue",
    "rescues",
    "rescued",
    "preserve",
    "preserves",
    "preserved",
    "keep alive",
    "governor",
    "governors",
    "legislature",
    "legislative",
    "lawmakers",
    "statehouse",
]

MANAGEMENT_CHANGE_TERMS = [
    "gm",
    "manager",
    "managers",
    "co-manager",
    "co-managers",
    "general manager",
    "board chair",
    "chair",
    "leadership",
    "leadership team",
]

LEADERSHIP_APPOINTMENT_TERMS = [
    "appoint",
    "appoints",
    "appointed",
    "name",
    "names",
    "named",
    "hire",
    "hires",
    "hired",
    "succeed",
    "succeeds",
    "succeeded",
    "promote",
    "promotes",
    "promoted",
]

DEPARTURE_TERMS = [
    "leave",
    "leaves",
    "left",
    "retire",
    "retires",
    "retiring",
    "retirement",
    "resign",
    "resigns",
    "resigned",
    "step down",
    "stepping down",
    "departure",
    "departs",
    "departed",
    "departing",
    "exit",
    "exits",
    "out",
]

STATION_TURMOIL_TERMS = [
    "leadership",
    "employees",
    "escalation",
    "future at stake",
    "sound the alarm",
    "staff sound the alarm",
    "could lose",
    "flagship station",
    "flagship npr station",
    "flagship public radio station",
    "staff warn",
    "warn",
    "uncertainty",
    "turmoil",
    "crisis",
    "walkout",
    "vote of no confidence",
]

STATION_OPERATION_TERMS = [
    "local news",
    "newscast",
    "newscasts",
    "newsroom",
    "lineup",
    "program",
    "programs",
    "programming",
    "schedule",
    "studio",
    "studios",
    "broadcast center",
    "production center",
    "remote",
    "remotely",
]

OPERATION_DISRUPTION_TERMS = [
    "close",
    "closes",
    "closing",
    "closure",
    "shut",
    "shuts",
    "shutdown",
    "remote",
    "remotely",
    "end",
    "ends",
    "ending",
    "cut",
    "cuts",
    "cutting",
    "drop",
    "drops",
    "dropping",
    "dropped",
    "move",
    "moves",
    "moving",
    "prune",
    "prunes",
    "pruned",
    "remove",
    "removes",
    "removed",
]

NETWORK_DISAFFILIATION_TERMS = [
    "drop",
    "drops",
    "dropping",
    "dropped",
    "cut ties",
    "cuts ties",
    "end affiliation",
    "ends affiliation",
    "ending affiliation",
    "discontinue affiliation",
    "discontinues affiliation",
    "discontinuing affiliation",
    "disaffiliate",
    "disaffiliates",
    "disaffiliation",
]

NETWORK_DISAFFILIATION_PATTERNS = [
    # Direct actions: "drops NPR", "leaving PBS", "disaffiliates from PBS".
    re.compile(
        r"\b(?:drop(?:s|ped|ping)?|leave(?:s)?|leaving|left|disaffiliat(?:e|es|ed|ing))\b"
        r"(?:\W+\w+){0,4}\W+\b(?:pbs|npr)\b",
        re.IGNORECASE,
    ),
    # "ends PBS affiliation" or "discontinues its NPR membership".
    re.compile(
        r"\b(?:end(?:s|ed|ing)?|discontinu(?:e|es|ed|ing))\b"
        r"(?:\W+\w+){0,4}\W+\b(?:pbs|npr)\b"
        r"(?:\W+\w+){0,3}\W+\b(?:affiliation|membership|programming|service)\b",
        re.IGNORECASE,
    ),
    # "ends its affiliation with PBS" and similar variants.
    re.compile(
        r"\b(?:end(?:s|ed|ing)?|discontinu(?:e|es|ed|ing))\b"
        r"(?:\W+\w+){0,4}\W+\b(?:affiliation|membership|programming|service)\b"
        r"(?:\W+\w+){0,4}\W+\b(?:pbs|npr)\b",
        re.IGNORECASE,
    ),
    # Reverse construction: "PBS affiliation ends".
    re.compile(
        r"\b(?:pbs|npr)\b(?:\W+\w+){0,4}\W+"
        r"\b(?:affiliation|membership|programming|service)\b"
        r"(?:\W+\w+){0,3}\W+\b(?:end(?:s|ed|ing)?|stop(?:s|ped|ping)?)\b",
        re.IGNORECASE,
    ),
    # Programming reductions, without treating generic funding cuts as disaffiliation.
    re.compile(
        r"\bcut(?:s|ting)?\b(?:\W+\w+){0,4}\W+\b(?:pbs|npr)\b"
        r"(?:\W+\w+){0,3}\W+\b(?:programming|service|shows?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bcut(?:s|ting)?\b(?:\W+\w+){0,2}\W+\bties\b"
        r"(?:\W+\w+){0,4}\W+\b(?:pbs|npr)\b",
        re.IGNORECASE,
    ),
]

CRITICAL_TERMS = [
    "funding",
    "federal funding",
    "defund",
    "layoff",
    "cuts",
    "license renewal",
    "station sale",
    "ceo",
    "general manager",
    "board",
    "lawsuit",
    "congress",
    "state budget",
]

US_SIGNAL_TERMS = [
    "u.s.",
    "united states",
    "fcc",
    "cpb",
    "pbs",
    "npr",
    "state budget",
    "congress",
]

NON_US_SIGNAL_TERMS = [
    "armenia",
    "india",
    "malaysia",
    "zambia",
    "europe",
    "eu",
    "bbc",
    "canada",
    "australia",
    "philippines",
    "sahel",
]

ENTERTAINMENT_TERMS = [
    "tiny desk",
    "tiktok",
    "youtube",
    "threads",
    "podcast episode",
    "concert",
    "sundance",
]

NOISE_TERMS = [
    "social media",
    "influencer",
    "public relations",
    "press release",
    "wire service",
    "coupon",
    "black friday",
    "deal",
    "sponsored",
]

LOW_SIGNAL_DOMAINS = {
    "linkedin.com",
    "instagram.com",
    "facebook.com",
    "youtube.com",
    "flickr.com",
    "www.flickr.com",
    "tiktok.com",
    "www.tiktok.com",
    "twitter.com",
    "www.twitter.com",
    "x.com",
    "www.x.com",
}
SOCIAL_PUBLISHERS = {
    "facebook": "facebook.com",
    "instagram": "instagram.com",
    "linkedin": "linkedin.com",
    "threads": "threads.net",
    "tiktok": "tiktok.com",
    "twitter": "twitter.com",
    "x": "x.com",
    "youtube": "youtube.com",
}
LOW_SIGNAL_DOMAINS.update(SOCIAL_PUBLISHERS.values())

SUPPRESSED_DOMAINS = {
    "current.org",
}
STOPWORDS = {
    "a",
    "an",
    "the",
    "and",
    "or",
    "to",
    "of",
    "for",
    "on",
    "in",
    "with",
    "at",
    "by",
    "from",
    "is",
    "are",
    "be",
}

_TERM_PATTERN_CACHE: dict[str, re.Pattern[str]] = {}


@dataclass(frozen=True)
class FeedItem:
    feed_title: str
    title: str
    link: str
    summary: str
    published: datetime | None


@dataclass(frozen=True)
class RankedItem:
    item_id: str
    title: str
    link: str
    domain: str
    summary: str
    published: str | None
    score: int
    bucket: str
    reasons: list[str]
    sources: list[str]
    duplicate_count: int
    source_hint_domain: str | None


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        pass
    for candidate in [value.replace("Z", "+00:00"), value]:
        try:
            dt = datetime.fromisoformat(candidate)
            return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _text(elem: ET.Element | None) -> str:
    if elem is None:
        return ""
    return " ".join("".join(elem.itertext()).split())


def _normalize_url(url: str) -> str:
    if not url:
        return ""
    parsed = urllib.parse.urlsplit(url.strip())
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    filtered = [(k, v) for k, v in query if k.lower() not in TRACKING_QUERY_KEYS]
    filtered.sort()
    path = parsed.path.rstrip("/") or "/"
    clean = urllib.parse.urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), path, urllib.parse.urlencode(filtered), ""))
    return clean


def _headline_core(title: str) -> str:
    normalized = (title or "").strip()
    if " - " in normalized:
        normalized = normalized.rsplit(" - ", 1)[0].strip()
    normalized = normalized.lower()
    replacements = {
        "national public radio": "npr",
        "public broadcasting service": "pbs",
        "first amendment violation": "first amendment",
        "citing first amendment": "first amendment",
    }
    for old, new in replacements.items():
        normalized = normalized.replace(old, new)
    return normalized


def _title_fingerprint(title: str) -> str:
    tokens = re.findall(r"[a-z0-9]+", _headline_core(title))
    tokens = [t for t in tokens if t not in STOPWORDS]
    return " ".join(tokens[:12])


def _term_pattern(term: str) -> re.Pattern[str]:
    normalized = term.lower().strip()
    pattern = _TERM_PATTERN_CACHE.get(normalized)
    if pattern is None:
        # Match full terms only, not partial word substrings (e.g. "gm" in "Fragomen").
        pattern = re.compile(rf"(?<![a-z0-9]){re.escape(normalized)}(?![a-z0-9])")
        _TERM_PATTERN_CACHE[normalized] = pattern
    return pattern


def _has_term(text: str, term: str) -> bool:
    return bool(_term_pattern(term).search(text))


def _has_any_term(text: str, terms: Iterable[str]) -> bool:
    return any(_has_term(text, term) for term in terms)


def _has_network_disaffiliation_signal(text: str) -> bool:
    if not _has_any_term(text, ["pbs", "npr"]):
        return False
    return _has_any_term(text, NETWORK_DISAFFILIATION_TERMS) or any(
        pattern.search(text) for pattern in NETWORK_DISAFFILIATION_PATTERNS
    )


def _plain_text(value: str) -> str:
    unescaped = html.unescape(value or "")
    without_tags = re.sub(r"<[^>]+>", " ", unescaped)
    return " ".join(without_tags.split())


def _looks_like_named_person(title: str) -> bool:
    tokens = re.findall(r"\b[A-Z][a-z]+(?:[-'][A-Z][a-z]+)?\b", title)
    return len(tokens) >= 2


def _has_us_call_sign(text: str) -> bool:
    for match in re.finditer(r"\b[KW][A-Z]{2,4}(?:-(?:FM|TV|DT|AM|LP|LD|CD))?\b", text):
        token = match.group(0)
        if token in {"WKRP"}:
            continue
        return True
    return False


def _load_station_names(path: Path) -> frozenset[str]:
    names = set()
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            name = (row.get("Grantee Name") or "").strip()
            call_sign = re.fullmatch(r"([KW][A-Z]{2,4})(?:-(?:FM|TV|DT|AM|LP))?", name)
            if call_sign:
                names.add(call_sign[1])
            elif _has_any_term(name.lower(), CORE_KEYWORDS + ["community radio"]):
                names.add(name.lower())
    if not names:
        raise ValueError(f"No public station names found in {path}")
    return frozenset(names)


def _matches_station(text: str, names: frozenset[str]) -> bool:
    for match in re.finditer(r"\b[KW][A-Z]{2,4}\b", text):
        if match[0] in names:
            return True
    return _has_any_term(text.lower(), (name for name in names if not name.isupper()))


def _is_public_media_commentary(text: str) -> bool:
    has_public_media = _has_any_term(text, CORE_KEYWORDS[:4] + WEAK_BRAND_KEYWORDS)
    has_commentary = _has_any_term(text, COMMENTARY_TERMS)
    has_policy_or_operation = _has_any_term(text, PUBLIC_MEDIA_POLICY_TERMS + CRITICAL_TERMS)
    return has_public_media and (has_commentary or has_policy_or_operation)


def _iter_outline_nodes(root: ET.Element) -> Iterable[ET.Element]:
    for node in root.findall(".//outline"):
        if node.get("xmlUrl"):
            yield node


def load_feed_urls_from_opml(opml_path: Path) -> list[tuple[str, str]]:
    root = ET.fromstring(opml_path.read_text(encoding="utf-8"))
    feeds: list[tuple[str, str]] = []
    seen: set[str] = set()
    for node in _iter_outline_nodes(root):
        url = (node.get("xmlUrl") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        title = (node.get("title") or node.get("text") or url).strip()
        feeds.append((title, url))
    return feeds


def load_feed_urls_from_opml_files(opml_paths: Iterable[Path]) -> list[tuple[str, str]]:
    feeds: list[tuple[str, str]] = []
    seen: set[str] = set()
    for opml_path in opml_paths:
        for title, url in load_feed_urls_from_opml(opml_path):
            if url in seen:
                continue
            seen.add(url)
            feeds.append((title, url))
    return feeds


def _fetch_url(url: str, timeout_seconds: int, retries: int) -> str:
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = Request(url, headers={"User-Agent": USER_AGENT})
            with urlopen(req, timeout=timeout_seconds) as resp:  # nosec B310
                return resp.read().decode("utf-8", errors="ignore")
        except (TimeoutError, urllib.error.URLError, OSError) as err:
            last_error = err
            if attempt >= retries:
                break
            time.sleep(1.25 * (attempt + 1))
    raise RuntimeError(f"Feed fetch failed after retries: {url}") from last_error


def _choose_atom_link(entry: ET.Element) -> str:
    for link in entry.findall("{*}link"):
        rel = (link.get("rel") or "alternate").lower()
        href = (link.get("href") or "").strip()
        if href and rel == "alternate":
            return href
    for link in entry.findall("{*}link"):
        href = (link.get("href") or "").strip()
        if href:
            return href
    return ""


def _parse_feed_xml(xml_text: str, default_feed_title: str) -> list[FeedItem]:
    root = ET.fromstring(xml_text)
    if root.tag.rsplit("}", 1)[-1].lower() not in {"rss", "rdf", "feed"}:
        raise ValueError("Response is not an RSS or Atom feed")
    items: list[FeedItem] = []
    if root.tag.lower().endswith("rss") or root.tag.lower().endswith("rdf"):
        channel = root.find("./channel")
        feed_title = _text(channel.find("title")) if channel is not None else default_feed_title
        for item in root.findall(".//item"):
            title = _text(item.find("title"))
            link = _text(item.find("link"))
            summary = _text(item.find("description"))
            published = _parse_datetime(_text(item.find("pubDate")) or _text(item.find("dc:date")))
            if title or link:
                items.append(
                    FeedItem(
                        feed_title=feed_title or default_feed_title,
                        title=title or "(no title)",
                        link=link,
                        summary=summary,
                        published=published,
                    )
                )
        return items

    feed_title = _text(root.find("{*}title")) or default_feed_title
    for entry in root.findall("{*}entry"):
        title = _text(entry.find("{*}title"))
        link = _choose_atom_link(entry)
        summary = _text(entry.find("{*}summary")) or _text(entry.find("{*}content"))
        published = _parse_datetime(_text(entry.find("{*}published")) or _text(entry.find("{*}updated")))
        if title or link:
            items.append(
                FeedItem(
                    feed_title=feed_title or default_feed_title,
                    title=title or "(no title)",
                    link=link,
                    summary=summary,
                    published=published,
                )
            )
    return items


def _score_item(title: str, summary: str, domain: str, published: datetime | None,
                station_names: frozenset[str] = frozenset()) -> tuple[int, list[str]]:
    raw_text = _plain_text(f"{title} {summary}")
    text = raw_text.lower()
    title_text = title.lower()
    score = 0
    reasons: list[str] = []
    core_public_hits = [term for term in CORE_KEYWORDS[:4] if _has_term(text, term)]
    weak_brand_hits = [term for term in WEAK_BRAND_KEYWORDS if _has_term(text, term)]
    us_term_hit = _has_any_term(text, US_SIGNAL_TERMS)
    us_callsign_hit = _has_us_call_sign(raw_text)
    google_news = _canonical_domain(domain) == "news.google.com"
    story_title = title.rsplit(" - ", 1)[0] if google_news else title
    public_station_headline = _matches_station(story_title, station_names)
    public_headline = public_station_headline or _has_any_term(
        story_title.lower(), CORE_KEYWORDS[:4] + ["community radio"]
    )
    station_callsign_headline = _has_us_call_sign(story_title)
    station_operation_disruption = _has_any_term(text, STATION_OPERATION_TERMS) and _has_any_term(
        text, OPERATION_DISRUPTION_TERMS
    )

    active_brewer_hit = _has_term(text, "mark brewer") and (
        _has_term(text, "woub")
        or _has_term(text, "ohio university")
        or _has_any_term(text, ACTIVE_REPORTING_WOUB_TERMS)
    )
    if _has_term(text, "caitlin mohler") or active_brewer_hit:
        score += 10
        reasons.append("active-reporting-person")
    elif _has_term(text, "woub") and _has_any_term(text, ACTIVE_REPORTING_WOUB_TERMS):
        score += 8
        reasons.append("active-reporting-woub")

    headline = _headline_core(title)
    if _has_any_term(headline, ["wtvi", "pbs charlotte", "pbs north carolina", "pbs nc"]):
        leadership_change = _has_any_term(
            headline, MANAGEMENT_CHANGE_TERMS + ["leader", "ceo", "chief executive"]
        ) and _has_any_term(headline, DEPARTURE_TERMS + LEADERSHIP_APPOINTMENT_TERMS)
        transaction = _has_any_term(
            headline, OWNERSHIP_DISPOSITION_TERMS + ["acquires", "acquiring", "merger", "merge", "agreement to combine"]
        )
        if leadership_change or transaction:
            score += 9
            reasons.append("active-reporting-north-carolina-pbs")

    # Promote "community radio" only when it appears in headline/title with U.S. station context.
    if _has_term(title_text, "community radio"):
        us_community_station_context = us_term_hit or us_callsign_hit or _has_any_term(
            text, ["community radio station", "community radio stations"]
        )
        if us_community_station_context:
            score += 5
            reasons.append("headline:community radio")
            reasons.append("us-community-radio-context")
        elif _has_any_term(text, NON_US_SIGNAL_TERMS):
            score -= 4
            reasons.append("non-us-community-radio-context")

    for term in CORE_KEYWORDS:
        if _has_term(text, term):
            # Core public-media phrases should generally surface on their own.
            score += 4 if term in CORE_KEYWORDS[:4] else 2
            reasons.append(f"keyword:{term}")
    for term in HIGH_SIGNAL_TERMS:
        if _has_term(text, term):
            score += 2
            reasons.append(f"high-signal:{term}")
    if _is_public_media_commentary(text):
        score += 2
        reasons.append("public-media-commentary")
    if (core_public_hits or weak_brand_hits) and _has_any_term(text, PUBLIC_MEDIA_LEGAL_DISPUTE_TERMS):
        score += 6
        reasons.append("public-media-legal-dispute")
    if core_public_hits and _has_any_term(text, PUBLIC_MEDIA_OPERATOR_SELECTION_TERMS):
        score += 4
        reasons.append("public-media-operator-selection")
    if weak_brand_hits and _has_any_term(text, PUBLIC_MEDIA_RESCUE_GOVERNANCE_TERMS):
        score += 6
        reasons.append("weak-brand+rescue-governance")
    if core_public_hits and _has_any_term(text, MANAGEMENT_CHANGE_TERMS) and _has_any_term(text, DEPARTURE_TERMS):
        score += 3
        reasons.append("public-media-management-change")
    if core_public_hits and _has_any_term(text, LEADERSHIP_APPOINTMENT_TERMS) and _looks_like_named_person(title):
        score += 2
        reasons.append("public-media-leadership-appointment")
    if public_headline and station_callsign_headline and _has_any_term(headline, MANAGEMENT_CHANGE_TERMS) and _has_any_term(headline, DEPARTURE_TERMS):
        score += 5
        reasons.append("callsign+management-departure")
    if public_headline and station_callsign_headline and _looks_like_named_person(story_title) and _has_any_term(headline, DEPARTURE_TERMS):
        score += 5
        reasons.append("callsign+named-person-departure")
    if public_headline and station_callsign_headline and _has_any_term(headline, STATION_TURMOIL_TERMS):
        score += 5
        reasons.append("callsign+station-turmoil")
    if station_callsign_headline and (public_headline or core_public_hits) and _has_any_term(text, OWNERSHIP_DISPOSITION_TERMS):
        score += 6
        reasons.append("callsign+ownership-disposition")
    if weak_brand_hits and station_operation_disruption:
        score += 6
        reasons.append("weak-brand+station-operations-disruption")
    # Google News appends the publisher to titles (for example, "... put on leave - NPR").
    # Ignore that attribution when deciding whether the story itself describes disaffiliation.
    network_signal_text = _headline_core(title) if _canonical_domain(domain) == "news.google.com" else text
    network_disaffiliation = bool(weak_brand_hits) and _has_network_disaffiliation_signal(network_signal_text)
    has_station_network_context = us_callsign_hit or _has_any_term(
        network_signal_text,
        [
            "station",
            "tv",
            "university",
            "college",
            "trustees",
            "board",
            "commission",
            "licensee",
            "public television",
            "public radio",
            "affiliation",
            "membership",
            "programming",
            "service",
            "affiliate",
        ],
    )
    named_person_leaving_network = _looks_like_named_person(title) and bool(
        re.search(
            r"\b(?:leave(?:s)?|leaving|left)\b(?:\W+\w+){0,4}\W+\b(?:pbs|npr)\b",
            network_signal_text,
            re.IGNORECASE,
        )
    )
    if network_disaffiliation and named_person_leaving_network and not has_station_network_context:
        network_disaffiliation = False
    if network_disaffiliation:
        score += 8
        reasons.append("weak-brand+network-disaffiliation")
    for term in NOISE_TERMS:
        if _has_term(text, term):
            score -= 2
            reasons.append(f"noise:{term}")
    for term in ENTERTAINMENT_TERMS:
        if _has_term(text, term):
            score -= 2
            reasons.append(f"entertainment:{term}")
    if domain in LOW_SIGNAL_DOMAINS:
        score -= 2
        reasons.append("low-signal-domain")
    if re.fullmatch(r"\d{8}_\d+(?:\(\d+\))?", title.strip()):
        score -= 4
        reasons.append("likely-media-dump-title")
    strong_or_critical = _has_any_term(
        text,
        CORE_KEYWORDS[:4]
        + CRITICAL_TERMS
        + PUBLIC_MEDIA_POLICY_TERMS
        + PUBLIC_MEDIA_RESCUE_GOVERNANCE_TERMS
        + NETWORK_DISAFFILIATION_TERMS
        + ["station"],
    )
    strong_or_critical = strong_or_critical or station_operation_disruption or network_disaffiliation
    if weak_brand_hits and not strong_or_critical:
        score -= 3
        reasons.append("weak-brand-only")

    if public_station_headline:
        leadership = _has_any_term(headline, MANAGEMENT_CHANGE_TERMS + [
            "station director", "executive director", "music director", "program director",
            "director of programming", "president", "ceo", "leader", "chief executive",
            "chief strategy officer",
        ]) and _has_any_term(headline, DEPARTURE_TERMS + LEADERSHIP_APPOINTMENT_TERMS + [
            "new", "joins", "welcomes", "to become", "returns home as", "takes on expanded leadership",
        ])
        station_change = _has_any_term(headline, OWNERSHIP_DISPOSITION_TERMS + [
            "acquires", "merger", "merge", "layoff", "layoffs", "job cuts",
            "shuts down", "shutdown", "goes dark", "ends broadcasting", "ceases broadcasting",
            "funding cuts", "cuts programming", "ends local news",
        ])
        if leadership or station_change:
            score = max(8, score)
            reasons.append("public-station-operations")

    if _has_term(text, "pbs") and _has_any_term(title_text, [
        "malta independent", "times of malta", "pbs malta", "malta's pbs",
    ]) and not public_station_headline:
        score = min(4, score)
        reasons.append("malta-public-broadcaster")

    non_us_term_hit = _has_any_term(text, NON_US_SIGNAL_TERMS)
    if (core_public_hits or weak_brand_hits) and non_us_term_hit and not (
        us_term_hit or station_callsign_headline or public_station_headline
    ):
        score -= 6
        reasons.append("non-us-public-media-context")

    if not public_station_headline and _has_any_term(text, [
        "public access station", "public access television", "public access cable",
        "public-access station", "public-access television", "public-access cable",
        "public, educational and government programming",
    ]):
        score = min(4, score)
        reasons.append("public-access-cable")

    if " - " in title_text:
        head, tail = title_text.rsplit(" - ", 1)
        if _has_any_term(tail, CORE_KEYWORDS[:4]) and not _has_any_term(head, CORE_KEYWORDS[:4]) and not strong_or_critical:
            score -= 3
            reasons.append("attribution-only-core-term")

    if score >= 8:
        bucket = "high"
    elif score >= 5:
        bucket = "maybe"
    else:
        bucket = "low"
    return score, [bucket] + reasons


def _bucket_for_score(score: int) -> str:
    if score >= 8:
        return "high"
    if score >= 5:
        return "maybe"
    return "low"


def _item_id(normalized_link: str, title: str, domain: str, published: datetime | None) -> str:
    if normalized_link:
        return normalized_link
    stamp = published.isoformat() if published else ""
    return hashlib.sha1(f"{title}|{domain}|{stamp}".encode("utf-8")).hexdigest()


def _source_hint_domain_from_title(title: str) -> str | None:
    if " - " not in title:
        return None
    tail = title.rsplit(" - ", 1)[-1].strip().lower()
    if tail in SOCIAL_PUBLISHERS:
        return SOCIAL_PUBLISHERS[tail]
    if re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", tail):
        return tail
    return None


def _is_job_listing(title: str, url: str, summary: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    if _canonical_domain(parsed.netloc) in {"publicmedia.careers", "jobs.current.org"}:
        return True
    headline = _headline_core(title)
    if _has_any_term(headline, (
        "job opening", "job openings", "job opportunity", "job opportunities", "job posting",
        "job vacancy", "now hiring", "apply for this job",
        "we are hiring", "we're hiring", "employment vacancy", "career opportunity",
    )) or re.search(r"\b(?:jobs? at|help wanted|position available|vacancy)\s*:", headline):
        return True
    description = _plain_text(summary).lower()
    return _has_any_term(description, ("apply for this job", "submit your application")) and _has_any_term(
        description, ("qualifications", "cover letter", "job description", "job duties"),
    )


def _canonical_domain(domain: str) -> str:
    domain = (domain or "").lower().strip()
    if domain.startswith("www."):
        return domain[4:]
    return domain


def _should_use_headline_level_dedupe(domain: str, source_hint_domain: str | None) -> bool:
    canonical_domain = _canonical_domain(domain)
    canonical_hint = _canonical_domain(source_hint_domain or "")
    return canonical_domain == "news.google.com" or canonical_hint in LOW_SIGNAL_DOMAINS


def dedupe_and_rank(
    items: list[FeedItem],
    since: datetime,
    include_seen: bool,
    seen_ids: set[str],
    max_items: int,
    max_item_age_days: int,
    station_names: frozenset[str] = frozenset(),
) -> tuple[list[RankedItem], list[RankedItem], dict[str, int]]:
    dedup: dict[str, dict] = {}
    now = datetime.now(timezone.utc)

    for raw in items:
        published = raw.published
        if published and published < since:
            continue
        if max_item_age_days > 0 and published and published < (now - timedelta(days=max_item_age_days)):
            continue
        normalized_link = _normalize_url(raw.link)
        domain = urllib.parse.urlsplit(normalized_link or raw.link).netloc.lower()
        if _canonical_domain(domain) in SUPPRESSED_DOMAINS or _is_job_listing(raw.title, normalized_link, raw.summary):
            continue
        source_hint_domain = _source_hint_domain_from_title(raw.title)
        fp = _title_fingerprint(raw.title)
        if _should_use_headline_level_dedupe(domain, source_hint_domain) and fp:
            dedupe_key = f"headline|{fp}"
        else:
            dedupe_key = normalized_link or f"{domain}|{fp}"
        item_id = _item_id(normalized_link, raw.title, domain, published)
        if not include_seen and item_id in seen_ids:
            continue

        score, reasons = _score_item(raw.title, raw.summary, domain, published, station_names)
        text = _plain_text(f"{raw.title} {raw.summary}").lower()
        social_source = _canonical_domain(source_hint_domain or domain)
        if social_source in LOW_SIGNAL_DOMAINS:
            if "public-station-operations" in reasons or "active-reporting-north-carolina-pbs" in reasons:
                score -= 3
                reasons.append(f"social-station-update:{social_source}")
            elif re.match(r"^(?:commentary|opinion|analysis|editorial)\s*:", _headline_core(raw.title)) and _is_public_media_commentary(text):
                score -= 1
                reasons.append(f"social-source-commentary:{social_source}")
            else:
                score = min(4, score)
                reasons.append(f"social-post-needs-corroboration:{social_source}")
        bucket = _bucket_for_score(score)
        entry = dedup.get(dedupe_key)
        if entry is None:
            dedup[dedupe_key] = {
                "item_id": item_id,
                "title": raw.title,
                "link": normalized_link or raw.link,
                "domain": domain,
                "headline_fp": fp,
                "summary": raw.summary,
                "published": published,
                "score": score,
                "bucket": bucket,
                "reasons": reasons[1:],
                "sources": [raw.feed_title],
                "duplicate_count": 0,
                "source_hint_domain": source_hint_domain,
            }
            continue
        entry["duplicate_count"] += 1
        if raw.feed_title not in entry["sources"]:
            entry["sources"].append(raw.feed_title)
        if published and (entry["published"] is None or published > entry["published"]):
            entry["published"] = published
        if score > entry["score"]:
            entry["score"] = score
            entry["bucket"] = bucket
            entry["reasons"] = reasons[1:]
            entry["source_hint_domain"] = source_hint_domain

    direct_headline_fps = {
        i["headline_fp"]
        for i in dedup.values()
        if i.get("headline_fp") and _canonical_domain(i["domain"]) != "news.google.com"
    }
    deduped_values = [
        i
        for i in dedup.values()
        if not (_canonical_domain(i["domain"]) == "news.google.com" and i.get("headline_fp") in direct_headline_fps)
    ]

    all_ranked = sorted(
        deduped_values,
        key=lambda i: (
            {"high": 3, "maybe": 2, "low": 1}.get(i["bucket"], 0),
            i["score"],
            i["published"] or now - timedelta(days=3650),
        ),
        reverse=True,
    )
    ranked = all_ranked[:max_items]

    result = [
        RankedItem(
            item_id=i["item_id"],
            title=i["title"],
            link=i["link"],
            domain=i["domain"],
            summary=i["summary"],
            published=i["published"].isoformat() if i["published"] else None,
            score=i["score"],
            bucket=i["bucket"],
            reasons=i["reasons"],
            sources=i["sources"],
            duplicate_count=i["duplicate_count"],
            source_hint_domain=i.get("source_hint_domain"),
        )
        for i in ranked
    ]
    all_result = [
        RankedItem(
            item_id=i["item_id"],
            title=i["title"],
            link=i["link"],
            domain=i["domain"],
            summary=i["summary"],
            published=i["published"].isoformat() if i["published"] else None,
            score=i["score"],
            bucket=i["bucket"],
            reasons=i["reasons"],
            sources=i["sources"],
            duplicate_count=i["duplicate_count"],
            source_hint_domain=i.get("source_hint_domain"),
        )
        for i in all_ranked
    ]

    counts = {"high": 0, "maybe": 0, "low": 0}
    for item in result:
        counts[item.bucket] += 1
    return result, all_result, counts


def _render_briefing(
    mode: str,
    since: datetime,
    items: list[RankedItem],
    counts: dict[str, int],
    include_low: bool,
    failures: list[dict[str, str]],
) -> str:
    lines = [
        f"# RSS Watch Briefing ({mode})",
        f"Generated: {datetime.now(timezone.utc).isoformat()}",
        f"Window start (UTC): {since.isoformat()}",
        f"Counts: high={counts['high']} maybe={counts['maybe']} low={counts['low']}",
        "",
    ]
    for bucket in ["high", "maybe", "low"]:
        if bucket == "low" and not include_low:
            continue
        bucket_items = [i for i in items if i.bucket == bucket]
        if not bucket_items:
            continue
        lines.append(f"## {bucket.title()} Priority")
        for item in bucket_items:
            dup = f" dupes:{item.duplicate_count}" if item.duplicate_count else ""
            sources = f" [{', '.join(item.sources[:3])}]" if item.sources else ""
            source_hint = f" src:{item.source_hint_domain}" if item.source_hint_domain else ""
            lines.append(f"- {item.title} ({item.domain}) score:{item.score}{dup}{source_hint}{sources}")
            lines.append(f"  {item.link}")
        lines.append("")
    if failures:
        lines.append("## Feed Failures")
        for failure in failures[:20]:
            lines.append(f"- {failure['feed']}: {failure['error']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


STORY_STOPWORDS = STOPWORDS | {
    "about", "after", "against", "and", "announces", "as", "by", "its", "new",
    "on", "one", "over", "says", "that", "their", "this", "to", "was", "will",
}
STORY_WORDS = {
    "appoints": "appoint", "appointed": "appoint", "appointment": "appoint",
    "hires": "appoint", "hired": "appoint", "joins": "appoint", "names": "appoint", "named": "appoint",
    "workers": "worker", "strikes": "strike", "striking": "strike",
    "merges": "merger", "merge": "merger", "acquisition": "merger",
    "financing": "funding", "funds": "funding",
}
STORY_MILESTONES = (
    ("proposed", "proposal", "plans to", "considering"),
    ("filed", "files", "filing"),
    ("approved", "approves", "clears"),
    ("finalized", "finalizes", "completes", "completed", "closes", "closed"),
    ("blocked", "blocks", "rejects", "rejected"),
    ("lawsuit", "sues", "sued"),
    ("strike ends", "ends strike", "reaches agreement", "reached agreement"),
)
StorySignature = tuple[frozenset[str], frozenset[int], frozenset[str]]


def _story_signature(title: str) -> StorySignature:
    headline = _headline_core(title).replace("public television and radio", "public media")
    words = re.findall(r"[a-z0-9]+", headline)
    tokens = frozenset(STORY_WORDS.get(word, word) for word in words if word not in STORY_STOPWORDS)
    milestones = frozenset(index for index, terms in enumerate(STORY_MILESTONES) if _has_any_term(headline, terms))
    numbers = frozenset(re.findall(r"\b\d+(?:\.\d+)?\s*(?:million|billion|percent|%)", headline))
    return tokens, milestones, numbers


def _same_story(left: StorySignature, right: StorySignature) -> bool:
    left_words, left_milestones, left_numbers = left
    right_words, right_milestones, right_numbers = right
    if left_milestones != right_milestones or (left_numbers and right_numbers and left_numbers != right_numbers):
        return False
    shared = len(left_words & right_words)
    return shared >= 4 and (
        shared / len(left_words | right_words) >= 0.55
        or (shared >= 5 and shared / min(len(left_words), len(right_words)) >= 0.85)
    )


def _slack_story_selection(items: list[RankedItem], recent_titles: Iterable[str]) -> tuple[list[RankedItem], int]:
    previous = [_story_signature(title) for title in recent_titles]
    selected = []
    signatures = []
    duplicates = 0
    for item in items:
        if item.bucket not in {"high", "maybe"}:
            continue
        signature = _story_signature(item.title)
        if any(_same_story(signature, existing) for existing in previous):
            duplicates += 1
            continue
        match = next((i for i, existing in enumerate(signatures) if _same_story(signature, existing)), None)
        if match is None:
            selected.append(item)
            signatures.append(signature)
            continue
        duplicates += 1
        chosen = selected[match]
        current_source = _canonical_domain(item.source_hint_domain or item.domain)
        chosen_source = _canonical_domain(chosen.source_hint_domain or chosen.domain)
        current_is_direct = _canonical_domain(item.domain) != "news.google.com" and current_source not in LOW_SIGNAL_DOMAINS
        chosen_is_weak = _canonical_domain(chosen.domain) == "news.google.com" or chosen_source in LOW_SIGNAL_DOMAINS
        if current_is_direct and chosen_is_weak:
            selected[match] = item
    return selected, duplicates


def _slack_batches(
    mode: str, items: list[RankedItem], max_items: int,
) -> list[tuple[str, list[str]]]:
    heading = "News Update"
    eligible = [item for item in items if item.bucket in {"high", "maybe"}]
    selected = eligible[:max_items] if max_items > 0 else eligible
    lines = [heading, ""]
    if not selected:
        lines.append("No new stories to report.")
        return [("\n".join(lines), [])]
    if len(eligible) > len(selected):
        lines.append(f"{len(eligible) - len(selected)} more qualifying items stayed eligible for a later digest.")
        lines.append("")
    batches = []
    item_ids = []
    length = len("\n".join(lines))
    continuation = heading
    for item in selected:
        title = " ".join(item.title.split()).replace("|", "·")
        if len(title) > 350:
            title = title[:349] + "…"
        title = html.escape(title, quote=False)
        link = html.escape(item.link, quote=False)
        line = f"- <{link}|{title}> ({item.domain})"
        if len(line) + len(continuation) + 1 > SLACK_BATCH_CHARS:
            line = f"- {title} ({item.domain})"
        if length + len(line) + 1 > SLACK_BATCH_CHARS:
            batches.append(("\n".join(lines), item_ids))
            lines = [continuation, ""]
            item_ids = []
            length = len(continuation) + 1
        lines.append(line)
        item_ids.append(item.item_id)
        length += len(line) + 1
    batches.append(("\n".join(lines), item_ids))
    return batches


def run(args: argparse.Namespace) -> dict:
    opml_path = Path(args.opml)
    additional_opml_paths = [Path(path) for path in getattr(args, "additional_opml", [])]
    state_path = Path(args.state)
    out_path = Path(args.out)
    brief_path = Path(args.brief)
    candidates_path = Path(args.candidates_out)

    state = load_state(state_path)
    roster_path = getattr(args, "station_roster", None)
    station_names = _load_station_names(Path(roster_path)) if roster_path else frozenset()
    now = datetime.now(timezone.utc)
    if (args.mode == "update" or args.since_last_checked) and state.last_checked:
        since = state.last_checked.astimezone(timezone.utc)
    else:
        since = now - timedelta(hours=args.window_hours)
    overlap_hours = getattr(args, "overlap_hours", 0)
    if overlap_hours:
        since = min(since, now - timedelta(hours=overlap_hours))

    feeds = load_feed_urls_from_opml_files([opml_path, *additional_opml_paths])
    if args.max_feeds is not None:
        feeds = feeds[: args.max_feeds]
    all_items: list[FeedItem] = []
    failures: list[dict[str, str]] = []

    def _fetch_and_parse(feed_title: str, feed_url: str) -> tuple[list[FeedItem], dict[str, str] | None]:
        try:
            xml_text = _fetch_url(feed_url, timeout_seconds=args.feed_timeout_seconds, retries=args.feed_retries)
            return _parse_feed_xml(xml_text, default_feed_title=feed_title), None
        except Exception as err:
            return [], {"feed": feed_title, "url": feed_url, "error": str(err)}

    with ThreadPoolExecutor(max_workers=args.parallelism) as pool:
        future_map = {pool.submit(_fetch_and_parse, title, url): (title, url) for title, url in feeds}
        for future in as_completed(future_map):
            items, failure = future.result()
            if items:
                all_items.extend(items)
            if failure:
                failures.append(failure)

    failed_urls = {failure["url"] for failure in failures}
    checked_urls = {url for _, url in feeds}
    failure_streaks = {url: streak for url, streak in state.feed_failure_streaks.items()
                       if url not in checked_urls and args.max_feeds is not None}
    failure_streaks.update({url: state.feed_failure_streaks.get(url, 0) + 1 for url in failed_urls})
    ranked, all_ranked, counts = dedupe_and_rank(
        items=all_items,
        since=since,
        include_seen=args.include_seen,
        seen_ids=set(state.seen_ids),
        max_items=args.max_items,
        max_item_age_days=args.max_item_age_days,
        station_names=station_names,
    )

    recent_cutoff = (now - timedelta(hours=72)).isoformat()
    recent_titles = {title: sent for title, sent in state.slack_story_titles.items() if sent >= recent_cutoff}
    slack_stories, duplicate_story_count = _slack_story_selection(all_ranked, recent_titles)
    slack_batches = _slack_batches(args.mode, slack_stories, args.slack_max_items)
    slack_titles_by_id = {item.item_id: item.title for item in slack_stories}
    slack_item_ids = [item_id for _, item_ids in slack_batches for item_id in item_ids]
    payload = {
        "mode": args.mode,
        "window_start_utc": since.isoformat(),
        "feed_count": len(feeds),
        "fetch_failures": failures,
        "persistent_feed_failures": [failure for failure in failures if failure_streaks[failure["url"]] >= 2],
        "candidate_count": len(all_ranked),
        "counts": counts,
        "items": [asdict(item) for item in ranked],
        "slack_item_ids": slack_item_ids,
        "slack_message_count": len(slack_batches),
        "slack_duplicate_story_count": duplicate_story_count,
        "slack_status": "not_attempted",
        "slack_error": "",
        "state_updated": False,
    }
    candidates_payload = {
        "mode": args.mode,
        "window_start_utc": since.isoformat(),
        "feed_count": len(feeds),
        "fetch_failures": failures,
        "counts_before_trim": {
            "high": sum(1 for item in all_ranked if item.bucket == "high"),
            "maybe": sum(1 for item in all_ranked if item.bucket == "maybe"),
            "low": sum(1 for item in all_ranked if item.bucket == "low"),
        },
        "candidate_count": len(all_ranked),
        "max_items": args.max_items,
        "items": [asdict(item) for item in all_ranked],
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    candidates_path.parent.mkdir(parents=True, exist_ok=True)
    candidates_path.write_text(json.dumps(candidates_payload, indent=2, sort_keys=True), encoding="utf-8")

    briefing = _render_briefing(args.mode, since, ranked, counts, args.include_low, failures)
    brief_path.parent.mkdir(parents=True, exist_ok=True)
    brief_path.write_text(briefing, encoding="utf-8")

    if args.dry_run:
        payload["slack_status"] = "dry_run"
        out_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        return payload

    if args.slack_webhook:
        posted_ids = []
        for index, (slack_text, item_ids) in enumerate(slack_batches):
            if index:
                time.sleep(1)
            try:
                post_to_slack(args.slack_webhook, SlackMessage(text=slack_text))
            except SlackPostError as err:
                payload["slack_status"] = "partial" if index else "failed"
                payload["slack_error"] = str(err)
                payload["slack_item_ids"] = posted_ids
                payload["slack_message_count"] = index
                if posted_ids:
                    state.seen_ids.extend(posted_ids)
                    recent_titles.update({slack_titles_by_id[item_id]: now.isoformat() for item_id in posted_ids})
                    state.slack_story_titles = recent_titles
                    save_state(state_path, state)
                    payload["state_updated"] = True
                out_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
                print(f"rss-watch: Slack post failed: {err}")
                return payload
            posted_ids.extend(item_ids)
        payload["slack_status"] = "sent"

    state.seen_ids.extend(item.item_id for item in ranked if not args.slack_webhook or item.bucket == "low")
    if args.slack_webhook:
        state.seen_ids.extend(slack_item_ids)
        recent_titles.update({slack_titles_by_id[item_id]: now.isoformat() for item_id in slack_item_ids})
        state.slack_story_titles = recent_titles
    state.seen_ids = state.seen_ids[-8000:]
    state.last_checked = now
    state.feed_failure_streaks = failure_streaks
    save_state(state_path, state)
    payload["state_updated"] = True
    out_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="RSS Watch")
    parser.add_argument("--opml", required=True, help="Path to OPML feed export")
    parser.add_argument(
        "--additional-opml",
        action="append",
        default=[],
        help="Additional OPML feed file; may be supplied more than once",
    )
    parser.add_argument("--mode", choices=["morning", "update"], default="morning")
    parser.add_argument("--window-hours", type=int, default=24)
    parser.add_argument("--overlap-hours", type=int, choices=range(0, 169), metavar="0–168", default=0,
                        help="Minimum lookback from scan time when resuming from a checkpoint")
    parser.add_argument("--station-roster", help="CPB grantee CSV used to recognize public station names and call signs")
    parser.add_argument(
        "--since-last-checked",
        action="store_true",
        help="Resume from state.last_checked in either mode (used by hosted runs)",
    )
    parser.add_argument("--state", default="output/state.json")
    parser.add_argument("--out", default="output/last-run.json")
    parser.add_argument("--candidates-out", default="output/candidates.json")
    parser.add_argument("--brief", default="output/briefing.md")
    parser.add_argument("--max-items", type=int, default=200)
    parser.add_argument(
        "--max-item-age-days",
        type=int,
        default=30,
        help="Exclude items older than this many days to avoid stale resurfaced feed items (0 disables).",
    )
    parser.add_argument("--include-low", action="store_true")
    parser.add_argument("--include-seen", action="store_true")
    parser.add_argument("--feed-timeout-seconds", type=int, default=int(os.environ.get("RSS_WATCH_TIMEOUT_SECONDS", "20")))
    parser.add_argument("--feed-retries", type=int, default=int(os.environ.get("RSS_WATCH_RETRIES", "1")))
    parser.add_argument("--parallelism", type=int, default=int(os.environ.get("RSS_WATCH_PARALLELISM", "8")))
    parser.add_argument("--max-feeds", type=int, help="Optional cap for feed fetches (first N feeds in OPML)")
    parser.add_argument("--slack-webhook", default=os.environ.get("SLACK_WEBHOOK_URL"))
    parser.add_argument("--slack-max-items", type=int, default=10, help="Maximum Slack items per scan (0 sends all qualifying items)")
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    run(args)


if __name__ == "__main__":
    main()
