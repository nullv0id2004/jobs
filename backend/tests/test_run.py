"""Tests for the nightly ingestion orchestrator (app/ingest/run.py).

Sibling ingest modules are built concurrently by other agents, so every one of
them (normalize, seniority, function_family, embed, adapters, core.embeddings)
is replaced with a fake injected into sys.modules — run.py resolves them
lazily via importlib, which consults sys.modules first. The DB is a dict-backed
FakeConn that routes the exact SQL run.py issues onto in-memory tables and
records events for assertions. No network, no database, no API keys.
"""

from __future__ import annotations

import sys
import types
import uuid
from contextlib import contextmanager

import pytest

import app.ingest.run as run_mod
from app.ingest.run import content_hash, run_ingestion
from app.models import NormalizedFields, RawJob, SeniorityResult

# ---------------------------------------------------------------------------
# Fake DB connection
# ---------------------------------------------------------------------------

def _norm(sql: str) -> str:
    return " ".join(sql.split()).lower()


class FakeCursor:
    def __init__(self, rows=None, rowcount=None):
        self._rows = list(rows or [])
        self.rowcount = rowcount if rowcount is not None else len(self._rows)

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class FakeConn:
    """In-memory stand-in for the psycopg connection used by run.py."""

    def __init__(self):
        self.companies: dict[str, dict] = {}   # id -> row
        self.jobs: dict[str, dict] = {}        # id -> row
        self.embeddings: dict[str, dict] = {}  # job_id -> {"model": ...}
        self.ingest_runs: list[dict] = []
        self.expired_sessions = 0              # rowcount for the session sweep
        self.events: list[tuple] = []          # (kind, payload...) audit log

    # -- state seeding helpers ---------------------------------------------
    def add_company(self, name, slug, platform="greenhouse", token=None,
                    enabled=True, consecutive_failures=0):
        cid = str(uuid.uuid4())
        self.companies[cid] = {
            "id": cid, "name": name, "slug": slug, "ats_platform": platform,
            "ats_token": token or slug, "enabled": enabled,
            "consecutive_failures": consecutive_failures,
            "last_run_status": None,
        }
        return cid

    def add_job(self, company_id, source_job_id, content_hash, status="ACTIVE",
                function_family=None, seniority_outcome="SENIOR_INFERRED_HIGH",
                title_normalized="senior engineer", location_city=None,
                location_country=None, description_original="desc",
                with_embedding=False, model="voyage-3"):
        jid = str(uuid.uuid4())
        self.jobs[jid] = {
            "id": jid, "company_id": company_id, "source_job_id": source_job_id,
            "content_hash": content_hash, "status": status,
            "function_family": function_family,
            "seniority_outcome": seniority_outcome,
            "title_normalized": title_normalized,
            "location_city": location_city, "location_country": location_country,
            "description_original": description_original,
        }
        if with_embedding:
            self.embeddings[jid] = {"model": model}
        return jid

    # -- psycopg surface -----------------------------------------------------
    def execute(self, sql, params=None):
        q = _norm(sql)
        p = params

        if q.startswith("select id, name, slug, ats_platform, ats_token from companies where enabled"):
            rows = [c for c in self.companies.values() if c["enabled"]]
            if "slug = %s" in q:
                rows = [c for c in rows if c["slug"] == p[0] or c["name"] == p[1]]
            rows = sorted(rows, key=lambda c: c["name"])
            return FakeCursor([{k: c[k] for k in
                                ("id", "name", "slug", "ats_platform", "ats_token")}
                               for c in rows])

        if q.startswith("select id, source_job_id, content_hash, status from jobs where company_id"):
            return FakeCursor([j for j in self.jobs.values()
                               if j["company_id"] == p[0]])

        if q.startswith("update jobs set last_seen_at = now() where id"):
            self.events.append(("touch", p[0]))
            return FakeCursor(rowcount=1)

        if q.startswith("insert into jobs ("):
            return self._upsert_job(p)

        if q.startswith("delete from job_embeddings where job_id = any"):
            for jid in p[0]:
                self.embeddings.pop(str(jid), None)
            self.events.append(("stale_embedding_delete", [str(j) for j in p[0]]))
            return FakeCursor()

        if q.startswith("insert into job_embeddings"):
            job_id, _vector, model = p
            self.embeddings[str(job_id)] = {"model": model}
            self.events.append(("embed_upsert", str(job_id), model))
            return FakeCursor(rowcount=1)

        if q.startswith("update jobs set status = 'closed' where company_id"):
            company_id = p[0]
            seen = set(p[1]) if "!= all" in q else set()
            closed = [j for j in self.jobs.values()
                      if j["company_id"] == company_id and j["status"] == "ACTIVE"
                      and j["source_job_id"] not in seen]
            for j in closed:
                j["status"] = "CLOSED"
                # Emulate the §5.1 trigger: closing drops the vector.
                self.embeddings.pop(j["id"], None)
            self.events.append(("close", company_id, sorted(seen)))
            return FakeCursor(rowcount=len(closed))

        if q.startswith("insert into ingest_runs (company_id, started_at, finished_at, jobs_seen"):
            self.ingest_runs.append({
                "company_id": p[0], "jobs_seen": p[2], "jobs_new": p[3],
                "jobs_updated": p[4], "jobs_closed": p[5], "jobs_rejected": p[6],
                "error": None,
            })
            return FakeCursor(rowcount=1)

        if q.startswith("insert into ingest_runs (company_id, started_at, finished_at, error)"):
            self.ingest_runs.append({"company_id": p[0], "error": p[2]})
            return FakeCursor(rowcount=1)

        if q.startswith("update companies set last_run_at = now(), last_run_status = 'ok'"):
            c = self.companies[p[0]]
            c["last_run_status"] = "ok"
            c["consecutive_failures"] = 0
            return FakeCursor(rowcount=1)

        if q.startswith("update companies set last_run_at = now(), last_run_status = 'error'"):
            c = self.companies[p[0]]
            c["last_run_status"] = "error"
            c["consecutive_failures"] += 1
            return FakeCursor([{"consecutive_failures": c["consecutive_failures"]}])

        if q.startswith("update companies set enabled = false"):
            self.companies[p[0]]["enabled"] = False
            return FakeCursor(rowcount=1)

        if q.startswith("select id, title_normalized, location_city, location_country, description_original from jobs"):
            outcomes = set(p[0])
            return FakeCursor([
                j for j in self.jobs.values()
                if j["status"] == "ACTIVE" and j["function_family"] is None
                and j["seniority_outcome"] in outcomes
            ])

        if q.startswith("update jobs set function_family = %s where id"):
            self.jobs[str(p[1])]["function_family"] = p[0]
            self.events.append(("family_update", str(p[1]), p[0]))
            return FakeCursor(rowcount=1)

        if q.startswith("select job_id from job_embeddings where job_id = any"):
            return FakeCursor([{"job_id": str(jid)} for jid in p[0]
                               if str(jid) in self.embeddings])

        if q.startswith("delete from match_sessions where expires_at < now()"):
            n, self.expired_sessions = self.expired_sessions, 0
            self.events.append(("session_sweep", n))
            return FakeCursor(rowcount=n)

        raise AssertionError(f"FakeConn received unrouted SQL: {q!r}")

    def _upsert_job(self, p: dict):
        existing = next(
            (j for j in self.jobs.values()
             if j["company_id"] == p["company_id"]
             and j["source_job_id"] == p["source_job_id"]),
            None,
        )
        row = existing if existing is not None else {"id": str(uuid.uuid4())}
        row.update({k: v for k, v in p.items()})
        # Mirror the columns the real upsert sets that aren't in the params.
        row["description_original"] = p["description_original"]
        row["status"] = "ACTIVE"
        self.jobs[row["id"]] = row
        self.events.append(("upsert", row["id"], p["source_job_id"]))
        return FakeCursor([{"id": row["id"]}])


