from __future__ import annotations

import html
import json
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import urlsplit

from src.models import CitedPoint, DigestArtifact, TopicSynthesis

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TEMPLATE_PATH = ROOT / "templates" / "digest.html"
DEFAULT_ARCHIVE_TEMPLATE_PATH = ROOT / "templates" / "index.html"
DEFAULT_PWA_DIR = ROOT / "templates" / "pwa"
DEFAULT_OUTPUT_DIR = ROOT / "output"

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

    sources_span = f'<span class="story-sources">{sources_line}</span>' if sources_line else ""
    summary_label = f"Rozwiń fakty i perspektywę ({source_count})"

    return (
        f'<article class="story" id="{story_id}" data-story-id="{story_id}">'
        '<div class="story-eyebrow">'
        f'<span class="story-number">{index:02d}</span>'
        f'<span class="badge-slate">{html.escape(coverage_label)}</span>'
        f'<span class="story-read-time">ok. {topic_read_minutes} min czytania</span>'
        f"{sources_span}"
        "</div>"
        f'<h2 class="story-headline">{headline}</h2>'
        f"{lead_html}"
        f"{coverage_html}"
        '<div class="story-actions">'
        '<button type="button" class="story-action-btn" data-action="toggle-read" '
        f'data-story-id="{story_id}" aria-pressed="false">Przeczytane</button>'
        '<span class="copy-control">'
        '<button type="button" class="story-action-btn" command="--copy-markdown" '
        f'commandfor="{story_id}" data-action="copy-markdown" '
        f'data-story-id="{story_id}">Kopiuj jako Markdown</button>'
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
        "</div>"
        "</details>"
        "</article>"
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


def sync_archive_and_navigation(
    output_dir: Path,
    *,
    archive_template_path: Path = DEFAULT_ARCHIVE_TEMPLATE_PATH,
    pwa_dir: Path = DEFAULT_PWA_DIR,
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
    read_minutes = _estimate_reading_minutes(artifact.digest.topics)

    page_title = f"World Digest — {date_iso}"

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

    main_html = f"{topics_section_html}{_render_status_panel(artifact)}"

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
