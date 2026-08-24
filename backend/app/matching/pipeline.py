"""End-to-end match pipeline (blueprint §11 + §12.2).

retrieve → rerank → verify → walk ranked order keeping verified jobs until
display_max, promoting the next-ranked result over any closure. Session
persistence is the API layer's job (routes.refine_match updates the caller's
match_sessions row with the {profile, results, meta} envelope) — the pipeline
writing its own row here would shadow that envelope and break next-best lookup.
"""

from __future__ import annotations

from time import perf_counter

from app.core.config import matching_config
from app.core.db import get_conn
from app.matching.liveness import verify_jobs
from app.matching.rerank import rerank
from app.matching.retrieval import format_location, retrieve
from app.models import CandidateProfile, MatchResult, RankedJob

_DETAILS_SQL = """\
select
  j.id as job_id,
  j.title_original,
  c.name as company,
  j.location_city,
  j.location_country,
  j.is_remote,
  j.remote_region,
  j.seniority_outcome,
  j.posted_at,
  j.posted_at_precision,
  j.last_verified_at,
  j.apply_url
from jobs j
join companies c on c.id = j.company_id
where j.id = any(%(ids)s::uuid[])"""

# first_seen_at is deliberately not selected (§12.4): it is our ingestion
# timestamp, never the employer's posting date, and must not reach the UI.

def _elapsed_ms(since: float) -> int:
    return int((perf_counter() - since) * 1000)


def _build_results(conn, kept: list[RankedJob]) -> list[MatchResult]:
    if not kept:
        return []
    rows = conn.execute(_DETAILS_SQL, {"ids": [entry.job_id for entry in kept]}).fetchall()
    details = {str(row["job_id"]): row for row in rows}

    results: list[MatchResult] = []
    for entry in kept:
        row = details.get(entry.job_id)
        if row is None:
            continue  # closed out from under us between verify and here
        remote_region = row["remote_region"]
        is_remote = bool(row["is_remote"])
        results.append(
            MatchResult(
                job_id=entry.job_id,
                rank=len(results) + 1,  # contiguous ranks after promotions
                match_score=entry.match_score,
                reasoning=entry.reasoning,
                title=row["title_original"],
                company=row["company"],
                location=format_location(row["location_city"], row["location_country"]),
                is_remote=is_remote,
                remote_region=remote_region,
                # Null remote_region passed the §11.1 filter but the source
                # never said which region — surface it, don't hide it.
                eligibility_unconfirmed=is_remote and remote_region is None,
                seniority_outcome=row["seniority_outcome"],
                posted_at=row["posted_at"],
                posted_at_precision=row["posted_at_precision"],
                last_verified_at=row["last_verified_at"],
                apply_url=row["apply_url"],
            )
        )
    return results


def run_match(profile: CandidateProfile) -> tuple[list[MatchResult], dict]:
    """Run the full pipeline. Returns (results, timings).

    timings: retrieval_ms, rerank_ms, verify_ms, total_ms, and thin — True
    when fewer than rerank.min_display results survived (return fewer rather
    than padding, and say so).
    """
    rerank_cfg = matching_config()["rerank"]
    display_max = int(rerank_cfg["display_max"])
    min_display = int(rerank_cfg["min_display"])

    started = perf_counter()
    with get_conn() as conn:
        step = perf_counter()
        cards = retrieve(conn, profile)
        retrieval_ms = _elapsed_ms(step)

        if not cards:
            total_ms = _elapsed_ms(started)
            timings = {
                "retrieval_ms": retrieval_ms,
                "rerank_ms": 0,
                "verify_ms": 0,
                "total_ms": total_ms,
                "thin": True,
            }
            return [], timings

        step = perf_counter()
        ranked = rerank(profile, cards)
        rerank_ms = _elapsed_ms(step)

        step = perf_counter()
        alive = verify_jobs(conn, [entry.job_id for entry in ranked])
        verify_ms = _elapsed_ms(step)

        # Walk ranked order, keep verified (or unverifiable-but-alive) jobs;
        # a dead job is dropped and the next-ranked one promoted (§12.2).
        kept: list[RankedJob] = []
        for entry in ranked:
            if not alive.get(entry.job_id, False):
                continue
            kept.append(entry)
            if len(kept) >= display_max:
                break

        results = _build_results(conn, kept)
        total_ms = _elapsed_ms(started)
        timings = {
            "retrieval_ms": retrieval_ms,
            "rerank_ms": rerank_ms,
            "verify_ms": verify_ms,
            "total_ms": total_ms,
            "thin": len(results) < min_display,
        }
        return results, timings