# ---------------------------------------------------------------------------
# Fake sibling modules + wiring
# ---------------------------------------------------------------------------

class FakeEnv:
    """Owns the FakeConn plus every faked sibling module for one test."""

    def __init__(self, monkeypatch):
        self.conn = FakeConn()
        self.score_calls: list[tuple] = []
        self.embed_calls: list[tuple[int, str]] = []   # (n_texts, input_type)
        self.fetch_calls: list[tuple[str, str]] = []   # (platform, token)
        self.residual_items: list = []
        self.model_reembed_calls = 0
        self.board_responses: dict[tuple[str, str], object] = {}  # list | Exception
        self.seniority_by_title: dict[str, SeniorityResult] = {}
        self.default_seniority = SeniorityResult(
            score=10, outcome="SENIOR_INFERRED_HIGH")
        self.deterministic_families: dict[str, str] = {}
        self.residual_result: dict[str, str | None] = {}
        self._install(monkeypatch)

    # -- fake module behaviours ---------------------------------------------
    def _normalize(self, raw: RawJob) -> NormalizedFields:
        return NormalizedFields(
            title_normalized=raw.title.lower(),
            description_text="STRIPPED::" + raw.description_html,
            apply_url_normalized=raw.apply_url,
            comp_min=raw.comp_min,
            comp_max=raw.comp_max,
            comp_currency=raw.comp_currency,
        )

    def _score(self, title, description, comp_min, comp_currency, country):
        self.score_calls.append((title, description, comp_min, comp_currency, country))
        return self.seniority_by_title.get(title, self.default_seniority)

    def _classify_residual(self, items):
        self.residual_items.append(items)
        return dict(self.residual_result)

    def _embed_texts(self, texts, input_type):
        self.embed_calls.append((len(texts), input_type))
        return [[0.1, 0.2, 0.3] for _ in texts]

    def _fetch_all(self, platform, token):
        self.fetch_calls.append((platform, token))
        resp = self.board_responses.get((platform, token), [])
        if isinstance(resp, Exception):
            raise resp
        return resp

    # -- installation --------------------------------------------------------
    def _install(self, monkeypatch):
        env = self

        def module(name, **attrs):
            mod = types.ModuleType(name)
            for k, v in attrs.items():
                setattr(mod, k, v)
            monkeypatch.setitem(sys.modules, name, mod)
            return mod

        module("app.ingest.normalize",
               normalize=env._normalize,
               strip_html=lambda s: "STRIPPED::" + s)
        module("app.ingest.seniority", score=env._score)
        module("app.ingest.function_family",
               classify_deterministic=lambda t: env.deterministic_families.get(t),
               classify_residual_batch=env._classify_residual)

        def compose(title, family, city, country, description, skills_hint=""):
            parts = [title, family or "", city or "", country or "", description]
            return "|".join(parts)

        def reembed_if_model_changed(conn):
            env.model_reembed_calls += 1
            return 0

        module("app.ingest.embed",
               compose_job_document=compose,
               reembed_if_model_changed=reembed_if_model_changed)
        module("app.core.embeddings", embed_texts=env._embed_texts)

        class FakeAdapterError(Exception):
            pass

        self.AdapterError = FakeAdapterError

        def get_adapter(platform):
            return types.SimpleNamespace(
                PLATFORM=platform,
                fetch_all=lambda token: env._fetch_all(platform, token),
            )

        module("app.ingest.adapters",
               AdapterError=FakeAdapterError, get_adapter=get_adapter)

        @contextmanager
        def fake_get_conn():
            yield env.conn

        monkeypatch.setattr(run_mod, "get_conn", fake_get_conn)


