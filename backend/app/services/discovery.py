import ipaddress
import math
import re
import socket
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from functools import lru_cache
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

import feedparser
import httpx
from bs4 import BeautifulSoup
from sqlalchemy import func, select
from zoneinfo import ZoneInfo

from app.config import CATEGORIES, env
from app.db import Candidate, Observation, Provider, Trend, Usage, log, now, stamp
from .media import ProductionError

API = "https://www.googleapis.com/youtube/v3"
FEEDS = {
    "ScienceDaily": "https://www.sciencedaily.com/rss/top/science.xml",
    "ScienceDaily Technology": "https://www.sciencedaily.com/rss/matter_energy.xml",
    "ScienceDaily Space & Time": "https://www.sciencedaily.com/rss/space_time.xml",
    "ScienceDaily Nature & Climate": "https://www.sciencedaily.com/rss/earth_climate.xml",
    "ScienceDaily Mind & Brain": "https://www.sciencedaily.com/rss/mind_brain.xml",
    "ScienceDaily Health": "https://www.sciencedaily.com/rss/health_medicine.xml",
    "ScienceDaily Strange & Offbeat": "https://www.sciencedaily.com/rss/strange_offbeat.xml",
    "Phys.org": "https://phys.org/rss-feed/",
    "Phys.org Space": "https://phys.org/rss-feed/space-news/",
    "Phys.org Earth": "https://phys.org/rss-feed/earth-news/",
    "Phys.org Technology": "https://phys.org/rss-feed/technology-news/",
    "Science News": "https://www.sciencenews.org/feed",
    "New Scientist": "https://www.newscientist.com/feed/home/",
    "Quanta Magazine": "https://www.quantamagazine.org/feed/",
    "Live Science": "https://www.livescience.com/feeds/all",
    "Space.com": "https://www.space.com/feeds/all",
    "Universe Today": "https://www.universetoday.com/feed",
    "Astronomy Magazine": "https://www.astronomy.com/feed/",
    "Physics World": "https://physicsworld.com/feed/",
    "Eos": "https://eos.org/feed",
    "MIT News": "https://news.mit.edu/rss/feed",
    "The Conversation": "https://theconversation.com/articles.atom",
    "Nature": "https://www.nature.com/nature.rss",
    "Science.org News": "https://www.science.org/rss/news_current.xml",
    "NASA Breaking News": "https://www.nasa.gov/rss/dyn/breaking_news.rss",
    "Medical Xpress": "https://medicalxpress.com/rss-feed/",
    "Tech Xplore": "https://techxplore.com/rss-feed/",
    "APS Research News": "https://www.psychologicalscience.org/feed",
    "Smithsonian Magazine": "https://www.smithsonianmag.com/rss/latest_articles/",
    "Archaeology Magazine": "https://www.archaeology.org/feed",
    "The Guardian Science": "https://www.theguardian.com/science/rss",
    "Ars Technica": "https://feeds.arstechnica.com/arstechnica/index",
    "TechCrunch": "https://techcrunch.com/feed/",
    "Wired": "https://www.wired.com/feed/rss",
    "The Verge": "https://www.theverge.com/rss/index.xml",
    "Engadget": "https://www.engadget.com/rss.xml",
    "BBC News": "https://feeds.bbci.co.uk/news/world/rss.xml",
    "BBC Science & Environment": "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml",
    "BBC Technology": "https://feeds.bbci.co.uk/news/technology/rss.xml",
}
STOP = set(
    "about after again also a an how why what the and is of in on for to at with by from that this these new as it are be you can they".split()
)
TRUSTED = (
    "nasa.gov",
    "esa.int",
    "noaa.gov",
    "usgs.gov",
    "edu",
    "ac.uk",
    "eso.org",
    "sciencedaily.com",
    "sciencenews.org",
    "phys.org",
    "arstechnica.com",
    "nature.com",
    "science.org",
    "doi.org",
    "aanda.org",
    "apnews.com",
    "bbc.com",
    "bbc.co.uk",
    "techcrunch.com",
    "space.com",
    "stsci.edu",
    "uu.se",
    "newscientist.com",
    "quantamagazine.org",
    "livescience.com",
    "universetoday.com",
    "astronomy.com",
    "physicsworld.com",
    "eos.org",
    "theconversation.com",
    "medicalxpress.com",
    "techxplore.com",
    "psychologicalscience.org",
    "smithsonianmag.com",
    "archaeology.org",
    "theguardian.com",
    "wired.com",
    "theverge.com",
    "engadget.com",
)


