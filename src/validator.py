from __future__ import annotations

import re

from src.fetcher import normalize_url
from src.models import (
    Article,
    CitedPoint,
    DigestOutput,
    SecondarySource,
    ValidationIssue,
    ValidationResult,
)

MAX_TOPICS = 5
MAX_SECONDARY_TOPICS = 30

_ALL_CAPS_RE = re.compile(r"\b[A-ZĄĆĘŁŃÓŚŹŻ]{5,}\b")
_ACRONYM_ALLOWLIST = {
    "UNESCO",
    "UNICEF",
    "UNHCR",
    "FRONTEX",
    "EUROPOL",
    "INTERPOL",
    "OECD",
    "SWIFT",
}


def _check_microcopy(
    text: str,
    topic_index: int | None,
    issues: list[ValidationIssue],
    *,
    label: str | None = None,
) -> None:
    prefix = label if label is not None else f"Wątek {topic_index}"
    if "!" in text:
        issues.append(
            ValidationIssue(
                severity="warning",
                code="MICROCOPY_EXCLAMATION",
                message=f"{prefix}: wykryto wykrzyknik w tekście (zasada AuDHD).",
                topic_index=topic_index,
            )
        )
    for match in _ALL_CAPS_RE.findall(text):
        if match not in _ACRONYM_ALLOWLIST:
            issues.append(
                ValidationIssue(
                    severity="warning",
                    code="MICROCOPY_ALL_CAPS",
                    message=(
                        f"{prefix}: wykryto słowo ALL CAPS ({match}) "
                        "w tekście (zasada AuDHD)."
                    ),
                    topic_index=topic_index,
                )
            )
            break