@pytest.fixture
def env(monkeypatch):
    return FakeEnv(monkeypatch)


def raw_job(i=1, title="Senior Engineer", desc="great role", location="Bengaluru, India"):
    return RawJob(
        source_job_id=f"j{i}",
        source_url=f"https://board.example/{i}",
        apply_url=f"https://board.example/{i}/apply",
        title=title,
        description_html=desc,
        location=location,
    )


REJECTED = SeniorityResult(score=-10, outcome="REJECTED_NOT_SENIOR")


# ---------------------------------------------------------------------------
# content_hash
# ---------------------------------------------------------------------------

def test_content_hash_treats_missing_location_as_empty():
    assert content_hash("t", "d", None) == content_hash("t", "d", "")
    assert content_hash("t", "d", "Pune") != content_hash("t", "d", None)


# ---------------------------------------------------------------------------
# Hash skip
# ---------------------------------------------------------------------------

def test_hash_skip_does_not_rescore_or_reembed(env):
    cid = env.conn.add_company("Acme", "acme")
    job = raw_job(1)
    jid = env.conn.add_job(cid, "j1",
                           content_hash(job.title, job.description_html, job.location),
                           with_embedding=True)
    env.board_responses[("greenhouse", "acme")] = [job]

    summary = run_ingestion()

    assert env.score_calls == []            # no re-score
    assert env.embed_calls == []            # no re-embed
    assert ("touch", [jid]) in env.conn.events  # batched: one UPDATE per company
    assert not any(e[0] == "upsert" for e in env.conn.events)
    assert summary["totals"] == {
        "companies_ok": 1, "companies_failed": 0, "jobs_seen": 1,
        "jobs_new": 0, "jobs_updated": 0, "jobs_closed": 0, "jobs_rejected": 0,
    }
    # Successful run: ingest_runs row written, failure counter reset.
    assert env.conn.ingest_runs[0]["jobs_seen"] == 1
    assert env.conn.companies[cid]["last_run_status"] == "ok"
    assert env.conn.companies[cid]["consecutive_failures"] == 0


