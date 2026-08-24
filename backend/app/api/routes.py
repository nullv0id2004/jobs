"""FastAPI routes for the Résumé-to-Roles prototype (blueprint §13, §18).

Session model — fully DB-backed in match_sessions (no in-process state; two
processes must agree). The jsonb `profile_json` column stores an envelope:

    profile_json = {
        "profile": {...},   # de-identified CandidateProfile dict (§18.2)
        "results": [...],   # ranked MatchResult dicts, stored at refine time so
                            # GET /results never recomputes LLM reasoning
        "meta":    {"counts": {...}, "latency_ms": int | null, "thin_corpus": bool},
    }

A session with empty result_job_ids is "parsed, not matched yet". The column is
jsonb, so this envelope needs no migration.
"""

from __future__ import annotations

import email
import email.policy
import time
import uuid
from typing import Any

from fastapi import APIRouter, Request
from psycopg.types.json import Json
from pydantic import ValidationError

from app.core.config import embedding_model, matching_config
from app.core.db import get_conn  # tests monkeypatch app.api.routes.get_conn
from app.models import INDEXABLE_OUTCOMES, CandidateProfile, MatchResult

router = APIRouter(prefix="/api")


class ApiError(Exception):
    """Carries the JSON error envelope; rendered by the handler in app.main."""

    def __init__(self, status_code: int, code: str, message: str,
                 extra: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra or {}  # merged at the top level next to "error"


# --- seams to sibling modules -------------------------------------------------
# These modules are built concurrently against the same contracts; importing
# them lazily keeps this module importable (and unit-testable with fakes)
# before they exist. Tests monkeypatch these names directly.

def extract_text(filename: str, data: bytes) -> str:
    from app.resume.extract import extract_text as impl
    return impl(filename, data)


def parse_resume(text: str) -> CandidateProfile:
    from app.resume.parse import parse_resume as impl
    return impl(text)


def deidentify(profile_dict: dict) -> dict:
    from app.resume.parse import deidentify as impl
    return impl(profile_dict)


def run_match(profile: CandidateProfile) -> tuple[list[MatchResult], dict]:
    from app.matching.pipeline import run_match as impl
    return impl(profile)


def verify_single(conn, job_id: str) -> bool:
    from app.matching.liveness import verify_single as impl
    return impl(conn, job_id)


# --- helpers ------------------------------------------------------------------

def _session_ttl_hours() -> int:
    return int(matching_config().get("session", {}).get("ttl_hours", 24))


def _min_display() -> int:
    return int(matching_config().get("rerank", {}).get("min_display", 20))


def _max_body_bytes() -> int:
    # Extraction enforces the authoritative per-file limit (>10MB → 422 with a
    # user message); this is just a hard ceiling on what we buffer in memory,
    # allowing for multipart framing overhead.
    max_file_mb = int(matching_config().get("resume", {}).get("max_file_mb", 10))
    return (max_file_mb + 2) * 1024 * 1024


def _require_uuid(value: str, code: str, message: str) -> str:
    """Validate path ids before they reach SQL; a malformed uuid is a 404, not a 500."""
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError):
        raise ApiError(404, code, message)


def _read_multipart_file(body: bytes, content_type: str) -> tuple[str, bytes] | None:
    """Extract the "file" field from a multipart/form-data body entirely in memory.

    Deliberately NOT Starlette's UploadFile: that spools uploads over 1MB to a
    disk temp file, and §18 forbids writing raw résumé bytes anywhere. The
    stdlib MIME parser round-trips binary payloads byte-exactly.
    """
    if "multipart/form-data" not in content_type.lower():
        return None
    prefix = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode()
    msg = email.message_from_bytes(prefix + body, policy=email.policy.HTTP)
    for part in msg.walk():
        if part.is_multipart():
            continue
        if part.get_param("name", header="content-disposition") == "file":
            payload = part.get_payload(decode=True) or b""
            return part.get_filename() or "resume", payload
    return None


def _sweep_expired_sessions(conn) -> None:
    # §18.1: sessions expire after 24h; the sweep must actually run, not rely on
    # the column default alone. Piggybacks on every session creation.
    conn.execute("delete from match_sessions where expires_at < now()")


