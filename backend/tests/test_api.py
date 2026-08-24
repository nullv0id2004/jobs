"""Unit tests for the FastAPI surface (app/api/routes.py + app/main.py).

Everything beyond this module's own code is faked: sibling pipeline modules are
monkeypatched at their seams in app.api.routes, and the DB is a FakeConn that
answers by SQL substring. No network, no database, no LLM.
"""

from __future__ import annotations

import tempfile
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.api import routes
from app.main import app
from app.models import CandidateProfile, MatchResult

SID = str(uuid.uuid4())
J1 = str(uuid.uuid4())
J2 = str(uuid.uuid4())
J3 = str(uuid.uuid4())

DT = datetime(2026, 8, 20, 3, 0, tzinfo=UTC)


# --- fakes -------------------------------------------------------------------

class FakeCursor:
    def __init__(self, rows):
        self._rows = rows or []

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class FakeConn:
    """Records every statement; a responder maps (sql, params) -> rows."""

    def __init__(self, responder=None):
        self.executed: list[tuple[str, tuple | list | None]] = []
        self.responder = responder or (lambda sql, params: [])

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        return FakeCursor(self.responder(sql, params))


def use_conn(monkeypatch, conn):
    @contextmanager
    def fake_get_conn():
        yield conn

    monkeypatch.setattr(routes, "get_conn", fake_get_conn)


def forbid_conn(monkeypatch):
    @contextmanager
    def fail_get_conn():
        raise AssertionError("DB must not be touched on this path")
        yield  # pragma: no cover

    monkeypatch.setattr(routes, "get_conn", fail_get_conn)


class FakeExtractionError(Exception):
    """Duck-typed stand-in for app.resume.extract.ExtractionError (contract:
    carries .user_message). Tests may not import the real module."""

    def __init__(self, user_message):
        super().__init__(user_message)
        self.user_message = user_message


def _boom(*args, **kwargs):
    raise AssertionError("temp file created: raw resume bytes touched disk")


def forbid_disk(monkeypatch):
    monkeypatch.setattr(tempfile, "SpooledTemporaryFile", _boom)
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", _boom)
    monkeypatch.setattr(tempfile, "TemporaryFile", _boom)
    monkeypatch.setattr(tempfile, "mkstemp", _boom)
    monkeypatch.setattr(tempfile, "mkdtemp", _boom)


def job_row(jid, *, status="ACTIVE", title="staff engineer", company="Acme",
            city="Bengaluru", country="IN", verified=DT):
    return {
        "id": uuid.UUID(jid),
        "title_original": title,
        "location_city": city,
        "location_country": country,
        "is_remote": False,
        "remote_region": None,
        "seniority_outcome": "SENIOR_INFERRED_HIGH",
        "posted_at": DT,
        "posted_at_precision": "exact",
        "last_verified_at": verified,
        "apply_url": f"https://jobs.example.com/{jid}",
        "status": status,
        "company": company,
    }


def stored_result(jid, rank):
    # Full MatchResult dict as the refine step would store it.
    return MatchResult(
        job_id=jid, rank=rank, match_score=90 - rank, reasoning=f"stored reasoning {rank}",
        title="stale title", company="StaleCo", location="Nowhere",
        seniority_outcome="SENIOR_INFERRED_HIGH",
        apply_url=f"https://stale.example.com/{jid}",
    ).model_dump(mode="json")


def client():
    return TestClient(app)


# --- POST /api/match ---------------------------------------------------------

