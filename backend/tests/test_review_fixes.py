"""Regression tests for the adversarial-review fixes:

1. Retrieval pins vectors to the configured embedding model (§9 / §16.19) and
   raises loudly on a stale corpus instead of silently returning nothing.
2. Rerank degrades to similarity order when the LLM yields no parsed output
   (refusal / truncation) instead of crashing the match with an AttributeError.
3. The refine endpoint de-identifies the client-supplied profile before it is
   matched or stored (§18.2 applies to every write path, not just upload).
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from app.api import routes
from app.core.config import embedding_model
from app.main import app
from app.matching import rerank as rerank_mod
from app.matching import retrieval
from app.matching.retrieval import StaleEmbeddingsError
from app.models import CandidateProfile, JobCard


class FakeCursor:
    def __init__(self, rows):
        self._rows = rows or []

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class FakeConn:
    def __init__(self, responder=None):
        self.executed = []
        self.responder = responder or (lambda sql, params: [])

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        return FakeCursor(self.responder(sql, params))


@pytest.fixture
def stub_embedding(monkeypatch):
    monkeypatch.setattr(retrieval, "_compose_profile_document", lambda profile: "doc")
    monkeypatch.setattr(retrieval, "_embed_query", lambda document: [0.1, 0.2])


def make_card(job_id, similarity):
    return JobCard(
        job_id=job_id,
        title="t",
        company="c",
        seniority_outcome="SENIOR_EXPLICIT",
        description_snippet="d",
        similarity=similarity,
    )


class TestRetrievalModelPinning:
    def test_sql_and_params_pin_the_configured_model(self, stub_embedding):
        conn = FakeConn(lambda sql, params: [])
        retrieval.retrieve(conn, CandidateProfile(country="IN"))
        sql, params = conn.executed[0]
        assert "e.model = %(model)s" in sql
        assert params["model"] == embedding_model()

    def test_stale_corpus_raises_instead_of_empty(self, stub_embedding):
        def responder(sql, params):
            if "count(*)" in sql:
                return [{"total": 42, "current": 0}]
            return []  # retrieval query: nothing under the configured model

        conn = FakeConn(responder)
        with pytest.raises(StaleEmbeddingsError):
            retrieval.retrieve(conn, CandidateProfile(country="IN"))

    def test_genuinely_empty_corpus_returns_empty_not_error(self, stub_embedding):
        def responder(sql, params):
            if "count(*)" in sql:
                return [{"total": 0, "current": 0}]
            return []

        conn = FakeConn(responder)
        assert retrieval.retrieve(conn, CandidateProfile(country="IN")) == []


class TestRerankFallback:
    def test_none_output_falls_back_to_similarity_order(self, monkeypatch):
        monkeypatch.setattr(rerank_mod, "_call_model", lambda system, user: None)
        cards = [make_card("a", 0.61), make_card("b", 0.83), make_card("c", 0.72)]
        ranked = rerank_mod.rerank(CandidateProfile(), cards)
        assert [r.job_id for r in ranked] == ["b", "c", "a"]
        assert [r.rank for r in ranked] == [1, 2, 3]
        assert [r.match_score for r in ranked] == [83, 72, 61]
        # Empty, never generic: §11.3 says generic reasoning is worse than none.
        assert all(r.reasoning == "" for r in ranked)


class TestRefineDeidentifies:
    def test_client_profile_is_scrubbed_before_match_and_store(self, monkeypatch):
        sid = str(uuid.uuid4())
        session_row = {
            "id": sid,
            "profile_json": {"profile": {}, "results": [], "meta": {}},
            "latency_ms": None,
        }
        conn = FakeConn(lambda sql, params: [session_row] if "select" in sql else [])

        @contextmanager
        def fake_get_conn():
            yield conn

        monkeypatch.setattr(routes, "get_conn", fake_get_conn)

        seen = {}

        def fake_run_match(profile):
            seen["profile"] = profile
            return [], {"thin": True}

        monkeypatch.setattr(routes, "run_match", fake_run_match)

        client = TestClient(app)
        resp = client.post(
            f"/api/match/{sid}/refine",
            json={
                "skills": ["python", "reach me at jane@example.com"],
                "current_title": "call +1 415 555 0100 anytime",
                "country": "US",
            },
        )
        assert resp.status_code == 200
        matched = seen["profile"]
        flat = matched.model_dump_json()
        assert "jane@example.com" not in flat
        assert "415 555 0100" not in flat
        # and the stored envelope is scrubbed too
        _update_sql, update_params = next(
            (sql, params) for sql, params in conn.executed if "update match_sessions" in sql
        )
        assert "jane@example.com" not in str(update_params[0].obj)

    def test_stale_embeddings_maps_to_503(self, monkeypatch):
        sid = str(uuid.uuid4())
        session_row = {"id": sid, "profile_json": {}, "latency_ms": None}
        conn = FakeConn(lambda sql, params: [session_row] if "select" in sql else [])

        @contextmanager
        def fake_get_conn():
            yield conn

        monkeypatch.setattr(routes, "get_conn", fake_get_conn)

        def fake_run_match(profile):
            raise StaleEmbeddingsError(StaleEmbeddingsError.user_message)

        monkeypatch.setattr(routes, "run_match", fake_run_match)

        client = TestClient(app)
        resp = client.post(f"/api/match/{sid}/refine", json={"country": "US"})
        assert resp.status_code == 503
        assert resp.json()["error"]["code"] == "corpus_stale"
