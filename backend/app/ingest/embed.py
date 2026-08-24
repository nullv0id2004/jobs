"""Embedding composition + storage (blueprint §9).

Jobs and candidate profiles are embedded as *composed documents*, not raw
descriptions: front-loading title / function / location and truncating the
description keeps company boilerplate from collapsing every posting toward
the same point in vector space.
"""

from __future__ import annotations

from pgvector import Vector

from app.core import config
from app.core.embeddings import embed_texts
from app.models import CandidateProfile

# §9: "first ~1500 chars of description" — enough to keep the discriminative
# opening of a posting while dropping the benefits/EEO boilerplate tail.
DESCRIPTION_CHAR_LIMIT = 1500


def _truncate_at_word(text: str, limit: int = DESCRIPTION_CHAR_LIMIT) -> str:
    """First ``limit`` chars of ``text``, never cutting through a word."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    # If the slice landed mid-word (a non-space on both sides of the cut),
    # drop the partial trailing word. rsplit is a no-op when the whole window
    # is one unbroken token, which degrades gracefully to a hard cut.
    if not text[limit].isspace() and not cut[-1].isspace():
        cut = cut.rsplit(None, 1)[0]
    return cut.rstrip()


def compose_job_document(
    title_normalized: str,
    function_family: str | None,
    location_city: str | None,
    location_country: str | None,
    description_text: str,
    skills_hint: str = "",
) -> str:
    """Exact §9 document shape: title / family / "city, country" / description /
    skills — each optional line skipped entirely when its data is absent."""
    lines = [title_normalized]
    if function_family:
        lines.append(function_family)
    location = ", ".join(part for part in (location_city, location_country) if part)
    if location:
        lines.append(location)
    description = _truncate_at_word(description_text.strip()) if description_text else ""
    if description:
        lines.append(description)
    if skills_hint and skills_hint.strip():
        lines.append(skills_hint.strip())
    return "\n".join(lines)


def compose_profile_document(profile: CandidateProfile) -> str:
    """Same shape as compose_job_document, from the candidate side (§11.2):
    query and corpus must occupy comparable vector space."""
    lines: list[str] = []
    if profile.current_title:
        lines.append(profile.current_title)
    if profile.function_family:
        lines.append(profile.function_family)
    location_parts = [loc for loc in profile.locations_of_interest if loc]
    if profile.country:
        location_parts.append(profile.country)
    if location_parts:
        lines.append(", ".join(location_parts))
    skills = [s for s in list(profile.specialisations) + list(profile.skills) if s]
    if skills:
        lines.append(", ".join(skills))
    return "\n".join(lines)


def embed_and_store(conn, job_id: str, document: str) -> None:
    """Embed one composed job document and upsert its vector with the model
    name — the model column is what makes §9's staleness rule enforceable."""
    vector = embed_texts([document], input_type="document")[0]
    conn.execute(
        """
        insert into job_embeddings (job_id, embedding, model, created_at)
        values (%s, %s, %s, now())
        on conflict (job_id) do update
           set embedding  = excluded.embedding,
               model      = excluded.model,
               created_at = now()
        """,
        (job_id, Vector(vector), config.embedding_model()),
    )


def reembed_if_model_changed(conn) -> int:
    """§9 model-change rule: vectors from different models are not comparable,
    so if ANY stored vector was produced by a model other than the configured
    one, recompose and re-embed EVERY job that has an embedding (keeping the
    space uniform), stamp the new model, and return how many were re-embedded.
    Returns 0 without any API call when the corpus is already on-model."""
    configured = config.embedding_model()
    row = conn.execute(
        "select count(*) as stale from job_embeddings where model <> %s",
        (configured,),
    ).fetchone()
    if not row or not row["stale"]:
        return 0

    # Local import: normalize.py is built concurrently by another module and
    # is only needed on the (rare) model-change path.
    from app.ingest.normalize import strip_html

    rows = conn.execute(
        """
        select j.id, j.title_normalized, j.function_family,
               j.location_city, j.location_country, j.description_original
        from jobs j
        join job_embeddings e on e.job_id = j.id
        order by j.id
        """
    ).fetchall()
    if not rows:
        return 0

    # jobs stores the source description (may be HTML); recompose from a
    # stripped copy exactly as the original ingest embedding did.
    documents = [
        compose_job_document(
            r["title_normalized"],
            r["function_family"],
            r["location_city"],
            r["location_country"],
            strip_html(r["description_original"]),
        )
        for r in rows
    ]
    vectors = embed_texts(documents, input_type="document")
    for r, vec in zip(rows, vectors):
        conn.execute(
            "update job_embeddings"
            " set embedding = %s, model = %s, created_at = now()"
            " where job_id = %s",
            (Vector(vec), configured, r["id"]),
        )
    return len(rows)