@lru_cache(maxsize=8192)
def words(text):
    return set(re.findall(r"[a-z0-9]{2,}", text.lower())) - STOP


@lru_cache(maxsize=8192)
def _sorted_words(text):
    return " ".join(sorted(words(text)))


@lru_cache(maxsize=8192)
def _trigrams(text):
    tokens = re.findall(r"[a-z]+", text.casefold())
    return set(zip(tokens, tokens[1:], tokens[2:]))


@lru_cache(maxsize=8192)
def _char_counts(text):
    return Counter(_sorted_words(text))


def signature(text):
    return _sorted_words(text)[:500] or text.casefold()[:500]


def similarity(first, second):
    a, b = words(first), words(second)
    lexical = len(a & b) / max(1, len(a | b))
    return max(
        lexical,
        SequenceMatcher(None, _sorted_words(first), _sorted_words(second)).ratio()
        * 0.78,
    )


def _close_enough(first, second):
    """True when the sorted-word strings might reach the 0.69 similarity threshold.

    SequenceMatcher.ratio() = 2*M/T, where M never exceeds the multiset
    intersection of the two strings. That ceiling lets us skip the expensive
    comparison for the vast majority of pairs without changing the result.
    """
    left, right = _sorted_words(first), _sorted_words(second)
    a, b = _char_counts(first), _char_counts(second)
    if len(a) > len(b):
        a, b = b, a
    shared = sum(min(count, b.get(char, 0)) for char, count in a.items())
    total = len(left) + len(right)
    return 2 * shared / max(1, total) >= 0.8846


def related_title(first, second):
    a, b = words(first), words(second)
    shared = a & b
    lexical = len(shared) / max(1, len(a | b))
    if lexical >= 0.69:
        return True
    if _close_enough(first, second):
        if (
            SequenceMatcher(None, _sorted_words(first), _sorted_words(second)).ratio()
            * 0.78
            >= 0.69
        ):
            return True
    if len(shared) < 4:
        return False
    if len(shared) / max(1, min(len(a), len(b))) < 0.50:
        return False
    anchors = _trigrams(first) & _trigrams(second)
    return bool(anchors) and any(
        all(word not in {"the", "of", "and"} for word in group) for group in anchors
    )


def category_for(text, options):
    tokens = words(text)
    result = max(options, key=lambda cat: len(tokens & words(CATEGORIES[cat])))
    return result if tokens & words(CATEGORIES[result]) else None


def novelty(day_hours, signals):
    return min(100, max(0, 86 - day_hours / 2 + 6 * (signals - 1)))


def score_coverage(values, weights):
    return sum(weight for key, weight in weights.items() if values.get(key) is not None)


def score_topic(values, weights):
    coverage = score_coverage(values, weights)
    if not coverage:
        return None
    weighted = sum(
        values[key] * weight
        for key, weight in weights.items()
        if values.get(key) is not None
    )
    return round(weighted / coverage, 1)


def candidate_rating(candidate, weights):
    breakdown = candidate.data.get("breakdown")
    if breakdown is None:
        return candidate.score, 0
    return score_topic(breakdown, weights), round(score_coverage(breakdown, weights), 1)


def parse_time(value):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def in_domain(host, domains):
    return any(host == domain or host.endswith(f".{domain}") for domain in domains)


