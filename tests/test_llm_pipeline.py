from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.fetcher import normalize_url
from src.llm_pipeline import (
    DEFAULT_STAGE1_MODEL,
    DEFAULT_STAGE2_MODEL,
    load_pipeline_config,
    load_recent_digest_context,
    run_pipeline,
    save_digest_json,
    select_and_group_topics,
    synthesize_digest,
)
from src.models import (
    Article,
    CitedPoint,
    DigestArtifact,
    DigestOutput,
    Stage1Selection,
    TopicCluster,
    TopicSynthesis,
)

FIXED_NOW = datetime(2026, 12, 20, 8, 30, 0, tzinfo=timezone.utc)


def _article(
    url: str,
    *,
    title: str = "Artykuł testowy",
    role: str = "FAKT",
    coverage: str = "FULL_TEXT",
    source_name: str = "BBC News (World)",
    text: str = "Pełna treść artykułu testowego o polityce publicznej i regulacjach.",
) -> Article:
    return Article(
        source_id=source_name.lower().replace(" ", "_"),
        source_name=source_name,
        role=role,  # type: ignore[arg-type]
        title=title,
        url=url,
        normalized_url=normalize_url(url),
        published_utc=FIXED_NOW,
        is_recent_24h=True,
        text=text,
        char_len=len(text),
        coverage_status=coverage,  # type: ignore[arg-type]
    )


