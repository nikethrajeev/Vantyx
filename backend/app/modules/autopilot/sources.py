"""Finds story material and reusable footage from free, keyless or free-key services."""

import asyncio
import random
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import httpx

from app.core.config import settings
from app.core.logging import logger

# Wikimedia's policy: name the tool and say how to reach whoever runs it
AGENT = {"User-Agent": f"VantyxBot/1.0 ({settings.CONTACT_URL}) httpx/{httpx.__version__}"}
TRENDS = "https://trends.google.com/trending/rss?geo={region}"
WIKI = "https://api.wikimedia.org/feed/v1/wikipedia/en"
COMMONS = "https://commons.wikimedia.org/w/api.php"
PIXABAY = "https://pixabay.com/api/videos/"
WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKI_WAITS = (5, 15, 30)
DULL_SECTIONS = re.compile(
    r"references|notes|citations|see also|external links|further reading|bibliography|awards|accolades|reception|"
    r"sales|track list|cast|soundtrack|filmography|discography|legal|lawsuit|controvers", re.IGNORECASE,
)
HT = "{https://trends.google.com/trending/rss}"

# Share-alike, non-commercial and no-derivatives licenses do not fit edited channel videos
REUSABLE = re.compile(r"^(CC0|CC BY \d(\.\d)?( [a-z]{2,3})?|CC BY|Public domain|PD\b.*)$", re.IGNORECASE)
MAX_CLIP_BYTES = 300 * 1024 * 1024
MAX_STOCK_BYTES = 80 * 1024 * 1024
_stock_results: Dict[str, List[Dict[str, Any]]] = {}  # Pixabay asks for repeated searches to be cached


@dataclass
class Material:
    """Facts the writer may use. `text` is the only thing it is allowed to rely on."""

    topic: str
    text: str
    credit: str


async def _get_json(client: httpx.AsyncClient, url: str, **kwargs: Any) -> Dict[str, Any]:
    response = await client.get(url, **kwargs)
    response.raise_for_status()
    return response.json()


def parse_trends(xml: str) -> List[Material]:
    found = []
    for item in ET.fromstring(xml).iter("item"):
        topic = (item.findtext("title") or "").strip()
        lines, outlets = [], []
        for news in item.findall(f"{HT}news_item"):
            headline = (news.findtext(f"{HT}news_item_title") or "").strip()
            outlet = (news.findtext(f"{HT}news_item_source") or "").strip()
            if headline:
                lines.append(f"- {headline} {news.findtext(f'{HT}news_item_snippet') or ''}".strip() + f" ({outlet})")
                outlets.append(outlet)
        if topic and len(lines) >= 2:  # one headline is too little to tell a story from
            found.append(Material(topic, "\n".join(lines), "Reported by " + ", ".join(dict.fromkeys(filter(None, outlets)))))
    return found


def _article(page: Dict[str, Any]) -> Optional[Material]:
    text = page.get("extract") or ""
    title = page.get("normalizedtitle") or page.get("titles", {}).get("normalized") or ""
    return Material(title, text, f"Facts from Wikipedia: {title}") if title and len(text) > 200 else None


async def news_material() -> List[Material]:
    """What people are searching for and reading about right now."""
    found: List[Material] = []
    async with httpx.AsyncClient(timeout=20.0, headers=AGENT, follow_redirects=True) as client:
        try:
            response = await client.get(TRENDS.format(region=settings.AUTOPILOT_REGION))
            response.raise_for_status()
            found += parse_trends(response.text)
        except (httpx.HTTPError, ET.ParseError) as exc:
            logger.warning(f"[Autopilot] Google Trends unavailable: {type(exc).__name__}")
        # Yesterday's list: today's is not complete until the day ends
        day = datetime.now(timezone.utc) - timedelta(days=1)
        try:
            feed = await _get_json(client, f"{WIKI}/featured/{day:%Y/%m/%d}")
            for story in feed.get("news", []):
                extracts = [link["extract"] for link in story.get("links", [])[:3] if link.get("extract")]
                if extracts:
                    headline = unescape(re.sub(r"<[^>]+>|<!--.*?-->", "", story.get("story", "")))
                    found.append(Material(headline[:120], "\n".join([headline, *extracts]), "Facts from Wikipedia"))
            found += filter(None, (_article(p) for p in feed.get("mostread", {}).get("articles", [])[:25]))
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning(f"[Autopilot] Wikipedia news unavailable: {type(exc).__name__}")
    return found


async def fact_material() -> List[Material]:
    """Events that happened on this day in history."""
    today = datetime.now(timezone.utc)
    async with httpx.AsyncClient(timeout=20.0, headers=AGENT) as client:
        feed = await _get_json(client, f"{WIKI}/onthisday/events/{today:%m/%d}")
    found = []
    for event in feed.get("events", []):
        extracts = [p["extract"] for p in event.get("pages", [])[:2] if p.get("extract")]
        if extracts:
            text = f"On this day in {event.get('year')}: {event['text']}\n" + "\n".join(extracts)
            found.append(Material(event["text"][:120], text, "Facts from Wikipedia"))
    return found


def article_sections(title: str, text: str) -> List[Material]:
    """Each part of an article can become its own video, so one topic lasts for months."""
    found = []
    name = ""
    for part in re.split(r"\n(?=== )", text):
        heading = re.match(r"== *([^=].*?) *==\n", part)
        name = heading[1] if heading else ""
        body = re.sub(r"\n=+ .*? =+\n", "\n", part[heading.end():] if heading else part).strip()
        if len(body) >= 400 and not DULL_SECTIONS.search(name):
            found.append(Material(f"{title}: {name}" if name else title, body[:2500], f"Facts from Wikipedia: {title}"))
    return found


