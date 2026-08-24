"""Nightly ingestion orchestrator (blueprint §6.3, CONTRACTS.md).

Per enabled company:
  adapter.fetch_all → hash-skip unchanged rows → normalise + score new/changed
  → upsert jobs (source facts / normalised facts / derived columns kept in
  their schema layers) → embed indexable outcomes (batched) → close
  previously-ACTIVE jobs absent from the board → ingest_runs bookkeeping with
  auto-disable after 3 consecutive adapter failures.

Then one global post-pass: residual function-family classification (single
batched LLM call), selective re-embeds for reclassified jobs that already hold
a vector, model-change re-embeds, and the expired match_sessions sweep.

Sibling ingest modules are resolved lazily via importlib: they are built
concurrently against CONTRACTS.md, and unit tests inject fakes through
sys.modules without shadowing the real modules for other test files.
"""

from __future__ import annotations

import hashlib
import importlib
from datetime import UTC, datetime
from typing import Any

import psycopg

from app.core.config import embedding_model
from app.core.db import get_conn
from app.models import INDEXABLE_OUTCOMES, RawJob

EMBED_BATCH_SIZE = 128        # max documents per embed_texts call
AUTO_DISABLE_AFTER = 3        # consecutive adapter failures before enabled=false
RESIDUAL_SNIPPET_CHARS = 500  # description snippet handed to the residual classifier


def _dep(name: str):
    """Late import of a sibling module (see module docstring)."""
    return importlib.import_module(name)


def content_hash(title_original: str, description_original: str,
                 location_original: str | None) -> str:
    """Change detector over the source facts that define 'the posting changed'."""
    payload = title_original + description_original + (location_original or "")
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# first_seen_at is deliberately absent from the conflict branch: it is the
# ingestion timestamp of first sight and must survive updates (blueprint §12.4).
_UPSERT_JOB_SQL = """
insert into jobs (
  company_id, source_job_id, source_url, apply_url, apply_url_normalized,
  external_req_id, title_original, description_original, location_original,
  posted_at, posted_at_precision, source_updated_at,
  title_normalized, location_city, location_country, is_remote, remote_region,
  employment_type, comp_min, comp_max, comp_currency,
  seniority_score, seniority_outcome, explicit_min_years, explicit_max_years,
  function_family, status, content_hash, last_seen_at
) values (
  %(company_id)s, %(source_job_id)s, %(source_url)s, %(apply_url)s, %(apply_url_normalized)s,
  %(external_req_id)s, %(title_original)s, %(description_original)s, %(location_original)s,
  %(posted_at)s, %(posted_at_precision)s, %(source_updated_at)s,
  %(title_normalized)s, %(location_city)s, %(location_country)s, %(is_remote)s, %(remote_region)s,
  %(employment_type)s, %(comp_min)s, %(comp_max)s, %(comp_currency)s,
  %(seniority_score)s, %(seniority_outcome)s, %(explicit_min_years)s, %(explicit_max_years)s,
  %(function_family)s, 'ACTIVE', %(content_hash)s, now()
)
on conflict (company_id, source_job_id) do update set
  source_url = excluded.source_url,
  apply_url = excluded.apply_url,
  apply_url_normalized = excluded.apply_url_normalized,
  external_req_id = excluded.external_req_id,
  title_original = excluded.title_original,
  description_original = excluded.description_original,
  location_original = excluded.location_original,
  posted_at = excluded.posted_at,
  posted_at_precision = excluded.posted_at_precision,
  source_updated_at = excluded.source_updated_at,
  title_normalized = excluded.title_normalized,
  location_city = excluded.location_city,
  location_country = excluded.location_country,
  is_remote = excluded.is_remote,
  remote_region = excluded.remote_region,
  employment_type = excluded.employment_type,
  comp_min = excluded.comp_min,
  comp_max = excluded.comp_max,
  comp_currency = excluded.comp_currency,
  seniority_score = excluded.seniority_score,
  seniority_outcome = excluded.seniority_outcome,
  explicit_min_years = excluded.explicit_min_years,
  explicit_max_years = excluded.explicit_max_years,
  function_family = excluded.function_family,
  status = 'ACTIVE',
  content_hash = excluded.content_hash,
  last_seen_at = now()
returning id
"""


def _vector_literal(vec: list[float]) -> str:
    # String literal + ::vector cast: works whether or not the pgvector
    # adapter got registered on this connection (fresh DB before migrations).
    return "[" + ",".join(repr(float(x)) for x in vec) + "]"


