from __future__ import annotations

import html
import json
import os
import re
import shutil
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import urljoin, urlsplit

from src.models import CitedPoint, DigestArtifact, SecondaryTopic, TopicSynthesis

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TEMPLATE_PATH = ROOT / "templates" / "digest.html"
DEFAULT_ARCHIVE_TEMPLATE_PATH = ROOT / "templates" / "index.html"
DEFAULT_PWA_DIR = ROOT / "templates" / "pwa"
DEFAULT_OUTPUT_DIR = ROOT / "output"
DEFAULT_SITE_URL = "https://wypuchaty.github.io/world-digest-mvp/"
DEFAULT_RSS_MAX_ITEMS = 30


def _resolve_site_url(site_url: Optional[str] = None) -> str:
    return (site_url or os.getenv("WORLD_DIGEST_SITE_URL", "")).strip() or DEFAULT_SITE_URL

_PWA_ASSET_FILES = (
    "manifest.webmanifest",
    "sw.js",
    "icon.svg",
    "icon-192.png",
    "icon-512.png",
)

_DIGEST_FILENAME_RE = re.compile(r"^digest_(\d{4}-\d{2}-\d{2})\.html$")
_EMBEDDED_DIGEST_RE = re.compile(
    r'<script\s+id="digest-data"\s+type="application/json">(.*?)</script>',
    flags=re.DOTALL,
)
_TOPIC_COUNT_FALLBACK_RE = re.compile(r"Wybrane wątki:\s*(\d+)")
_READ_MINUTES_FALLBACK_RE = re.compile(r"ok\.\s*(\d+)\s*min czytania")

_NAV_HEADER_START = "<!-- WD_NAV_HEADER_START -->"
_NAV_HEADER_END = "<!-- WD_NAV_HEADER_END -->"
_NAV_FOOTER_START = "<!-- WD_NAV_FOOTER_START -->"
_NAV_FOOTER_END = "<!-- WD_NAV_FOOTER_END -->"

_COVERAGE_LABELS = {
    "FULL_TEXT": "Pełny tekst",
    "SNIPPET_ONLY": "Tylko skrót RSS",
    "ERROR": "Błąd pobierania",
}

_SEVERITY_LABELS = {
    "warning": "Uwaga",
    "error": "Korekta walidacji",
}

_ROLE_LABELS = {
    "FAKT": "Fakt",
    "PERSPEKTYWA": "Perspektywa",
}


def load_digest_artifact(json_path: Path) -> DigestArtifact:
    return DigestArtifact.model_validate_json(json_path.read_text(encoding="utf-8"))


def sanitize_url(url: str) -> Optional[str]:
    if not url:
        return None
    cleaned = url.strip()
    if not cleaned:
        return None
    parts = urlsplit(cleaned)
    if parts.scheme.lower() not in {"http", "https"}:
        return None
    if not parts.netloc:
        return None
    return cleaned


def _format_source_ref(point: CitedPoint) -> str:
    source_name = html.escape(point.source_name)
    safe_url = sanitize_url(point.source_url)
    if safe_url is not None:
        escaped_url = html.escape(safe_url, quote=True)
        return (
            f'<span class="point-source">'
            f'<a href="{escaped_url}" target="_blank" rel="noopener noreferrer">{source_name}</a>'
            f"</span>"
        )
    return f'<span class="point-source">{source_name}</span>'


def _render_points_list(points: list[CitedPoint]) -> str:
    items = [
        f"<li>{html.escape(point.text)}{_format_source_ref(point)}</li>"
        for point in points
    ]
    return f'<ul class="point-list">{"".join(items)}</ul>'


def _format_quote_text(text: str) -> str:
    cleaned = text.strip()
    if not cleaned:
        return ""
    opening = ('"', "„", "“", "«")
    closing = ('"', "”", "“", "»")
    if cleaned.startswith(opening) and cleaned.endswith(closing) and len(cleaned) >= 2:
        return cleaned
    return f"„{cleaned}”"


def _render_quotes_block(quotes: list[CitedPoint]) -> str:
    if not quotes:
        return ""
    items: list[str] = []
    for quote in quotes:
        q_text = _format_quote_text(quote.text)
        if not q_text:
            continue
        items.append(
            '<blockquote class="quote-item">'
            f"<p>{html.escape(q_text)}</p>"
            f'<footer class="quote-attribution">{_format_source_ref(quote)}</footer>'
            "</blockquote>"
        )
    if not items:
        return ""
    return (
        '<div class="story-quotes">'
        "<h3>Kluczowe cytaty</h3>"
        f'<div class="quotes-list">{"".join(items)}</div>'
        "</div>"
    )


def _render_timeline_block(timeline: list[str]) -> str:
    steps = [step.strip() for step in timeline if step and step.strip()]
    if not steps:
        return ""
    items = [f"<li>{html.escape(step)}</li>" for step in steps]
    return (
        '<div class="story-timeline">'
        "<h3>Jak do tego doszło</h3>"
        f'<ol class="timeline-list">{"".join(items)}</ol>'
        "</div>"
    )


def _count_topic_words(topic: TopicSynthesis) -> int:
    words = len(topic.topic_headline_pl.split())
    words += len(topic.summary_pl.split())
    if topic.context_pl:
        words += len(topic.context_pl.split())
    for pt in topic.facts:
        words += len(pt.text.split())
    if topic.left_perspective:
        for pt in topic.left_perspective:
            words += len(pt.text.split())
    for pt in topic.quotes:
        words += len(pt.text.split())
    for step in topic.timeline:
        words += len(step.split())
    if topic.is_continuation and topic.whats_new_pl:
        words += len(topic.whats_new_pl.split())
    return words


def _estimate_topic_reading_minutes(topic: TopicSynthesis) -> int:
    words = _count_topic_words(topic)
    return max(1, round(words / 180)) if words else 1


def _estimate_reading_minutes(topics: list[TopicSynthesis]) -> int:
    words = sum(_count_topic_words(topic) for topic in topics)
    return max(1, round(words / 180)) if words else 1


def _format_markdown_points(points: list[CitedPoint]) -> str:
    lines: list[str] = []
    for pt in points:
        safe_url = sanitize_url(pt.source_url)
        if safe_url is not None:
            lines.append(f"- {pt.text} ([{pt.source_name}]({safe_url}))")
        else:
            lines.append(f"- {pt.text} ({pt.source_name})")
    return "\n".join(lines)