def test_match_happy_path_returns_profile_and_session_and_never_touches_disk(monkeypatch):
    forbid_disk(monkeypatch)
    # >1MB so Starlette's UploadFile would have spooled to disk; binary content
    # (CRLFs, high bytes) proves the in-memory multipart parse is byte-exact.
    data = b"%PDF-1.7\r\n" + bytes(range(256)) * 5000 + b"\r\nno trailing newline"
    assert len(data) > 1024 * 1024

    seen = {}

    def fake_extract(filename, blob):
        seen["filename"] = filename
        seen["data"] = blob
        return "senior engineer resume text, long enough to parse"

    profile = CandidateProfile(
        years_experience=9, seniority_band="senior_ic",
        function_family="engineering", country="IN", skills=["python"],
    )

    def fake_deidentify(d):
        d = dict(d)
        d["_deidentified"] = True
        return d

    def responder(sql, params):
        if "insert into match_sessions" in sql:
            return [{"id": uuid.UUID(SID)}]
        return []

    conn = FakeConn(responder)
    monkeypatch.setattr(routes, "extract_text", fake_extract)
    monkeypatch.setattr(routes, "parse_resume", lambda text: profile)
    monkeypatch.setattr(routes, "deidentify", fake_deidentify)
    use_conn(monkeypatch, conn)

    resp = client().post("/api/match", files={"file": ("cv.pdf", data, "application/pdf")})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["session_id"] == SID
    assert body["profile"]["function_family"] == "engineering"
    assert body["profile"]["_deidentified"] is True
    # extraction received the exact uploaded bytes
    assert seen["filename"] == "cv.pdf"
    assert seen["data"] == data

    # expired-session sweep piggybacked on creation
    assert any("delete from match_sessions" in sql and "expires_at < now()" in sql
               for sql, _ in conn.executed)

    # session row stores the {"profile","results","meta"} envelope, empty results
    _insert_sql, insert_params = next(
        (sql, params) for sql, params in conn.executed if "insert into match_sessions" in sql
    )
    envelope = insert_params[0].obj  # psycopg Json wrapper
    assert set(envelope) == {"profile", "results", "meta"}
    assert envelope["results"] == []
    assert envelope["profile"]["_deidentified"] is True
    assert insert_params[1] == []  # empty result_job_ids = parsed, not matched

    # raw file bytes never reach the database
    for _sql, params in conn.executed:
        for p in params or ():
            assert not isinstance(p, (bytes, bytearray))


def test_match_scanned_file_returns_422_with_guidance(monkeypatch):
    guidance = ("This file looks like a scanned image. Please upload a "
                "text-based PDF or DOCX.")

    def fake_extract(filename, blob):
        raise FakeExtractionError(guidance)

    monkeypatch.setattr(routes, "extract_text", fake_extract)
    monkeypatch.setattr(routes, "parse_resume",
                        lambda text: pytest.fail("parse must not run after extraction failure"))
    forbid_conn(monkeypatch)  # no session is created for a failed extraction

    resp = client().post("/api/match", files={"file": ("scan.pdf", b"\x00\x01scan", "application/pdf")})

    assert resp.status_code == 422
    body = resp.json()
    assert body["error"]["code"] == "extraction_failed"
    assert body["error"]["message"] == guidance


def test_match_without_file_field_is_422_envelope(monkeypatch):
    forbid_conn(monkeypatch)
    resp = client().post("/api/match", data={"note": "no file here"})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_request"


# --- POST /api/match/{id}/refine --------------------------------------------

def test_refine_unknown_session_404(monkeypatch):
    conn = FakeConn(lambda sql, params: [])  # session select finds nothing
    use_conn(monkeypatch, conn)
    monkeypatch.setattr(routes, "run_match",
                        lambda profile: pytest.fail("run_match must not run for unknown session"))

    resp = client().post(f"/api/match/{SID}/refine", json={"country": "IN"})

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "session_not_found"


def test_refine_malformed_session_id_is_404_not_500(monkeypatch):
    forbid_conn(monkeypatch)
    resp = client().post("/api/match/not-a-uuid/refine", json={"country": "IN"})
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "session_not_found"


def test_refine_invalid_profile_422(monkeypatch):
    forbid_conn(monkeypatch)
    resp = client().post(f"/api/match/{SID}/refine",
                         json={"seniority_band": "galactic_overlord"})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_profile"