def _flush_embeddings(conn, pending: list[tuple[Any, str]]) -> None:
    """Embed queued (job_id, document) pairs — one embed_texts call per <=128
    docs — and upsert vectors with the configured model name."""
    if not pending:
        return
    embeddings = _dep("app.core.embeddings")
    model = embedding_model()
    for start in range(0, len(pending), EMBED_BATCH_SIZE):
        chunk = pending[start:start + EMBED_BATCH_SIZE]
        vectors = embeddings.embed_texts([doc for _, doc in chunk], "document")
        for (job_id, _), vec in zip(chunk, vectors):
            conn.execute(
                "insert into job_embeddings (job_id, embedding, model) "
                "values (%s, %s::vector, %s) "
                "on conflict (job_id) do update set embedding = excluded.embedding, "
                "model = excluded.model, created_at = now()",
                (job_id, _vector_literal(vec), model),
            )


def _process_company(conn, company: dict, raw_jobs: list[RawJob]) -> dict:
    """Ingest one company's board inside an open transaction. Returns counts."""
    normalize = _dep("app.ingest.normalize")
    seniority = _dep("app.ingest.seniority")
    function_family = _dep("app.ingest.function_family")
    embed = _dep("app.ingest.embed")

    existing = {
        r["source_job_id"]: r
        for r in conn.execute(
            "select id, source_job_id, content_hash, status from jobs "
            "where company_id = %s",
            (company["id"],),
        ).fetchall()
    }

    stats = {"jobs_seen": len(raw_jobs), "jobs_new": 0, "jobs_updated": 0,
             "jobs_closed": 0, "jobs_rejected": 0}
    seen_ids: list[str] = []
    pending_docs: list[tuple[Any, str]] = []   # queued for batched embedding
    stale_embedding_ids: list[Any] = []        # outcome no longer indexable
    unchanged_ids: list[Any] = []              # hash-skipped; one batched touch

    for raw in raw_jobs:
        seen_ids.append(raw.source_job_id)
        digest = content_hash(raw.title, raw.description_html, raw.location)
        prev = existing.get(raw.source_job_id)

        # Hash-skip applies only to rows still ACTIVE: a job that reappears on
        # the board after being CLOSED must be reprocessed even if unchanged.
        if prev is not None and prev["content_hash"] == digest and prev["status"] == "ACTIVE":
            # Batched below: >90% of a typical night hits this branch, and one
            # UPDATE per job made the whole run WAN-latency-bound.
            unchanged_ids.append(prev["id"])
            continue

        fields = normalize.normalize(raw)
        sen = seniority.score(fields.title_normalized, fields.description_text,
                              fields.comp_min, fields.comp_currency,
                              fields.location_country)
        family = function_family.classify_deterministic(fields.title_normalized)

        row = conn.execute(_UPSERT_JOB_SQL, {
            "company_id": company["id"],
            "source_job_id": raw.source_job_id,
            "source_url": raw.source_url,
            "apply_url": raw.apply_url,
            "apply_url_normalized": fields.apply_url_normalized,
            "external_req_id": fields.external_req_id,
            "title_original": raw.title,
            "description_original": raw.description_html,
            "location_original": raw.location,
            "posted_at": raw.posted_at,
            "posted_at_precision": raw.posted_at_precision,
            "source_updated_at": raw.source_updated_at,
            "title_normalized": fields.title_normalized,
            "location_city": fields.location_city,
            "location_country": fields.location_country,
            "is_remote": fields.is_remote,
            "remote_region": fields.remote_region,
            "employment_type": fields.employment_type,
            "comp_min": fields.comp_min,
            "comp_max": fields.comp_max,
            "comp_currency": fields.comp_currency,
            "seniority_score": sen.score,
            "seniority_outcome": sen.outcome,
            "explicit_min_years": sen.explicit_min_years,
            "explicit_max_years": sen.explicit_max_years,
            "function_family": family,
            "content_hash": digest,
        }).fetchone()
        job_id = row["id"]

        stats["jobs_new" if prev is None else "jobs_updated"] += 1
        if sen.outcome == "REJECTED_NOT_SENIOR":
            stats["jobs_rejected"] += 1

        if sen.outcome in INDEXABLE_OUTCOMES:
            doc = embed.compose_job_document(
                fields.title_normalized, family, fields.location_city,
                fields.location_country, fields.description_text)
            pending_docs.append((job_id, doc))
        else:
            # Outcome dropped out of the index: any vector left over from a
            # previous version of this posting is stale.
            stale_embedding_ids.append(job_id)

    if unchanged_ids:
        conn.execute(
            "update jobs set last_seen_at = now() where id = any(%s::uuid[])",
            (unchanged_ids,),
        )

    if stale_embedding_ids:
        conn.execute(
            "delete from job_embeddings where job_id = any(%s::uuid[])",
            (stale_embedding_ids,),
        )

    _flush_embeddings(conn, pending_docs)

    # Absence from the board response means closed (blueprint §12.1). A single
    # UPDATE; the §5.1 trigger drops each closed row's vector synchronously.
    if seen_ids:
        cur = conn.execute(
            "update jobs set status = 'CLOSED' "
            "where company_id = %s and status = 'ACTIVE' "
            "and source_job_id != all(%s)",
            (company["id"], seen_ids),
        )
    else:
        cur = conn.execute(
            "update jobs set status = 'CLOSED' "
            "where company_id = %s and status = 'ACTIVE'",
            (company["id"],),
        )
    stats["jobs_closed"] = cur.rowcount
    return stats