def format_story_markdown(topic: TopicSynthesis) -> str:
    sections = [f"## {topic.topic_headline_pl.strip()}"]

    summary = topic.summary_pl.strip()
    if summary:
        sections.append(summary)

    if topic.is_continuation and topic.whats_new_pl and topic.whats_new_pl.strip():
        sections.append(f"**Kontynuacja — co się zmieniło:** {topic.whats_new_pl.strip()}")

    if topic.context_pl and topic.context_pl.strip():
        sections.append(f"### Kontekst\n{topic.context_pl.strip()}")

    if topic.facts:
        sections.append(f"### Fakty\n{_format_markdown_points(topic.facts)}")
    else:
        sections.append(
            "### Fakty\nBrak potwierdzonych punktów faktograficznych dla tego wątku."
        )

    if topic.left_perspective:
        sections.append(
            f"### Perspektywa progresywna\n{_format_markdown_points(topic.left_perspective)}"
        )
    else:
        sections.append(
            "### Perspektywa progresywna\n"
            "Brak źródeł z koszyka Perspektywa dla tego wątku w ostatnich 24 godzinach."
        )

    if topic.quotes:
        sections.append(f"### Kluczowe cytaty\n{_format_markdown_points(topic.quotes)}")

    clean_timeline = [step.strip() for step in topic.timeline if step and step.strip()]
    if clean_timeline:
        timeline_lines = "\n".join(f"{idx}. {step}" for idx, step in enumerate(clean_timeline, start=1))
        sections.append(f"### Jak do tego doszło\n{timeline_lines}")

    return "\n\n".join(sections)


def _collect_source_names(topic: TopicSynthesis) -> list[str]:
    seen: set[str] = set()
    names: list[str] = []
    for pt in topic.facts:
        if pt.source_name not in seen:
            seen.add(pt.source_name)
            names.append(pt.source_name)
    if topic.left_perspective:
        for pt in topic.left_perspective:
            if pt.source_name not in seen:
                seen.add(pt.source_name)
                names.append(pt.source_name)
    for pt in topic.quotes:
        if pt.source_name not in seen:
            seen.add(pt.source_name)
            names.append(pt.source_name)
    return names


@dataclass(frozen=True)
class SourceCoverage:
    fact_count: int
    perspective_count: int
    blindspot: Optional[Literal["FAKT", "PERSPEKTYWA"]] = None


def _build_role_lookup(artifact: DigestArtifact) -> dict[str, str]:
    return {
        fs.name.strip().lower(): fs.role
        for fs in artifact.feed_statuses
        if fs.name.strip()
    }


def _compute_source_coverage(
    topic: TopicSynthesis,
    role_by_name: dict[str, str],
) -> SourceCoverage:
    fact_sources: set[str] = set()
    perspective_sources: set[str] = set()

    for pt in topic.facts:
        source_key = pt.source_name.strip().lower() or pt.source_url.strip().lower()
        if not source_key:
            continue
        role = role_by_name.get(source_key, "FAKT")
        if role == "PERSPEKTYWA":
            perspective_sources.add(source_key)
        else:
            fact_sources.add(source_key)

    if topic.left_perspective:
        for pt in topic.left_perspective:
            source_key = pt.source_name.strip().lower() or pt.source_url.strip().lower()
            if not source_key:
                continue
            role = role_by_name.get(source_key, "PERSPEKTYWA")
            if role == "PERSPEKTYWA":
                perspective_sources.add(source_key)
            else:
                fact_sources.add(source_key)

    fact_count = len(fact_sources)
    perspective_count = len(perspective_sources)

    blindspot: Optional[Literal["FAKT", "PERSPEKTYWA"]] = None
    if fact_count > 0 and perspective_count == 0:
        blindspot = "PERSPEKTYWA"
    elif perspective_count > 0 and fact_count == 0:
        blindspot = "FAKT"

    return SourceCoverage(
        fact_count=fact_count,
        perspective_count=perspective_count,
        blindspot=blindspot,
    )


def _render_source_coverage(coverage: SourceCoverage) -> str:
    if coverage.fact_count == 0 and coverage.perspective_count == 0:
        return ""

    segments = []
    if coverage.fact_count > 0:
        segments.append(
            '<span class="coverage-segment coverage-segment--fact" '
            f'style="flex-grow: {coverage.fact_count}"></span>'
        )
    if coverage.perspective_count > 0:
        segments.append(
            '<span class="coverage-segment coverage-segment--perspective" '
            f'style="flex-grow: {coverage.perspective_count}"></span>'
        )

    blindspot_html = ""
    if coverage.blindspot == "PERSPEKTYWA":
        blindspot_html = (
            '<span class="badge-blindspot">'
            "Martwe pole: tylko koszyk Fakt (brak źródeł Perspektywa)"
            "</span>"
        )
    elif coverage.blindspot == "FAKT":
        blindspot_html = (
            '<span class="badge-blindspot">'
            "Martwe pole: tylko koszyk Perspektywa (brak źródeł Fakt)"
            "</span>"
        )

    return (
        '<div class="story-coverage">'
        f'<span class="coverage-bar" aria-hidden="true">{"".join(segments)}</span>'
        '<span class="coverage-counts">'
        '<span class="coverage-label">Pokrycie:</span>'
        '<span class="coverage-item">'
        '<span class="coverage-dot coverage-dot--fact" aria-hidden="true"></span>'
        f"Fakt: {coverage.fact_count}"
        "</span>"
        '<span class="coverage-item">'
        '<span class="coverage-dot coverage-dot--perspective" aria-hidden="true"></span>'
        f"Perspektywa: {coverage.perspective_count}"
        "</span>"
        "</span>"
        f"{blindspot_html}"
        "</div>"
    )


