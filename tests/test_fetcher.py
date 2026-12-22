from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

import src.fetcher as fetcher_mod

from src.fetcher import (
    FULL_TEXT_CHAR_THRESHOLD,
    enrich_articles_full_text,
    extract_article_text_from_html,
    fetch_all_feeds,
    normalize_url,
    strip_html,
)
from src.models import Article, SourceConfig

FIXED_NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)


def _rss_xml(items_xml: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8" ?>
<rss version="2.0">
  <channel>
    <title>Test Feed</title>
    <link>https://example.com</link>
    <description>Feed</description>
    {items_xml}
  </channel>
</rss>"""


def test_strip_html_cleans_tags_and_entities() -> None:
    raw = "<p>Hello &amp; <b>world</b>!</p>\n   <div>Second&nbsp;line</div>"
    assert strip_html(raw) == "Hello & world ! Second line"


def test_normalize_url_removes_tracking_and_trailing_slash() -> None:
    url = "HTTPS://Example.com/news/story/?utm_source=rss&at_campaign=rss&id=42&fbclid=abc#section"
    assert normalize_url(url) == "https://example.com/news/story?id=42"
    assert normalize_url("https://example.com/") == "https://example.com/"


def test_fetch_all_feeds_classification_dedup_and_error_isolation() -> None:
    long_text = "A" * (FULL_TEXT_CHAR_THRESHOLD + 500)
    ok_xml = _rss_xml(
        f"""
        <item>
          <title>Recent Full</title>
          <link>https://example.com/article-1/?utm_source=rss</link>
          <pubDate>Sun, 20 Dec 2026 08:00:00 GMT</pubDate>
          <description><![CDATA[<p>{long_text}</p>]]></description>
        </item>
        <item>
          <title>Duplicate Full</title>
          <link>https://example.com/article-1?at_medium=RSS</link>
          <pubDate>Sun, 20 Dec 2026 09:00:00 GMT</pubDate>
          <description><![CDATA[<p>{long_text}</p>]]></description>
        </item>
        <item>
          <title>Old Snippet</title>
          <link>https://example.com/article-old</link>
          <pubDate>Fri, 18 Dec 2026 08:00:00 GMT</pubDate>
          <description>Short snippet text.</description>
        </item>
        """
    )
    empty_xml = _rss_xml("")

    def handler(request: httpx.Request) -> httpx.Response:
        if "ok.xml" in str(request.url):
            return httpx.Response(200, text=ok_xml)
        if "err500.xml" in str(request.url):
            return httpx.Response(500, text="Server error")
        if "empty.xml" in str(request.url):
            return httpx.Response(200, text=empty_xml)
        return httpx.Response(404, text="Not found")

    sources = [
        SourceConfig(id="ok", name="OK Feed", role="FAKT", language="en", rss_url="https://feed.test/ok.xml"),
        SourceConfig(id="err", name="Error Feed", role="FAKT", language="en", rss_url="https://feed.test/err500.xml"),
        SourceConfig(id="empty", name="Empty Feed", role="PERSPEKTYWA", language="pl", rss_url="https://feed.test/empty.xml"),
    ]

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        statuses, articles = fetch_all_feeds(sources, hours=24, now_utc=FIXED_NOW, client=client)

    assert len(statuses) == 3
    assert statuses[0].http_status == 200
    assert statuses[0].total_entries == 3
    assert statuses[0].last_24h == 2
    assert statuses[0].coverage_status == "FULL_TEXT"
    assert statuses[0].error is None

    assert statuses[1].http_status == 500
    assert statuses[1].coverage_status == "ERROR"
    assert statuses[1].error == "HTTP 500"

    assert statuses[2].http_status == 200
    assert statuses[2].total_entries == 0
    assert statuses[2].coverage_status == "ERROR"
    assert statuses[2].error is not None

    # Deduplicated: article-1 appears once, plus article-old
    assert len(articles) == 2
    assert articles[0].coverage_status == "FULL_TEXT"
    assert articles[0].is_recent_24h is True
    assert articles[1].coverage_status == "SNIPPET_ONLY"
    assert articles[1].is_recent_24h is False


def test_fetch_all_feeds_only_recent_filter() -> None:
    xml = _rss_xml(
        """
        <item>
          <title>Recent</title>
          <link>https://example.com/recent</link>
          <pubDate>Sun, 20 Dec 2026 10:00:00 GMT</pubDate>
          <description>Recent short text</description>
        </item>
        <item>
          <title>Stale</title>
          <link>https://example.com/stale</link>
          <pubDate>Thu, 17 Dec 2026 10:00:00 GMT</pubDate>
          <description>Old short text</description>
        </item>
        """
    )
    sources = [
        SourceConfig(id="s1", name="S1", role="FAKT", language="en", rss_url="https://feed.test/s1.xml"),
    ]
    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=xml))
    with httpx.Client(transport=transport) as client:
        statuses, articles = fetch_all_feeds(
            sources,
            hours=24,
            only_recent=True,
            now_utc=FIXED_NOW,
            client=client,
        )

    assert statuses[0].last_24h == 1
    assert len(articles) == 1
    assert articles[0].url == "https://example.com/recent"


def test_extract_article_text_from_html_prefers_article_and_skips_noise() -> None:
    p1 = "Pierwszy merytoryczny akapit artykułu opisujący decyzję parlamentu i kontekst prawny."
    p2 = "Drugi akapit zawierający konkretne liczby, daty oraz stanowiska stron uczestniczących w debacie."
    p3 = "Trzeci akapit opisujący skutki gospodarcze i społeczne wprowadzanych regulacji."
    p4 = "Czwarty akapit podsumowujący harmonogram wdrożenia oraz reakcje organizacji społecznych."
    p5 = "Piąty akapit z informacjami o kolejnych głosowaniach zaplanowanych na przyszły miesiąc."
    p6 = "Szósty akapit dodający szczegółowe wyjaśnienie dotyczące nadzoru i egzekwowania prawa."
    html_doc = f"""
    <html>
      <body>
        <nav><p>Menu nawigacyjne serwisu informacyjnego i linki do wszystkich działów portalu.</p></nav>
        <script>console.log("ignore me");</script>
        <article>
          <p>{p1}</p>
          <p>{p2}</p>
          <p>{p3}</p>
          <p>{p4}</p>
          <p>{p5}</p>
          <p>{p6}</p>
          <p>{p1}</p>
          <p>Za krótki.</p>
        </article>
        <footer><p>Stopka strony z informacjami o prawach autorskich i polityce prywatności.</p></footer>
      </body>
    </html>
    """
    extracted = extract_article_text_from_html(html_doc)
    assert p1 in extracted
    assert p6 in extracted
    assert extracted.count(p1) == 1
    assert "Menu nawigacyjne" not in extracted
    assert "Stopka strony" not in extracted
    assert "ignore me" not in extracted
    assert "Za krótki" not in extracted


def test_enrich_articles_full_text_upgrade_fallback_and_skip() -> None:
    long_para = "To jest rozbudowany akapit pełnego artykułu prasowego. " * 22
    article_html = f"<html><body><article><p>{long_para}</p></article></body></html>"

    snippet_ok = Article(
        source_id="bbc",
        source_name="BBC News (World)",
        role="FAKT",
        title="OK article",
        url="https://bbc.test/ok",
        normalized_url="https://bbc.test/ok",
        published_utc=FIXED_NOW,
        is_recent_24h=True,
        text="Short RSS snippet.",
        char_len=len("Short RSS snippet."),
        coverage_status="SNIPPET_ONLY",
    )
    snippet_403 = Article(
        source_id="guardian",
        source_name="The Guardian (World)",
        role="PERSPEKTYWA",
        title="Blocked article",
        url="https://guardian.test/blocked",
        normalized_url="https://guardian.test/blocked",
        published_utc=FIXED_NOW,
        is_recent_24h=True,
        text="Original guardian snippet kept on 403.",
        char_len=len("Original guardian snippet kept on 403."),
        coverage_status="SNIPPET_ONLY",
    )
    already_full = Article(
        source_id="jacobin",
        source_name="Jacobin",
        role="PERSPEKTYWA",
        title="Already full",
        url="https://jacobin.test/full",
        normalized_url="https://jacobin.test/full",
        published_utc=FIXED_NOW,
        is_recent_24h=True,
        text="F" * (FULL_TEXT_CHAR_THRESHOLD + 50),
        char_len=FULL_TEXT_CHAR_THRESHOLD + 50,
        coverage_status="FULL_TEXT",
    )

    called_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_urls.append(str(request.url))
        if "bbc.test/ok" in str(request.url):
            return httpx.Response(200, text=article_html)
        if "guardian.test/blocked" in str(request.url):
            return httpx.Response(403, text="Forbidden")
        return httpx.Response(404, text="Not found")

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        result = enrich_articles_full_text([snippet_ok, snippet_403, already_full], client=client)

    assert result[0].coverage_status == "FULL_TEXT"
    assert result[0].char_len >= FULL_TEXT_CHAR_THRESHOLD
    assert result[1].coverage_status == "SNIPPET_ONLY"
    assert result[1].text == "Original guardian snippet kept on 403."
    assert result[2].coverage_status == "FULL_TEXT"
    assert "https://jacobin.test/full" not in called_urls


def test_extract_article_text_uses_trafilatura_when_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p1 = "Pierwszy akapit wyodrębniony przez trafilatura z niestandardowej struktury div." * 4
    p2 = "Drugi akapit zawierający szczegółowe dane liczbowe oraz kontekst regulacyjny." * 4
    fake_output = f"{p1}\nZa krótki.\n{p2}\n{p1}\n"

    monkeypatch.setattr(
        fetcher_mod,
        "_trafilatura",
        SimpleNamespace(extract=lambda *_args, **_kwargs: fake_output),
    )

    extracted = extract_article_text_from_html("<html><body><div>minimal</div></body></html>")
    assert p1 in extracted
    assert p2 in extracted
    assert extracted.count(p1) == 1
    assert "Za krótki." not in extracted


def test_extract_article_text_falls_back_when_trafilatura_missing_empty_or_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p1 = "Pierwszy pełny akapit artykułu w znaczniku article do testu mechanizmu fallback."
    p2 = "Drugi pełny akapit artykułu opisujący przebieg głosowania w parlamencie europejskim."
    p3 = "Trzeci pełny akapit artykułu prezentujący stanowiska związków zawodowych i pracodawców."
    p4 = "Czwarty pełny akapit artykułu z podsumowaniem harmonogramu wejścia przepisów w życie."
    p5 = "Piąty pełny akapit artykułu opisujący procedury kontroli oraz nadzoru administracyjnego."
    html_doc = f"<html><body><article><p>{p1}</p><p>{p2}</p><p>{p3}</p><p>{p4}</p><p>{p5}</p></article></body></html>"

    # 1. brak biblioteki
    monkeypatch.setattr(fetcher_mod, "_trafilatura", None)
    assert p1 in extract_article_text_from_html(html_doc)

    # 2. trafilatura zwraca None
    monkeypatch.setattr(
        fetcher_mod,
        "_trafilatura",
        SimpleNamespace(extract=lambda *_args, **_kwargs: None),
    )
    assert p2 in extract_article_text_from_html(html_doc)

    # 3. trafilatura rzuca wyjątek
    def _boom(*_args, **_kwargs):
        raise RuntimeError("parser error")

    monkeypatch.setattr(
        fetcher_mod,
        "_trafilatura",
        SimpleNamespace(extract=_boom),
    )
    assert p5 in extract_article_text_from_html(html_doc)