def publisher_key(url):
    """Collapse several feeds from one outlet, so corroboration needs distinct publishers."""
    host = (urlparse(url).hostname or "").casefold().removeprefix("www.")
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in {"co", "ac", "com", "org", "gov", "net", "edu"}:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def fetch_public(url, limit=2_000_000, trusted=None, redirects=2):
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or parsed.port not in (443, None)
        or not host
        or trusted
        and not in_domain(host, trusted)
    ):
        raise ProductionError("Source URL must be a supported public HTTPS endpoint")
    addresses = sorted(
        {
            ipaddress.ip_address(row[4][0])
            for row in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        },
        key=lambda ip: ip.version,
    )
    if not addresses or any(not ip.is_global for ip in addresses):
        raise ProductionError("Source does not resolve exclusively to public addresses")
    target = httpx.URL(url).copy_with(host=str(addresses[0]))
    with httpx.Client(timeout=env.feed_timeout_seconds, trust_env=False) as client:
        with client.stream(
            "GET",
            target,
            headers={"Host": host, "User-Agent": "ShortsAutopilot/0.1 (RSS reader)"},
            extensions={"sni_hostname": host},
        ) as response:
            if (
                response.is_redirect
                and redirects > 0
                and response.headers.get("location")
            ):
                redirected = urljoin(url, response.headers["location"])
                if urlparse(redirected).hostname == host:
                    return fetch_public(
                        redirected, limit, trusted, redirects=redirects - 1
                    )
            response.raise_for_status()
            payload = bytearray()
            for chunk in response.iter_bytes():
                payload.extend(chunk)
                if len(payload) > limit:
                    raise ProductionError("Source exceeded its response size limit")
            return bytes(payload)


def clean(html):
    if not html or ("<" not in html and "&" not in html):
        return " ".join((html or "").split())
    return " ".join(
        BeautifulSoup(html or "", "html.parser").get_text(" ", strip=True).split()
    )


@dataclass
class Signal:
    provider: str
    title: str
    url: str
    published: str | None
    excerpt: str = ""
    region: str | None = None
    external_id: str | None = None
    engagement: dict = field(default_factory=dict)
    fetched: str = field(default_factory=stamp)


def feed_signals(name, url):
    feed = feedparser.parse(fetch_public(url))
    if not feed.entries and feed.bozo:
        raise ProductionError("The source did not return a readable feed")
    rows = []
    query = parse_qs(urlparse(url).query)
    region = (query.get("geo") or query.get("gl") or [None])[0]
    for entry in feed.entries[:50]:
        href = entry.get("link", "")
        if urlparse(href).scheme != "https" or not entry.get("title"):
            continue
        published = entry.get("published_parsed") or entry.get("updated_parsed")
        rows.append(
            Signal(
                name,
                clean(entry.title)[:250],
                href,
                datetime(*published[:6], tzinfo=UTC).isoformat() if published else None,
                clean(entry.get("summary", ""))[:1600],
                region,
                engagement={"search_volume_label": entry["ht_approx_traffic"]}
                if entry.get("ht_approx_traffic")
                else {},
            )
        )
    return rows


def use_quota(db, bucket, limits=None):
    limits = limits or {
        "search": env.youtube_search_limit,
        "uploads": env.youtube_upload_limit,
        "general": env.youtube_general_limit,
    }
    day = now().astimezone(ZoneInfo("America/Los_Angeles")).date().isoformat()
    name = f"youtube-{bucket}"
    used = db.scalar(
        select(func.coalesce(func.sum(Usage.units), 0)).where(
            Usage.bucket == name, Usage.day == day
        )
    )
    if used >= limits[bucket]:
        raise ProductionError(
            f"YouTube {bucket} quota reached for this Pacific Time day"
        )
    db.add(Usage(bucket=name, day=day, units=1))
    db.commit()


def public_youtube(db, endpoint, **params):
    key = env.youtube_api_key.get_secret_value()
    if not key:
        raise ProductionError("YouTube discovery requires a Data API key")
    use_quota(db, "search" if endpoint == "search" else "general")
    try:
        response = httpx.get(
            f"{API}/{endpoint}", params={"key": key, **params}, timeout=15
        )
    except httpx.HTTPError as error:
        raise ProductionError("YouTube discovery connection failed") from error
    if response.is_error:
        raise ProductionError(f"YouTube returned HTTP {response.status_code}")
    return response.json().get("items", [])