def _record_success(conn, company: dict, started_at: datetime, stats: dict) -> None:
    conn.execute(
        "insert into ingest_runs (company_id, started_at, finished_at, jobs_seen, "
        "jobs_new, jobs_updated, jobs_closed, jobs_rejected) "
        "values (%s, %s, now(), %s, %s, %s, %s, %s)",
        (company["id"], started_at, stats["jobs_seen"], stats["jobs_new"],
         stats["jobs_updated"], stats["jobs_closed"], stats["jobs_rejected"]),
    )
    conn.execute(
        "update companies set last_run_at = now(), last_run_status = 'ok', "
        "consecutive_failures = 0 where id = %s",
        (company["id"],),
    )


def _record_failure(conn, company: dict, started_at: datetime, error: str) -> dict:
    conn.execute(
        "insert into ingest_runs (company_id, started_at, finished_at, error) "
        "values (%s, %s, now(), %s)",
        (company["id"], started_at, error),
    )
    row = conn.execute(
        "update companies set last_run_at = now(), last_run_status = 'error', "
        "consecutive_failures = consecutive_failures + 1 "
        "where id = %s returning consecutive_failures",
        (company["id"],),
    ).fetchone()
    failures = row["consecutive_failures"]
    disabled = failures >= AUTO_DISABLE_AFTER
    if disabled:
        # Auto-disable: a migrated board token otherwise fails silently forever.
        # Surfaced via /api/health; re-enabling is a human decision.
        conn.execute("update companies set enabled = false where id = %s",
                     (company["id"],))
    return {"error": error, "consecutive_failures": failures, "disabled": disabled}


def _post_pass(conn) -> dict:
    """After all companies: residual family classification, selective re-embeds,
    model-change re-embeds, expired session sweep."""
    normalize = _dep("app.ingest.normalize")
    function_family = _dep("app.ingest.function_family")
    embed = _dep("app.ingest.embed")

    residual_rows = conn.execute(
        "select id, title_normalized, location_city, location_country, "
        "description_original from jobs "
        "where status = 'ACTIVE' and function_family is null "
        "and seniority_outcome = any(%s)",
        (list(INDEXABLE_OUTCOMES),),
    ).fetchall()

    classified = 0
    reembedded = 0
    if residual_rows:
        by_id = {str(r["id"]): r for r in residual_rows}
        items = [
            (job_id, r["title_normalized"],
             normalize.strip_html(r["description_original"])[:RESIDUAL_SNIPPET_CHARS])
            for job_id, r in by_id.items()
        ]
        # Key by str regardless of what the classifier used, so the re-embed
        # loop below can look results up by the string ids it carries.
        results = {
            str(job_id): family
            for job_id, family in function_family.classify_residual_batch(items).items()
        }

        changed_ids: list[str] = []
        for job_id, family in results.items():
            if family is None or job_id not in by_id:
                continue  # classifier declined or answered off-list; leave null
            conn.execute("update jobs set function_family = %s where id = %s",
                         (family, job_id))
            classified += 1
            changed_ids.append(job_id)

        if changed_ids:
            # Re-embed only reclassified jobs that already hold a vector: the
            # composed document leads with function_family, so it changed.
            have_embedding = {
                str(r["job_id"])
                for r in conn.execute(
                    "select job_id from job_embeddings where job_id = any(%s::uuid[])",
                    (changed_ids,),
                ).fetchall()
            }
            pending: list[tuple[Any, str]] = []
            for job_id in changed_ids:
                if job_id not in have_embedding:
                    continue
                r = by_id[job_id]
                doc = embed.compose_job_document(
                    r["title_normalized"], results[job_id], r["location_city"],
                    r["location_country"],
                    normalize.strip_html(r["description_original"]))
                pending.append((job_id, doc))
            _flush_embeddings(conn, pending)
            reembedded = len(pending)

    model_reembedded = embed.reembed_if_model_changed(conn)
    swept = conn.execute("delete from match_sessions where expires_at < now()").rowcount

    return {
        "residual_classified": classified,
        "residual_reembedded": reembedded,
        "model_reembedded": model_reembedded,
        "sessions_expired": swept,
    }


