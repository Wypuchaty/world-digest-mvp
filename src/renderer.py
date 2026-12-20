from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from src.models import CitedPoint, DigestArtifact, TopicSynthesis

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TEMPLATE_PATH = ROOT / "templates" / "digest.html"
DEFAULT_OUTPUT_DIR = ROOT / "output"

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


def _estimate_reading_minutes(topics: list[TopicSynthesis]) -> int:
    words = 0
    for topic in topics:
        words += len(topic.topic_headline_pl.split())
        words += len(topic.summary_pl.split())
        if topic.context_pl:
            words += len(topic.context_pl.split())
        for pt in topic.facts:
            words += len(pt.text.split())
        if topic.left_perspective:
            for pt in topic.left_perspective:
                words += len(pt.text.split())
    return max(1, round(words / 180)) if words else 1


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


def _render_story(index: int, topic: TopicSynthesis) -> str:
    headline = html.escape(topic.topic_headline_pl)
    coverage_label = _COVERAGE_LABELS.get(topic.coverage_status, html.escape(topic.coverage_status))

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
        '<article class="story">'
        '<div class="story-eyebrow">'
        f'<span class="story-number">{index:02d}</span>'
        f'<span class="badge-slate">{html.escape(coverage_label)}</span>'
        f"{sources_span}"
        "</div>"
        f'<h2 class="story-headline">{headline}</h2>'
        f"{lead_html}"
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


def render_digest_html(
    artifact: DigestArtifact,
    *,
    template_path: Path = DEFAULT_TEMPLATE_PATH,
) -> str:
    template = template_path.read_text(encoding="utf-8")

    date_iso = artifact.generated_at_utc.date().isoformat()
    time_utc = artifact.generated_at_utc.strftime("%H:%M UTC")
    topic_count = len(artifact.digest.topics)
    read_minutes = _estimate_reading_minutes(artifact.digest.topics)

    page_title = f"World Digest — {date_iso}"

    header_html = (
        '<div class="masthead-topbar">'
        f'<span class="masthead-date">Wydanie {html.escape(date_iso)} • {html.escape(time_utc)}</span>'
        f"{_render_theme_panel()}"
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
    )

    if artifact.digest.topics:
        stories = [
            _render_story(idx, topic)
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
    )

    digest_json = json.dumps(artifact.model_dump(mode="json"), ensure_ascii=False).replace(
        "</", "<\\/"
    )

    result = (
        template.replace("{{PAGE_TITLE}}", html.escape(page_title))
        .replace("{{HEADER_HTML}}", header_html)
        .replace("{{MAIN_HTML}}", main_html)
        .replace("{{FOOTER_HTML}}", footer_html)
        .replace("{{DIGEST_JSON}}", digest_json)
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
) -> Path:
    target = output_path or (
        output_dir / f"digest_{artifact.generated_at_utc.date().isoformat()}.html"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    rendered = render_digest_html(artifact, template_path=template_path)
    target.write_text(rendered, encoding="utf-8")
    return target


def render_from_json_file(
    json_path: Path,
    *,
    output_path: Optional[Path] = None,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    template_path: Path = DEFAULT_TEMPLATE_PATH,
) -> Path:
    artifact = load_digest_artifact(json_path)
    return save_digest_html(
        artifact,
        output_path=output_path,
        output_dir=output_dir,
        template_path=template_path,
    )