def video_signal(item, name, region=None):
    snip = item["snippet"]
    stats = {
        key: int(v) for key, v in item.get("statistics", {}).items() if str(v).isdigit()
    }
    video_id = item["id"]
    return Signal(
        name,
        clean(snip["title"]),
        f"https://www.youtube.com/watch?v={video_id}",
        snip.get("publishedAt"),
        clean(snip.get("description", ""))[:1200],
        region,
        video_id,
        {
            **stats,
            "channel": snip.get("channelTitle"),
            "channel_id": snip.get("channelId"),
            "license": item.get("status", {}).get("license"),
            "duration": item.get("contentDetails", {}).get("duration"),
        },
    )


def youtube_search(db, query, prefs, *, recent=True, duration=None, license_type=None):
    params = dict(
        part="snippet",
        type="video",
        maxResults=8,
        q=query[:200],
        regionCode=prefs.regions[0],
        relevanceLanguage=env.target_language,
        order="relevance",
    )
    if recent:
        params["publishedAfter"] = (now() - timedelta(days=30)).isoformat()
    if duration:
        params["videoDuration"] = duration
    if license_type:
        params["videoLicense"] = license_type
    found = public_youtube(db, "search", **params)
    ids = [item["id"]["videoId"] for item in found if item["id"].get("videoId")]
    if not ids:
        return []
    rows = public_youtube(
        db, "videos", part="snippet,statistics,status,contentDetails", id=",".join(ids)
    )
    return [video_signal(item, "YouTube search", prefs.regions[0]) for item in rows]


def velocity(signal, previous):
    views = signal.engagement.get("viewCount")
    if views is None:
        return None, None
    if previous:
        prev = previous.data.get("engagement", {}).get("viewCount")
        hours = (now() - parse_time(previous.created)).total_seconds() / 3600
        if prev is not None and hours >= 0.5 and views >= prev:
            return (views - prev) / hours, "Observed views/hour"
    published = parse_time(signal.published)
    if published and now() > published:
        return views / max(
            1, (now() - published).total_seconds() / 3600
        ), "Estimated lifetime views/hour"
    return None, None


def persist_signal(db, signal, prefs, known):
    category = category_for(f"{signal.title} {signal.excerpt[:400]}", prefs.categories)
    published = parse_time(signal.published)
    if not category or (published and now() - published > timedelta(days=21)):
        return False
    key = signature(signal.title)
    trend = next(
        (
            t
            for t in known
            if t.signature == key or related_title(t.title, signal.title)
        ),
        None,
    )
    if trend is None:
        trend = Trend(title=signal.title, signature=key, category=category, data={})
        db.add(trend)
        db.flush()
        known.append(trend)
    dedup_key = signal.external_id or f"{signal.url}|{key}"
    previous = db.scalar(
        select(Observation)
        .where(Observation.external_key == dedup_key)
        .order_by(Observation.id.desc())
        .limit(1)
    )
    if previous and now() - parse_time(previous.created) < timedelta(minutes=15):
        return False
    history = [d for d in trend.data.get("signals", []) if d["url"] != signal.url]
    history = [asdict(signal), *history][:10]
    strength, kind = velocity(signal, previous)
    if strength is None and trend.data.get("velocity_kind"):
        strength, kind = trend.data["views_per_hour"], trend.data["velocity_kind"]
    age = max(0, (now() - published).total_seconds() / 3600) if published else None
    topic_words = words(trend.title)
    refs = [row for row in history if row.get("external_id")]
    regions = sorted({s["region"] for s in history if s.get("region")})
    score = {
        "momentum": novelty(age, len(history)) if age is not None else None,
        "engagement": min(100, math.log10(1 + strength) * 20)
        if strength is not None
        else None,
        "story": min(
            95,
            54
            + 11
            * len(
                set(re.findall(r"[a-z]+", trend.title.lower()))
                & {
                    "hidden",
                    "surprising",
                    "mystery",
                    "unexpected",
                    "rare",
                    "first",
                    "how",
                    "why",
                }
            ),
        ),
        "visual": 80 if category in list(CATEGORIES)[:7] else 62,
        "audience": min(100, 72 + 7 * len(regions)) if regions else 65,
        "competition": max(25, 85 - 8 * len(refs)) if refs else None,
        "channel": 90 if category == prefs.categories[0] else 75,
    }
    trend.data = {
        **trend.data,
        "signals": history,
        "last_seen": stamp(),
        "age_hours": age,
        "views_per_hour": strength,
        "velocity_kind": kind,
        "regions": regions,
        "keywords": sorted(topic_words),
    }
    db.add(Observation(trend_id=trend.id, external_key=dedup_key, data=asdict(signal)))
    candidate = db.scalar(
        select(Candidate).where(
            Candidate.trend_id == trend.id, Candidate.channel_id == 1
        )
    )
    if candidate is None:
        candidate = Candidate(trend_id=trend.id, channel_id=1)
        db.add(candidate)
    candidate.score = score_topic(score, prefs.weights) or 0
    candidate.data = {
        "breakdown": score,
        "eligibility": "Research and rights checks pending",
    }
    return True