def test_refine_runs_match_and_updates_session_row(monkeypatch):
    results = [
        MatchResult(job_id=J1, rank=1, match_score=88, reasoning="your X maps to their Y",
                    title="staff engineer", company="Acme",
                    seniority_outcome="SENIOR_INFERRED_HIGH", apply_url="https://a/1"),
        MatchResult(job_id=J2, rank=2, match_score=80, reasoning="your P maps to their Q",
                    title="principal engineer", company="Beta",
                    seniority_outcome="SENIOR_EXPLICIT", apply_url="https://a/2"),
    ]
    monkeypatch.setattr(routes, "run_match", lambda profile: (results, {"retrieve_ms": 40}))

    def responder(sql, params):
        if "from match_sessions where id" in sql:
            return [{"id": uuid.UUID(SID), "profile_json": {}, "result_job_ids": [],
                     "latency_ms": None}]
        return []

    conn = FakeConn(responder)
    use_conn(monkeypatch, conn)

    resp = client().post(f"/api/match/{SID}/refine",
                         json={"country": "IN", "function_family": "engineering"})

    assert resp.status_code == 200
    assert resp.json() == {"session_id": SID}

    _update_sql, update_params = next(
        (sql, params) for sql, params in conn.executed if "update match_sessions" in sql
    )
    envelope = update_params[0].obj
    assert [r["job_id"] for r in envelope["results"]] == [J1, J2]
    assert envelope["results"][0]["reasoning"] == "your X maps to their Y"
    assert envelope["profile"]["country"] == "IN"
    assert envelope["meta"]["counts"]["returned"] == 2
    assert envelope["meta"]["thin_corpus"] is True  # 2 < min_display(20)
    assert update_params[1] == [J1, J2]  # result_job_ids column mirrors the results


# --- GET /api/match/{id}/results ---------------------------------------------

def test_results_unknown_or_expired_session_404(monkeypatch):
    conn = FakeConn(lambda sql, params: [])
    use_conn(monkeypatch, conn)
    resp = client().get(f"/api/match/{SID}/results")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "session_not_found"


def test_results_hydrates_stored_results_from_jobs_table(monkeypatch):
    envelope = {
        "profile": {"country": "IN"},
        "results": [stored_result(J1, 1), stored_result(J2, 2)],
        "meta": {"counts": {"returned": 2}, "latency_ms": 3100, "thin_corpus": True},
    }

    def responder(sql, params):
        if "from match_sessions where id" in sql:
            return [{"id": uuid.UUID(SID), "profile_json": envelope,
                     "result_job_ids": [J1, J2], "latency_ms": 3100}]
        if "from jobs j join companies" in sql:
            return [job_row(J1, title="fresh title", company="FreshCo"),
                    job_row(J2)]
        return []

    use_conn(monkeypatch, FakeConn(responder))

    resp = client().get(f"/api/match/{SID}/results")

    assert resp.status_code == 200
    body = resp.json()
    assert body["meta"] == {"counts": {"returned": 2}, "latency_ms": 3100, "thin_corpus": True}
    assert [r["rank"] for r in body["results"]] == [1, 2]
    first = body["results"][0]
    # reasoning/rank/score come from the stored JSON — never recomputed
    assert first["reasoning"] == "stored reasoning 1"
    assert first["match_score"] == 89
    # display fields hydrated from the jobs table, not the stale stored copy
    assert first["title"] == "fresh title"
    assert first["company"] == "FreshCo"
    assert first["apply_url"] == f"https://jobs.example.com/{J1}"
    assert first["last_verified_at"] is not None
    assert "first_seen_at" not in first  # §12.4: never exposed


# --- POST /api/jobs/{id}/apply -----------------------------------------------

def test_apply_alive_returns_redirect_url(monkeypatch):
    def responder(sql, params):
        if "select id, apply_url, status from jobs" in sql:
            return [{"id": uuid.UUID(J1), "apply_url": "https://jobs.example.com/live",
                     "status": "ACTIVE"}]
        return []

    use_conn(monkeypatch, FakeConn(responder))
    monkeypatch.setattr(routes, "verify_single", lambda conn, job_id: True)

    resp = client().post(f"/api/jobs/{J1}/apply")
    assert resp.status_code == 200
    assert resp.json() == {"redirect_url": "https://jobs.example.com/live"}


