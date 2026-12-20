from __future__ import annotations

from src.fetcher import normalize_url
from src.models import Article, CitedPoint, DigestOutput, TopicSynthesis
from src.validator import validate_digest


def _article(
    url: str,
    role: str = "FAKT",
    coverage: str = "SNIPPET_ONLY",
    source_name: str = "BBC News (World)",
) -> Article:
    return Article(
        source_id="src",
        source_name=source_name,
        role=role,  # type: ignore[arg-type]
        title="Title",
        url=url,
        normalized_url=normalize_url(url),
        published_utc=None,
        is_recent_24h=True,
        text="Body",
        char_len=1200 if coverage == "FULL_TEXT" else 200,
        coverage_status=coverage,  # type: ignore[arg-type]
    )


def test_validate_digest_passes_valid_fact_and_perspective() -> None:
    articles = [
        _article("https://bbc.test/1", role="FAKT", coverage="SNIPPET_ONLY", source_name="BBC"),
        _article("https://jacobin.test/1", role="PERSPEKTYWA", coverage="FULL_TEXT", source_name="Jacobin"),
    ]
    digest = DigestOutput(
        topics=[
            TopicSynthesis(
                topic_headline_pl="Zmiany w prawie pracy",
                facts=[CitedPoint(text="Rząd przedstawił projekt ustawy.", source_url="https://bbc.test/1", source_name="BBC")],
                left_perspective=[
                    CitedPoint(
                        text="Związki zawodowe wskazują na brak zabezpieczeń dla umów krótkoterminowych.",
                        source_url="https://jacobin.test/1",
                        source_name="Jacobin",
                    )
                ],
                coverage_status="FULL_TEXT",
            )
        ]
    )
    res = validate_digest(digest, articles)
    assert res.is_valid is True
    assert res.issues == []
    assert res.digest.topics[0].left_perspective is not None


def test_validate_digest_removes_unknown_url() -> None:
    articles = [_article("https://bbc.test/1", role="FAKT")]
    digest = DigestOutput(
        topics=[
            TopicSynthesis(
                topic_headline_pl="Neutralny nagłówek",
                facts=[
                    CitedPoint(text="Poprawny fakt.", source_url="https://bbc.test/1", source_name="BBC"),
                    CitedPoint(text="Zmyślony fakt.", source_url="https://evil.test/fake", source_name="Fake"),
                ],
                left_perspective=None,
                coverage_status="SNIPPET_ONLY",
            )
        ]
    )
    res = validate_digest(digest, articles)
    assert res.is_valid is False
    assert any(i.code == "UNKNOWN_SOURCE_URL" for i in res.issues)
    assert len(res.digest.topics[0].facts) == 1
    assert res.digest.topics[0].facts[0].source_url == "https://bbc.test/1"


def test_validate_digest_enforces_left_perspective_null_without_perspective_sources() -> None:
    articles = [_article("https://bbc.test/1", role="FAKT")]
    digest = DigestOutput(
        topics=[
            TopicSynthesis(
                topic_headline_pl="Temat tylko ze źródła FAKT",
                facts=[CitedPoint(text="Fakt.", source_url="https://bbc.test/1", source_name="BBC")],
                left_perspective=[
                    CitedPoint(text="Nieuprawniony komentarz.", source_url="https://bbc.test/1", source_name="BBC")
                ],
                coverage_status="SNIPPET_ONLY",
            )
        ]
    )
    res = validate_digest(digest, articles)
    assert res.is_valid is False
    codes = {i.code for i in res.issues}
    assert "NON_PERSPECTIVE_SOURCE_IN_LEFT_PERSPECTIVE" in codes
    assert "LEFT_PERSPECTIVE_MUST_BE_NULL" in codes
    assert res.digest.topics[0].left_perspective is None
    # Original input must not be mutated
    assert digest.topics[0].left_perspective is not None


def test_validate_digest_downgrades_overstated_coverage_status() -> None:
    articles = [_article("https://bbc.test/1", role="FAKT", coverage="SNIPPET_ONLY")]
    digest = DigestOutput(
        topics=[
            TopicSynthesis(
                topic_headline_pl="Krótki wpis RSS",
                facts=[CitedPoint(text="Fakt.", source_url="https://bbc.test/1", source_name="BBC")],
                left_perspective=None,
                coverage_status="FULL_TEXT",
            )
        ]
    )
    res = validate_digest(digest, articles)
    assert res.is_valid is False
    assert any(i.code == "COVERAGE_STATUS_OVERSTATED" for i in res.issues)
    assert res.digest.topics[0].coverage_status == "SNIPPET_ONLY"


def test_validate_digest_truncates_max_topics() -> None:
    articles = [_article("https://bbc.test/1", role="FAKT")]
    topics = [
        TopicSynthesis(
            topic_headline_pl=f"Temat {i}",
            facts=[CitedPoint(text="Fakt.", source_url="https://bbc.test/1", source_name="BBC")],
            left_perspective=None,
            coverage_status="SNIPPET_ONLY",
        )
        for i in range(9)
    ]
    res = validate_digest(DigestOutput(topics=topics), articles, max_topics=7)
    assert res.is_valid is False
    assert any(i.code == "TOO_MANY_TOPICS" for i in res.issues)
    assert len(res.digest.topics) == 7


def test_validate_digest_microcopy_warnings_keep_valid_true() -> None:
    articles = [_article("https://bbc.test/1", role="FAKT")]
    digest = DigestOutput(
        topics=[
            TopicSynthesis(
                topic_headline_pl="PILNE zmiany w regulacjach!",
                facts=[CitedPoint(text="Ważny komunikat.", source_url="https://bbc.test/1", source_name="BBC")],
                left_perspective=None,
                coverage_status="SNIPPET_ONLY",
            )
        ]
    )
    res = validate_digest(digest, articles)
    assert res.is_valid is True
    codes = {i.code for i in res.issues}
    assert "MICROCOPY_EXCLAMATION" in codes
    assert "MICROCOPY_ALL_CAPS" in codes
    assert all(i.severity == "warning" for i in res.issues)