def refresh(db, prefs, force=False):
    sources = {
        **FEEDS,
        "Google Trends": f"https://trends.google.com/trending/rss?geo={prefs.regions[0]}",
        "Google News Top Stories": f"https://news.google.com/rss?hl=en-{prefs.regions[0]}&gl={prefs.regions[0]}&ceid={prefs.regions[0]}:en",
        **{f"Custom feed {i + 1}": url for i, url in enumerate(prefs.extra_feeds)},
    }
    providers = {provider.name: provider for provider in db.scalars(select(Provider))}

    def allowed(provider):
        return (
            force
            or not provider
            or not provider.data.get("next_fetch")
            or parse_time(provider.data["next_fetch"]) <= now()
        )

    pending = {
        name: url for name, url in sources.items() if allowed(providers.get(name))
    }
    known = list(db.scalars(select(Trend).order_by(Trend.id.desc()).limit(600)))
    totals = {}

    def consume(name, entries, error=None):
        provider = providers.get(name) or Provider(name=name)
        db.add(provider)
        failures = (
            (provider.data or {}).get("consecutive_errors", 0) + 1 if error else 0
        )
        provider.data = {
            "last_fetch": stamp(),
            "next_fetch": (
                now()
                + timedelta(
                    minutes=min(180, 15 * 2 ** min(4, failures)) if error else 180
                )
            ).isoformat(),
            "error": error,
            "consecutive_errors": failures,
            "items": len(entries),
        }
        totals[name] = sum(persist_signal(db, s, prefs, known) for s in entries)
        if error:
            log(db, f"{name}: {error}", severity="warning")

    with ThreadPoolExecutor(max_workers=5) as pool:
        for name, future in [
            (n, pool.submit(feed_signals, n, url)) for n, url in pending.items()
        ]:
            try:
                entries = future.result()
            except (OSError, httpx.HTTPError, ValueError, ProductionError) as error:
                label = (
                    f"HTTP {error.response.status_code}"
                    if isinstance(error, httpx.HTTPStatusError)
                    else type(error).__name__
                )
                consume(name, [], f"Feed unavailable ({label})")
            else:
                consume(name, entries)
    if env.youtube_api_key.get_secret_value():
        for region in prefs.regions:
            name = f"YouTube popular · {region}"
            if not allowed(providers.get(name)):
                continue
            try:
                result = public_youtube(
                    db,
                    "videos",
                    part="snippet,statistics,status,contentDetails",
                    chart="mostPopular",
                    regionCode=region,
                    maxResults=30,
                )
                consume(name, [video_signal(item, name, region) for item in result])
            except ProductionError as error:
                consume(name, [], str(error))
        name = "YouTube recent uploads"
        if allowed(providers.get(name)):
            try:
                found = []
                for cat in prefs.categories[:5]:
                    found.extend(youtube_search(db, cat, prefs))
                consume(name, found)
            except ProductionError as error:
                consume(name, [], str(error))
    db.commit()
    return totals


