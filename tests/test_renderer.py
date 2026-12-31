from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

import pytest

import run as run_cli
from src.llm_pipeline import save_digest_json
from src.models import (
    CitedPoint,
    DigestArtifact,
    DigestOutput,
    FeedStatus,
    SecondarySource,
    SecondaryTopic,
    TopicSynthesis,
    ValidationIssue,
)
from src.renderer import (
    render_digest_html,
    render_from_json_file,
    render_newsletter_html,
    sanitize_url,
    save_digest_html,
    scan_digest_issues,
    sync_archive_and_navigation,
)

FIXED_NOW = datetime(2026, 12, 20, 8, 30, 0, tzinfo=timezone.utc)


def _sample_artifact(
    *,
    topics: list[TopicSynthesis] | None = None,
    feed_statuses: list[FeedStatus] | None = None,
    issues: list[ValidationIssue] | None = None,
) -> DigestArtifact:
    if topics is None:
        topics = [
            TopicSynthesis(
                topic_headline_pl="Regulacje czasu pracy i algorytmów w UE",
                summary_pl="Parlament Europejski zakończył pierwszy etap prac nad przejrzystością algorytmów kadrowych. Nowe przepisy mają objąć duże przedsiębiorstwa zatrudniające powyżej 250 osób.",
                context_pl="Zmiany wpisują się w unijny pakiet regulacji dotyczących nadzoru człowieka nad zautomatyzowanym zarządzaniem pracą.",
                facts=[
                    CitedPoint(
                        text="Parlament omówił projekt przepisów o przejrzystości algorytmów kadrowych.",
                        source_url="https://bbc.test/eu-ai-work",
                        source_name="BBC News (World)",
                    )
                ],
                left_perspective=[
                    CitedPoint(
                        text="Związki zawodowe domagają się prawa do weryfikacji decyzji systemów.",
                        source_url="https://guardian.test/unions-ai",
                        source_name="The Guardian (World)",
                    )
                ],
                coverage_status="FULL_TEXT",
            )
        ]
    if feed_statuses is None:
        feed_statuses = [
            FeedStatus(
                id="bbc",
                name="BBC News (World)",
                role="FAKT",
                rss_url="https://bbc.test/rss",
                http_status=200,
                total_entries=10,
                last_24h=4,
                avg_chars=1200,
                coverage_status="FULL_TEXT",
            )
        ]
    return DigestArtifact(
        generated_at_utc=FIXED_NOW,
        window_hours=24,
        stage1_model="gemini-3.5-flash-lite",
        stage2_model="gemini-3.8-flash",
        input_article_count=4,
        selected_cluster_count=len(topics),
        is_valid=not any(i.severity == "error" for i in (issues or [])),
        issues=issues or [],
        feed_statuses=feed_statuses,
        digest=DigestOutput(topics=topics),
    )


def _extract_style_block(html_text: str) -> str:
    match = re.search(r"<style>(.*?)</style>", html_text, flags=re.DOTALL | re.IGNORECASE)
    assert match is not None, "Brak sekcji <style> w wyrenderowanym HTML."
    return match.group(1)