def test_apply_closed_job_409_with_next_best(monkeypatch):
    envelope = {
        "profile": {},
        "results": [stored_result(J1, 1), stored_result(J2, 2), stored_result(J3, 3)],
        "meta": {},
    }

    def responder(sql, params):
        if "select id, apply_url, status from jobs" in sql:
            return [{"id": uuid.UUID(J1), "apply_url": "https://x", "status": "ACTIVE"}]
        if "any(result_job_ids)" in sql:
            return [{"profile_json": envelope}]
        if "from jobs j join companies" in sql:
            # J2 has since closed too; J3 is the next unclosed result
            return [job_row(J2, status="CLOSED"),
                    job_row(J3, title="lead engineer", company="NextCo")]
        return []

    conn = FakeConn(responder)
    use_conn(monkeypatch, conn)
    calls = {}

    def fake_verify(c, job_id):
        calls["job_id"] = job_id
        return False

    monkeypatch.setattr(routes, "verify_single", fake_verify)

    resp = client().post(f"/api/jobs/{J1}/apply")

    assert resp.status_code == 409
    assert calls["job_id"] == J1
    body = resp.json()
    assert body["error"]["code"] == "job_closed"
    nb = body["next_best"]
    assert nb["job_id"] == J3
    assert nb["rank"] == 3
    assert nb["title"] == "lead engineer"
    assert nb["company"] == "NextCo"
    assert nb["reasoning"] == "stored reasoning 3"  # stored, not recomputed


def test_apply_closed_with_no_session_yields_null_next_best(monkeypatch):
    def responder(sql, params):
        if "select id, apply_url, status from jobs" in sql:
            return [{"id": uuid.UUID(J1), "apply_url": "https://x", "status": "ACTIVE"}]
        return []

    use_conn(monkeypatch, FakeConn(responder))
    monkeypatch.setattr(routes, "verify_single", lambda conn, job_id: False)

    resp = client().post(f"/api/jobs/{J1}/apply")
    assert resp.status_code == 409
    assert resp.json()["next_best"] is None


def test_apply_unknown_job_404(monkeypatch):
    use_conn(monkeypatch, FakeConn(lambda sql, params: []))
    monkeypatch.setattr(routes, "verify_single",
                        lambda conn, job_id: pytest.fail("must not verify unknown job"))
    resp = client().post(f"/api/jobs/{uuid.uuid4()}/apply")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "job_not_found"


# --- GET /api/health ----------------------------------------------------------

def test_health_shape(monkeypatch):
    def responder(sql, params):
        if "seniority_outcome = any" in sql:
            return [{"n": 812}]
        if "select count(*) as n from jobs" in sql:
            return [{"n": 1030}]
        if "from ingest_runs" in sql:
            return [{"started_at": DT, "finished_at": DT, "error": None}]
        if "from companies" in sql:
            return [
                {"name": "Acme", "ats_platform": "greenhouse", "enabled": True,
                 "consecutive_failures": 0, "last_run_at": DT, "last_run_status": "ok"},
                {"name": "BrokenCo", "ats_platform": "lever", "enabled": False,
                 "consecutive_failures": 3, "last_run_at": DT, "last_run_status": "error"},
            ]
        return []

    use_conn(monkeypatch, FakeConn(responder))
    monkeypatch.setattr(routes, "embedding_model", lambda: "voyage-test")

    resp = client().get("/api/health")

    assert resp.status_code == 200
    body = resp.json()
    assert body["corpus"] == {"active_senior": 812, "total_active": 1030}
    assert body["last_ingest_run"]["status"] == "ok"
    assert body["last_ingest_run"]["time"] is not None
    assert body["embedding_model"] == "voyage-test"
    assert body["auto_disabled"] == ["BrokenCo"]
    assert len(body["companies"]) == 2
    for c in body["companies"]:
        assert set(c) == {"name", "platform", "enabled", "consecutive_failures",
                         "last_run_at", "last_run_status"}
    assert body["companies"][1]["platform"] == "lever"


# --- error envelope everywhere -------------------------------------------------

def test_unknown_route_gets_json_error_envelope():
    resp = client().get("/api/definitely-not-a-route")
    assert resp.status_code == 404
    body = resp.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message"}
