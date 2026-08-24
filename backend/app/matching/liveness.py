"""Liveness verification against the source board APIs (blueprint §12.2, §12.3).

Never HEAD the apply URL to decide liveness: ATS platforms soft-close (HTTP
200 with a "no longer open" body), so a status code is not evidence either
way. Presence in the board's JSON is the signal; one fetch per company covers
every job at that company, and an in-process TTL cache makes repeat lookups
across a demo session nearly free.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from collections.abc import Callable

import httpx

from app.core.config import matching_config

logger = logging.getLogger(__name__)

_USER_AGENT = "resume-to-roles-prototype/0.1 (job liveness check)"

_JOBS_WITH_BOARD_SQL = """\
select j.id, j.source_job_id, j.apply_url, c.ats_platform, c.ats_token
from jobs j
join companies c on c.id = j.company_id
where j.id = any(%(ids)s::uuid[])"""

_MARK_CLOSED_SQL = "update jobs set status = 'CLOSED' where id = any(%(ids)s::uuid[])"
_MARK_VERIFIED_SQL = (
    "update jobs set last_verified_at = now() where id = any(%(ids)s::uuid[])"
)


class BoardCache:
    """In-process cache of board responses: {(platform, token): (fetched_at, ids)}.

    now_fn is injectable so tests can freeze time.
    """

    def __init__(
        self,
        ttl_seconds: float | None = None,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        if ttl_seconds is None:
            ttl_seconds = float(matching_config()["liveness"]["board_cache_ttl_seconds"])
        self.ttl_seconds = ttl_seconds
        self._now_fn = now_fn
        self._entries: dict[tuple[str, str], tuple[float, set[str]]] = {}

    def get(self, platform: str, token: str) -> set[str] | None:
        """Cached source_job_id set, or None on miss/expiry."""
        entry = self._entries.get((platform, token))
        if entry is None:
            return None
        fetched_at, ids = entry
        if self._now_fn() - fetched_at >= self.ttl_seconds:
            del self._entries[(platform, token)]
            return None
        return ids

    def put(self, platform: str, token: str, ids: set[str]) -> None:
        self._entries[(platform, token)] = (self._now_fn(), set(ids))


# One shared cache per process, created lazily so importing this module never
# touches config.
_module_cache: BoardCache | None = None


def _default_cache() -> BoardCache:
    global _module_cache
    if _module_cache is None:
        _module_cache = BoardCache()
    return _module_cache


def _get_adapter(platform: str):
    # Lazy import: the ingest module group is built independently.
    from app.ingest.adapters import get_adapter

    return get_adapter(platform)


def _board_ids(platform: str, token: str, cache: BoardCache) -> set[str]:
    """source_job_ids currently on the board, via cache. Raises on fetch failure."""
    ids = cache.get(platform, token)
    if ids is not None:
        return ids
    adapter = _get_adapter(platform)
    ids = {raw.source_job_id for raw in adapter.fetch_all(token)}
    cache.put(platform, token, ids)
    return ids


def verify_jobs(conn, job_ids: list[str], *, cache: BoardCache | None = None) -> dict:
    """Board-API presence check per §12.2. Returns {job_id: alive?}.

    Absent from the board → status CLOSED (trigger drops the vector), False.
    Present → last_verified_at = now(), True.
    Board fetch failure → that company's jobs are unverifiable-but-alive:
    True, but no last_verified_at and never CLOSED — a fetch error is not
    evidence of closure.
    """
    if not job_ids:
        return {}
    cache = cache if cache is not None else _default_cache()

    rows = conn.execute(_JOBS_WITH_BOARD_SQL, {"ids": list(job_ids)}).fetchall()
    groups: dict[tuple[str, str], list] = defaultdict(list)
    for row in rows:
        groups[(row["ats_platform"], row["ats_token"])].append(row)

    results: dict[str, bool] = {}
    confirmed: list[str] = []
    closed: list[str] = []
    for (platform, token), group_rows in groups.items():
        try:
            board_ids = _board_ids(platform, token, cache)
        except Exception:
            logger.warning(
                "board fetch failed for %s/%s; treating %d job(s) as "
                "unverifiable-but-alive",
                platform,
                token,
                len(group_rows),
                exc_info=True,
            )
            for row in group_rows:
                results[str(row["id"])] = True
            continue
        for row in group_rows:
            job_id = str(row["id"])
            if row["source_job_id"] in board_ids:
                results[job_id] = True
                confirmed.append(job_id)
            else:
                results[job_id] = False
                closed.append(job_id)

    if closed:
        conn.execute(_MARK_CLOSED_SQL, {"ids": closed})
    if confirmed:
        conn.execute(_MARK_VERIFIED_SQL, {"ids": confirmed})
    return results


def verify_single(conn, job_id: str, *, cache: BoardCache | None = None) -> bool:
    """Apply-click re-verification per §12.3 — same board path as verify_jobs.

    When the board lookup is unavailable, fall back to fetching the apply page
    and checking the body for known closure phrases; the status code alone is
    never treated as evidence in either direction.
    """
    cache = cache if cache is not None else _default_cache()
    row = conn.execute(_JOBS_WITH_BOARD_SQL, {"ids": [job_id]}).fetchone()
    if row is None:
        return False

    try:
        board_ids = _board_ids(row["ats_platform"], row["ats_token"], cache)
    except Exception:
        logger.warning(
            "board fetch failed for %s/%s; falling back to apply-page body check",
            row["ats_platform"],
            row["ats_token"],
            exc_info=True,
        )
        return _apply_page_check(conn, row)

    if row["source_job_id"] in board_ids:
        conn.execute(_MARK_VERIFIED_SQL, {"ids": [str(row["id"])]})
        return True
    conn.execute(_MARK_CLOSED_SQL, {"ids": [str(row["id"])]})
    return False


def _apply_page_check(conn, row) -> bool:
    """Fallback: GET the apply page and look for closure phrases in the body."""
    try:
        response = httpx.get(
            row["apply_url"],
            timeout=30.0,
            follow_redirects=True,
            headers={"User-Agent": _USER_AGENT},
        )
        body = response.text.lower()
    except Exception:
        logger.warning(
            "apply page fetch failed for job %s; treating as alive", row["id"],
            exc_info=True,
        )
        return True  # unverifiable is not closed

    for phrase in matching_config()["liveness"]["closure_phrases"]:
        if phrase.lower() in body:
            conn.execute(_MARK_CLOSED_SQL, {"ids": [str(row["id"])]})
            return False
    # No closure phrase: alive. The status code is deliberately ignored —
    # soft-closed postings return 200 and transient errors return 5xx.
    return True