class FakeInteractionsAPI:
    def __init__(self, responses: list[str | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        if not self._responses:
            raise AssertionError("Nieoczekiwane dodatkowe wywołanie interactions.create")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(output_text=item)


class FakeGeminiClient:
    def __init__(self, responses: list[str | Exception]) -> None:
        self.interactions = FakeInteractionsAPI(responses)


def test_run_pipeline_happy_path_two_stages_and_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_STAGE1_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("GEMINI_STAGE2_MODEL", "gemini-3.8-flash")

    art_fact = _article(
        "https://bbc.test/ai-regulation",
        title="EU advances AI workplace regulation",
        role="FAKT",
        coverage="FULL_TEXT",
        source_name="BBC News (World)",
    )
    art_persp = _article(
        "https://guardian.test/ai-workers",
        title="Unions warn about algorithmic management",
        role="PERSPEKTYWA",
        coverage="FULL_TEXT",
        source_name="The Guardian (World)",
    )
    art_noise = _article(
        "https://tech.test/new-model-launch",
        title="Startup releases faster AI model benchmark",
        role="FAKT",
        coverage="SNIPPET_ONLY",
        source_name="DW",
    )

    stage1_resp = Stage1Selection(
        clusters=[
            TopicCluster(
                working_title_pl="Regulacje sztucznej inteligencji w miejscu pracy",
                rationale_pl="Istotny wpływ na prawo pracy i ochronę pracowników.",
                article_urls=[art_fact.url, art_persp.url],
            )
        ]
    ).model_dump_json()

    stage2_resp = TopicSynthesis(
        topic_headline_pl="Nowe regulacje dotyczące AI w miejscu pracy",
        facts=[
            CitedPoint(
                text="Unia Europejska proceduje przepisy regulujące użycie algorytmów w pracy.",
                source_url=art_fact.url,
                source_name=art_fact.source_name,
            )
        ],
        left_perspective=[
            CitedPoint(
                text="Związki zawodowe zwracają uwagę na ryzyko nadmiernego nadzoru nad pracownikami.",
                source_url=art_persp.url,
                source_name=art_persp.source_name,
            )
        ],
        coverage_status="FULL_TEXT",
    ).model_dump_json()

    client = FakeGeminiClient([stage1_resp, stage2_resp])
    artifact = run_pipeline(
        [art_fact, art_persp, art_noise],
        client=client,
        now_utc=FIXED_NOW,
    )

    assert len(client.interactions.calls) == 2
    call1, call2 = client.interactions.calls

    assert call1["model"] == "gemini-3.5-flash-lite"
    assert call1["store"] is False
    assert call1["response_format"]["mime_type"] == "application/json"
    assert "clusters" in call1["response_format"]["schema"]["properties"]

    assert call2["model"] == "gemini-3.8-flash"
    assert call2["store"] is False
    assert call2["response_format"]["mime_type"] == "application/json"
    assert "topic_headline_pl" in call2["response_format"]["schema"]["properties"]
    assert "new-model-launch" not in call2["input"]

    assert artifact.is_valid is True
    assert artifact.issues == []
    assert artifact.input_article_count == 3
    assert artifact.selected_cluster_count == 1
    assert artifact.stage1_model == "gemini-3.5-flash-lite"
    assert artifact.stage2_model == "gemini-3.8-flash"
    assert artifact.generated_at_utc == FIXED_NOW
    assert len(artifact.digest.topics) == 1
    assert artifact.digest.topics[0].left_perspective is not None


def test_stage1_sanitizes_unknown_urls_duplicates_and_max_topics() -> None:
    a1 = _article("https://bbc.test/story-1")
    a2 = _article("https://dw.test/story-2")
    a3 = _article("https://osw.test/story-3")

    stage1_resp = Stage1Selection(
        clusters=[
            TopicCluster(
                working_title_pl="Pusty po filtracji",
                rationale_pl="Nieznany link",
                article_urls=["https://evil.test/hallucinated"],
            ),
            TopicCluster(
                working_title_pl="Wątek 1",
                rationale_pl="Kluczowy",
                article_urls=[
                    "https://bbc.test/story-1/?utm_source=rss",
                    "https://bbc.test/story-1",
                    "https://evil.test/unknown",
                ],
            ),
            TopicCluster(
                working_title_pl="Wątek 2",
                rationale_pl="Kluczowy",
                article_urls=[a2.url],
            ),
            TopicCluster(
                working_title_pl="Wątek 3 ponad limit",
                rationale_pl="Kluczowy",
                article_urls=[a3.url],
            ),
        ]
    ).model_dump_json()

    client = FakeGeminiClient([stage1_resp])
    selection = select_and_group_topics([a1, a2, a3], client=client, max_topics=2)

    assert len(selection.clusters) == 2
    assert selection.clusters[0].working_title_pl == "Wątek 1"
    assert selection.clusters[0].article_urls == [a1.url]
    assert selection.clusters[1].working_title_pl == "Wątek 2"
    assert selection.clusters[1].article_urls == [a2.url]


def test_run_pipeline_enforces_deterministic_validator_after_stage2() -> None:
    art_fact = _article(
        "https://bbc.test/snippet-only",
        role="FAKT",
        coverage="SNIPPET_ONLY",
        text="Krótki fragment RSS.",
    )

    stage1_resp = Stage1Selection(
        clusters=[
            TopicCluster(
                working_title_pl="Wątek tylko z krótkiego RSS",
                rationale_pl="Sprawdzenie walidatora",
                article_urls=[art_fact.url],
            )
        ]
    ).model_dump_json()

    stage2_resp = TopicSynthesis(
        topic_headline_pl="Nagłówek neutralny",
        facts=[
            CitedPoint(
                text="Poprawny fakt ze źródła.",
                source_url=art_fact.url,
                source_name=art_fact.source_name,
            ),
            CitedPoint(
                text="Halucynowany fakt.",
                source_url="https://fake.test/invented",
                source_name="Fake",
            ),
        ],
        left_perspective=[
            CitedPoint(
                text="Niedozwolony komentarz bez źródła PERSPEKTYWA.",
                source_url=art_fact.url,
                source_name=art_fact.source_name,
            )
        ],
        coverage_status="FULL_TEXT",
    ).model_dump_json()

    client = FakeGeminiClient([stage1_resp, stage2_resp])
    artifact = run_pipeline([art_fact], client=client, now_utc=FIXED_NOW)

    assert artifact.is_valid is False
    codes = {issue.code for issue in artifact.issues}
    assert "UNKNOWN_SOURCE_URL" in codes
    assert "NON_PERSPECTIVE_SOURCE_IN_LEFT_PERSPECTIVE" in codes
    assert "LEFT_PERSPECTIVE_MUST_BE_NULL" in codes
    assert "COVERAGE_STATUS_OVERSTATED" in codes

    topic = artifact.digest.topics[0]
    assert len(topic.facts) == 1
    assert topic.facts[0].source_url == art_fact.url
    assert topic.left_perspective is None
    assert topic.coverage_status == "SNIPPET_ONLY"


def test_run_pipeline_empty_articles_or_empty_clusters_skips_llm() -> None:
    client_empty = FakeGeminiClient([])
    artifact_empty = run_pipeline([], client=client_empty, now_utc=FIXED_NOW)
    assert client_empty.interactions.calls == []
    assert artifact_empty.is_valid is True
    assert artifact_empty.input_article_count == 0
    assert artifact_empty.selected_cluster_count == 0
    assert artifact_empty.digest.topics == []

    art = _article("https://bbc.test/only-noise")
    client_no_clusters = FakeGeminiClient([Stage1Selection(clusters=[]).model_dump_json()])
    artifact_no_clusters = run_pipeline(
        [art],
        client=client_no_clusters,
        now_utc=FIXED_NOW,
    )
    assert len(client_no_clusters.interactions.calls) == 1
    assert artifact_no_clusters.is_valid is True
    assert artifact_no_clusters.input_article_count == 1
    assert artifact_no_clusters.selected_cluster_count == 0
    assert artifact_no_clusters.digest.topics == []


def test_load_pipeline_config_env_and_missing_key(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    missing_env = tmp_path / "missing.env"

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_STAGE1_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_STAGE2_MODEL", raising=False)

    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        load_pipeline_config(env_path=missing_env, require_api_key=True)

    monkeypatch.setenv("GEMINI_API_KEY", "your_gemini_api_key_here")
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        load_pipeline_config(env_path=missing_env, require_api_key=True)

    cfg_defaults = load_pipeline_config(env_path=missing_env, require_api_key=False)
    assert cfg_defaults.stage1_model == DEFAULT_STAGE1_MODEL
    assert cfg_defaults.stage2_model == DEFAULT_STAGE2_MODEL

    monkeypatch.setenv("GEMINI_API_KEY", "test-secret-value")
    monkeypatch.setenv("GEMINI_STAGE1_MODEL", "custom-stage1")
    monkeypatch.setenv("GEMINI_STAGE2_MODEL", "custom-stage2")
    cfg_custom = load_pipeline_config(env_path=missing_env, require_api_key=True)
    assert cfg_custom.api_key == "test-secret-value"
    assert cfg_custom.stage1_model == "custom-stage1"
    assert cfg_custom.stage2_model == "custom-stage2"


def test_save_digest_json_writes_clean_utf8_without_bom(tmp_path: Path) -> None:
    artifact = DigestArtifact(
        generated_at_utc=FIXED_NOW,
        window_hours=24,
        stage1_model=DEFAULT_STAGE1_MODEL,
        stage2_model=DEFAULT_STAGE2_MODEL,
        input_article_count=2,
        selected_cluster_count=1,
        is_valid=True,
        issues=[],
        digest=DigestOutput(
            topics=[
                TopicSynthesis(
                    topic_headline_pl="Zmiany podatkowe w państwach Unii Europejskiej",
                    facts=[
                        CitedPoint(
                            text="Przyjęto założenia nowej dyrektywy żółtej księgi.",
                            source_url="https://bbc.test/tax",
                            source_name="BBC News (World)",
                        )
                    ],
                    left_perspective=None,
                    coverage_status="SNIPPET_ONLY",
                )
            ]
        ),
    )

    out_path = save_digest_json(artifact, output_dir=tmp_path)
    assert out_path == tmp_path / "digest_2026-12-20.json"

    raw_bytes = out_path.read_bytes()
    assert not raw_bytes.startswith(b"\xef\xbb\xbf")

    text = raw_bytes.decode("utf-8")
    assert "Zmiany podatkowe w państwach Unii Europejskiej" in text
    assert "żółtej księgi" in text

    parsed_json = json.loads(text)
    assert parsed_json["schema_version"] == "1.0"

    restored = DigestArtifact.model_validate_json(text)
    assert restored == artifact


def test_stage2_synthesizes_per_cluster_and_tolerates_single_cluster_failure() -> None:
    a1 = _article("https://bbc.test/topic-1", title="Temat 1")
    a2 = _article("https://dw.test/topic-2", title="Temat 2")
    selection = Stage1Selection(
        clusters=[
            TopicCluster(
                working_title_pl="Klaster 1",
                rationale_pl="Pierwszy",
                article_urls=[a1.url],
            ),
            TopicCluster(
                working_title_pl="Klaster 2",
                rationale_pl="Drugi",
                article_urls=[a2.url],
            ),
        ]
    )
    topic2_json = TopicSynthesis(
        topic_headline_pl="Poprawny wątek 2",
        facts=[
            CitedPoint(
                text="Fakt z drugiego klastra.",
                source_url=a2.url,
                source_name=a2.source_name,
            )
        ],
        left_perspective=None,
        coverage_status="FULL_TEXT",
    ).model_dump_json()

    # Klaster 1 zawodzi dwukrotnie (pierwsza próba + retry), klaster 2 przechodzi
    client_partial = FakeGeminiClient(
        [
            RuntimeError("transient disconnect 1"),
            RuntimeError("transient disconnect 2"),
            topic2_json,
        ]
    )
    result = synthesize_digest(
        selection,
        [a1, a2],
        client=client_partial,
        fallback_model=None,
        max_retries_per_cluster=1,
        retry_delay_sec=0.0,
    )
    assert len(client_partial.interactions.calls) == 3
    assert len(result.topics) == 1
    assert result.topics[0].topic_headline_pl == "Poprawny wątek 2"

    # Gdy wszystkie klastry zawodzą, wyjątek jest propagowany
    client_all_fail = FakeGeminiClient(
        [
            RuntimeError("fail 1a"),
            RuntimeError("fail 1b"),
            RuntimeError("fail 2a"),
            RuntimeError("fail 2b"),
        ]
    )
    with pytest.raises(RuntimeError, match="fail 2b"):
        synthesize_digest(
            selection,
            [a1, a2],
            client=client_all_fail,
            fallback_model=None,
            max_retries_per_cluster=1,
            retry_delay_sec=0.0,
        )


def test_stage2_sticky_fallback_to_stage1_model_on_503() -> None:
    a1 = _article("https://bbc.test/topic-1", title="Temat 1")
    a2 = _article("https://dw.test/topic-2", title="Temat 2")
    selection = Stage1Selection(
        clusters=[
            TopicCluster(
                working_title_pl="Klaster 1",
                rationale_pl="Pierwszy",
                article_urls=[a1.url],
            ),
            TopicCluster(
                working_title_pl="Klaster 2",
                rationale_pl="Drugi",
                article_urls=[a2.url],
            ),
        ]
    )
    topic1_json = TopicSynthesis(
        topic_headline_pl="Wątek 1 z fallbacku",
        facts=[
            CitedPoint(
                text="Fakt z pierwszego klastra.",
                source_url=a1.url,
                source_name=a1.source_name,
            )
        ],
        left_perspective=None,
        coverage_status="FULL_TEXT",
    ).model_dump_json()
    topic2_json = TopicSynthesis(
        topic_headline_pl="Wątek 2 z fallbacku",
        facts=[
            CitedPoint(
                text="Fakt z drugiego klastra.",
                source_url=a2.url,
                source_name=a2.source_name,
            )
        ],
        left_perspective=None,
        coverage_status="FULL_TEXT",
    ).model_dump_json()

    client = FakeGeminiClient(
        [
            RuntimeError("503 service_unavailable"),
            topic1_json,
            topic2_json,
        ]
    )
    result = synthesize_digest(
        selection,
        [a1, a2],
        client=client,
        model="gemini-3.8-flash",
        fallback_model="gemini-3.5-flash-lite",
        max_retries_per_cluster=0,
        retry_delay_sec=0.0,
    )

    assert len(client.interactions.calls) == 3
    assert client.interactions.calls[0]["model"] == "gemini-3.8-flash"
    assert client.interactions.calls[1]["model"] == "gemini-3.5-flash-lite"
    assert client.interactions.calls[2]["model"] == "gemini-3.5-flash-lite"
    assert [t.topic_headline_pl for t in result.topics] == [
        "Wątek 1 z fallbacku",
        "Wątek 2 z fallbacku",
    ]


def test_load_recent_digest_context_filters_dates_and_ignores_corrupt(
    tmp_path: Path,
) -> None:
    # Uszkodzony plik oraz plik bieżącej/przyszłej daty muszą zostać pominięte
    (tmp_path / "digest_2026-12-19.json").write_text("{not valid json", encoding="utf-8")
    for day in (13, 14, 15, 16, 17, 18, 20, 21):
        art = DigestArtifact(
            generated_at_utc=datetime(2026, 12, day, 8, 0, 0, tzinfo=timezone.utc),
            window_hours=24,
            stage1_model=DEFAULT_STAGE1_MODEL,
            stage2_model=DEFAULT_STAGE2_MODEL,
            input_article_count=1,
            selected_cluster_count=1,
            is_valid=True,
            digest=DigestOutput(
                topics=[
                    TopicSynthesis(
                        topic_headline_pl=f"Nagłówek {day}",
                        summary_pl=f"Streszczenie z dnia {day}.",
                        facts=[],
                        coverage_status="FULL_TEXT",
                    )
                ]
            ),
        )
        save_digest_json(art, output_dir=tmp_path)

    ctx = load_recent_digest_context(
        tmp_path,
        before_date=FIXED_NOW.date(),
        max_days=5,
    )
    assert [entry["date"] for entry in ctx] == [
        "2026-12-18",
        "2026-12-17",
        "2026-12-16",
        "2026-12-15",
        "2026-12-14",
    ]
    assert ctx[0]["topics"][0]["headline"] == "Nagłówek 18"


def test_run_pipeline_passes_recent_context_to_stage2(tmp_path: Path) -> None:
    prev_art = DigestArtifact(
        generated_at_utc=datetime(2026, 12, 19, 8, 0, 0, tzinfo=timezone.utc),
        window_hours=24,
        stage1_model=DEFAULT_STAGE1_MODEL,
        stage2_model=DEFAULT_STAGE2_MODEL,
        input_article_count=1,
        selected_cluster_count=1,
        is_valid=True,
        digest=DigestOutput(
            topics=[
                TopicSynthesis(
                    topic_headline_pl="Rozmowy o pakiecie energetycznym",
                    summary_pl="Wczoraj rozpoczęto negocjacje.",
                    facts=[],
                    coverage_status="FULL_TEXT",
                )
            ]
        ),
    )
    save_digest_json(prev_art, output_dir=tmp_path)

    art = _article("https://bbc.test/energy", title="Energy talks continue")
    stage1_resp = Stage1Selection(
        clusters=[
            TopicCluster(
                working_title_pl="Kontynuacja rozmów energetycznych",
                rationale_pl="Wpływ na rynek energii.",
                article_urls=[art.url],
            )
        ]
    ).model_dump_json()
    stage2_resp = TopicSynthesis(
        topic_headline_pl="Nowy etap rozmów o pakiecie energetycznym",
        summary_pl="Przedstawiono kompromisowy projekt.",
        is_continuation=True,
        whats_new_pl="Strony uzgodniły harmonogram konsultacji na kolejny miesiąc.",
        facts=[
            CitedPoint(
                text="Opublikowano wstępny harmonogram.",
                source_url=art.url,
                source_name=art.source_name,
            )
        ],
        coverage_status="FULL_TEXT",
    ).model_dump_json()

    client = FakeGeminiClient([stage1_resp, stage2_resp])
    result = run_pipeline(
        [art],
        client=client,
        now_utc=FIXED_NOW,
        output_dir=tmp_path,
    )
    assert len(client.interactions.calls) == 2
    stage2_input = client.interactions.calls[1]["input"]
    assert "recent_digests_context" in stage2_input
    assert "Rozmowy o pakiecie energetycznym" in stage2_input
    assert result.digest.topics[0].is_continuation is True
    assert result.digest.topics[0].whats_new_pl == (
        "Strony uzgodniły harmonogram konsultacji na kolejny miesiąc."
    )


def test_stage2_timeout_triggers_sticky_fallback() -> None:
    import time as _time

    a1 = _article("https://bbc.test/topic-timeout", title="Temat timeout")
    selection = Stage1Selection(
        clusters=[
            TopicCluster(
                working_title_pl="Klaster timeout",
                rationale_pl="Test twardego limitu czasu",
                article_urls=[a1.url],
            )
        ]
    )
    fallback_json = TopicSynthesis(
        topic_headline_pl="Wątek z fallbacku po timeout",
        facts=[
            CitedPoint(
                text="Fakt.",
                source_url=a1.url,
                source_name=a1.source_name,
            )
        ],
        coverage_status="FULL_TEXT",
    ).model_dump_json()

    class SlowThenFastInteractions:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def create(self, **kwargs: Any) -> SimpleNamespace:
            self.calls.append(kwargs)
            if len(self.calls) == 1:
                _time.sleep(0.4)
                raise AssertionError("Pierwsze wywołanie powinno zostać przerwane timeoutem")
            return SimpleNamespace(output_text=fallback_json)

    client = SimpleNamespace(interactions=SlowThenFastInteractions())
    result = synthesize_digest(
        selection,
        [a1],
        client=client,
        model="gemini-3.8-flash",
        fallback_model="gemini-3.5-flash-lite",
        call_timeout_sec=0.1,
        max_retries_per_cluster=0,
        retry_delay_sec=0.0,
    )
    assert len(client.interactions.calls) == 2
    assert client.interactions.calls[0]["model"] == "gemini-3.8-flash"
    assert client.interactions.calls[1]["model"] == "gemini-3.5-flash-lite"
    assert result.topics[0].topic_headline_pl == "Wątek z fallbacku po timeout"


def test_run_pipeline_splits_primary_and_secondary_from_stage1() -> None:
    articles = [
        _article(
            f"https://bbc.test/story-{i}",
            title=f"Wiadomość {i}",
            role="PERSPEKTYWA" if i % 2 == 0 else "FAKT",
            source_name="The Guardian (World)" if i % 2 == 0 else "BBC News (World)",
        )
        for i in range(1, 9)
    ]

    clusters = [
        TopicCluster(
            working_title_pl=f"Wątek {i}",
            rationale_pl=f"Uzasadnienie wątku {i}.",
            article_urls=[articles[i - 1].url],
        )
        for i in range(1, 9)
    ]
    stage1_resp = Stage1Selection(clusters=clusters).model_dump_json()

    stage2_responses = [
        TopicSynthesis(
            topic_headline_pl=f"Synteza {i}",
            facts=[
                CitedPoint(
                    text=f"Fakt {i}.",
                    source_url=articles[i - 1].url,
                    source_name=articles[i - 1].source_name,
                )
            ],
            coverage_status="FULL_TEXT",
        ).model_dump_json()
        for i in range(1, 6)
    ]

    client = FakeGeminiClient([stage1_resp, *stage2_responses])
    artifact = run_pipeline(
        articles,
        client=client,
        max_topics=5,
        max_secondary_topics=30,
        enrich_full_text=False,
        now_utc=FIXED_NOW,
    )

    # 1 Stage 1 call + exactly 5 Stage 2 calls (secondary topics skip Stage 2)
    assert len(client.interactions.calls) == 6
    assert artifact.selected_cluster_count == 8
    assert len(artifact.digest.topics) == 5
    assert len(artifact.digest.secondary_topics) == 3
    assert artifact.digest.secondary_topics[0].topic_headline_pl == "Wątek 6"
    assert artifact.digest.secondary_topics[0].summary_pl == "Uzasadnienie wątku 6."
    assert artifact.digest.secondary_topics[0].sources[0].source_url == articles[5].url
    assert artifact.digest.secondary_topics[0].sources[0].role == articles[5].role
    assert artifact.is_valid is True


def test_run_pipeline_records_fallback_stage2_model() -> None:
    art = _article("https://bbc.test/fb", title="Temat z fallbackiem")
    stage1_resp = Stage1Selection(
        clusters=[
            TopicCluster(
                working_title_pl="Klaster fallback",
                rationale_pl="Test zapisu modelu fallbackowego.",
                article_urls=[art.url],
            )
        ]
    ).model_dump_json()
    stage2_resp = TopicSynthesis(
        topic_headline_pl="Synteza z modelu fallbackowego",
        facts=[
            CitedPoint(
                text="Fakt.",
                source_url=art.url,
                source_name=art.source_name,
            )
        ],
        coverage_status="FULL_TEXT",
    ).model_dump_json()

    client = FakeGeminiClient([stage1_resp, RuntimeError("503 unavailable"), stage2_resp])
    artifact = run_pipeline(
        [art],
        client=client,
        stage1_model="gemini-3.5-flash-lite",
        stage2_model="gemini-3.8-flash",
        enrich_full_text=False,
        now_utc=FIXED_NOW,
    )
    assert artifact.stage1_model == "gemini-3.5-flash-lite"
    assert artifact.stage2_model == "gemini-3.5-flash-lite"
    assert len(artifact.digest.topics) == 1