# Search headlines contain generic language that must not count as evidence of relevance.
EVIDENCE_STOP = set(
    """first pictures images image shows show space released releases reveal reveals revealed
    scientists researchers study studies discovered discovery find found mystery solving researchers contains
    thought expected previously more surprising rare hidden new may could massive views photo
    detailed universe cosmic solution solve solving explains possible estimate estimated nasa
    has have had your which helps enough than we were them their our these those""".split()
)
EVIDENCE_ALIASES = {
    "solar": "sun",
    "telescopes": "telescope",
    "meteorites": "meteorite",
    "memories": "memory",
    "exoplanet": "planet",
}
DOI = re.compile(r"10\.\d{4,9}/[-._;()/:A-Z0-9]+", re.I)


def evidence_terms(text):
    return {
        EVIDENCE_ALIASES.get(term, term)
        for term in words(text) - EVIDENCE_STOP
        if not term.isdigit()
    }


def relevant_evidence(topic, title):
    target = evidence_terms(topic)
    shared = target & evidence_terms(title)
    return bool(
        target
        and len(shared) >= min(2, len(target))
        and len(shared) / len(target) >= 0.34
    )


def page_evidence(page, headline):
    main = page.select_one("article") or page.select_one("main") or page
    terms = evidence_terms(headline)
    chunks = list(
        dict.fromkeys(
            re.split(
                r"\b(?:image credit|credit):",
                clean(tag.get_text(" ", strip=True)),
                maxsplit=1,
                flags=re.I,
            )[0]
            for tag in main.select("p, figcaption")
        )
    )
    chunks = [chunk for chunk in chunks if 50 <= len(chunk) <= 1600]

    def interest(text):
        overlap = len(evidence_terms(text) & terms)
        concrete = bool(
            re.search(
                r"\b\d+(?:[.,]\d+)?\s*(?:million|billion|percent|%|fields|degrees|hours)\b",
                text,
                re.I,
            )
        )
        return overlap * 2 + (3 if concrete else 0)

    promising = [
        text for text in sorted(chunks, key=interest, reverse=True) if interest(text)
    ]
    candidates = list(dict.fromkeys([*chunks[:2], *promising[:10], *chunks[2:4]]))
    return " ".join(candidates)[:3500]


def article_evidence(url, headline, fallback=""):
    excerpt = fallback
    dois = []
    try:
        page = BeautifulSoup(
            fetch_public(url, limit=3_500_000, trusted=TRUSTED), "html.parser"
        )
        excerpt = page_evidence(page, headline) or excerpt
        for link in page.select("a[href*='doi.org/']"):
            match = DOI.search(unquote(link.get("href", "")))
            if match:
                dois.append(match.group().rstrip(".;"))
    except (OSError, httpx.HTTPError, ProductionError, ValueError):
        pass
    return excerpt, list(dict.fromkeys(dois))


def supplemental_article(url, topic, context=""):
    host = urlparse(url).hostname or ""
    if not in_domain(host, TRUSTED):
        raise ProductionError(
            "Use a source from a supported publisher, university, or science institution"
        )
    try:
        page = BeautifulSoup(
            fetch_public(url, limit=3_500_000, trusted=TRUSTED), "html.parser"
        )
    except (OSError, httpx.HTTPError, ValueError) as error:
        raise ProductionError(
            "The source could not be read. Try a public page from the original publisher."
        ) from error
    headline = page.select_one("h1")
    metadata = page.select_one("meta[property='og:title']")
    title = clean(
        headline.get_text(" ", strip=True)
        if headline
        else (metadata.get("content", "") if metadata else "")
    )
    excerpt = page_evidence(page, topic)
    subject = f"{topic} {context}"
    shared = evidence_terms(subject) & evidence_terms(f"{title} {excerpt[:1800]}")
    if not (
        relevant_evidence(topic, title)
        or (
            bool(evidence_terms(subject) & evidence_terms(title))
            and (
                relevant_evidence(topic, f"{title} {excerpt[:1800]}")
                or (context and len(shared) >= 4)
            )
        )
    ):
        raise ProductionError("The source does not match the topic closely enough")
    if len(excerpt) < 100:
        raise ProductionError(
            "The source did not expose enough readable text for verification"
        )
    published = page.select_one("meta[property='article:published_time']")
    publisher = "NASA" if in_domain(host, ("nasa.gov",)) else host.removeprefix("www.")
    return dict(
        url=url,
        title=title,
        publisher=publisher,
        published=published.get("content") if published else None,
        excerpt=excerpt,
    )


