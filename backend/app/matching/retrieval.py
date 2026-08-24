"""Vector retrieval for matching (blueprint §11.2).

Embed the candidate profile with the same composed-document shape as the job
corpus (§9), then run one SQL query joining jobs + companies + job_embeddings
under the §11.1 hard filter, ordered by cosine distance.
"""

from __future__ import annotations

import html
import re

from app.core.config import matching_config
from app.matching.filters import hard_filter_sql
from app.models import CandidateProfile, JobCard

# Candidate country → remote_region value used for the :region filter param
# (CONTRACTS.md: IN→'IN', US→'US', GB/DE/FR/NL/PL/UA→'EMEA', SG/JP/AU→'APAC').
_COUNTRY_REGION = {
    "IN": "IN",
    "US": "US",
    "GB": "EMEA",
    "DE": "EMEA",
    "FR": "EMEA",
    "NL": "EMEA",
    "PL": "EMEA",
    "UA": "EMEA",
    "SG": "APAC",
    "JP": "APAC",
    "AU": "APAC",
}

# One query: hard filter → cosine distance order → top_k. The ORDER BY repeats
# the operator expression (not the alias) so the HNSW index can drive it.
_RETRIEVAL_SQL = """\
select
  j.id as job_id,
  j.title_original,
  c.name as company,
  j.location_city,
  j.location_country,
  j.is_remote,
  j.remote_region,
  j.seniority_outcome,
  j.function_family,
  j.description_original,
  e.embedding <=> %(query_vec)s::vector as distance
from jobs j
join companies c on c.id = j.company_id
join job_embeddings e on e.job_id = j.id and e.model = %(model)s
{predicate}
order by e.embedding <=> %(query_vec)s::vector
limit %(top_k)s"""

# §9: vectors from different embedding models are not comparable. The join
# above refuses to serve off-model vectors; this error makes the failure loud
# instead of silently returning an empty result set.


class StaleEmbeddingsError(RuntimeError):
    """Configured embedding model differs from every stored vector's model."""

    user_message = (
        "The embedding model changed and the corpus has not been re-embedded "
        "yet. Run the ingestion (npm run ingest) before matching."
    )


def region_for_country(country: str | None) -> str | None:
    if not country:
        return None
    return _COUNTRY_REGION.get(country.strip().upper())


def _compose_profile_document(profile: CandidateProfile) -> str:
    # Lazy import: the ingest module group is built independently.
    from app.ingest.embed import compose_profile_document

    return compose_profile_document(profile)


def _embed_query(document: str) -> list[float]:
    # Lazy import: keeps this module importable without the embeddings module.
    from app.core.embeddings import embed_texts

    return embed_texts([document], input_type="query")[0]


def format_location(city: str | None, country: str | None) -> str | None:
    parts = [p for p in (city, country) if p]
    return ", ".join(parts) if parts else None


def _snippet(text: str | None, limit: int) -> str:
    """~limit chars of the description, cut at a word boundary.

    description_original may still carry HTML (source fact, stored verbatim),
    so strip tags before snipping.
    """
    cleaned = re.sub(r"<[^>]+>", " ", text or "")
    cleaned = html.unescape(cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned.rfind(" ", 0, limit + 1)
    if cut <= 0:
        cut = limit
    return cleaned[:cut].rstrip() + "…"


def retrieve(conn, profile: CandidateProfile) -> list[JobCard]:
    cfg = matching_config()
    retrieval_cfg = cfg["retrieval"]
    snippet_chars = int(cfg["rerank"]["card_description_chars"])
    floor = float(retrieval_cfg["similarity_floor"])
    boost = float(retrieval_cfg["function_family_boost"])

    from app.core.config import embedding_model

    document = _compose_profile_document(profile)
    vector = _embed_query(document)
    model = embedding_model()

    predicate = (
        hard_filter_sql()
        .replace(":country", "%(country)s")
        .replace(":region", "%(region)s")
    )
    sql = _RETRIEVAL_SQL.format(predicate=predicate)
    params = {
        # String literal + ::vector cast works with or without the pgvector
        # adapter being registered on the connection.
        "query_vec": "[" + ",".join(str(float(v)) for v in vector) + "]",
        "country": profile.country,
        "region": region_for_country(profile.country),
        "top_k": int(retrieval_cfg["top_k"]),
        "model": model,
    }
    rows = conn.execute(sql, params).fetchall()

    if not rows:
        # Distinguish "thin corpus" from "every vector belongs to another
        # model" (§16: a model change must not silently serve zero results).
        counts = conn.execute(
            "select count(*) as total, "
            "count(*) filter (where model = %(model)s) as current "
            "from job_embeddings",
            {"model": model},
        ).fetchone()
        if counts and counts["total"] and not counts["current"]:
            raise StaleEmbeddingsError(StaleEmbeddingsError.user_message)

    cards: list[JobCard] = []
    for row in rows:
        similarity = 1.0 - float(row["distance"])
        # Absolute floor, not just top-k: below it return fewer and say so
        # (§11.2). The floor applies to the raw similarity, before any boost.
        if similarity < floor:
            continue
        if (
            profile.function_family
            and row["function_family"] == profile.function_family
        ):
            similarity += boost  # ranking boost only — never a filter (§11.1)
        cards.append(
            JobCard(
                job_id=str(row["job_id"]),
                title=row["title_original"],
                company=row["company"],
                location=format_location(row["location_city"], row["location_country"]),
                is_remote=bool(row["is_remote"]),
                remote_region=row["remote_region"],
                seniority_outcome=row["seniority_outcome"],
                function_family=row["function_family"],
                description_snippet=_snippet(row["description_original"], snippet_chars),
                similarity=similarity,
            )
        )

    # Stable sort: equal-similarity rows keep their cosine-distance order,
    # boosted rows move ahead of unboosted ties.
    cards.sort(key=lambda card: card.similarity, reverse=True)
    return cards