def validate_digest(
    digest: DigestOutput,
    articles: list[Article],
    *,
    max_topics: int = MAX_TOPICS,
    max_secondary_topics: int = MAX_SECONDARY_TOPICS,
) -> ValidationResult:
    cleaned = digest.model_copy(deep=True)
    issues: list[ValidationIssue] = []

    by_url: dict[str, Article] = {}
    for article in articles:
        by_url[article.url] = article
        by_url[article.normalized_url] = article

    has_any_perspective_article = any(a.role == "PERSPEKTYWA" for a in articles)

    if len(cleaned.topics) > max_topics:
        issues.append(
            ValidationIssue(
                severity="error",
                code="TOO_MANY_TOPICS",
                message=(
                    f"Liczba wątków ({len(cleaned.topics)}) przekracza limit {max_topics} "
                    f"— przycięto do {max_topics}."
                ),
            )
        )
        cleaned.topics = cleaned.topics[:max_topics]

    for idx, topic in enumerate(cleaned.topics):
        matched_articles: list[Article] = []

        valid_facts: list[CitedPoint] = []
        for point in topic.facts:
            art = by_url.get(point.source_url) or by_url.get(normalize_url(point.source_url))
            if art is None:
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="UNKNOWN_SOURCE_URL",
                        message=f"Wątek {idx}: nieznany source_url w facts: {point.source_url}",
                        topic_index=idx,
                    )
                )
                continue
            point.source_name = art.source_name
            valid_facts.append(point)
            matched_articles.append(art)
        topic.facts = valid_facts

        if topic.left_perspective is not None:
            valid_perspective: list[CitedPoint] = []
            for point in topic.left_perspective:
                art = by_url.get(point.source_url) or by_url.get(normalize_url(point.source_url))
                if art is None:
                    issues.append(
                        ValidationIssue(
                            severity="error",
                            code="UNKNOWN_SOURCE_URL",
                            message=(
                                f"Wątek {idx}: nieznany source_url w left_perspective: "
                                f"{point.source_url}"
                            ),
                            topic_index=idx,
                        )
                    )
                    continue
                if art.role != "PERSPEKTYWA":
                    issues.append(
                        ValidationIssue(
                            severity="error",
                            code="NON_PERSPECTIVE_SOURCE_IN_LEFT_PERSPECTIVE",
                            message=(
                                f"Wątek {idx}: źródło {point.source_url} ma rolę {art.role}, "
                                "a nie PERSPEKTYWA."
                            ),
                            topic_index=idx,
                        )
                    )
                    continue
                point.source_name = art.source_name
                valid_perspective.append(point)
                matched_articles.append(art)

            if not has_any_perspective_article or not valid_perspective:
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="LEFT_PERSPECTIVE_MUST_BE_NULL",
                        message=(
                            f"Wątek {idx}: brak poprawnych źródeł PERSPEKTYWA "
                            "— nadpisano left_perspective na null."
                        ),
                        topic_index=idx,
                    )
                )
                topic.left_perspective = None
            else:
                topic.left_perspective = valid_perspective

        if topic.quotes:
            valid_quotes: list[CitedPoint] = []
            for point in topic.quotes:
                art = by_url.get(point.source_url) or by_url.get(normalize_url(point.source_url))
                if art is None:
                    issues.append(
                        ValidationIssue(
                            severity="error",
                            code="UNKNOWN_SOURCE_URL",
                            message=(
                                f"Wątek {idx}: nieznany source_url w quotes: "
                                f"{point.source_url}"
                            ),
                            topic_index=idx,
                        )
                    )
                    continue
                point.source_name = art.source_name
                valid_quotes.append(point)
                matched_articles.append(art)
            topic.quotes = valid_quotes

        if (
            matched_articles
            and all(a.coverage_status == "SNIPPET_ONLY" for a in matched_articles)
            and topic.coverage_status == "FULL_TEXT"
        ):
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="COVERAGE_STATUS_OVERSTATED",
                    message=(
                        f"Wątek {idx}: wszystkie źródła mają SNIPPET_ONLY "
                        "— obniżono coverage_status z FULL_TEXT na SNIPPET_ONLY."
                    ),
                    topic_index=idx,
                )
            )
            topic.coverage_status = "SNIPPET_ONLY"

        _check_microcopy(topic.topic_headline_pl, idx, issues)
        if topic.summary_pl:
            _check_microcopy(topic.summary_pl, idx, issues)
        if topic.context_pl:
            _check_microcopy(topic.context_pl, idx, issues)
        for pt in topic.facts:
            _check_microcopy(pt.text, idx, issues)
        if topic.left_perspective:
            for pt in topic.left_perspective:
                _check_microcopy(pt.text, idx, issues)
        for pt in topic.quotes:
            _check_microcopy(pt.text, idx, issues)
        for step in topic.timeline:
            _check_microcopy(step, idx, issues)
        if not topic.is_continuation and topic.whats_new_pl is not None:
            topic.whats_new_pl = None
        if topic.whats_new_pl:
            _check_microcopy(topic.whats_new_pl, idx, issues)

    if len(cleaned.secondary_topics) > max_secondary_topics:
        issues.append(
            ValidationIssue(
                severity="error",
                code="TOO_MANY_SECONDARY_TOPICS",
                message=(
                    f"Liczba wątków dodatkowych ({len(cleaned.secondary_topics)}) przekracza "
                    f"limit {max_secondary_topics} — przycięto do {max_secondary_topics}."
                ),
            )
        )
        cleaned.secondary_topics = cleaned.secondary_topics[:max_secondary_topics]

    for sec_idx, sec_topic in enumerate(cleaned.secondary_topics):
        valid_sources: list[SecondarySource] = []
        for src in sec_topic.sources:
            art = by_url.get(src.source_url) or by_url.get(normalize_url(src.source_url))
            if art is None:
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="UNKNOWN_SOURCE_URL",
                        message=(
                            f"Wątek dodatkowy {sec_idx}: nieznany source_url w sources: "
                            f"{src.source_url}"
                        ),
                        topic_index=None,
                    )
                )
                continue
            src.source_name = art.source_name
            src.role = art.role
            valid_sources.append(src)
        sec_topic.sources = valid_sources

        sec_label = f"Wątek dodatkowy {sec_idx}"
        _check_microcopy(sec_topic.topic_headline_pl, None, issues, label=sec_label)
        if sec_topic.summary_pl:
            _check_microcopy(sec_topic.summary_pl, None, issues, label=sec_label)

    is_valid = not any(issue.severity == "error" for issue in issues)
    return ValidationResult(digest=cleaned, issues=issues, is_valid=is_valid)
