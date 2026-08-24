"""Shared data models. Layer discipline mirrors the jobs table (blueprint §5):
source facts / normalised facts / derived fields stay separable."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

SeniorityOutcome = Literal[
    "SENIOR_EXPLICIT",
    "SENIOR_INFERRED_HIGH",
    "SENIOR_INFERRED_MEDIUM",
    "SENIOR_UNCLEAR",
    "REJECTED_NOT_SENIOR",
]

INDEXABLE_OUTCOMES = ("SENIOR_EXPLICIT", "SENIOR_INFERRED_HIGH", "SENIOR_INFERRED_MEDIUM")


class RawJob(BaseModel):
    """What an ATS adapter returns. Source facts only — nothing inferred."""

    source_job_id: str
    source_url: str
    apply_url: str
    title: str
    description_html: str  # may be plain text; normaliser strips HTML
    location: str | None = None
    posted_at: datetime | None = None
    posted_at_precision: Literal["exact", "relative_derived", "unknown"] = "unknown"
    source_updated_at: datetime | None = None
    employment_type_raw: str | None = None
    comp_min: float | None = None
    comp_max: float | None = None
    comp_currency: str | None = None


class NormalizedFields(BaseModel):
    """Deterministic transforms of source facts (blueprint §7). No LLM here."""

    title_normalized: str
    description_text: str  # HTML stripped
    location_city: str | None = None
    location_country: str | None = None
    is_remote: bool = False
    remote_region: str | None = None  # 'IN','US','EMEA','APAC','GLOBAL'; None = unstated
    employment_type: str | None = None  # full_time | contract | part_time | internship
    apply_url_normalized: str
    external_req_id: str | None = None
    comp_min: float | None = None
    comp_max: float | None = None
    comp_currency: str | None = None


class SeniorityResult(BaseModel):
    score: int
    outcome: SeniorityOutcome
    explicit_min_years: int | None = None
    explicit_max_years: int | None = None
    signals: list[str] = Field(default_factory=list)  # which weights fired, for debugging


class CandidateProfile(BaseModel):
    """Structured profile parsed from a résumé (blueprint §10).
    De-identified: never carries name, contact details or current employer."""

    years_experience: int | None = None
    seniority_band: Literal["senior_ic", "lead", "manager", "director", "executive"] | None = None
    function_family: Literal["engineering", "data", "sales", "marketing", "finance", "operations", "product", "legal", "hr"] | None = None
    specialisations: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    current_title: str | None = None
    locations_of_interest: list[str] = Field(default_factory=list)
    country: str | None = None  # ISO-3166 alpha-2
    open_to_remote: bool = False
    industries: list[str] = Field(default_factory=list)


class JobCard(BaseModel):
    """Compact rerank input (blueprint §11.3): never the full posting."""

    job_id: str
    title: str
    company: str
    location: str | None = None
    is_remote: bool = False
    remote_region: str | None = None
    seniority_outcome: str
    function_family: str | None = None
    description_snippet: str  # ~300 chars, trimmed
    similarity: float


class RankedJob(BaseModel):
    job_id: str
    rank: int
    match_score: int  # 0-100
    reasoning: str  # one sentence, cites both sides


class RerankOutput(BaseModel):
    """Structured output schema for the rerank LLM call."""

    ranked: list[RankedJob]


class MatchResult(BaseModel):
    """One displayed result card (API response shape)."""

    job_id: str
    rank: int
    match_score: int
    reasoning: str
    title: str
    company: str
    location: str | None = None
    is_remote: bool = False
    remote_region: str | None = None
    eligibility_unconfirmed: bool = False  # remote_region null → confirm-eligibility tag
    seniority_outcome: str
    posted_at: datetime | None = None
    posted_at_precision: str | None = None
    last_verified_at: datetime | None = None
    apply_url: str