def _extract_visible_body_text(html_text: str) -> str:
    body_match = re.search(r"<body\b[^>]*>(.*?)</body>", html_text, flags=re.DOTALL | re.IGNORECASE)
    assert body_match is not None
    body = body_match.group(1)
    body = re.sub(r"<script.*?</script>", "", body, flags=re.DOTALL | re.IGNORECASE)
    body = re.sub(r"<style.*?</style>", "", body, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", body)
    return re.sub(r"\s+", " ", text).strip()


def test_render_digest_and_roundtrip_from_json(tmp_path: Path) -> None:
    artifact = _sample_artifact()
    json_path = save_digest_json(artifact, output_dir=tmp_path)
    html_path = render_from_json_file(json_path, output_dir=tmp_path)

    assert html_path.name == "digest_2026-12-20.html"
    assert html_path.exists()

    content = html_path.read_text(encoding="utf-8")
    assert "World Digest" in content
    assert "2026-12-20" in content
    assert "Regulacje czasu pracy i algorytmów w UE" in content
    assert "Parlament Europejski zakończył pierwszy etap prac" in content
    assert "Zmiany wpisują się w unijny pakiet regulacji" in content
    assert '<article class="story" id="story-1" data-story-id="story-1">' in content
    assert "https://bbc.test/eu-ai-work" in content
    assert "https://guardian.test/unions-ai" in content

    embedded = re.search(
        r'<script id="digest-data" type="application/json">(.*?)</script>',
        content,
        flags=re.DOTALL,
    )
    assert embedded is not None
    parsed = json.loads(embedded.group(1))
    assert parsed["schema_version"] == "1.0"
    assert len(parsed["digest"]["topics"]) == 1


def test_audhd_hci_invariants_in_rendered_html() -> None:
    artifact = _sample_artifact()
    rendered = render_digest_html(artifact)
    css = _extract_style_block(rendered)

    assert "#FAF7F2" in css
    assert "#1F2428" in css
    assert "data-theme-choice" not in rendered
    assert 'class="theme-panel"' not in rendered
    for removed_theme in ("light-high", "dark-soft", "dark-high"):
        assert removed_theme not in css

    assert re.search(r"#(?:fff(?:fff)?|000(?:000)?)\b", css, flags=re.IGNORECASE) is None
    assert re.search(r"font-style\s*:\s*italic", css, flags=re.IGNORECASE) is None
    assert "prefers-reduced-motion" in css
    assert "line-height: 1.6" in css

    for summary in re.findall(r"<summary>(.*?)</summary>", rendered, flags=re.DOTALL | re.IGNORECASE):
        assert re.search(r"<h[23]\b", summary, flags=re.IGNORECASE) is None

    visible_text = _extract_visible_body_text(rendered)
    assert "!" not in visible_text

    assert "<footer" in rendered
    assert "Zakończ przegląd na dziś" in rendered
    assert "Cofnij" in rendered


def test_left_perspective_none_and_snippet_only() -> None:
    topic = TopicSynthesis(
        topic_headline_pl="Nowa ustawa budżetowa w parlamencie",
        facts=[
            CitedPoint(
                text="Projekt ustawy przeszedł do dalszych prac komisji.",
                source_url="https://osw.test/budget",
                source_name="OSW",
            )
        ],
        left_perspective=None,
        coverage_status="SNIPPET_ONLY",
    )
    rendered = render_digest_html(_sample_artifact(topics=[topic]))

    assert "Brak źródeł z koszyka Perspektywa dla tego wątku w ostatnich 24 godzinach." in rendered
    assert "Tylko skrót RSS" in rendered
    assert "notice-slate" in rendered
    assert "Ten wątek powstał wyłącznie na podstawie krótkich opisów RSS." in rendered


def test_empty_topics_and_amber_status_panel() -> None:
    feed_error = FeedStatus(
        id="jacobin",
        name="Jacobin",
        role="PERSPEKTYWA",
        rss_url="https://jacobin.test/rss",
        http_status=503,
        coverage_status="ERROR",
        error="HTTP 503",
    )
    issue = ValidationIssue(
        severity="warning",
        code="MICROCOPY_EXCLAMATION",
        message="Wątek 0: wykryto wykrzyknik w tekście (zasada AuDHD).",
        topic_index=0,
    )
    rendered = render_digest_html(
        _sample_artifact(topics=[], feed_statuses=[feed_error], issues=[issue])
    )

    assert "Brak wybranych wątków w tym oknie czasowym." in rendered
    assert "status-panel notice-amber" in rendered
    assert "Jacobin" in rendered
    assert "HTTP 503" in rendered
    assert "MICROCOPY_EXCLAMATION" in rendered
    assert "Kanały: 0 aktywnych, 1 z błędem" in rendered


def test_security_xss_and_url_sanitization() -> None:
    assert sanitize_url("javascript:alert(1)") is None
    assert sanitize_url("data:text/html,<script>") is None
    assert sanitize_url("https://example.org/news") == "https://example.org/news"
    assert sanitize_url("http://example.org/news") == "http://example.org/news"

    malicious_topic = TopicSynthesis(
        topic_headline_pl="<script>alert(1)</script> Tytuł",
        facts=[
            CitedPoint(
                text="Tekst z </script><img src=x onerror=alert(2)>",
                source_url="javascript:alert(3)",
                source_name="Złe źródło",
            )
        ],
        left_perspective=None,
        coverage_status="FULL_TEXT",
    )
    rendered = render_digest_html(_sample_artifact(topics=[malicious_topic]))

    assert "<script>alert(1)</script>" not in rendered
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
    assert 'href="javascript:' not in rendered

    embedded = re.search(
        r'<script id="digest-data" type="application/json">(.*?)</script>',
        rendered,
        flags=re.DOTALL,
    )
    assert embedded is not None
    assert "<\\/script>" in embedded.group(1)
    parsed = json.loads(embedded.group(1))
    assert "<script>alert(1)</script>" in parsed["digest"]["topics"][0]["topic_headline_pl"]


def test_run_cli_from_json_offline(tmp_path: Path) -> None:
    artifact = _sample_artifact()
    json_path = save_digest_json(artifact, output_dir=tmp_path)
    out_dir = tmp_path / "rendered"

    exit_code = run_cli.main(
        ["--from-json", str(json_path), "--output-dir", str(out_dir), "--no-open"]
    )
    assert exit_code == 0
    html_path = out_dir / "digest_2026-12-20.html"
    assert html_path.exists()
    assert "Regulacje czasu pracy i algorytmów w UE" in html_path.read_text(encoding="utf-8")


def test_run_cli_full_flow_mocked(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    artifact = _sample_artifact()

    monkeypatch.setattr(run_cli, "load_sources", lambda _path: [])
    monkeypatch.setattr(
        run_cli,
        "fetch_all_feeds",
        lambda _sources, **_kwargs: (artifact.feed_statuses, []),
    )
    monkeypatch.setattr(run_cli, "run_pipeline", lambda _articles, **_kwargs: artifact)

    exit_code = run_cli.main(["--output-dir", str(tmp_path), "--no-open"])
    assert exit_code == 0
    assert (tmp_path / "digest_2026-12-20.json").exists()
    assert (tmp_path / "digest_2026-12-20.html").exists()


def test_source_coverage_balanced_and_deduplicated() -> None:
    feed_statuses = [
        FeedStatus(
            id="bbc",
            name="BBC News (World)",
            role="FAKT",
            rss_url="https://bbc.test/rss",
            http_status=200,
            coverage_status="FULL_TEXT",
        ),
        FeedStatus(
            id="oko",
            name="OKO.press",
            role="PERSPEKTYWA",
            rss_url="https://oko.test/rss",
            http_status=200,
            coverage_status="FULL_TEXT",
        ),
        FeedStatus(
            id="guardian",
            name="The Guardian (World)",
            role="PERSPEKTYWA",
            rss_url="https://guardian.test/rss",
            http_status=200,
            coverage_status="FULL_TEXT",
        ),
    ]
    topic = TopicSynthesis(
        topic_headline_pl="Wątek ze źródłami z obu koszyków",
        facts=[
            CitedPoint(
                text="Punkt pierwszy BBC.",
                source_url="https://bbc.test/a",
                source_name="BBC News (World)",
            ),
            CitedPoint(
                text="Punkt drugi BBC.",
                source_url="https://bbc.test/b",
                source_name="BBC News (World)",
            ),
            CitedPoint(
                text="Punkt faktograficzny z OKO.press.",
                source_url="https://oko.test/a",
                source_name="OKO.press",
            ),
        ],
        left_perspective=[
            CitedPoint(
                text="Komentarz OKO.press.",
                source_url="https://oko.test/a",
                source_name="OKO.press",
            ),
            CitedPoint(
                text="Komentarz The Guardian.",
                source_url="https://guardian.test/a",
                source_name="The Guardian (World)",
            ),
        ],
        coverage_status="FULL_TEXT",
    )
    rendered = render_digest_html(_sample_artifact(topics=[topic], feed_statuses=feed_statuses))

    assert "class=\"coverage-segment coverage-segment--fact\"" in rendered
    assert "class=\"coverage-segment coverage-segment--perspective\"" in rendered
    assert "Fakt: 1" in rendered
    assert "Perspektywa: 2" in rendered
    assert 'class="badge-blindspot"' not in rendered
    assert "Martwe pole" not in rendered


def test_source_coverage_blindspot_missing_perspective() -> None:
    topic = TopicSynthesis(
        topic_headline_pl="Wątek wyłącznie z koszyka Fakt",
        facts=[
            CitedPoint(
                text="Jedyny punkt faktograficzny.",
                source_url="https://bbc.test/only-fact",
                source_name="BBC News (World)",
            )
        ],
        left_perspective=None,
        coverage_status="FULL_TEXT",
    )
    rendered = render_digest_html(_sample_artifact(topics=[topic]))

    assert "Fakt: 1" in rendered
    assert "Perspektywa: 0" in rendered
    assert "class=\"coverage-segment coverage-segment--fact\"" in rendered
    assert "class=\"coverage-segment coverage-segment--perspective\"" not in rendered
    assert "Martwe pole: tylko koszyk Fakt (brak źródeł Perspektywa)" in rendered


def test_source_coverage_blindspot_missing_fact() -> None:
    feed_statuses = [
        FeedStatus(
            id="oko",
            name="OKO.press",
            role="PERSPEKTYWA",
            rss_url="https://oko.test/rss",
            http_status=200,
            coverage_status="FULL_TEXT",
        )
    ]
    topic = TopicSynthesis(
        topic_headline_pl="Wątek wyłącznie z koszyka Perspektywa",
        facts=[
            CitedPoint(
                text="Fakt opisany w źródle Perspektywa.",
                source_url="https://oko.test/only-perspective",
                source_name="OKO.press",
            )
        ],
        left_perspective=[
            CitedPoint(
                text="Komentarz z tego samego źródła.",
                source_url="https://oko.test/only-perspective",
                source_name="OKO.press",
            )
        ],
        coverage_status="FULL_TEXT",
    )
    rendered = render_digest_html(_sample_artifact(topics=[topic], feed_statuses=feed_statuses))

    assert "Fakt: 0" in rendered
    assert "Perspektywa: 1" in rendered
    assert "class=\"coverage-segment coverage-segment--perspective\"" in rendered
    assert "class=\"coverage-segment coverage-segment--fact\"" not in rendered
    assert "Martwe pole: tylko koszyk Perspektywa (brak źródeł Fakt)" in rendered


def test_source_coverage_empty_sources() -> None:
    topic = TopicSynthesis(
        topic_headline_pl="Wątek bez źródeł",
        facts=[],
        left_perspective=None,
        coverage_status="FULL_TEXT",
    )
    rendered = render_digest_html(_sample_artifact(topics=[topic]))

    assert 'class="coverage-bar"' not in rendered
    assert 'class="badge-blindspot"' not in rendered
    assert "Martwe pole" not in rendered


def test_density_switch_and_scan_mode_markup() -> None:
    rendered = render_digest_html(_sample_artifact())
    css = _extract_style_block(rendered)

    assert 'data-density="full"' in rendered
    assert 'data-density-choice="full"' in rendered
    assert 'data-density-choice="scan"' in rendered
    assert "Pełne wydanie" in rendered
    assert "Szybki skan" in rendered
    assert "wd_density" in rendered
    assert 'html[data-density="scan"]' in css
    assert ".story-details" in css
    assert ".story-coverage" in css


def test_per_story_reading_time_calculation() -> None:
    short_topic = TopicSynthesis(
        topic_headline_pl="Krótki wątek",
        summary_pl="Krótkie streszczenie.",
        facts=[
            CitedPoint(
                text="Jeden krótki fakt.",
                source_url="https://bbc.test/short",
                source_name="BBC News (World)",
            )
        ],
        left_perspective=None,
        coverage_status="FULL_TEXT",
    )
    long_text = " ".join(["słowo"] * 360)
    long_topic = TopicSynthesis(
        topic_headline_pl="Długi wątek",
        summary_pl=long_text,
        facts=[],
        left_perspective=None,
        coverage_status="FULL_TEXT",
    )

    rendered = render_digest_html(_sample_artifact(topics=[short_topic, long_topic]))
    assert '<span class="story-read-time">ok. 1 min czytania</span>' in rendered
    assert '<span class="story-read-time">ok. 2 min czytania</span>' in rendered


def test_read_toggle_and_copy_markdown_markup_and_payload() -> None:
    topic_with_persp = TopicSynthesis(
        topic_headline_pl="Temat pierwszy",
        summary_pl="Lead pierwszego tematu.",
        context_pl="Kontekst pierwszego tematu.",
        facts=[
            CitedPoint(
                text="Fakt pierwszy.",
                source_url="https://bbc.test/one",
                source_name="BBC News (World)",
            )
        ],
        left_perspective=[
            CitedPoint(
                text="Perspektywa pierwsza.",
                source_url="https://guardian.test/one",
                source_name="The Guardian (World)",
            )
        ],
        coverage_status="FULL_TEXT",
    )
    topic_without_persp = TopicSynthesis(
        topic_headline_pl="Temat bez perspektywy",
        facts=[
            CitedPoint(
                text="Fakt z podejrzanym URL.",
                source_url="javascript:alert(1)",
                source_name="Niepewne źródło",
            )
        ],
        left_perspective=None,
        coverage_status="FULL_TEXT",
    )

    rendered = render_digest_html(
        _sample_artifact(topics=[topic_with_persp, topic_without_persp])
    )

    assert 'data-action="toggle-read"' in rendered
    assert 'aria-pressed="false"' in rendered
    assert "Przeczytane" in rendered
    assert 'class="story-expanded-actions"' in rendered
    assert rendered.count('data-action="toggle-read" data-story-id="story-1"') == 2
    assert rendered.count('data-action="toggle-read" data-story-id="story-2"') == 2
    assert (
        'document.querySelectorAll(\'[data-action="toggle-read"][data-story-id="\' + storyId + \'"]\')'
        in rendered
    )
    assert 'data-action="copy-markdown"' in rendered
    assert 'command="--copy-markdown"' not in rendered
    assert 'commandfor="story-1"' not in rendered
    assert "Kopiuj jako Markdown" in rendered
    assert '<span class="copy-status" role="status"></span>' in rendered
    assert "wd_read_" in rendered

    md_match = re.search(
        r'<script id="digest-markdown" type="application/json">(.*?)</script>',
        rendered,
        flags=re.DOTALL,
    )
    assert md_match is not None
    md_map = json.loads(md_match.group(1))
    assert set(md_map.keys()) == {"story-1", "story-2"}

    md1 = md_map["story-1"]
    assert "## Temat pierwszy" in md1
    assert "Lead pierwszego tematu." in md1
    assert "### Kontekst\nKontekst pierwszego tematu." in md1
    assert "- Fakt pierwszy. ([BBC News (World)](https://bbc.test/one))" in md1
    assert "- Perspektywa pierwsza. ([The Guardian (World)](https://guardian.test/one))" in md1

    md2 = md_map["story-2"]
    assert "## Temat bez perspektywy" in md2
    assert "- Fakt z podejrzanym URL. (Niepewne źródło)" in md2
    assert "javascript:" not in md2
    assert "Brak źródeł z koszyka Perspektywa dla tego wątku w ostatnich 24 godzinach." in md2


def _artifact_for_date(date_iso: str, topic_count: int) -> DigestArtifact:
    year, month, day = (int(part) for part in date_iso.split("-"))
    dt = datetime(year, month, day, 8, 30, 0, tzinfo=timezone.utc)
    topics = [
        TopicSynthesis(
            topic_headline_pl=f"Wątek {idx} z dnia {date_iso}",
            summary_pl=" ".join(["słowo"] * (180 if idx == 1 else 20)),
            facts=[
                CitedPoint(
                    text="Fakt testowy.",
                    source_url=f"https://bbc.test/{date_iso}/{idx}",
                    source_name="BBC News (World)",
                )
            ],
            left_perspective=None,
            coverage_status="FULL_TEXT",
        )
        for idx in range(1, topic_count + 1)
    ]
    return DigestArtifact(
        generated_at_utc=dt,
        window_hours=24,
        stage1_model="gemini-3.5-flash-lite",
        stage2_model="gemini-3.8-flash",
        input_article_count=max(1, topic_count),
        selected_cluster_count=topic_count,
        is_valid=True,
        issues=[],
        feed_statuses=[
            FeedStatus(
                id="bbc",
                name="BBC News (World)",
                role="FAKT",
                rss_url="https://bbc.test/rss",
                http_status=200,
                total_entries=10,
                last_24h=4,
                avg_chars=1200,
                coverage_status="FULL_TEXT",
            )
        ],
        digest=DigestOutput(topics=topics),
    )


def test_time_travel_navigation_and_archive_multiple_dates(tmp_path: Path) -> None:
    # Pliki niebędące poprawnymi wydaniami powinny zostać zignorowane
    (tmp_path / "poc_llm_test.json").write_text("{}", encoding="utf-8")
    (tmp_path / "digest_not-a-date.html").write_text("<html></html>", encoding="utf-8")
    (tmp_path / "digest_2026-99-99.html").write_text("<html></html>", encoding="utf-8")

    save_digest_html(_artifact_for_date("2026-12-18", 1), output_dir=tmp_path)
    save_digest_html(_artifact_for_date("2026-12-20", 3), output_dir=tmp_path)
    save_digest_html(_artifact_for_date("2026-12-19", 2), output_dir=tmp_path)

    issues = scan_digest_issues(tmp_path)
    assert [item.date_iso for item in issues] == ["2026-12-18", "2026-12-19", "2026-12-20"]

    html_18 = (tmp_path / "digest_2026-12-18.html").read_text(encoding="utf-8")
    html_19 = (tmp_path / "digest_2026-12-19.html").read_text(encoding="utf-8")
    html_20 = (tmp_path / "digest_2026-12-20.html").read_text(encoding="utf-8")

    # 2026-12-18: brak Poprzednie, jest Następne -> 2026-12-19
    assert html_18.count('aria-label="Wydania — góra"') == 1
    assert html_18.count('aria-label="Wydania — dół"') == 1
    assert html_18.count('href="index.html"') == 2
    assert 'rel="prev"' not in html_18
    assert html_18.count('href="digest_2026-12-19.html" rel="next"') == 2

    # 2026-12-19: oba linki sąsiednie aktywne
    assert html_19.count('href="digest_2026-12-18.html" rel="prev"') == 2
    assert html_19.count('href="digest_2026-12-20.html" rel="next"') == 2
    assert html_19.count('href="index.html"') == 2

    # 2026-12-20: jest Poprzednie -> 2026-12-19, brak Następne
    assert html_20.count('href="digest_2026-12-19.html" rel="prev"') == 2
    assert 'rel="next"' not in html_20
    assert html_20.count('href="index.html"') == 2

    # Archiwum index.html: najnowsze pierwsze + liczba wątków + czas czytania
    index_html = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "Zapisane wydania: 3" in index_html
    assert "digest_not-a-date.html" not in index_html
    assert "digest_2026-99-99.html" not in index_html

    pos_20 = index_html.index('class="archive-link" href="digest_2026-12-20.html"')
    pos_19 = index_html.index('class="archive-link" href="digest_2026-12-19.html"')
    pos_18 = index_html.index('class="archive-link" href="digest_2026-12-18.html"')
    assert pos_20 < pos_19 < pos_18

    assert "Wybrane wątki: 3" in index_html
    assert "Wybrane wątki: 2" in index_html
    assert "Wybrane wątki: 1" in index_html
    assert "min czytania" in index_html


def test_time_travel_auto_refreshes_neighbor_links(tmp_path: Path) -> None:
    save_digest_html(_artifact_for_date("2026-12-18", 1), output_dir=tmp_path)
    html_18 = (tmp_path / "digest_2026-12-18.html").read_text(encoding="utf-8")
    assert 'rel="next"' not in html_18

    save_digest_html(_artifact_for_date("2026-12-20", 1), output_dir=tmp_path)
    html_18 = (tmp_path / "digest_2026-12-18.html").read_text(encoding="utf-8")
    html_20 = (tmp_path / "digest_2026-12-20.html").read_text(encoding="utf-8")
    assert 'href="digest_2026-12-20.html" rel="next"' in html_18
    assert 'href="digest_2026-12-18.html" rel="prev"' in html_20

    save_digest_html(_artifact_for_date("2026-12-19", 1), output_dir=tmp_path)
    html_18 = (tmp_path / "digest_2026-12-18.html").read_text(encoding="utf-8")
    html_20 = (tmp_path / "digest_2026-12-20.html").read_text(encoding="utf-8")
    assert 'href="digest_2026-12-19.html" rel="next"' in html_18
    assert 'href="digest_2026-12-19.html" rel="prev"' in html_20


def test_archive_index_audhd_invariants_and_empty_state(tmp_path: Path) -> None:
    index_path = sync_archive_and_navigation(tmp_path)
    assert index_path == tmp_path / "index.html"
    content = index_path.read_text(encoding="utf-8")
    css = _extract_style_block(content)

    assert "#FAF7F2" in css
    assert "#1F2428" in css
    assert "data-theme-choice" not in content
    assert 'class="theme-panel"' not in content
    for removed_theme in ("light-high", "dark-soft", "dark-high"):
        assert removed_theme not in css

    assert re.search(r"#(?:fff(?:fff)?|000(?:000)?)\b", css, flags=re.IGNORECASE) is None
    assert re.search(r"font-style\s*:\s*italic", css, flags=re.IGNORECASE) is None
    assert "prefers-reduced-motion" in css
    assert "line-height: 1.6" in css

    visible_text = _extract_visible_body_text(content)
    assert "!" not in visible_text
    assert "Brak zapisanych wydań w tym katalogu." in content
    assert "Zapisane wydania: 0" in content


def test_pwa_assets_and_manifest_linked_in_output(tmp_path: Path) -> None:
    html_path = save_digest_html(_artifact_for_date("2026-12-21", 2), output_dir=tmp_path)
    index_path = tmp_path / "index.html"

    for asset in (
        "manifest.webmanifest",
        "sw.js",
        "icon.svg",
        "icon-192.png",
        "icon-512.png",
        ".nojekyll",
    ):
        assert (tmp_path / asset).is_file(), f"Brak pliku PWA: {asset}"

    manifest = json.loads((tmp_path / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == "./index.html"
    assert manifest["background_color"] == "#F4EFE6"
    icon_srcs = {icon["src"] for icon in manifest["icons"]}
    assert {"./icon-192.png", "./icon-512.png", "./icon.svg"} <= icon_srcs

    for page_path in (html_path, index_path):
        page_html = page_path.read_text(encoding="utf-8")
        assert '<link rel="manifest" href="manifest.webmanifest">' in page_html
        assert '<link rel="apple-touch-icon" href="icon-192.png">' in page_html
        assert 'navigator.serviceWorker.register("./sw.js")' in page_html


def test_quotes_and_timeline_rendered_in_html_and_markdown() -> None:
    topic = TopicSynthesis(
        topic_headline_pl="Wątek z cytatem i osią czasu",
        summary_pl="Zwięzłe podsumowanie.",
        facts=[
            CitedPoint(
                text="Fakt pierwszy.",
                source_url="https://bbc.test/fact",
                source_name="BBC News (World)",
            )
        ],
        quotes=[
            CitedPoint(
                text="Potrzebujemy przejrzystych zasad nadzoru.",
                source_url="https://bbc.test/fact",
                source_name="BBC News (World)",
            ),
            CitedPoint(
                text="„To zmienia warunki pracy w całym sektorze.”",
                source_url="javascript:alert(1)",
                source_name="Niebezpieczne źródło",
            ),
        ],
        timeline=[
            "Projekt ustawy wpłynął do komisji.",
            "Przeprowadzono wysłuchanie publiczne.",
        ],
        coverage_status="FULL_TEXT",
    )
    rendered = render_digest_html(_sample_artifact(topics=[topic]))
    assert "Kluczowe cytaty" in rendered
    assert "„Potrzebujemy przejrzystych zasad nadzoru.”" in rendered
    assert "„„" not in rendered
    assert 'href="javascript:' not in rendered
    assert "Jak do tego doszło" in rendered
    assert "Projekt ustawy wpłynął do komisji." in rendered
    assert "Przeprowadzono wysłuchanie publiczne." in rendered

    md_match = re.search(
        r'<script id="digest-markdown" type="application/json">(.*?)</script>',
        rendered,
        flags=re.DOTALL,
    )
    assert md_match is not None
    md = json.loads(md_match.group(1))["story-1"]
    assert "### Kluczowe cytaty" in md
    assert "### Jak do tego doszło" in md
    assert "1. Projekt ustawy wpłynął do komisji." in md
    assert "javascript:" not in md


def test_continuation_badge_and_whats_new_rendered() -> None:
    topic = TopicSynthesis(
        topic_headline_pl="Dalszy ciąg rozmów budżetowych",
        summary_pl="Komisja wznowiła obrady nad poprawkami.",
        is_continuation=True,
        whats_new_pl="Dodano poprawkę dotyczącą finansowania transportu lokalnego.",
        facts=[
            CitedPoint(
                text="Wniosek przyjęto większością głosów.",
                source_url="https://bbc.test/budget",
                source_name="BBC News (World)",
            )
        ],
        coverage_status="FULL_TEXT",
    )
    rendered = render_digest_html(_sample_artifact(topics=[topic]))
    assert "badge-continuation" in rendered
    assert "Kontynuacja" in rendered
    assert "Co się zmieniło:" in rendered
    assert "Dodano poprawkę dotyczącą finansowania transportu lokalnego." in rendered

    md_match = re.search(
        r'<script id="digest-markdown" type="application/json">(.*?)</script>',
        rendered,
        flags=re.DOTALL,
    )
    assert md_match is not None
    md = json.loads(md_match.group(1))["story-1"]
    assert "**Kontynuacja — co się zmieniło:**" in md


def test_content_muting_filter_markup_and_audhd() -> None:
    rendered = render_digest_html(_sample_artifact())
    assert 'id="mute-panel"' in rendered
    assert "Filtr tematów" in rendered
    assert 'for="mute-keyword-input"' in rendered
    assert 'id="mute-keyword-input"' in rendered
    assert "wd_muted_keywords" in rendered
    assert 'data-action="undo-mute"' in rendered
    assert 'class="story-mute-shield"' in rendered
    assert "Wyciszony temat (pasuje:" in rendered
    assert "kliknij, aby pokazać" in rendered
    visible_text = _extract_visible_body_text(rendered)
    assert "!" not in visible_text


def test_keyboard_navigation_shortcuts_and_input_guard() -> None:
    rendered = render_digest_html(_sample_artifact())
    css = _extract_style_block(rendered)

    assert "Skróty klawiszowe" in rendered
    assert "<kbd>j</kbd>" in rendered
    assert "<kbd>k</kbd>" in rendered
    assert "<kbd>Enter</kbd>" in rendered
    assert "<kbd>r</kbd>" in rendered
    assert '.story[data-active="true"]' in css
    assert 'tag === "INPUT"' in rendered
    assert 'tag === "TEXTAREA"' in rendered
    assert 'tag === "SELECT"' in rendered
    assert "isComposing" in rendered


def test_audio_briefing_bar_markup_and_speech_api() -> None:
    rendered = render_digest_html(_sample_artifact())
    assert 'id="audio-bar"' in rendered
    assert "Poranny briefing do słuchania" in rendered
    assert 'data-action="audio-play"' in rendered
    assert 'data-action="audio-pause"' in rendered
    assert 'data-action="audio-stop"' in rendered
    assert 'for="audio-rate"' in rendered
    assert 'id="audio-rate"' in rendered
    assert "0.9x" in rendered
    assert "1.0x" in rendered
    assert "1.2x" in rendered
    assert '"pl-PL"' in rendered
    assert 'getAttribute("data-muted") === "true"' in rendered


def test_rss_feed_generation_and_autodiscovery(tmp_path: Path) -> None:
    save_digest_html(_artifact_for_date("2026-12-19", 1), output_dir=tmp_path)
    html_20 = save_digest_html(_artifact_for_date("2026-12-20", 2), output_dir=tmp_path)
    index_path = tmp_path / "index.html"
    feed_path = tmp_path / "feed.xml"

    assert feed_path.is_file()
    rss_xml = feed_path.read_text(encoding="utf-8")
    root = ET.fromstring(rss_xml)
    assert root.tag == "rss"
    assert root.attrib.get("version") == "2.0"

    channel = root.find("channel")
    assert channel is not None
    items = channel.findall("item")
    assert len(items) == 2
    assert items[0].findtext("title") == "World Digest — 2026-12-20"
    assert items[0].findtext("link", "").endswith("digest_2026-12-20.html")
    assert items[0].findtext("pubDate") is not None
    assert "Wątek 1 z dnia 2026-12-20" in (items[0].findtext("description") or "")

    for page_path in (html_20, index_path):
        page_html = page_path.read_text(encoding="utf-8")
        assert '<link rel="alternate" type="application/rss+xml"' in page_html
        assert 'href="feed.xml"' in page_html
    assert 'href="feed.xml">Kanał RSS</a>' in index_path.read_text(encoding="utf-8")


def test_newsletter_export_cli_and_audhd(tmp_path: Path) -> None:
    artifact = _sample_artifact()
    json_path = save_digest_json(artifact, output_dir=tmp_path)
    out_dir = tmp_path / "exported"

    exit_code = run_cli.main(
        [
            "--from-json",
            str(json_path),
            "--output-dir",
            str(out_dir),
            "--no-open",
            "--export-email",
        ]
    )
    assert exit_code == 0
    newsletter_path = out_dir / "newsletter_2026-12-20.html"
    assert newsletter_path.is_file()
    assert (out_dir / "feed.xml").is_file()

    content = newsletter_path.read_text(encoding="utf-8")
    assert "<script" not in content.lower()
    assert "#FAF7F2" in content
    assert "#1F2428" in content
    assert re.search(r"#(?:fff(?:fff)?|000(?:000)?)\b", content, flags=re.IGNORECASE) is None
    assert "Regulacje czasu pracy i algorytmów w UE" in content
    assert "!" not in _extract_visible_body_text(content)
    assert render_newsletter_html(artifact) == content


def test_mobile_first_audhd_typography(tmp_path: Path) -> None:
    html_path = save_digest_html(_sample_artifact(), output_dir=tmp_path)
    index_path = tmp_path / "index.html"
    assert index_path.is_file()

    for page_path in (html_path, index_path):
        page_html = page_path.read_text(encoding="utf-8")
        css = _extract_style_block(page_html)
        assert "#F4EFE6" in css
        assert "#FAF7F2" in css
        assert "--shadow-card:" in css
        assert "font-size: 100%;" in css
        assert "--fs-body: 1.125rem;" in css
        assert "font-size: 23px;" not in css
        assert "Plus Jakarta Sans" in css
        assert 'media="(min-width: 900px)"' in page_html
        assert "Google Sans" in css
        assert re.search(r"font-style\s*:\s*italic", css, flags=re.IGNORECASE) is None
        assert "data-text-scale-pick" not in page_html
        assert "text-scale" not in page_html


def test_rss_feed_limit_and_env_site_url(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from datetime import timedelta
    from src.renderer import IssueEntry, render_rss_feed

    monkeypatch.setenv("WORLD_DIGEST_SITE_URL", "https://example.org/digest")
    base_date = datetime(2026, 11, 1, tzinfo=timezone.utc).date()
    entries = [
        IssueEntry(
            date_iso=(base_date + timedelta(days=offset)).isoformat(),
            filename=f"digest_{(base_date + timedelta(days=offset)).isoformat()}.html",
            path=tmp_path / f"digest_{(base_date + timedelta(days=offset)).isoformat()}.html",
        )
        for offset in range(35)
    ]

    rss_xml = render_rss_feed(entries)
    root = ET.fromstring(rss_xml)
    channel = root.find("channel")
    assert channel is not None
    assert channel.findtext("link") == "https://example.org/digest/"
    items = channel.findall("item")
    assert len(items) == 30
    assert items[0].findtext("title") == f"World Digest — {(base_date + timedelta(days=34)).isoformat()}"


def test_run_cli_handles_timeout_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(run_cli, "load_sources", lambda _path: [])
    monkeypatch.setattr(
        run_cli,
        "fetch_all_feeds",
        lambda _sources, **_kwargs: (_ for _ in ()).throw(TimeoutError("Limit czasu RSS")),
    )

    exit_code = run_cli.main(["--output-dir", str(tmp_path), "--no-open"])
    assert exit_code == 1
    captured = capsys.readouterr()
    assert "Błąd uruchomienia:" in captured.err
    assert "Limit czasu RSS" in captured.err


def test_render_more_stories_section_audhd_and_newsletter() -> None:
    base_artifact = _sample_artifact()
    base_artifact.digest.secondary_topics = [
        SecondaryTopic(
            topic_headline_pl="Rozmowy o transporcie kolejowym w Europie",
            summary_pl="Państwa członkowskie uzgadniają wspólne zasady połączeń transgranicznych.",
            sources=[
                SecondarySource(
                    source_name="DW",
                    source_url="https://dw.test/rail",
                    role="FAKT",
                ),
                SecondarySource(
                    source_name="Krytyka Polityczna",
                    source_url="javascript:alert(1)",
                    role="PERSPEKTYWA",
                ),
            ],
        )
    ]

    rendered = render_digest_html(base_artifact)
    assert '<details class="more-stories-panel" id="more-stories-panel">' in rendered
    assert '<details class="more-stories-panel" id="more-stories-panel" open' not in rendered
    assert "Więcej ze świata: +1" in rendered
    assert "Rozmowy o transporcie kolejowym w Europie" in rendered
    assert 'id="more-story-1"' in rendered
    assert 'href="https://dw.test/rail"' in rendered
    assert 'href="javascript:' not in rendered
    assert "isStoryInsideClosedDetails" in rendered
    assert "morePanel.open = false" in rendered

    css = _extract_style_block(rendered)
    assert re.search(r"#(?:fff(?:fff)?|000(?:000)?)\b", css, flags=re.IGNORECASE) is None
    assert re.search(r"font-style\s*:\s*italic", css, flags=re.IGNORECASE) is None

    for summary in re.findall(r"<summary>(.*?)</summary>", rendered, flags=re.DOTALL | re.IGNORECASE):
        assert re.search(r"<h[23]\b", summary, flags=re.IGNORECASE) is None

    assert "!" not in _extract_visible_body_text(rendered)

    newsletter = render_newsletter_html(base_artifact)
    assert "Więcej ze świata" in newsletter
    assert "Rozmowy o transporcie kolejowym w Europie" in newsletter
    assert 'href="https://dw.test/rail"' in newsletter
    assert 'href="javascript:' not in newsletter
    assert "!" not in _extract_visible_body_text(newsletter)


def test_mobile_typography_scale_present_in_digest_and_index(tmp_path: Path) -> None:
    artifact = _sample_artifact()
    digest_css = _extract_style_block(render_digest_html(artifact))
    index_path = sync_archive_and_navigation(tmp_path)
    index_css = _extract_style_block(index_path.read_text(encoding="utf-8"))

    for css in (digest_css, index_css):
        mobile_block = re.search(
            r"@media\s*\(max-width:\s*899px\)\s*\{(.*?)\n\s*\}",
            css,
            flags=re.DOTALL,
        )
        assert mobile_block is not None, "Brak reguły mobilnej @media (max-width: 899px)."
        block = mobile_block.group(1)
        assert "--fs-h1: 2.125rem;" in block
        assert "--fs-h2: 1.75rem;" in block
        assert "--fs-body: 1.5rem;" in block
        assert "--fs-meta: 1.375rem;" in block
        assert "--fs-micro: 1.25rem;" in block
