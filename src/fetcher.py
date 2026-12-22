from __future__ import annotations

import calendar
import json
import re
from datetime import datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import httpx

try:
    import trafilatura as _trafilatura
except ImportError:
    _trafilatura = None

from src.models import Article, FeedStatus, SourceConfig

ROOT = Path(__file__).resolve().parent.parent
SOURCES_PATH = ROOT / "config" / "sources.json"
FULL_TEXT_CHAR_THRESHOLD = 900
HEADERS = {
    "User-Agent": "WorldDigestMVP/0.1 (+local personal RSS reader)"
}
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pl-PL,pl;q=0.9,en-US;q=0.8,en;q=0.7",
}
_SKIP_TAGS = {"script", "style", "noscript", "nav", "header", "footer", "aside", "form", "svg"}

_TRACKING_PARAMS = {
    "at_medium",
    "at_campaign",
    "fbclid",
    "gclid",
}


def load_sources(path: Path = SOURCES_PATH) -> list[SourceConfig]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [SourceConfig.model_validate(item) for item in raw]


def strip_html(raw: str) -> str:
    if not raw:
        return ""
    text = re.sub(r"<[^>]+>", " ", raw)
    text = unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def extract_entry_text(entry) -> str:
    parts: list[str] = []
    if entry.get("content"):
        for c in entry.content:
            val = c.get("value", "") if isinstance(c, dict) else ""
            if val:
                parts.append(val)
    if entry.get("summary"):
        parts.append(entry.summary)
    if entry.get("description"):
        parts.append(entry.description)
    cleaned = [strip_html(p) for p in parts if p]
    return max(cleaned, key=len, default="")


def parse_entry_datetime(entry) -> Optional[datetime]:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    ts = calendar.timegm(parsed)
    return datetime.fromtimestamp(ts, tz=timezone.utc)


def normalize_url(url: str) -> str:
    if not url:
        return ""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    path = parts.path
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    query_items = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    query = urlencode(query_items)
    return urlunsplit((scheme, netloc, path, query, ""))


def _fetch_with_client(
    client: httpx.Client,
    sources: list[SourceConfig],
    *,
    hours: int,
    only_recent: bool,
    now_utc: datetime,
) -> tuple[list[FeedStatus], list[Article]]:
    cutoff = now_utc - timedelta(hours=hours)
    statuses: list[FeedStatus] = []
    articles: list[Article] = []
    seen_urls: set[str] = set()

    for src in sources:
        status = FeedStatus(
            id=src.id,
            name=src.name,
            role=src.role,
            rss_url=src.rss_url,
        )
        try:
            resp = client.get(src.rss_url)
            status.http_status = resp.status_code
            if resp.status_code != 200:
                status.error = f"HTTP {resp.status_code}"
                statuses.append(status)
                continue

            feed = feedparser.parse(resp.text)
            entries = feed.entries or []
            status.total_entries = len(entries)
            if not entries:
                status.error = "Brak wpisów w kanale (pusty lub niepoprawny XML)"
                statuses.append(status)
                continue

            char_lengths: list[int] = []
            recent_count = 0
            for entry in entries:
                body = extract_entry_text(entry)
                char_len = len(body)
                char_lengths.append(char_len)

                dt = parse_entry_datetime(entry)
                is_recent = dt is not None and dt >= cutoff
                if is_recent:
                    recent_count += 1

                raw_url = (entry.get("link") or "").strip()
                if not raw_url:
                    continue

                norm_url = normalize_url(raw_url)
                if not norm_url or norm_url in seen_urls:
                    continue
                seen_urls.add(norm_url)

                if only_recent and not is_recent:
                    continue

                articles.append(
                    Article(
                        source_id=src.id,
                        source_name=src.name,
                        role=src.role,
                        title=strip_html(entry.get("title", "")),
                        url=raw_url,
                        normalized_url=norm_url,
                        published_utc=dt,
                        is_recent_24h=is_recent,
                        text=body,
                        char_len=char_len,
                        coverage_status=(
                            "FULL_TEXT" if char_len >= FULL_TEXT_CHAR_THRESHOLD else "SNIPPET_ONLY"
                        ),
                    )
                )

            avg_len = int(sum(char_lengths) / len(char_lengths)) if char_lengths else 0
            status.last_24h = recent_count
            status.avg_chars = avg_len
            status.coverage_status = (
                "FULL_TEXT" if avg_len >= FULL_TEXT_CHAR_THRESHOLD else "SNIPPET_ONLY"
            )
        except Exception as exc:
            status.error = str(exc)

        statuses.append(status)

    return statuses, articles


