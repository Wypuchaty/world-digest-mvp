from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

Role = Literal["FAKT", "PERSPEKTYWA"]
CoverageStatus = Literal["FULL_TEXT", "SNIPPET_ONLY"]
FeedCoverageStatus = Literal["FULL_TEXT", "SNIPPET_ONLY", "ERROR"]


class SourceConfig(BaseModel):
    id: str
    name: str
    role: Role
    language: str
    rss_url: str
    fallback_note: Optional[str] = None


class Article(BaseModel):
    source_id: str
    source_name: str
    role: Role
    title: str
    url: str
    normalized_url: str
    published_utc: Optional[datetime] = None
    is_recent_24h: bool
    text: str
    char_len: int
    coverage_status: CoverageStatus


class FeedStatus(BaseModel):
    id: str
    name: str
    role: Role
    rss_url: str
    http_status: Optional[int] = None
    total_entries: int = 0
    last_24h: int = 0
    avg_chars: int = 0
    coverage_status: FeedCoverageStatus = "ERROR"
    error: Optional[str] = None


class CitedPoint(BaseModel):
    text: str
    source_url: str
    source_name: str


class TopicSynthesis(BaseModel):
    topic_headline_pl: str = Field(..., description="Neutralny tytuł bez clickbaitu po polsku")
    summary_pl: str = Field(
        default="",
        description="Zwięzły, konkretny lead 2–3 zdania po polsku: co się stało i jakie są główne ustalenia",
    )
    context_pl: Optional[str] = Field(
        default=None,
        description="Krótkie tło lub znaczenie społeczno-polityczne (1–2 zdania), wyłącznie na podstawie przekazanych źródeł",
    )
    facts: list[CitedPoint]
    left_perspective: Optional[list[CitedPoint]] = None
    quotes: list[CitedPoint] = Field(
        default_factory=list,
        description="1–2 dosłowne cytaty wypowiedzi z tekstów źródłowych z dokładnym source_url i source_name",
    )
    timeline: list[str] = Field(
        default_factory=list,
        description="2–3 krótkie chronologiczne punkty „Jak do tego doszło” wyłącznie na podstawie źródeł",
    )
    is_continuation: bool = Field(
        default=False,
        description="Czy wątek jest kontynuacją tematu z ostatnich 3–5 wydań",
    )
    whats_new_pl: Optional[str] = Field(
        default=None,
        description="Jedno spokojne zdanie po polsku opisujące, co się zmieniło od poprzedniego wydania (lub null)",
    )
    coverage_status: CoverageStatus


class SecondarySource(BaseModel):
    source_name: str
    source_url: str
    role: Role


class SecondaryTopic(BaseModel):
    topic_headline_pl: str
    summary_pl: str
    sources: list[SecondarySource] = Field(default_factory=list)


class DigestOutput(BaseModel):
    topics: list[TopicSynthesis]
    secondary_topics: list[SecondaryTopic] = Field(default_factory=list)


class ValidationIssue(BaseModel):
    severity: Literal["error", "warning"]
    code: str
    message: str
    topic_index: Optional[int] = None


class ValidationResult(BaseModel):
    digest: DigestOutput
    issues: list[ValidationIssue]
    is_valid: bool


class TopicCluster(BaseModel):
    working_title_pl: str = Field(..., description="Roboczy neutralny tytuł wątku po polsku")
    rationale_pl: str = Field(
        ...,
        description="Krótkie uzasadnienie wagi społeczno-politycznej lub regulacyjnej",
    )
    article_urls: list[str] = Field(
        default_factory=list,
        description="Dokładne adresy URL artykułów w wątku",
    )


class Stage1Selection(BaseModel):
    clusters: list[TopicCluster] = Field(default_factory=list)


class DigestArtifact(BaseModel):
    schema_version: str = "1.0"
    generated_at_utc: datetime
    window_hours: int = 24
    stage1_model: str
    stage2_model: str
    input_article_count: int
    selected_cluster_count: int
    is_valid: bool
    issues: list[ValidationIssue] = Field(default_factory=list)
    feed_statuses: list[FeedStatus] = Field(default_factory=list)
    digest: DigestOutput