async def _ask_wikipedia(client: httpx.AsyncClient, **params: Any) -> Dict[str, Any]:
    """Wikipedia reports being busy inside a normal answer, so look for that and wait."""
    problem = ""
    for wait in (*WIKI_WAITS, None):
        data = await _get_json(client, WIKI_API, params={"action": "query", "format": "json", **params})
        if "error" not in data:
            return data.get("query", {})
        problem = data["error"].get("code", "")
        if wait is not None:
            await asyncio.sleep(wait)
    raise RuntimeError(f"Wikipedia is busy ({problem}).")


async def topic_material(topic: str, articles: int = 6) -> List[Material]:
    """Facts about a channel's own topic."""
    found: List[Material] = []
    async with httpx.AsyncClient(timeout=20.0, headers=AGENT) as client:
        data = await _ask_wikipedia(client, list="search", srsearch=topic, srlimit=25, srnamespace=0)
        titles = [h["title"] for h in data.get("search", []) if not re.match(r"(List|Outline|Index|Timeline) of ", h["title"])]
        for title in random.sample(titles, min(articles, len(titles))):
            data = await _ask_wikipedia(client, prop="extracts", explaintext=1, titles=title, redirects=1)
            for article in data.get("pages", {}).values():
                found += article_sections(title, article.get("extract") or "")
    return found


# ---------------- Stock footage ----------------

@dataclass
class StockVideo:
    id: int
    tags: str
    link: str
    thumbnail: str
    duration: float


def best_stock_file(video: Dict[str, Any]) -> Optional[str]:
    """Pick the sharpest version that is not too big. Wide videos are cropped, so height matters most."""
    files = [
        f for f in video.get("videos", {}).values()
        if f.get("url") and (f.get("height") or 0) >= 720 and 0 < (f.get("size") or 0) <= MAX_STOCK_BYTES
    ]
    return max(files, key=lambda f: f["height"])["url"] if files else None


def _relevance(search: str, tags: str) -> float:
    """Share of the searched words that the video is tagged with."""
    words = [w.rstrip("s") for w in re.findall(r"[a-z]+", search.lower())]
    tagged = {w.rstrip("s") for w in re.findall(r"[a-z]+", tags.lower())}
    return sum(w in tagged for w in words) / len(words) if words else 0.0


async def search_stock(client: httpx.AsyncClient, search: str) -> List[StockVideo]:
    """Pixabay videos for a search, best tag match first. Poor matches are dropped."""
    if search not in _stock_results:
        data = await _get_json(client, PIXABAY, params={
            "key": settings.PIXABAY_API_KEY.strip(), "q": search[:100], "video_type": "film",
            "safesearch": "true", "per_page": 30,
        })
        _stock_results[search] = data.get("hits", [])
    found = []
    for hit in _stock_results[search]:
        link = best_stock_file(hit)
        small = hit.get("videos", {}).get("tiny") or hit.get("videos", {}).get("small") or {}
        if link and _relevance(search, hit.get("tags", "")) >= 0.5:
            found.append(StockVideo(
                hit["id"], hit.get("tags", ""), link, small.get("thumbnail") or "", float(hit.get("duration") or 0)
            ))
    return sorted(found, key=lambda v: -_relevance(search, v.tags))


async def fetch_thumbnail(client: httpx.AsyncClient, video: StockVideo) -> Optional[bytes]:
    if not video.thumbnail:
        return None
    try:
        response = await client.get(video.thumbnail, follow_redirects=True)
        response.raise_for_status()
        return response.content if len(response.content) < 400_000 else None
    except httpx.HTTPError:
        return None


async def download(client: httpx.AsyncClient, url: str, destination: Path, limit: int) -> None:
    size = 0
    async with client.stream("GET", url, follow_redirects=True) as response:
        response.raise_for_status()
        with open(destination, "wb") as f:
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > limit:
                    raise ValueError("The video file is too large.")
                f.write(chunk)


# ---------------- Reusable clips ----------------

@dataclass
class ReusableVideo:
    key: str
    title: str
    description: str
    download_url: str
    page_url: str
    license: str
    creator: str
    duration: float

    @property
    def credit(self) -> str:
        return f'"{self.title}" by {self.creator}, {self.license}, via Wikimedia Commons (edited): {self.page_url}'


def _plain(value: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", value))).strip()


def parse_commons(data: Dict[str, Any]) -> List[ReusableVideo]:
    found = []
    pages = sorted(data.get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
    for page in pages:
        info = (page.get("videoinfo") or [{}])[0]
        meta = {k: _plain(str(v.get("value", ""))) for k, v in info.get("extmetadata", {}).items()}
        duration = float(info.get("duration") or 0)
        if (
            not REUSABLE.match(meta.get("LicenseShortName", ""))
            or meta.get("Restrictions")
            or not 20 <= duration <= 1200
            or (info.get("height") or 0) < 720
            or (info.get("size") or 0) > MAX_CLIP_BYTES
        ):
            continue
        name = re.sub(r"\.\w+$", "", page["title"].removeprefix("File:"))
        found.append(ReusableVideo(
            key=f"commons_{page['pageid']}", title=name[:200], description=meta.get("ImageDescription", "")[:800],
            download_url=info["url"], page_url=info["descriptionurl"], license=meta["LicenseShortName"],
            creator=(meta.get("Artist") or "Unknown author")[:120], duration=duration,
        ))
    return found


async def reusable_videos(search: str) -> List[ReusableVideo]:
    async with httpx.AsyncClient(timeout=30.0, headers=AGENT) as client:
        return parse_commons(await _get_json(client, COMMONS, params={
            "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6, "gsrlimit": 50,
            "gsrsearch": f"filetype:video {search}", "prop": "videoinfo",
            "viprop": "url|size|mime|extmetadata",
        }))