def _load_session(conn, session_id: str) -> dict:
    """Return the unexpired session row or raise 404 (unknown and expired look alike)."""
    row = conn.execute(
        "select id, profile_json, result_job_ids, latency_ms "
        "from match_sessions where id = %s and expires_at > now()",
        (session_id,),
    ).fetchone()
    if row is None:
        raise ApiError(404, "session_not_found", "Unknown or expired session.")
    return row


def _results_to_dicts(results: list) -> list[dict]:
    # run_match returns MatchResult models per contract; tolerate plain dicts too.
    return [r.model_dump(mode="json") if hasattr(r, "model_dump") else dict(r)
            for r in results]


def _fetch_job_rows(conn, job_ids: list[str]) -> dict[str, dict]:
    """Current job + company fields for hydration, keyed by job id (as str)."""
    if not job_ids:
        return {}
    rows = conn.execute(
        "select j.id, j.title_original, j.location_city, j.location_country, "
        "j.is_remote, j.remote_region, j.seniority_outcome, j.posted_at, "
        "j.posted_at_precision, j.last_verified_at, j.apply_url, j.status, "
        "c.name as company "
        "from jobs j join companies c on c.id = j.company_id "
        "where j.id = any(%s::uuid[])",
        (job_ids,),
    ).fetchall()
    return {str(r["id"]): r for r in rows}


def _hydrate_result(stored: dict, jrow: dict | None) -> MatchResult | None:
    """MatchResult from the stored ranked dict, refreshed from the jobs table.

    rank/match_score/reasoning always come from the stored JSON (never
    recomputed); display fields come from the live job row when it exists.
    """
    base = dict(stored)
    if jrow is not None:
        location = ", ".join(
            p for p in (jrow.get("location_city"), jrow.get("location_country")) if p
        ) or base.get("location")
        base.update(
            title=jrow["title_original"],
            company=jrow["company"],
            location=location,
            is_remote=jrow["is_remote"],
            remote_region=jrow["remote_region"],
            # §11.1: unscoped remote passes the filter but carries an eligibility tag
            eligibility_unconfirmed=bool(jrow["is_remote"]) and jrow["remote_region"] is None,
            seniority_outcome=jrow["seniority_outcome"] or base.get("seniority_outcome", "SENIOR_UNCLEAR"),
            posted_at=jrow["posted_at"],
            posted_at_precision=jrow["posted_at_precision"],
            last_verified_at=jrow["last_verified_at"],
            apply_url=jrow["apply_url"],
        )
    try:
        return MatchResult.model_validate(base)
    except ValidationError:
        return None  # a malformed stored entry is dropped, never a 500


def _extraction_error_message(exc: Exception) -> str | None:
    """Duck-typed ExtractionError detection: the contract guarantees a
    .user_message attribute, and the class itself may not be importable while
    sibling modules are being built (tests raise their own fake)."""
    msg = getattr(exc, "user_message", None)
    return msg if isinstance(msg, str) and msg else None


# --- routes -------------------------------------------------------------------

