from __future__ import annotations

import json
import re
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
    TopicSynthesis,
    ValidationIssue,
)
from src.renderer import render_digest_html, render_from_json_file, sanitize_url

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
    body_match = re.search(r"<body>(.*?)</body>", html_text, flags=re.DOTALL | re.IGNORECASE)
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
    assert '<article class="story">' in content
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
    for theme in ("light-soft", "light-high", "dark-soft", "dark-high"):
        assert f'data-theme="{theme}"' in css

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