def paper_evidence(row, topic, citing_excerpt=""):
    title = clean(" ".join(row.get("title", [])))
    if not (
        relevant_evidence(topic, title)
        or (citing_excerpt and relevant_evidence(title, citing_excerpt))
    ):
        return None
    abstract = clean(row.get("abstract", ""))
    if len(abstract) < 100:
        primary_url = row.get("resource", {}).get("primary", {}).get("URL", "")
        if primary_url and in_domain(urlparse(primary_url).hostname or "", TRUSTED):
            abstract, _ = article_evidence(primary_url, title)
    if len(abstract) < 100:
        return None
    date = (row.get("published", {}).get("date-parts") or [[]])[0]
    return dict(
        url=f"https://doi.org/{row['DOI']}",
        title=title,
        publisher=row.get("publisher", "Crossref"),
        published="-".join(str(part).zfill(2) for part in date) or None,
        excerpt=abstract[:3000],
    )


def crossref_sources(topic, cited_dois):
    try:
        with httpx.Client(timeout=12) as client:
            for doi in list(dict.fromkeys(cited_dois))[:3]:
                result = client.get(
                    f"https://api.crossref.org/works/{quote(doi, safe='/')}"
                )
                if result.is_success:
                    yield result.json()["message"]
            if cited_dois:
                return
            result = client.get(
                "https://api.crossref.org/works",
                params={
                    "query.bibliographic": topic[:220],
                    "rows": 6,
                    "select": "DOI,title,abstract,publisher,published,URL,resource",
                },
            )
            result.raise_for_status()
            yield from result.json()["message"]["items"]
    except (httpx.HTTPError, KeyError, ValueError):
        return


def gather_evidence(topic, signals):
    evidence, seen, cited_dois = [], set(), {}
    for signal in signals:
        url = signal["url"]
        if (
            url in seen
            or not in_domain(urlparse(url).hostname or "", TRUSTED)
            or not relevant_evidence(topic, signal["title"])
        ):
            continue
        seen.add(url)
        excerpt, dois = article_evidence(
            url, signal["title"], signal.get("excerpt", "")
        )
        if len(excerpt) >= 100:
            for doi in dois:
                cited_dois.setdefault(doi.casefold(), excerpt)
            evidence.append(
                dict(
                    url=url,
                    title=signal["title"],
                    publisher=signal["provider"],
                    published=signal.get("published"),
                    excerpt=excerpt,
                )
            )
        if len(seen) >= 6:
            break
    unique = {}
    for source in evidence:
        unique.setdefault(publisher_key(source["url"]), source)
    # The linked paper has priority. Broad Crossref results supplement single-source stories.
    time_sensitive = re.search(
        r"\b(?:first images|first pictures|launches|announces|releases)\b", topic, re.I
    )
    if cited_dois or (len(unique) < 2 and not time_sensitive):
        for row in crossref_sources(topic, cited_dois):
            source = paper_evidence(
                row, topic, cited_dois.get(row.get("DOI", "").casefold(), "")
            )
            if source and source["url"] not in seen:
                unique.setdefault(source["publisher"].casefold(), source)
                seen.add(source["url"])
    return list(unique.values())[:5]