def _process_company_with_retry(company: dict, raw_jobs, started_at) -> dict:
    """Process one company, retrying once on a fresh connection if the pooled
    connection was reaped mid-run (a long Voyage backoff can leave it idle for
    minutes). The failed transaction rolled back, so reprocessing is idempotent
    — upserts plus hash-skip."""
    try:
        with get_conn() as conn:
            stats = _process_company(conn, company, raw_jobs)
            _record_success(conn, company, started_at, stats)
            return stats
    except psycopg.OperationalError:
        with get_conn() as conn:
            stats = _process_company(conn, company, raw_jobs)
            _record_success(conn, company, started_at, stats)
            return stats


def run_ingestion(only_company: str | None = None) -> dict:
    """Full §6.3 nightly run. Returns a summary dict (see format_summary)."""
    adapters = _dep("app.ingest.adapters")

    with get_conn() as conn:
        sql = ("select id, name, slug, ats_platform, ats_token "
               "from companies where enabled")
        params: tuple = ()
        if only_company:
            sql += " and (slug = %s or name = %s)"
            params = (only_company, only_company)
        sql += " order by name"
        companies = [dict(r) for r in conn.execute(sql, params).fetchall()]

    reports: list[dict] = []
    totals = {"companies_ok": 0, "companies_failed": 0, "jobs_seen": 0,
              "jobs_new": 0, "jobs_updated": 0, "jobs_closed": 0,
              "jobs_rejected": 0}

    for company in companies:
        adapter = adapters.get_adapter(company["ats_platform"])
        started_at = datetime.now(UTC)
        # The board fetch is live HTTP: keep it outside any DB transaction.
        try:
            raw_jobs = adapter.fetch_all(company["ats_token"])
        except adapters.AdapterError as exc:
            message = str(exc) or exc.__class__.__name__
            with get_conn() as conn:
                failure = _record_failure(conn, company, started_at, message)
            totals["companies_failed"] += 1
            reports.append({"slug": company["slug"], "name": company["name"],
                            "status": "error", **failure})
            continue

        try:
            stats = _process_company_with_retry(company, raw_jobs, started_at)
        except psycopg.OperationalError as exc:
            # Connection lost twice in a row: record the failure and move on —
            # one flaky company must not abort the other sixty-two.
            message = f"db connection lost: {exc}"
            with get_conn() as conn:
                failure = _record_failure(conn, company, started_at, message)
            totals["companies_failed"] += 1
            reports.append({"slug": company["slug"], "name": company["name"],
                            "status": "error", **failure})
            continue

        totals["companies_ok"] += 1
        for key in ("jobs_seen", "jobs_new", "jobs_updated", "jobs_closed",
                    "jobs_rejected"):
            totals[key] += stats[key]
        reports.append({"slug": company["slug"], "name": company["name"],
                        "status": "ok", **stats})

    try:
        with get_conn() as conn:
            post = _post_pass(conn)
    except psycopg.OperationalError:
        # Same reap-retry as the per-company path.
        with get_conn() as conn:
            post = _post_pass(conn)

    return {"companies": reports, "totals": totals, **post}


def format_summary(summary: dict) -> str:
    """Readable per-company table + totals, shared by the CLI scripts."""
    header = (f"{'company':<26} {'status':<7} {'seen':>6} {'new':>5} "
              f"{'upd':>5} {'closed':>7} {'rej':>5}")
    lines = [header, "-" * len(header)]
    for c in summary["companies"]:
        if c["status"] == "ok":
            lines.append(
                f"{c['slug']:<26} {'ok':<7} {c['jobs_seen']:>6} {c['jobs_new']:>5} "
                f"{c['jobs_updated']:>5} {c['jobs_closed']:>7} {c['jobs_rejected']:>5}")
        else:
            suffix = "  [AUTO-DISABLED]" if c.get("disabled") else ""
            lines.append(f"{c['slug']:<26} {'error':<7} {c['error']}{suffix}")
    t = summary["totals"]
    lines.append("-" * len(header))
    lines.append(
        f"companies: {t['companies_ok']} ok, {t['companies_failed']} failed | "
        f"seen {t['jobs_seen']}  new {t['jobs_new']}  updated {t['jobs_updated']}  "
        f"closed {t['jobs_closed']}  rejected {t['jobs_rejected']}")
    lines.append(
        f"residual family classified: {summary['residual_classified']} "
        f"(re-embedded {summary['residual_reembedded']}) | "
        f"model-change re-embeds: {summary['model_reembedded']} | "
        f"expired sessions removed: {summary['sessions_expired']}")
    return "\n".join(lines)