@router.post("/match")
async def create_match(request: Request) -> dict:
    """Multipart résumé upload → parse only (no matching yet: the UI shows
    editable chips first). Returns {"session_id", "profile"}."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > _max_body_bytes():
        raise ApiError(413, "file_too_large", "File is too large. Maximum size is 10MB.")

    body = await request.body()
    if len(body) > _max_body_bytes():
        raise ApiError(413, "file_too_large", "File is too large. Maximum size is 10MB.")

    parsed_part = _read_multipart_file(body, request.headers.get("content-type", ""))
    if parsed_part is None or not parsed_part[1]:
        raise ApiError(422, "invalid_request",
                       'Upload a résumé as multipart form-data under the "file" field.')
    filename, data = parsed_part

    try:
        text = extract_text(filename, data)
    except Exception as exc:
        user_message = _extraction_error_message(exc)
        if user_message is None:
            raise
        raise ApiError(422, "extraction_failed", user_message)

    profile = parse_resume(text)
    # §18.2: strip identity keys defensively even though the model has no such fields
    profile_dict = deidentify(profile.model_dump(mode="json"))

    envelope = {
        "profile": profile_dict,
        "results": [],
        "meta": {"counts": {"returned": 0}, "latency_ms": None, "thin_corpus": False},
    }
    with get_conn() as conn:
        _sweep_expired_sessions(conn)
        row = conn.execute(
            "insert into match_sessions (profile_json, result_job_ids, expires_at) "
            "values (%s, %s::uuid[], now() + make_interval(hours => %s)) returning id",
            (Json(envelope), [], _session_ttl_hours()),
        ).fetchone()
        session_id = str(row["id"])

    # Raw bytes and extracted text go out of scope here — never persisted (§18.1).
    return {"session_id": session_id, "profile": profile_dict}


@router.post("/match/{session_id}/refine")
async def refine_match(session_id: str, request: Request) -> dict:
    """Edited profile JSON (the body IS the profile) → run the match pipeline,
    store ranked results in the same session row. Results come from GET."""
    session_id = _require_uuid(session_id, "session_not_found", "Unknown or expired session.")
    try:
        payload = await request.json()
    except ValueError:  # bad JSON / bad encoding
        raise ApiError(422, "invalid_profile", "Body must be a candidate-profile JSON object.")
    try:
        profile = CandidateProfile.model_validate(payload)
    except ValidationError as exc:
        raise ApiError(422, "invalid_profile", f"Invalid profile: {exc.errors()[0].get('msg', 'validation failed')}")

    # §18.2 applies to every write path: chips are free text, so a pasted
    # email/phone must be scrubbed here exactly as on the upload path.
    profile = CandidateProfile.model_validate(deidentify(profile.model_dump(mode="json")))

    with get_conn() as conn:
        _load_session(conn, session_id)  # 404 before spending LLM/embedding calls

    started = time.perf_counter()
    try:
        results, timings = run_match(profile)
    except Exception as exc:
        # Duck-typed like the other cross-module seams in this file: a stale
        # embedding corpus (§9 model change) is an operator problem, not a 500.
        if type(exc).__name__ == "StaleEmbeddingsError":
            raise ApiError(503, "corpus_stale", getattr(exc, "user_message", str(exc)))
        raise
    latency_ms = int((time.perf_counter() - started) * 1000)

    results_json = _results_to_dicts(results)
    meta = {
        "counts": {"returned": len(results_json)},
        "latency_ms": latency_ms,
        # §14 thin-state banner: fewer strong matches than a normal page
        "thin_corpus": len(results_json) < _min_display(),
        "timings": timings,
    }
    envelope = {"profile": profile.model_dump(mode="json"), "results": results_json, "meta": meta}
    with get_conn() as conn:
        _load_session(conn, session_id)  # re-check: could have expired mid-match
        conn.execute(
            "update match_sessions set profile_json = %s, result_job_ids = %s::uuid[], "
            "latency_ms = %s where id = %s",
            (Json(envelope), [r["job_id"] for r in results_json], latency_ms, session_id),
        )
    return {"session_id": session_id}


@router.get("/match/{session_id}/results")
async def get_results(session_id: str) -> dict:
    """Stored ranked results, hydrated from the jobs table by the stored ids.
    Reasoning/rank/score are never recomputed here."""
    session_id = _require_uuid(session_id, "session_not_found", "Unknown or expired session.")
    with get_conn() as conn:
        row = _load_session(conn, session_id)
        envelope = row["profile_json"] or {}
        stored = sorted(envelope.get("results", []), key=lambda r: r.get("rank", 0))
        job_rows = _fetch_job_rows(conn, [r["job_id"] for r in stored if r.get("job_id")])

    hydrated = []
    for entry in stored:
        result = _hydrate_result(entry, job_rows.get(str(entry.get("job_id"))))
        if result is not None:
            hydrated.append(result.model_dump(mode="json"))

    meta = dict(envelope.get("meta") or {})
    meta.setdefault("counts", {"returned": len(hydrated)})
    meta.setdefault("latency_ms", row.get("latency_ms"))
    meta.setdefault("thin_corpus", False)
    return {"results": hydrated, "meta": meta}


@router.post("/jobs/{job_id}/apply")
async def apply_to_job(job_id: str) -> dict:
    """Re-verify liveness on click (§12.3). Alive → redirect target; closed →
    409 with the next-ranked still-open result from the session that showed it."""
    job_id = _require_uuid(job_id, "job_not_found", "Unknown job.")
    with get_conn() as conn:
        job = conn.execute(
            "select id, apply_url, status from jobs where id = %s", (job_id,)
        ).fetchone()
        if job is None:
            raise ApiError(404, "job_not_found", "Unknown job.")

        if verify_single(conn, job_id):
            return {"redirect_url": job["apply_url"]}

        next_best = _find_next_best(conn, job_id)

    payload = next_best.model_dump(mode="json") if next_best is not None else None
    raise ApiError(
        409, "job_closed",
        "This role appears to have just been filled or closed.",
        extra={"next_best": payload},
    )


def _find_next_best(conn, closed_job_id: str) -> MatchResult | None:
    """Next unclosed stored result after the clicked one, from the most recent
    unexpired session whose results contained the clicked job."""
    session = conn.execute(
        "select profile_json from match_sessions "
        "where %s::uuid = any(result_job_ids) and expires_at > now() "
        "order by created_at desc limit 1",
        (closed_job_id,),
    ).fetchone()
    if session is None:
        return None
    stored = sorted((session["profile_json"] or {}).get("results", []),
                    key=lambda r: r.get("rank", 0))
    ids = [str(r.get("job_id")) for r in stored]
    # start after the clicked job; if it is somehow absent, consider the whole list
    start = ids.index(closed_job_id) + 1 if closed_job_id in ids else 0
    candidates = [r for r in stored[start:] if str(r.get("job_id")) != closed_job_id]
    job_rows = _fetch_job_rows(conn, [str(r["job_id"]) for r in candidates if r.get("job_id")])
    for entry in candidates:
        jrow = job_rows.get(str(entry.get("job_id")))
        # "unclosed" means still ACTIVE — REVIEW jobs are not offerable either
        if jrow is not None and jrow.get("status") == "ACTIVE":
            return _hydrate_result(entry, jrow)
    return None


@router.get("/health")
async def health() -> dict:
    """One-request pre-demo check (§13): corpus freshness + adapter status."""
    with get_conn() as conn:
        active_senior = conn.execute(
            "select count(*) as n from jobs where status = 'ACTIVE' "
            "and seniority_outcome = any(%s)",
            (list(INDEXABLE_OUTCOMES),),
        ).fetchone()["n"]
        total_active = conn.execute(
            "select count(*) as n from jobs where status = 'ACTIVE'"
        ).fetchone()["n"]
        last_run = conn.execute(
            "select started_at, finished_at, error from ingest_runs "
            "order by started_at desc limit 1"
        ).fetchone()
        company_rows = conn.execute(
            "select name, ats_platform, enabled, consecutive_failures, "
            "last_run_at, last_run_status from companies order by name"
        ).fetchall()

    companies = [
        {
            "name": c["name"],
            "platform": c["ats_platform"],
            "enabled": c["enabled"],
            "consecutive_failures": c["consecutive_failures"],
            "last_run_at": c["last_run_at"],
            "last_run_status": c["last_run_status"],
        }
        for c in company_rows
    ]
    # §6.3 auto-disable: 3 consecutive failures flips enabled off; surface here
    auto_disabled = [
        c["name"] for c in companies
        if not c["enabled"] and c["consecutive_failures"] >= 3
    ]
    return {
        "corpus": {"active_senior": active_senior, "total_active": total_active},
        "last_ingest_run": (
            {
                "time": last_run["finished_at"] or last_run["started_at"],
                "status": "error" if last_run["error"] else "ok",
                "error": last_run["error"],
            }
            if last_run is not None
            else None
        ),
        "companies": companies,
        "auto_disabled": auto_disabled,
        "embedding_model": embedding_model(),
    }
