from __future__ import annotations

from src.fetcher import normalize_url
from src.models import (
    Article,
    CitedPoint,
    DigestOutput,
    SecondarySource,
    SecondaryTopic,
    TopicSynthesis,
)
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


def test_validate_digest_quotes_url_and_timeline_microcopy() -> None:
    articles = [_article("https://bbc.test/1", role="FAKT", coverage="FULL_TEXT")]
    digest = DigestOutput(
        topics=[
            TopicSynthesis(
                topic_headline_pl="Wątek z cytatami i osią czasu",
                facts=[
                    CitedPoint(
                        text="Fakt.",
                        source_url="https://bbc.test/1",
                        source_name="BBC",
                    )
                ],
                quotes=[
                    CitedPoint(
                        text="To wymaga szerokiej debaty publicznej!",
                        source_url="https://bbc.test/1",
                        source_name="BBC",
                    ),
                    CitedPoint(
                        text="Zmyślony cytat.",
                        source_url="https://fake.test/quote",
                        source_name="Fake",
                    ),
                ],
                timeline=[
                    "Komisja przedstawiła projekt w październiku.",
                    "PILNE głosowanie odbyło się w grudniu.",
                ],
                coverage_status="FULL_TEXT",
            )
        ]
    )
    res = validate_digest(digest, articles)
    assert res.is_valid is False
    codes = {i.code for i in res.issues}
    assert "UNKNOWN_SOURCE_URL" in codes
    assert "MICROCOPY_EXCLAMATION" in codes
    assert "MICROCOPY_ALL_CAPS" in codes
    assert len(res.digest.topics[0].quotes) == 1
    assert res.digest.topics[0].quotes[0].source_url == "https://bbc.test/1"


def test_validate_digest_continuation_whats_new_microcopy_and_cleanup() -> None:
    articles = [_article("https://bbc.test/1", role="FAKT", coverage="FULL_TEXT")]
    digest = DigestOutput(
        topics=[
            TopicSynthesis(
                topic_headline_pl="Kontynuowany temat",
                facts=[
                    CitedPoint(
                        text="Fakt.",
                        source_url="https://bbc.test/1",
                        source_name="BBC",
                    )
                ],
                is_continuation=True,
                whats_new_pl="Komisja ogłosiła decyzję!",
                coverage_status="FULL_TEXT",
            ),
            TopicSynthesis(
                topic_headline_pl="Nowy temat",
                facts=[
                    CitedPoint(
                        text="Fakt.",
                        source_url="https://bbc.test/1",
                        source_name="BBC",
                    )
                ],
                is_continuation=False,
                whats_new_pl="Nie powinno tu być.",
                coverage_status="FULL_TEXT",
            ),
        ]
    )
    res = validate_digest(digest, articles)
    assert res.is_valid is True
    assert any(i.code == "MICROCOPY_EXCLAMATION" and i.topic_index == 0 for i in res.issues)
    assert res.digest.topics[0].whats_new_pl == "Komisja ogłosiła decyzję!"
    assert res.digest.topics[1].whats_new_pl is None


def test_validate_digest_secondary_topics_limit_urls_and_microcopy() -> None:
    articles = [
        _article("https://bbc.test/1", role="FAKT", source_name="BBC"),
        _article("https://guardian.test/1", role="PERSPEKTYWA", source_name="The Guardian"),
    ]
    secondary = [
        SecondaryTopic(
            topic_headline_pl="PILNE wydarzenie w regionie!",
            summary_pl="Krótkie streszczenie bez wykrzyknika.",
            sources=[
                SecondarySource(
                    source_name="BBC",
                    source_url="https://bbc.test/1",
                    role="FAKT",
                ),
                SecondarySource(
                    source_name="Fake",
                    source_url="https://evil.test/unknown",
                    role="FAKT",
                ),
            ],
        ),
        SecondaryTopic(
            topic_headline_pl="Drugi wątek dodatkowy",
            summary_pl="Opis drugiego wątku.",
            sources=[
                SecondarySource(
                    source_name="The Guardian",
                    source_url="https://guardian.test/1",
                    role="PERSPEKTYWA",
                )
            ],
        ),
        SecondaryTopic(
            topic_headline_pl="Trzeci wątek ponad limit",
            summary_pl="Powinien zostać przycięty.",
            sources=[],
        ),
    ]
    digest = DigestOutput(topics=[], secondary_topics=secondary)
    res = validate_digest(digest, articles, max_topics=5, max_secondary_topics=2)

    assert res.is_valid is False
    codes = {i.code for i in res.issues}
    assert "TOO_MANY_SECONDARY_TOPICS" in codes
    assert "UNKNOWN_SOURCE_URL" in codes
    assert "MICROCOPY_EXCLAMATION" in codes
    assert "MICROCOPY_ALL_CAPS" in codes
    assert len(res.digest.secondary_topics) == 2
    assert len(res.digest.secondary_topics[0].sources) == 1
    assert res.digest.secondary_topics[0].sources[0].source_url == "https://bbc.test/1"


def test_validate_digest_normalizes_source_name_and_role() -> None:
    articles = [
        _article("https://bbc.test/1", role="FAKT", coverage="FULL_TEXT", source_name="BBC News (World)"),
        _article("https://guardian.test/1", role="PERSPEKTYWA", coverage="FULL_TEXT", source_name="The Guardian (World)"),
    ]
    digest = DigestOutput(
        topics=[
            TopicSynthesis(
                topic_headline_pl="Test normalizacji nazw źródeł",
                facts=[
                    CitedPoint(
                        text="Fakt testowy.",
                        source_url="https://bbc.test/1",
                        source_name="BBC",
                    )
                ],
                left_perspective=[
                    CitedPoint(
                        text="Perspektywa testowa.",
                        source_url="https://guardian.test/1",
                        source_name="Guardian",
                    )
                ],
                quotes=[
                    CitedPoint(
                        text="Dosłowny cytat.",
                        source_url="https://bbc.test/1",
                        source_name="Bbc News",
                    )
                ],
                coverage_status="FULL_TEXT",
            )
        ],
        secondary_topics=[
            SecondaryTopic(
                topic_headline_pl="Wątek dodatkowy",
                summary_pl="Opis wątku.",
                sources=[
                    SecondarySource(
                        source_name="Guardian UK",
                        source_url="https://guardian.test/1",
                        role="FAKT",
                    )
                ],
            )
        ],
    )

    res = validate_digest(digest, articles)
    assert res.is_valid is True
    assert res.digest.topics[0].facts[0].source_name == "BBC News (World)"
    assert res.digest.topics[0].left_perspective is not None
    assert res.digest.topics[0].left_perspective[0].source_name == "The Guardian (World)"
    assert res.digest.topics[0].quotes[0].source_name == "BBC News (World)"
    assert res.digest.secondary_topics[0].sources[0].source_name == "The Guardian (World)"
    assert res.digest.secondary_topics[0].sources[0].role == "PERSPEKTYWA"