def test_closed_job_with_same_hash_is_reprocessed(env):
    # Hash skip must not apply to CLOSED rows: reappearance reactivates.
    cid = env.conn.add_company("Acme", "acme")
    job = raw_job(1)
    jid = env.conn.add_job(cid, "j1",
                           content_hash(job.title, job.description_html, job.location),
                           status="CLOSED")
    env.board_responses[("greenhouse", "acme")] = [job]

    summary = run_ingestion()

    assert len(env.score_calls) == 1
    assert env.conn.jobs[jid]["status"] == "ACTIVE"
    assert summary["totals"]["jobs_updated"] == 1


# ---------------------------------------------------------------------------
# New / changed jobs
# ---------------------------------------------------------------------------

def test_new_indexable_job_is_scored_upserted_and_embedded(env):
    env.conn.add_company("Acme", "acme")
    env.deterministic_families["senior engineer"] = "engineering"
    env.board_responses[("greenhouse", "acme")] = [raw_job(1)]

    summary = run_ingestion()

    assert len(env.score_calls) == 1
    # Normalised description (not raw HTML) went to the scorer.
    assert env.score_calls[0][1] == "STRIPPED::great role"
    assert summary["totals"]["jobs_new"] == 1

    (jid,) = [e[1] for e in env.conn.events if e[0] == "upsert"]
    row = env.conn.jobs[jid]
    assert row["title_original"] == "Senior Engineer"      # source fact kept
    assert row["title_normalized"] == "senior engineer"    # normalised fact
    assert row["seniority_outcome"] == "SENIOR_INFERRED_HIGH"  # derived
    assert row["function_family"] == "engineering"
    assert row["content_hash"] == content_hash(
        "Senior Engineer", "great role", "Bengaluru, India")

    assert env.embed_calls == [(1, "document")]
    assert env.conn.embeddings[jid]["model"] == "voyage-3"


def test_changed_job_is_rescored_and_counted_updated(env):
    cid = env.conn.add_company("Acme", "acme")
    jid = env.conn.add_job(cid, "j1", "old-hash", with_embedding=True)
    env.board_responses[("greenhouse", "acme")] = [raw_job(1, desc="rewritten posting")]

    summary = run_ingestion()

    assert len(env.score_calls) == 1
    assert summary["totals"]["jobs_updated"] == 1
    assert summary["totals"]["jobs_new"] == 0
    assert env.conn.jobs[jid]["content_hash"] == content_hash(
        "Senior Engineer", "rewritten posting", "Bengaluru, India")