def _render_story(
    index: int,
    topic: TopicSynthesis,
    role_by_name: dict[str, str] | None = None,
) -> str:
    story_id = f"story-{index}"
    headline = html.escape(topic.topic_headline_pl)
    coverage_label = _COVERAGE_LABELS.get(topic.coverage_status, html.escape(topic.coverage_status))
    topic_read_minutes = _estimate_topic_reading_minutes(topic)
    coverage_html = _render_source_coverage(
        _compute_source_coverage(topic, role_by_name or {})
    )

    source_urls = {p.source_url for p in topic.facts}
    if topic.left_perspective:
        source_urls.update(p.source_url for p in topic.left_perspective)
    if topic.quotes:
        source_urls.update(p.source_url for p in topic.quotes)
    source_count = len(source_urls)
    source_names = _collect_source_names(topic)
    sources_line = html.escape(" • ".join(source_names)) if source_names else ""

    lead_text = topic.summary_pl.strip()
    if not lead_text and topic.facts:
        lead_text = topic.facts[0].text
    lead_html = f'<p class="story-lead">{html.escape(lead_text)}</p>' if lead_text else ""

    snippet_notice = ""
    if topic.coverage_status == "SNIPPET_ONLY":
        snippet_notice = (
            '<div class="notice-slate">'
            "<p>Ten wątek powstał wyłącznie na podstawie krótkich opisów RSS. "
            "Pełna treść artykułów nie była dostępna w kanale. "
            "Otwórz linki źródłowe, aby przeczytać całe materiały.</p>"
            "</div>"
        )

    context_html = ""
    if topic.context_pl and topic.context_pl.strip():
        context_html = (
            '<div class="story-context">'
            '<p class="story-context-label">Kontekst</p>'
            f"<p>{html.escape(topic.context_pl.strip())}</p>"
            "</div>"
        )

    facts_html = (
        _render_points_list(topic.facts)
        if topic.facts
        else "<p class=\"perspective-empty\">Brak potwierdzonych punktów faktograficznych dla tego wątku.</p>"
    )

    if topic.left_perspective:
        perspective_html = _render_points_list(topic.left_perspective)
    else:
        perspective_html = (
            '<p class="perspective-empty">Brak źródeł z koszyka Perspektywa dla tego wątku '
            "w ostatnich 24 godzinach.</p>"
        )

    quotes_html = _render_quotes_block(topic.quotes)
    timeline_html = _render_timeline_block(topic.timeline)

    continuation_badge = (
        '<span class="badge-slate badge-continuation">Kontynuacja</span>'
        if topic.is_continuation
        else ""
    )
    whats_new_html = ""
    if topic.is_continuation and topic.whats_new_pl and topic.whats_new_pl.strip():
        whats_new_html = (
            '<div class="story-whats-new">'
            '<span class="story-whats-new-label">Co się zmieniło:</span> '
            f'<span>{html.escape(topic.whats_new_pl.strip())}</span>'
            "</div>"
        )

    sources_span = f'<span class="story-sources">{sources_line}</span>' if sources_line else ""
    summary_label = f"Rozwiń fakty i perspektywę ({source_count})"

    return (
        f'<article class="story" id="{story_id}" data-story-id="{story_id}">'
        '<div class="story-mute-shield" hidden>'
        '<button type="button" class="story-mute-reveal" data-action="reveal-muted" '
        f'data-story-id="{story_id}">'
        'Wyciszony temat (pasuje: <span class="mute-match-word"></span>) — kliknij, aby pokazać'
        "</button>"
        "</div>"
        '<div class="story-body">'
        '<div class="story-eyebrow">'
        f'<span class="story-number">{index:02d}</span>'
        f'<span class="badge-slate">{html.escape(coverage_label)}</span>'
        f"{continuation_badge}"
        f'<span class="story-read-time">ok. {topic_read_minutes} min czytania</span>'
        f"{sources_span}"
        "</div>"
        f'<h2 class="story-headline">{headline}</h2>'
        f"{lead_html}"
        f"{whats_new_html}"
        f"{coverage_html}"
        '<div class="story-actions">'
        '<button type="button" class="story-action-btn" data-action="toggle-read" '
        f'data-story-id="{story_id}" aria-pressed="false">Przeczytane</button>'
        '<span class="copy-control">'
        '<button type="button" class="story-action-btn" '
        f'data-action="copy-markdown" data-story-id="{story_id}">Kopiuj jako Markdown</button>'
        '<span class="copy-status" role="status"></span>'
        "</span>"
        "</div>"
        '<details class="topic-card story-details">'
        f"<summary>{html.escape(summary_label)}</summary>"
        '<div class="story-expanded">'
        f"{snippet_notice}"
        f"{context_html}"
        '<div class="story-columns">'
        '<div class="story-col">'
        "<h3>Fakty</h3>"
        f"{facts_html}"
        "</div>"
        '<div class="story-col story-col--perspective">'
        "<h3>Perspektywa progresywna</h3>"
        f"{perspective_html}"
        "</div>"
        "</div>"
        f"{quotes_html}"
        f"{timeline_html}"
        "</div>"
        "</details>"
        "</div>"
        "</article>"
    )


def _render_secondary_story(index: int, topic: SecondaryTopic) -> str:
    story_id = f"more-story-{index}"
    headline = html.escape(topic.topic_headline_pl.strip())
    summary = topic.summary_pl.strip()
    lead_html = f'<p class="story-lead">{html.escape(summary)}</p>' if summary else ""

    source_names: list[str] = []
    seen_names: set[str] = set()
    source_items: list[str] = []
    for src in topic.sources:
        if src.source_name and src.source_name not in seen_names:
            seen_names.add(src.source_name)
            source_names.append(src.source_name)
        safe_url = sanitize_url(src.source_url)
        role_label = _ROLE_LABELS.get(src.role, html.escape(src.role))
        role_mod = "perspective" if src.role == "PERSPEKTYWA" else "fact"
        role_badge = (
            f'<span class="secondary-source-role secondary-source-role--{role_mod}">'
            f"{html.escape(role_label)}</span>"
        )
        src_name_escaped = html.escape(src.source_name)
        if safe_url is not None:
            link_html = (
                f'<a href="{html.escape(safe_url, quote=True)}" '
                f'target="_blank" rel="noopener noreferrer">{src_name_escaped}</a>'
            )
        else:
            link_html = f"<span>{src_name_escaped}</span>"
        source_items.append(f"<li>{role_badge}{link_html}</li>")

    sources_line = html.escape(" • ".join(source_names)) if source_names else ""
    sources_span = f'<span class="story-sources">{sources_line}</span>' if sources_line else ""
    sources_list_html = (
        f'<ul class="secondary-sources">{"".join(source_items)}</ul>'
        if source_items
        else ""
    )

    return (
        f'<article class="story story--secondary" id="{story_id}" '
        f'data-story-id="{story_id}" data-secondary="true">'
        '<div class="story-mute-shield" hidden>'
        '<button type="button" class="story-mute-reveal" data-action="reveal-muted" '
        f'data-story-id="{story_id}">'
        'Wyciszony temat (pasuje: <span class="mute-match-word"></span>) — kliknij, aby pokazać'
        "</button>"
        "</div>"
        '<div class="story-body">'
        '<div class="story-eyebrow">'
        f'<span class="story-number">{index:02d}</span>'
        '<span class="badge-slate">Skrót z selekcji</span>'
        f"{sources_span}"
        "</div>"
        f'<h3 class="story-headline story-headline--secondary">{headline}</h3>'
        f"{lead_html}"
        f"{sources_list_html}"
        '<div class="story-actions">'
        '<button type="button" class="story-action-btn" data-action="toggle-read" '
        f'data-story-id="{story_id}" aria-pressed="false">Przeczytane</button>'
        "</div>"
        "</div>"
        "</article>"
    )


def _render_more_section(secondary_topics: list[SecondaryTopic]) -> str:
    if not secondary_topics:
        return ""
    count = len(secondary_topics)
    items = [
        _render_secondary_story(idx, topic)
        for idx, topic in enumerate(secondary_topics, start=1)
    ]
    summary_meta = html.escape(
        f"+{count} wątków — krótkie streszczenia i linki źródłowe"
    )
    return (
        '<details class="more-stories-panel" id="more-stories-panel">'
        "<summary>"
        '<span class="more-summary-text">'
        "<span>Więcej ze świata</span>"
        f'<span class="more-summary-meta">{summary_meta}</span>'
        "</span>"
        "</summary>"
        '<div class="more-stories-body">'
        f'<div class="stories-list stories-list--secondary">{"".join(items)}</div>'
        "</div>"
        "</details>"
    )