def fetch_all_feeds(
    sources: list[SourceConfig],
    *,
    hours: int = 24,
    only_recent: bool = False,
    client: Optional[httpx.Client] = None,
    now_utc: Optional[datetime] = None,
) -> tuple[list[FeedStatus], list[Article]]:
    current_time = now_utc or datetime.now(timezone.utc)
    if client is not None:
        return _fetch_with_client(
            client,
            sources,
            hours=hours,
            only_recent=only_recent,
            now_utc=current_time,
        )

    with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=15.0) as managed_client:
        return _fetch_with_client(
            managed_client,
            sources,
            hours=hours,
            only_recent=only_recent,
            now_utc=current_time,
        )


class _ArticleHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._article_depth = 0
        self._main_depth = 0
        self._in_p = False
        self._buf: list[str] = []
        self.article_paragraphs: list[str] = []
        self.main_paragraphs: list[str] = []
        self.all_paragraphs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        lower = tag.lower()
        if lower in _SKIP_TAGS:
            self._skip_depth += 1
        elif lower == "article":
            self._article_depth += 1
        elif lower == "main":
            self._main_depth += 1
        elif lower == "p" and self._skip_depth == 0:
            self._in_p = True
            self._buf = []

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in _SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif lower == "article" and self._article_depth > 0:
            self._article_depth -= 1
        elif lower == "main" and self._main_depth > 0:
            self._main_depth -= 1
        elif lower == "p" and self._in_p:
            text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            if len(text) >= 40:
                self.all_paragraphs.append(text)
                if self._article_depth > 0:
                    self.article_paragraphs.append(text)
                if self._main_depth > 0:
                    self.main_paragraphs.append(text)
            self._in_p = False
            self._buf = []

    def handle_data(self, data: str) -> None:
        if self._in_p and self._skip_depth == 0:
            self._buf.append(data)


def _dedupe_paragraphs(paragraphs: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for p in paragraphs:
        if p in seen:
            continue
        seen.add(p)
        result.append(p)
    return result


def _extract_article_text_fallback(html_doc: str) -> str:
    parser = _ArticleHTMLParser()
    parser.feed(html_doc)
    parser.close()

    art_paras = _dedupe_paragraphs(parser.article_paragraphs)
    if len(" ".join(art_paras)) >= 400:
        return "\n\n".join(art_paras)

    main_paras = _dedupe_paragraphs(parser.main_paragraphs)
    if len(" ".join(main_paras)) >= 400:
        return "\n\n".join(main_paras)

    all_paras = _dedupe_paragraphs(parser.all_paragraphs)
    return "\n\n".join(all_paras)


def _extract_with_trafilatura(html_doc: str) -> str:
    if _trafilatura is None:
        return ""
    try:
        extracted = _trafilatura.extract(
            html_doc,
            include_comments=False,
            include_tables=False,
            deduplicate=True,
        )
    except Exception:
        return ""
    if not extracted:
        return ""
    cleaned_lines = [
        re.sub(r"\s+", " ", line).strip()
        for line in extracted.splitlines()
    ]
    paragraphs = _dedupe_paragraphs([line for line in cleaned_lines if len(line) >= 40])
    return "\n\n".join(paragraphs)


def extract_article_text_from_html(html_doc: str) -> str:
    if not html_doc:
        return ""
    trafilatura_text = _extract_with_trafilatura(html_doc)
    if len(trafilatura_text) >= 400:
        return trafilatura_text
    fallback_text = _extract_article_text_fallback(html_doc)
    if len(trafilatura_text) > len(fallback_text):
        return trafilatura_text
    return fallback_text


def _enrich_with_client(
    client: httpx.Client,
    articles: list[Article],
    *,
    timeout: float,
) -> list[Article]:
    enriched: list[Article] = []
    for article in articles:
        if article.coverage_status == "FULL_TEXT" or not article.url:
            enriched.append(article)
            continue
        try:
            resp = client.get(article.url, timeout=timeout)
            if resp.status_code != 200:
                enriched.append(article)
                continue
            extracted = extract_article_text_from_html(resp.text)
            if len(extracted) > article.char_len:
                enriched.append(
                    article.model_copy(
                        update={
                            "text": extracted,
                            "char_len": len(extracted),
                            "coverage_status": (
                                "FULL_TEXT"
                                if len(extracted) >= FULL_TEXT_CHAR_THRESHOLD
                                else "SNIPPET_ONLY"
                            ),
                        }
                    )
                )
            else:
                enriched.append(article)
        except Exception:
            enriched.append(article)
    return enriched


def enrich_articles_full_text(
    articles: list[Article],
    *,
    client: Optional[httpx.Client] = None,
    timeout: float = 8.0,
) -> list[Article]:
    if not articles:
        return []
    if client is not None:
        return _enrich_with_client(client, articles, timeout=timeout)

    with httpx.Client(
        headers=BROWSER_HEADERS,
        follow_redirects=True,
        timeout=timeout,
    ) as managed_client:
        return _enrich_with_client(managed_client, articles, timeout=timeout)