def test_rejected_job_gets_no_embedding_and_stale_vector_deleted(env):
    cid = env.conn.add_company("Acme", "acme")
    # Changed posting that previously held a vector, now scored REJECTED.
    jid = env.conn.add_job(cid, "j1", "old-hash", with_embedding=True)
    env.seniority_by_title["graduate analyst"] = REJECTED
    env.board_responses[("greenhouse", "acme")] = [
        raw_job(1, title="Graduate Analyst")]

    summary = run_ingestion()

    assert summary["totals"]["jobs_rejected"] == 1
    assert env.embed_calls == []                       # never embedded
    assert jid not in env.conn.embeddings              # stale vector removed
    assert any(e[0] == "stale_embedding_delete" and jid in e[1]
               for e in env.conn.events)
    # The row itself is still stored (derived outcome recorded, not indexed).
    assert env.conn.jobs[jid]["seniority_outcome"] == "REJECTED_NOT_SENIOR"


# ---------------------------------------------------------------------------
# Close on absence
# ---------------------------------------------------------------------------

def test_previously_active_jobs_absent_from_board_are_closed(env):
    cid = env.conn.add_company("Acme", "acme")
    job1 = raw_job(1)
    kept = env.conn.add_job(
        cid, "j1", content_hash(job1.title, job1.description_html, job1.location))
    gone = env.conn.add_job(cid, "j2", "whatever-hash", with_embedding=True)
    env.conn.add_job(cid, "j3", "x", status="CLOSED")
    env.board_responses[("greenhouse", "acme")] = [job1]

    summary = run_ingestion()

    assert env.conn.jobs[kept]["status"] == "ACTIVE"
    assert env.conn.jobs[gone]["status"] == "CLOSED"
    assert gone not in env.conn.embeddings             # trigger drops vector
    assert summary["totals"]["jobs_closed"] == 1       # j3 not re-counted
    # Single UPDATE carrying every seen id, hash-skipped ones included.
    close_events = [e for e in env.conn.events if e[0] == "close"]
    assert close_events == [("close", cid, ["j1"])]


# ---------------------------------------------------------------------------
# Adapter failure + auto-disable
# ---------------------------------------------------------------------------

def test_adapter_failure_records_run_and_increments_counter(env):
    cid = env.conn.add_company("Acme", "acme", consecutive_failures=0)
    env.board_responses[("greenhouse", "acme")] = env.AdapterError("HTTP 500")

    summary = run_ingestion()

    assert summary["totals"]["companies_failed"] == 1
    assert env.conn.ingest_runs[0]["error"] == "HTTP 500"
    company = env.conn.companies[cid]
    assert company["consecutive_failures"] == 1
    assert company["enabled"] is True                  # below threshold
    assert company["last_run_status"] == "error"
    report = summary["companies"][0]
    assert report["status"] == "error" and report["disabled"] is False


def test_third_consecutive_failure_auto_disables_company(env):
    cid = env.conn.add_company("Acme", "acme", consecutive_failures=2)
    env.board_responses[("greenhouse", "acme")] = env.AdapterError("HTTP 404 board gone")

    summary = run_ingestion()

    company = env.conn.companies[cid]
    assert company["consecutive_failures"] == 3
    assert company["enabled"] is False
    assert summary["companies"][0]["disabled"] is True
    assert env.conn.ingest_runs[0]["error"] == "HTTP 404 board gone"


def test_one_failing_board_does_not_stop_the_others(env):
    ok_id = env.conn.add_company("Alpha", "alpha")
    env.conn.add_company("Beta", "beta", platform="lever")
    env.board_responses[("greenhouse", "alpha")] = [raw_job(1)]
    env.board_responses[("lever", "beta")] = env.AdapterError("timeout")

    summary = run_ingestion()

    assert summary["totals"]["companies_ok"] == 1
    assert summary["totals"]["companies_failed"] == 1
    assert env.conn.companies[ok_id]["last_run_status"] == "ok"


# ---------------------------------------------------------------------------
# Batching + company filter
# ---------------------------------------------------------------------------