def _render_status_panel(artifact: DigestArtifact) -> str:
    error_count = sum(1 for fs in artifact.feed_statuses if fs.coverage_status == "ERROR")
    active_count = len(artifact.feed_statuses) - error_count
    issue_count = len(artifact.issues)
    has_amber = error_count > 0 or issue_count > 0
    panel_class = "status-panel notice-amber" if has_amber else "status-panel notice-slate"

    summary_parts = [f"Kanały: {active_count} aktywnych, {error_count} z błędem"]
    if issue_count > 0:
        summary_parts.append(f"Uwagi walidacji: {issue_count}")
    summary_meta = html.escape(" | ".join(summary_parts))

    if artifact.feed_statuses:
        feed_items = []
        for fs in artifact.feed_statuses:
            role_label = _ROLE_LABELS.get(fs.role, html.escape(fs.role))
            cov_label = _COVERAGE_LABELS.get(fs.coverage_status, html.escape(fs.coverage_status))
            err_suffix = f" — {html.escape(fs.error)}" if fs.error else ""
            feed_items.append(
                f"<li><strong>{html.escape(fs.name)}</strong> "
                f"({html.escape(role_label)}): {html.escape(cov_label)}, "
                f"wpisy z okna: {fs.last_24h}{err_suffix}</li>"
            )
        feeds_html = f'<ul class="status-list">{"".join(feed_items)}</ul>'
    else:
        feeds_html = "<p>Brak zapisanego raportu kanałów RSS dla tego pliku.</p>"

    if artifact.issues:
        issue_items = []
        for issue in artifact.issues:
            sev_label = _SEVERITY_LABELS.get(issue.severity, html.escape(issue.severity))
            issue_items.append(
                f"<li><strong>{html.escape(sev_label)}</strong> "
                f'(<span class="mono">{html.escape(issue.code)}</span>): '
                f"{html.escape(issue.message)}</li>"
            )
        issues_html = (
            '<div class="status-block">'
            "<h3>Uwagi walidacji</h3>"
            f'<ul class="status-list">{"".join(issue_items)}</ul>'
            "</div>"
        )
    else:
        issues_html = (
            '<div class="status-block">'
            "<h3>Uwagi walidacji</h3>"
            "<p>Brak uwag walidacji dla tego przeglądu.</p>"
            "</div>"
        )

    meta_html = (
        '<p class="status-meta mono">'
        f"Artykuły wejściowe: {artifact.input_article_count} | "
        f"Klastry: {artifact.selected_cluster_count} | "
        f"Etap 1: {html.escape(artifact.stage1_model)} | "
        f"Etap 2: {html.escape(artifact.stage2_model)}"
        "</p>"
    )

    return (
        f'<details class="{panel_class}">'
        "<summary>"
        '<span class="status-summary-text">'
        "<span>Status źródeł i walidacji</span>"
        f'<span class="status-summary-meta">{summary_meta}</span>'
        "</span>"
        "</summary>"
        '<div class="status-body">'
        "<h3>Kanały RSS</h3>"
        f"{feeds_html}"
        f"{issues_html}"
        f"{meta_html}"
        "</div>"
        "</details>"
    )


def _render_audio_bar() -> str:
    return (
        '<section class="audio-bar" id="audio-bar" aria-label="Poranny briefing do słuchania" hidden>'
        '<span class="audio-label">Poranny briefing do słuchania</span>'
        '<div class="audio-controls">'
        '<button type="button" class="audio-btn" data-action="audio-play">Odtwórz</button>'
        '<button type="button" class="audio-btn" data-action="audio-pause" aria-pressed="false">Pauza</button>'
        '<button type="button" class="audio-btn" data-action="audio-stop">Stop</button>'
        '<label class="audio-rate-label" for="audio-rate">Tempo</label>'
        '<select id="audio-rate" class="audio-rate-select">'
        '<option value="0.9">0.9x</option>'
        '<option value="1.0" selected>1.0x</option>'
        '<option value="1.2">1.2x</option>'
        "</select>"
        "</div>"
        '<span class="audio-status" id="audio-status" role="status"></span>'
        "</section>"
    )


def _render_mute_panel() -> str:
    return (
        '<details class="mute-panel" id="mute-panel">'
        '<summary>Filtr tematów <span class="mute-count" id="mute-count"></span></summary>'
        '<div class="mute-panel-body">'
        '<form class="mute-form" id="mute-form">'
        '<label class="mute-label" for="mute-keyword-input">'
        "Wycisz wątki zawierające słowo lub frazę"
        "</label>"
        '<div class="mute-input-row">'
        '<input id="mute-keyword-input" class="mute-input" type="text" '
        'autocomplete="off" placeholder="np. wybory, cła">'
        '<button type="submit" class="mute-submit-btn">Dodaj</button>'
        '<button type="button" class="mute-undo-btn" data-action="undo-mute" '
        'id="mute-undo-btn" hidden>Cofnij</button>'
        "</div>"
        "</form>"
        '<div class="mute-chips" id="mute-chips" aria-label="Wyciszone słowa-klucze"></div>'
        '<p class="mute-status" id="mute-status" role="status"></p>'
        "</div>"
        "</details>"
    )


def _render_density_switch() -> str:
    return (
        '<div class="density-switch" role="group" aria-label="Tryb czytania">'
        '<button type="button" data-density-choice="full" aria-pressed="true">Pełne wydanie</button>'
        '<button type="button" data-density-choice="scan" aria-pressed="false">Szybki skan</button>'
        "</div>"
    )


def _render_theme_panel() -> str:
    return (
        '<details class="theme-panel">'
        "<summary>Wygląd</summary>"
        '<div class="theme-options" role="group" aria-label="Wybór motywu kontrastu">'
        '<button type="button" data-theme-choice="light-soft" aria-pressed="false">Jasny miękki</button>'
        '<button type="button" data-theme-choice="light-high" aria-pressed="false">Jasny wysoki kontrast</button>'
        '<button type="button" data-theme-choice="dark-soft" aria-pressed="false">Ciemny miękki</button>'
        '<button type="button" data-theme-choice="dark-high" aria-pressed="false">Ciemny wysoki kontrast</button>'
        "</div>"
        "</details>"
    )


@dataclass(frozen=True)
class IssueNavigation:
    prev_filename: Optional[str] = None
    prev_date: Optional[str] = None
    next_filename: Optional[str] = None
    next_date: Optional[str] = None
    archive_filename: str = "index.html"


@dataclass(frozen=True)
class IssueEntry:
    date_iso: str
    filename: str
    path: Path
    topic_count: Optional[int] = None
    read_minutes: Optional[int] = None