def test_embedding_calls_batched_at_128_documents(env):
    env.conn.add_company("Acme", "acme")
    env.board_responses[("greenhouse", "acme")] = [raw_job(i) for i in range(130)]

    run_ingestion()

    assert env.embed_calls == [(128, "document"), (2, "document")]
    assert len(env.conn.embeddings) == 130


def test_only_company_filter_limits_the_run(env):
    env.conn.add_company("Alpha", "alpha")
    env.conn.add_company("Beta", "beta", platform="lever")
    env.board_responses[("greenhouse", "alpha")] = [raw_job(1)]
    env.board_responses[("lever", "beta")] = [raw_job(2)]

    summary = run_ingestion(only_company="beta")

    assert env.fetch_calls == [("lever", "beta")]
    assert [c["slug"] for c in summary["companies"]] == ["beta"]


# ---------------------------------------------------------------------------
# Post-pass: residual classification, re-embeds, session sweep
# ---------------------------------------------------------------------------

def test_residual_classification_updates_rows_and_selectively_reembeds(env):
    # No enabled companies: exercise the post-pass in isolation.
    cid = env.conn.add_company("Off", "off", enabled=False)
    with_vec = env.conn.add_job(cid, "r1", "h1", title_normalized="quant lead",
                                description_original="alpha role",
                                with_embedding=True)
    no_vec = env.conn.add_job(cid, "r2", "h2", title_normalized="growth wizard",
                              description_original="beta role")
    unknown = env.conn.add_job(cid, "r3", "h3", title_normalized="mystery",
                               description_original="gamma role")
    # Not eligible for residual classification:
    env.conn.add_job(cid, "r4", "h4", function_family="sales")
    env.conn.add_job(cid, "r5", "h5", seniority_outcome="SENIOR_UNCLEAR")
    env.conn.add_job(cid, "r6", "h6", status="CLOSED")

    env.residual_result = {with_vec: "data", no_vec: "marketing", unknown: None}
    env.conn.expired_sessions = 4

    summary = run_ingestion()

    # Only ACTIVE + indexable + null-family jobs reached the classifier,
    # with stripped description snippets.
    (items,) = env.residual_items
    assert {i[0] for i in items} == {with_vec, no_vec, unknown}
    assert {i[0]: i[2] for i in items}[with_vec] == "STRIPPED::alpha role"

    assert env.conn.jobs[with_vec]["function_family"] == "data"
    assert env.conn.jobs[no_vec]["function_family"] == "marketing"
    assert env.conn.jobs[unknown]["function_family"] is None

    # Re-embed only the reclassified job that already held a vector.
    assert env.embed_calls == [(1, "document")]
    assert [e for e in env.conn.events if e[0] == "embed_upsert"] == [
        ("embed_upsert", with_vec, "voyage-3")]

    assert summary["residual_classified"] == 2
    assert summary["residual_reembedded"] == 1
    assert summary["model_reembedded"] == 0
    assert env.model_reembed_calls == 1                # §9 check always runs
    assert summary["sessions_expired"] == 4            # expired sweep ran


def test_post_pass_with_nothing_residual_still_sweeps_and_checks_model(env):
    summary = run_ingestion()

    assert env.residual_items == []                    # no batch call issued
    assert env.model_reembed_calls == 1
    assert summary["residual_classified"] == 0
    assert summary["sessions_expired"] == 0


# ---------------------------------------------------------------------------
# Summary formatting (shared by the CLI scripts)
# ---------------------------------------------------------------------------

def test_format_summary_renders_table_and_totals(env):
    env.conn.add_company("Acme", "acme")
    env.conn.add_company("Bad Co", "badco", consecutive_failures=2)
    env.board_responses[("greenhouse", "acme")] = [raw_job(1)]
    env.board_responses[("greenhouse", "badco")] = env.AdapterError("HTTP 404")

    text = run_mod.format_summary(run_ingestion())

    assert "acme" in text and "badco" in text
    assert "[AUTO-DISABLED]" in text
    assert "companies: 1 ok, 1 failed" in text
    assert "expired sessions removed: 0" in text