def _is_valid_iso_date(value: str) -> bool:
    try:
        datetime.strptime(value, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _extract_issue_metadata(html_path: Path) -> tuple[Optional[int], Optional[int]]:
    content = ""
    try:
        content = html_path.read_text(encoding="utf-8")
    except OSError:
        content = ""

    if content:
        embedded_match = _EMBEDDED_DIGEST_RE.search(content)
        if embedded_match is not None:
            raw_json = embedded_match.group(1).replace("<\\/", "</")
            try:
                artifact = DigestArtifact.model_validate_json(raw_json)
                return (
                    len(artifact.digest.topics),
                    _estimate_reading_minutes(artifact.digest.topics),
                )
            except ValueError:
                pass

    sidecar_json = html_path.with_suffix(".json")
    if sidecar_json.is_file():
        try:
            artifact = load_digest_artifact(sidecar_json)
            return (
                len(artifact.digest.topics),
                _estimate_reading_minutes(artifact.digest.topics),
            )
        except (OSError, ValueError):
            pass

    if content:
        topic_match = _TOPIC_COUNT_FALLBACK_RE.search(content)
        read_match = _READ_MINUTES_FALLBACK_RE.search(content)
        topic_count = int(topic_match.group(1)) if topic_match else None
        read_minutes = int(read_match.group(1)) if read_match else None
        return topic_count, read_minutes

    return None, None


def scan_digest_issues(output_dir: Path) -> list[IssueEntry]:
    if not output_dir.is_dir():
        return []

    entries: list[IssueEntry] = []
    for path in output_dir.iterdir():
        if not path.is_file():
            continue
        match = _DIGEST_FILENAME_RE.match(path.name)
        if match is None:
            continue
        date_iso = match.group(1)
        if not _is_valid_iso_date(date_iso):
            continue
        topic_count, read_minutes = _extract_issue_metadata(path)
        entries.append(
            IssueEntry(
                date_iso=date_iso,
                filename=path.name,
                path=path,
                topic_count=topic_count,
                read_minutes=read_minutes,
            )
        )

    entries.sort(key=lambda item: item.date_iso)
    return entries


def _render_issue_nav(
    navigation: IssueNavigation,
    *,
    placement: Literal["header", "footer"],
) -> str:
    if placement == "header":
        start_marker, end_marker = _NAV_HEADER_START, _NAV_HEADER_END
        aria_label = "Wydania — góra"
    else:
        start_marker, end_marker = _NAV_FOOTER_START, _NAV_FOOTER_END
        aria_label = "Wydania — dół"

    if navigation.prev_filename:
        prev_date_html = (
            f' <span class="issue-nav-date">({html.escape(navigation.prev_date)})</span>'
            if navigation.prev_date
            else ""
        )
        prev_html = (
            '<a class="issue-nav-link issue-nav-link--prev" '
            f'href="{html.escape(navigation.prev_filename, quote=True)}" rel="prev">'
            f'<span aria-hidden="true">←</span> Poprzednie{prev_date_html}'
            "</a>"
        )
    else:
        prev_html = (
            '<span class="issue-nav-disabled issue-nav-link--prev">'
            '<span aria-hidden="true">←</span> Poprzednie'
            "</span>"
        )

    archive_html = (
        '<a class="issue-nav-link issue-nav-link--archive" '
        f'href="{html.escape(navigation.archive_filename, quote=True)}">'
        "Archiwum"
        "</a>"
    )

    if navigation.next_filename:
        next_date_html = (
            f' <span class="issue-nav-date">({html.escape(navigation.next_date)})</span>'
            if navigation.next_date
            else ""
        )
        next_html = (
            '<a class="issue-nav-link issue-nav-link--next" '
            f'href="{html.escape(navigation.next_filename, quote=True)}" rel="next">'
            f'Następne{next_date_html} <span aria-hidden="true">→</span>'
            "</a>"
        )
    else:
        next_html = (
            '<span class="issue-nav-disabled issue-nav-link--next">'
            'Następne <span aria-hidden="true">→</span>'
            "</span>"
        )

    return (
        f"{start_marker}"
        f'<nav class="issue-nav issue-nav--{placement}" aria-label="{html.escape(aria_label, quote=True)}">'
        f"{prev_html}"
        f"{archive_html}"
        f"{next_html}"
        "</nav>"
        f"{end_marker}"
    )


def _replace_marked_block(
    content: str,
    start_marker: str,
    end_marker: str,
    replacement: str,
) -> str:
    start_idx = content.find(start_marker)
    end_idx = content.find(end_marker)
    if start_idx == -1 or end_idx == -1 or start_idx >= end_idx:
        return content
    return content[:start_idx] + replacement + content[end_idx + len(end_marker) :]


def render_archive_index_html(
    issues: list[IssueEntry],
    *,
    template_path: Path = DEFAULT_ARCHIVE_TEMPLATE_PATH,
) -> str:
    template = template_path.read_text(encoding="utf-8")
    ordered = sorted(issues, key=lambda item: item.date_iso, reverse=True)
    issue_count = len(ordered)

    subtitle_parts = [f"<span>Zapisane wydania: {issue_count}</span>"]
    if ordered:
        latest = ordered[0]
        subtitle_parts.append('<span class="meta-dot" aria-hidden="true">•</span>')
        subtitle_parts.append(
            f'<span><a href="{html.escape(latest.filename, quote=True)}">'
            f"Otwórz najnowsze ({html.escape(latest.date_iso)})"
            "</a></span>"
        )
    subtitle_parts.append('<span class="meta-dot" aria-hidden="true">•</span>')
    subtitle_parts.append('<span><a href="feed.xml">Kanał RSS</a></span>')

    header_html = (
        '<div class="masthead-topbar">'
        '<span class="masthead-date">Archiwum wydań</span>'
        f"{_render_theme_panel()}"
        "</div>"
        "<h1>World Digest</h1>"
        f'<p class="masthead-subtitle">{"".join(subtitle_parts)}</p>'
    )

    if ordered:
        items_html: list[str] = []
        for idx, entry in enumerate(ordered):
            latest_badge = (
                '<span class="badge-slate">Najnowsze</span>' if idx == 0 else ""
            )
            meta_parts: list[str] = []
            if entry.topic_count is not None:
                meta_parts.append(f"Wybrane wątki: {entry.topic_count}")
            if entry.read_minutes is not None:
                meta_parts.append(f"ok. {entry.read_minutes} min czytania")
            meta_html = (
                f'<span class="archive-meta">{html.escape(" • ".join(meta_parts))}</span>'
                if meta_parts
                else ""
            )
            items_html.append(
                "<li>"
                f'<a class="archive-link" href="{html.escape(entry.filename, quote=True)}">'
                '<span class="archive-link-main">'
                f'<span class="archive-date">{html.escape(entry.date_iso)}</span>'
                f"{latest_badge}"
                "</span>"
                f"{meta_html}"
                "</a>"
                "</li>"
            )
        main_html = (
            '<section class="archive-section" aria-label="Lista wydań">'
            "<h2>Wszystkie wydania</h2>"
            f'<ol class="archive-list" role="list">{"".join(items_html)}</ol>'
            "</section>"
        )
    else:
        main_html = (
            '<section class="archive-section" aria-label="Lista wydań">'
            '<div class="notice-slate">'
            "<p>Brak zapisanych wydań w tym katalogu. "
            "Po wygenerowaniu pierwszego przeglądu pojawi się on na tej liście.</p>"
            "</div>"
            "</section>"
        )

    footer_html = (
        "<p>Archiwum lokalne World Digest. Wszystkie pliki wydań są zapisywane offline w katalogu wyjściowym.</p>"
    )

    return (
        template.replace("{{PAGE_TITLE}}", "World Digest — Archiwum wydań")
        .replace("{{HEADER_HTML}}", header_html)
        .replace("{{MAIN_HTML}}", main_html)
        .replace("{{FOOTER_HTML}}", footer_html)
    )


def _copy_pwa_assets(output_dir: Path, pwa_dir: Path = DEFAULT_PWA_DIR) -> None:
    if pwa_dir.is_dir():
        for filename in _PWA_ASSET_FILES:
            src = pwa_dir / filename
            if src.is_file():
                shutil.copy2(src, output_dir / filename)
    nojekyll = output_dir / ".nojekyll"
    if not nojekyll.exists():
        nojekyll.write_text("", encoding="utf-8")


def _load_artifact_for_issue(entry: IssueEntry) -> Optional[DigestArtifact]:
    try:
        content = entry.path.read_text(encoding="utf-8")
    except OSError:
        content = ""
    if content:
        embedded_match = _EMBEDDED_DIGEST_RE.search(content)
        if embedded_match is not None:
            raw_json = embedded_match.group(1).replace("<\\/", "</")
            try:
                return DigestArtifact.model_validate_json(raw_json)
            except ValueError:
                pass
    sidecar_json = entry.path.with_suffix(".json")
    if sidecar_json.is_file():
        try:
            return load_digest_artifact(sidecar_json)
        except (OSError, ValueError):
            pass
    return None


def render_rss_feed(
    issues: list[IssueEntry],
    *,
    site_url: Optional[str] = None,
    max_items: int = DEFAULT_RSS_MAX_ITEMS,
) -> str:
    resolved_site_url = _resolve_site_url(site_url)
    base_url = resolved_site_url if resolved_site_url.endswith("/") else f"{resolved_site_url}/"
    feed_url = urljoin(base_url, "feed.xml")
    atom_ns = "http://www.w3.org/2005/Atom"
    ET.register_namespace("atom", atom_ns)

    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = "World Digest"
    ET.SubElement(channel, "link").text = base_url
    ET.SubElement(channel, "description").text = (
        "Spokojny codzienny przegląd wydarzeń ze świata w standardzie AuDHD."
    )
    ET.SubElement(channel, "language").text = "pl"
    ET.SubElement(
        channel,
        f"{{{atom_ns}}}link",
        {"href": feed_url, "rel": "self", "type": "application/rss+xml"},
    )

    ordered = sorted(issues, key=lambda item: item.date_iso, reverse=True)
    if max_items > 0:
        ordered = ordered[:max_items]
    if ordered:
        latest_dt = datetime.strptime(ordered[0].date_iso, "%Y-%m-%d").replace(
            hour=6, minute=30, tzinfo=timezone.utc
        )
        ET.SubElement(channel, "lastBuildDate").text = format_datetime(latest_dt)

    for entry in ordered:
        artifact = _load_artifact_for_issue(entry)
        item_url = urljoin(base_url, entry.filename)
        item_el = ET.SubElement(channel, "item")
        ET.SubElement(item_el, "title").text = f"World Digest — {entry.date_iso}"
        ET.SubElement(item_el, "link").text = item_url
        guid_el = ET.SubElement(item_el, "guid", {"isPermaLink": "true"})
        guid_el.text = item_url

        if artifact is not None:
            pub_dt = artifact.generated_at_utc
            if pub_dt.tzinfo is None:
                pub_dt = pub_dt.replace(tzinfo=timezone.utc)
            lines = []
            for topic in artifact.digest.topics:
                headline = topic.topic_headline_pl.strip()
                summary = topic.summary_pl.strip()
                if summary:
                    lines.append(f"• {headline}: {summary[:220]}")
                else:
                    lines.append(f"• {headline}")
            description = (
                "\n".join(lines)
                if lines
                else "Brak wybranych wątków w tym wydaniu."
            )
        else:
            pub_dt = datetime.strptime(entry.date_iso, "%Y-%m-%d").replace(
                hour=6, minute=30, tzinfo=timezone.utc
            )
            description = f"Wydanie z dnia {entry.date_iso}."

        ET.SubElement(item_el, "pubDate").text = format_datetime(pub_dt)
        ET.SubElement(item_el, "description").text = description

    ET.indent(rss, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(
        rss, encoding="unicode"
    ) + "\n"


def write_rss_feed(
    issues: list[IssueEntry],
    output_dir: Path,
    *,
    site_url: Optional[str] = None,
    max_items: int = DEFAULT_RSS_MAX_ITEMS,
) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    feed_path = output_dir / "feed.xml"
    feed_path.write_text(
        render_rss_feed(issues, site_url=site_url, max_items=max_items),
        encoding="utf-8",
    )
    return feed_path


def render_newsletter_html(artifact: DigestArtifact) -> str:
    date_iso = artifact.generated_at_utc.date().isoformat()
    topic_count = len(artifact.digest.topics)
    read_minutes = _estimate_reading_minutes(artifact.digest.topics)

    stories_html: list[str] = []
    for idx, topic in enumerate(artifact.digest.topics, start=1):
        headline = html.escape(topic.topic_headline_pl)
        lead = html.escape(topic.summary_pl.strip()) if topic.summary_pl.strip() else ""
        lead_block = (
            f'<p style="margin:0 0 12px 0;color:#394047;line-height:1.6;">{lead}</p>'
            if lead
            else ""
        )
        whats_new_block = ""
        if topic.is_continuation and topic.whats_new_pl and topic.whats_new_pl.strip():
            whats_new_block = (
                '<p style="margin:0 0 12px 0;padding:8px 12px;background-color:#EBF0F4;'
                'border-left:3px solid #36526A;color:#394047;font-size:14px;line-height:1.5;">'
                '<strong style="color:#36526A;">Kontynuacja — co się zmieniło:</strong> '
                f"{html.escape(topic.whats_new_pl.strip())}</p>"
            )

        fact_items: list[str] = []
        for pt in topic.facts:
            safe_url = sanitize_url(pt.source_url)
            src_html = (
                f'<a href="{html.escape(safe_url, quote=True)}" style="color:#294D6B;">'
                f"{html.escape(pt.source_name)}</a>"
                if safe_url
                else html.escape(pt.source_name)
            )
            fact_items.append(
                f'<li style="margin:0 0 8px 0;line-height:1.55;">{html.escape(pt.text)} ({src_html})</li>'
            )
        facts_block = (
            f'<ul style="margin:0 0 12px 0;padding-left:20px;color:#394047;">{"".join(fact_items)}</ul>'
            if fact_items
            else ""
        )

        persp_block = ""
        if topic.left_perspective:
            persp_items: list[str] = []
            for pt in topic.left_perspective:
                safe_url = sanitize_url(pt.source_url)
                src_html = (
                    f'<a href="{html.escape(safe_url, quote=True)}" style="color:#294D6B;">'
                    f"{html.escape(pt.source_name)}</a>"
                    if safe_url
                    else html.escape(pt.source_name)
                )
                persp_items.append(
                    f'<li style="margin:0 0 8px 0;line-height:1.55;">{html.escape(pt.text)} ({src_html})</li>'
                )
            persp_block = (
                '<p style="margin:12px 0 6px 0;font-weight:700;color:#36526A;">Perspektywa progresywna</p>'
                f'<ul style="margin:0;padding-left:20px;color:#394047;">{"".join(persp_items)}</ul>'
            )

        stories_html.append(
            '<section style="padding:20px 0;border-bottom:1px solid #DDD5C7;">'
            f'<p style="margin:0 0 6px 0;font-size:13px;color:#555D66;">Wątek {idx:02d}</p>'
            f'<h2 style="margin:0 0 10px 0;font-size:20px;line-height:1.3;color:#1F2428;">{headline}</h2>'
            f"{lead_block}"
            f"{whats_new_block}"
            f"{facts_block}"
            f"{persp_block}"
            "</section>"
        )

    body_content = (
        "".join(stories_html)
        if stories_html
        else '<p style="color:#394047;line-height:1.6;">Brak wybranych wątków w tym wydaniu.</p>'
    )

    if artifact.digest.secondary_topics:
        sec_items: list[str] = []
        for topic in artifact.digest.secondary_topics:
            sec_headline = html.escape(topic.topic_headline_pl.strip())
            sec_summary = html.escape(topic.summary_pl.strip())
            sec_links: list[str] = []
            for src in topic.sources:
                safe_url = sanitize_url(src.source_url)
                name_esc = html.escape(src.source_name)
                if safe_url is not None:
                    sec_links.append(
                        f'<a href="{html.escape(safe_url, quote=True)}" style="color:#294D6B;">{name_esc}</a>'
                    )
                else:
                    sec_links.append(name_esc)
            links_line = (
                f'<p style="margin:6px 0 0 0;font-size:13px;color:#555D66;">Źródła: {", ".join(sec_links)}</p>'
                if sec_links
                else ""
            )
            summary_block = (
                f'<p style="margin:0;font-size:14px;color:#394047;line-height:1.55;">{sec_summary}</p>'
                if sec_summary
                else ""
            )
            sec_items.append(
                '<li style="margin:0 0 14px 0;">'
                f'<p style="margin:0 0 4px 0;font-size:16px;font-weight:700;color:#1F2428;">{sec_headline}</p>'
                f"{summary_block}"
                f"{links_line}"
                "</li>"
            )
        body_content += (
            '<section style="padding:20px 0 4px 0;">'
            '<h2 style="margin:0 0 12px 0;font-size:18px;line-height:1.3;color:#36526A;">Więcej ze świata</h2>'
            f'<ul style="margin:0;padding-left:20px;color:#394047;">{"".join(sec_items)}</ul>'
            "</section>"
        )

    return (
        "<!doctype html>\n"
        '<html lang="pl">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"  <title>World Digest Newsletter — {html.escape(date_iso)}</title>\n"
        "</head>\n"
        '<body style="margin:0;padding:24px 16px;background-color:#FAF7F2;color:#1F2428;'
        'font-family:system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif;font-size:16px;">\n'
        '  <div style="max-width:600px;margin:0 auto;">\n'
        '    <header style="padding-bottom:16px;border-bottom:2px solid #C9BFAE;">\n'
        '      <h1 style="margin:0 0 8px 0;font-size:28px;line-height:1.2;color:#1F2428;">World Digest</h1>\n'
        f'      <p style="margin:0;font-size:14px;color:#555D66;">Wydanie {html.escape(date_iso)} • '
        f"Wybrane wątki: {topic_count} • ok. {read_minutes} min czytania</p>\n"
        "    </header>\n"
        f"    <main>{body_content}</main>\n"
        '    <footer style="padding-top:16px;font-size:13px;color:#555D66;line-height:1.5;">\n'
        f"      <p style=\"margin:0;\">Koniec przeglądu z dnia {html.escape(date_iso)}. "
        "Wygenerowano lokalnie przez World Digest MVP.</p>\n"
        "    </footer>\n"
        "  </div>\n"
        "</body>\n"
        "</html>\n"
    )


def save_newsletter_html(
    artifact: DigestArtifact,
    *,
    output_path: Optional[Path] = None,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
) -> Path:
    target = output_path or (
        output_dir / f"newsletter_{artifact.generated_at_utc.date().isoformat()}.html"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_newsletter_html(artifact), encoding="utf-8")
    return target


def sync_archive_and_navigation(
    output_dir: Path,
    *,
    archive_template_path: Path = DEFAULT_ARCHIVE_TEMPLATE_PATH,
    pwa_dir: Path = DEFAULT_PWA_DIR,
    site_url: Optional[str] = None,
    max_rss_items: int = DEFAULT_RSS_MAX_ITEMS,
) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    issues = scan_digest_issues(output_dir)

    for idx, entry in enumerate(issues):
        prev_entry = issues[idx - 1] if idx > 0 else None
        next_entry = issues[idx + 1] if idx + 1 < len(issues) else None
        nav = IssueNavigation(
            prev_filename=prev_entry.filename if prev_entry else None,
            prev_date=prev_entry.date_iso if prev_entry else None,
            next_filename=next_entry.filename if next_entry else None,
            next_date=next_entry.date_iso if next_entry else None,
        )
        original = entry.path.read_text(encoding="utf-8")
        updated = _replace_marked_block(
            original,
            _NAV_HEADER_START,
            _NAV_HEADER_END,
            _render_issue_nav(nav, placement="header"),
        )
        updated = _replace_marked_block(
            updated,
            _NAV_FOOTER_START,
            _NAV_FOOTER_END,
            _render_issue_nav(nav, placement="footer"),
        )
        if updated != original:
            entry.path.write_text(updated, encoding="utf-8")

    index_path = output_dir / "index.html"
    index_html = render_archive_index_html(issues, template_path=archive_template_path)
    index_path.write_text(index_html, encoding="utf-8")
    write_rss_feed(issues, output_dir, site_url=site_url, max_items=max_rss_items)
    _copy_pwa_assets(output_dir, pwa_dir=pwa_dir)
    return index_path


def render_digest_html(
    artifact: DigestArtifact,
    *,
    template_path: Path = DEFAULT_TEMPLATE_PATH,
    navigation: Optional[IssueNavigation] = None,
) -> str:
    template = template_path.read_text(encoding="utf-8")
    nav = navigation or IssueNavigation()

    date_iso = artifact.generated_at_utc.date().isoformat()
    time_utc = artifact.generated_at_utc.strftime("%H:%M UTC")
    topic_count = len(artifact.digest.topics)
    secondary_count = len(artifact.digest.secondary_topics)
    read_minutes = _estimate_reading_minutes(artifact.digest.topics)

    page_title = f"World Digest — {date_iso}"
    secondary_meta_html = (
        '<span class="meta-dot" aria-hidden="true">•</span>'
        f"<span>Więcej ze świata: +{secondary_count}</span>"
        if secondary_count > 0
        else ""
    )

    header_html = (
        '<div class="masthead-topbar">'
        f'<span class="masthead-date">Wydanie {html.escape(date_iso)} • {html.escape(time_utc)}</span>'
        '<div class="masthead-controls">'
        f"{_render_density_switch()}"
        f"{_render_theme_panel()}"
        "</div>"
        "</div>"
        "<h1>World Digest</h1>"
        '<p class="masthead-subtitle">'
        f"<span>Przegląd dnia {html.escape(date_iso)}</span>"
        '<span class="meta-dot" aria-hidden="true">•</span>'
        f"<span>Wybrane wątki: {topic_count}</span>"
        f"{secondary_meta_html}"
        '<span class="meta-dot" aria-hidden="true">•</span>'
        f"<span>ok. {read_minutes} min czytania</span>"
        '<span class="meta-dot" aria-hidden="true">•</span>'
        f"<span>ostatnie {artifact.window_hours} godzin</span>"
        "</p>"
        f"{_render_issue_nav(nav, placement='header')}"
    )

    if artifact.digest.topics:
        role_by_name = _build_role_lookup(artifact)
        stories = [
            _render_story(idx, topic, role_by_name)
            for idx, topic in enumerate(artifact.digest.topics, start=1)
        ]
        topics_section_html = (
            '<section class="topics-section" aria-label="Wybrane wątki">'
            '<div class="section-toolbar">'
            '<span class="section-label">Najważniejsze wydarzenia</span>'
            '<button type="button" class="toggle-all-btn" '
            'data-action="toggle-all-topics" aria-expanded="false">'
            '<span class="label-expand">Rozwiń wszystkie</span>'
            '<span class="label-collapse">Zwiń wszystkie</span>'
            "</button>"
            "</div>"
            f"{_render_audio_bar()}"
            f"{_render_mute_panel()}"
            f'<div class="stories-list">{"".join(stories)}</div>'
            "</section>"
        )
    else:
        topics_section_html = (
            '<section class="topics-section" aria-label="Wybrane wątki">'
            '<div class="notice-slate">'
            "<p>Brak wybranych wątków w tym oknie czasowym. "
            f"Kanały nie dostarczyły artykułów spełniających kryteria z ostatnich {artifact.window_hours} godzin. "
            "Sprawdź sekcję statusu źródeł poniżej.</p>"
            "</div>"
            "</section>"
        )

    more_section_html = _render_more_section(artifact.digest.secondary_topics)
    main_html = f"{topics_section_html}{more_section_html}{_render_status_panel(artifact)}"

    footer_html = (
        f'<div data-closure-container data-date="{html.escape(date_iso, quote=True)}">'
        "<h2>Koniec dzisiejszego przeglądu</h2>"
        f"<p>Koniec dzisiejszego przeglądu. To wszystkie wybrane wątki z ostatnich {artifact.window_hours} godzin.</p>"
        '<div class="closure-actions">'
        '<button type="button" data-action="complete-digest">Zakończ przegląd na dziś</button>'
        "</div>"
        '<div class="closure-done-panel" id="closure-done-panel" hidden>'
        "<p>Przegląd został zamknięty na dziś. Możesz zamknąć tę kartę.</p>"
        '<button type="button" data-action="undo-complete">Cofnij</button>'
        "</div>"
        "</div>"
        '<details class="shortcuts-panel">'
        "<summary>Skróty klawiszowe</summary>"
        '<ul class="shortcuts-list">'
        '<li><kbd>j</kbd> — następny wątek</li>'
        '<li><kbd>k</kbd> — poprzedni wątek</li>'
        '<li><kbd>Enter</kbd> — rozwiń lub zwiń szczegóły aktywnego wątku</li>'
        '<li><kbd>r</kbd> — oznacz aktywny wątek jako przeczytany</li>'
        "</ul>"
        "</details>"
        f"{_render_issue_nav(nav, placement='footer')}"
    )

    digest_json = json.dumps(artifact.model_dump(mode="json"), ensure_ascii=False).replace(
        "</", "<\\/"
    )
    markdown_map = {
        f"story-{idx}": format_story_markdown(topic)
        for idx, topic in enumerate(artifact.digest.topics, start=1)
    }
    digest_markdown_json = json.dumps(markdown_map, ensure_ascii=False).replace(
        "</", "<\\/"
    )

    result = (
        template.replace("{{PAGE_TITLE}}", html.escape(page_title))
        .replace("{{HEADER_HTML}}", header_html)
        .replace("{{MAIN_HTML}}", main_html)
        .replace("{{FOOTER_HTML}}", footer_html)
        .replace("{{DIGEST_JSON}}", digest_json)
        .replace("{{DIGEST_MARKDOWN_JSON}}", digest_markdown_json)
        .replace(
            'id="closure-ritual"',
            f'id="closure-ritual" data-digest-date="{html.escape(date_iso, quote=True)}"',
        )
    )
    return result


def save_digest_html(
    artifact: DigestArtifact,
    *,
    output_path: Optional[Path] = None,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    template_path: Path = DEFAULT_TEMPLATE_PATH,
    update_archive: bool = True,
) -> Path:
    target = output_path or (
        output_dir / f"digest_{artifact.generated_at_utc.date().isoformat()}.html"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    rendered = render_digest_html(artifact, template_path=template_path)
    target.write_text(rendered, encoding="utf-8")
    if update_archive:
        sync_archive_and_navigation(target.parent)
    return target


def render_from_json_file(
    json_path: Path,
    *,
    output_path: Optional[Path] = None,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    template_path: Path = DEFAULT_TEMPLATE_PATH,
    update_archive: bool = True,
) -> Path:
    artifact = load_digest_artifact(json_path)
    return save_digest_html(
        artifact,
        output_path=output_path,
        output_dir=output_dir,
        template_path=template_path,
        update_archive=update_archive,
    )
