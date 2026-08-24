"""Unit tests for the matching module group (filters, retrieval, rerank,
liveness, pipeline). DB, embeddings, anthropic, and adapters are all mocked —
no network, no database, no API keys."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.matching import filters, liveness, pipeline, rerank, retrieval
from app.matching.liveness import BoardCache
from app.models import CandidateProfile, JobCard, RankedJob, RerankOutput

# --------------------------------------------------------------------------
# fakes


class FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class FakeConn:
    """Records executed SQL; routes SELECTs through an optional router."""

    def __init__(self, router=None):
        self.executed = []  # list of (sql, params)
        self._router = router

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        rows = self._router(sql, params) if self._router else []
        return FakeCursor(rows or [])

    def sql_containing(self, fragment):
        return [(sql, params) for sql, params in self.executed if fragment in sql]


def make_profile(**overrides):
    base = {
        "years_experience": 12,
        "seniority_band": "director",
        "function_family": "engineering",
        "skills": ["python", "distributed systems"],
        "country": "IN",
        "open_to_remote": True,
    }
    base.update(overrides)
    return CandidateProfile(**base)


def make_card(job_id, **overrides):
    base = {
        "job_id": job_id,
        "title": "Senior Engineer",
        "company": "Acme",
        "location": "Bengaluru, IN",
        "is_remote": False,
        "remote_region": None,
        "seniority_outcome": "SENIOR_EXPLICIT",
        "function_family": "engineering",
        "description_snippet": "Builds things.",
        "similarity": 0.8,
    }
    base.update(overrides)
    return JobCard(**base)


def retrieval_row(job_id, distance, **overrides):
    base = {
        "job_id": job_id,
        "title_original": "Senior Engineer",
        "company": "Acme",
        "location_city": "Bengaluru",
        "location_country": "IN",
        "is_remote": False,
        "remote_region": None,
        "seniority_outcome": "SENIOR_EXPLICIT",
        "function_family": "engineering",
        "description_original": "Own the platform. " * 40,
        "distance": distance,
    }
    base.update(overrides)
    return base


# --------------------------------------------------------------------------
# filters


class TestHardFilterSql:
    def test_contains_status_and_the_three_senior_outcomes(self):
        sql = filters.hard_filter_sql()
        assert "status = 'ACTIVE'" in sql
        for outcome in ("SENIOR_EXPLICIT", "SENIOR_INFERRED_HIGH", "SENIOR_INFERRED_MEDIUM"):
            assert f"'{outcome}'" in sql
        assert "SENIOR_UNCLEAR" not in sql
        assert "REJECTED_NOT_SENIOR" not in sql

    def test_contains_region_scoped_remote_clause_with_null_passing(self):
        sql = filters.hard_filter_sql()
        assert "location_country = :country" in sql
        assert "remote_region is null or remote_region in (:region, 'GLOBAL')" in sql
        assert "is_remote" in sql

    def test_function_family_appears_in_no_filter(self):
        assert "function_family" not in filters.hard_filter_sql()


class TestRegionForCountry:
    @pytest.mark.parametrize(
        "country,region",
        [
            ("IN", "IN"),
            ("US", "US"),
            ("GB", "EMEA"),
            ("DE", "EMEA"),
            ("FR", "EMEA"),
            ("NL", "EMEA"),
            ("PL", "EMEA"),
            ("UA", "EMEA"),
            ("SG", "APAC"),
            ("JP", "APAC"),
            ("AU", "APAC"),
            ("BR", None),
            (None, None),
            ("", None),
        ],
    )
    def test_mapping(self, country, region):
        assert retrieval.region_for_country(country) == region

    def test_case_insensitive(self):
        assert retrieval.region_for_country("in") == "IN"


# --------------------------------------------------------------------------
# retrieval


@pytest.fixture
def stub_embedding(monkeypatch):
    monkeypatch.setattr(retrieval, "_compose_profile_document", lambda profile: "doc")
    monkeypatch.setattr(retrieval, "_embed_query", lambda document: [0.1, 0.2, 0.3])


class TestRetrieve:
    def test_similarity_floor_drops_rows(self, stub_embedding):
        # Config-relative: one row just above the configured floor, one just
        # below — the floor value itself is a tuning knob (§11.2).
        from app.core.config import matching_config

        floor = float(matching_config()["retrieval"]["similarity_floor"])
        rows = [
            retrieval_row("a", 1.0 - (floor + 0.05)),  # sim = floor + 0.05 → kept
            retrieval_row("b", 1.0 - (floor - 0.05)),  # sim = floor - 0.05 → dropped
        ]
        conn = FakeConn(lambda sql, params: rows if "job_embeddings" in sql else [])
        cards = retrieval.retrieve(conn, make_profile())
        assert [c.job_id for c in cards] == ["a"]
        assert cards[0].similarity == pytest.approx(floor + 0.05 + 0.05)  # + family boost

    def test_boost_reorders_equal_similarity_pairs(self, stub_embedding):
        # Same distance; only "b" matches the profile's function family.
        rows = [
            retrieval_row("a", 0.30, function_family="sales"),
            retrieval_row("b", 0.30, function_family="engineering"),
        ]
        conn = FakeConn(lambda sql, params: rows if "job_embeddings" in sql else [])
        cards = retrieval.retrieve(conn, make_profile(function_family="engineering"))
        assert [c.job_id for c in cards] == ["b", "a"]
        assert cards[0].similarity > cards[1].similarity

    def test_no_boost_when_profile_family_none(self, stub_embedding):
        rows = [retrieval_row("a", 0.30, function_family="engineering")]
        conn = FakeConn(lambda sql, params: rows if "job_embeddings" in sql else [])
        cards = retrieval.retrieve(conn, make_profile(function_family=None))
        assert cards[0].similarity == pytest.approx(0.70)

    def test_query_carries_country_region_and_top_k(self, stub_embedding):
        conn = FakeConn()
        retrieval.retrieve(conn, make_profile(country="DE"))
        sql, params = conn.executed[0]
        assert params["country"] == "DE"
        assert params["region"] == "EMEA"
        assert params["top_k"] == 50
        assert "limit %(top_k)s" in sql
        assert "join companies" in sql and "join job_embeddings" in sql
        assert "function_family" not in sql.split("from jobs")[1].split("order by")[0].split("where")[1]

    def test_snippet_cut_at_word_boundary(self):
        text = "alpha beta gamma delta " * 40
        snippet = retrieval._snippet(text, 300)
        assert len(snippet) <= 301  # limit + ellipsis
        assert snippet.endswith("…")
        # never cut mid-word: the part before the ellipsis is a whole word
        assert snippet[:-1].split()[-1] in {"alpha", "beta", "gamma", "delta"}

    def test_snippet_strips_html(self):
        assert retrieval._snippet("<p>Hello&nbsp;<b>world</b></p>", 300) == "Hello world"


# --------------------------------------------------------------------------
# rerank


class TestRerank:
    def test_filters_hallucinated_ids_and_clamps_scores(self, monkeypatch):
        cards = [make_card("a"), make_card("b"), make_card("c")]
        model_output = RerankOutput(
            ranked=[
                RankedJob(job_id="a", rank=1, match_score=150, reasoning="over"),
                RankedJob(job_id="ghost", rank=2, match_score=90, reasoning="fake id"),
                RankedJob(job_id="b", rank=3, match_score=-5, reasoning="under"),
                RankedJob(job_id="a", rank=4, match_score=80, reasoning="duplicate"),
            ]
        )
        monkeypatch.setattr(rerank, "_call_model", lambda system, user: model_output)
        ranked = rerank.rerank(make_profile(), cards)
        assert [r.job_id for r in ranked] == ["a", "b"]
        assert [r.match_score for r in ranked] == [100, 0]
        assert [r.rank for r in ranked] == [1, 2]  # contiguous after filtering

    def test_empty_cards_short_circuits_without_model_call(self, monkeypatch):
        def boom(system, user):
            raise AssertionError("model must not be called with no cards")

        monkeypatch.setattr(rerank, "_call_model", boom)
        assert rerank.rerank(make_profile(), []) == []

    def test_prompt_frames_jobs_as_untrusted_and_forbids_padding(self, monkeypatch):
        captured = {}

        def capture(system, user):
            captured["system"] = system
            captured["user"] = user
            return RerankOutput(ranked=[])

        monkeypatch.setattr(rerank, "_call_model", capture)
        rerank.rerank(make_profile(), [make_card("a")])
        system = captured["system"].lower()
        assert "untrusted" in system
        assert "never pad" in system
        assert "at most 35" in system  # rerank.return_count from matching.yaml
        assert "one concrete fact" in system
        # compact cards, not full postings, reach the model
        assert '"description_snippet"' in captured["user"]

    def test_truncates_to_return_count(self, monkeypatch):
        cards = [make_card(f"j{i}") for i in range(40)]
        model_output = RerankOutput(
            ranked=[
                RankedJob(job_id=f"j{i}", rank=i + 1, match_score=90, reasoning="r")
                for i in range(40)
            ]
        )
        monkeypatch.setattr(rerank, "_call_model", lambda system, user: model_output)
        assert len(rerank.rerank(make_profile(), cards)) == 35


# --------------------------------------------------------------------------
# liveness


def liveness_row(job_id, source_job_id, platform="greenhouse", token="acme"):
    return {
        "id": job_id,
        "source_job_id": source_job_id,
        "apply_url": f"https://boards.example.com/{token}/{source_job_id}",
        "ats_platform": platform,
        "ats_token": token,
    }


class CountingAdapter:
    def __init__(self, ids_by_token, fail=False):
        self.ids_by_token = ids_by_token
        self.fail = fail
        self.calls = 0

    def fetch_all(self, token):
        self.calls += 1
        if self.fail:
            raise RuntimeError("board down")
        return [SimpleNamespace(source_job_id=i) for i in self.ids_by_token[token]]


class TestBoardCache:
    def test_ttl_respected_with_frozen_clock(self):
        clock = {"t": 0.0}
        cache = BoardCache(ttl_seconds=100, now_fn=lambda: clock["t"])
        cache.put("greenhouse", "acme", {"1", "2"})
        assert cache.get("greenhouse", "acme") == {"1", "2"}
        clock["t"] = 99.9
        assert cache.get("greenhouse", "acme") == {"1", "2"}
        clock["t"] = 100.0  # exactly ttl → expired
        assert cache.get("greenhouse", "acme") is None

    def test_miss_on_unknown_board(self):
        cache = BoardCache(ttl_seconds=100, now_fn=lambda: 0.0)
        assert cache.get("lever", "nobody") is None

    def test_default_ttl_comes_from_config(self):
        assert BoardCache(now_fn=lambda: 0.0).ttl_seconds == 10800


class TestVerifyJobs:
    def test_dead_marked_closed_and_alive_verified(self, monkeypatch):
        adapter = CountingAdapter({"acme": {"sj1"}})
        monkeypatch.setattr(liveness, "_get_adapter", lambda platform: adapter)
        rows = [liveness_row("id1", "sj1"), liveness_row("id2", "sj2")]
        conn = FakeConn(lambda sql, params: rows if "select" in sql else [])
        cache = BoardCache(ttl_seconds=100, now_fn=lambda: 0.0)

        result = liveness.verify_jobs(conn, ["id1", "id2"], cache=cache)

        assert result == {"id1": True, "id2": False}
        closed = conn.sql_containing("status = 'CLOSED'")
        assert len(closed) == 1 and closed[0][1]["ids"] == ["id2"]
        verified = conn.sql_containing("last_verified_at = now()")
        assert len(verified) == 1 and verified[0][1]["ids"] == ["id1"]

    def test_one_board_fetch_per_company_and_cache_reused(self, monkeypatch):
        adapter = CountingAdapter({"acme": {"sj1", "sj2"}})
        monkeypatch.setattr(liveness, "_get_adapter", lambda platform: adapter)
        rows = [liveness_row("id1", "sj1"), liveness_row("id2", "sj2")]
        conn = FakeConn(lambda sql, params: rows if "select" in sql else [])
        cache = BoardCache(ttl_seconds=100, now_fn=lambda: 0.0)

        liveness.verify_jobs(conn, ["id1", "id2"], cache=cache)
        liveness.verify_jobs(conn, ["id1", "id2"], cache=cache)

        assert adapter.calls == 1  # second run served from cache

    def test_fetch_failure_does_not_close_jobs(self, monkeypatch):
        adapter = CountingAdapter({}, fail=True)
        monkeypatch.setattr(liveness, "_get_adapter", lambda platform: adapter)
        rows = [liveness_row("id1", "sj1"), liveness_row("id2", "sj2")]
        conn = FakeConn(lambda sql, params: rows if "select" in sql else [])
        cache = BoardCache(ttl_seconds=100, now_fn=lambda: 0.0)

        result = liveness.verify_jobs(conn, ["id1", "id2"], cache=cache)

        # unverifiable-but-alive: nothing closed, nothing stamped verified
        assert result == {"id1": True, "id2": True}
        assert conn.sql_containing("status = 'CLOSED'") == []
        assert conn.sql_containing("last_verified_at") == []

    def test_empty_input(self):
        assert liveness.verify_jobs(FakeConn(), []) == {}


class TestVerifySingle:
    def test_alive_on_board(self, monkeypatch):
        adapter = CountingAdapter({"acme": {"sj1"}})
        monkeypatch.setattr(liveness, "_get_adapter", lambda platform: adapter)
        conn = FakeConn(lambda sql, params: [liveness_row("id1", "sj1")] if "select" in sql else [])
        cache = BoardCache(ttl_seconds=100, now_fn=lambda: 0.0)
        assert liveness.verify_single(conn, "id1", cache=cache) is True
        assert len(conn.sql_containing("last_verified_at = now()")) == 1

    def test_absent_from_board_marks_closed(self, monkeypatch):
        adapter = CountingAdapter({"acme": {"other"}})
        monkeypatch.setattr(liveness, "_get_adapter", lambda platform: adapter)
        conn = FakeConn(lambda sql, params: [liveness_row("id1", "sj1")] if "select" in sql else [])
        cache = BoardCache(ttl_seconds=100, now_fn=lambda: 0.0)
        assert liveness.verify_single(conn, "id1", cache=cache) is False
        assert len(conn.sql_containing("status = 'CLOSED'")) == 1

    def test_fallback_closure_phrase_in_body(self, monkeypatch):
        adapter = CountingAdapter({}, fail=True)
        monkeypatch.setattr(liveness, "_get_adapter", lambda platform: adapter)
        monkeypatch.setattr(
            liveness.httpx,
            "get",
            lambda url, **kw: SimpleNamespace(
                status_code=200, text="Sorry, this position has been filled."
            ),
        )
        conn = FakeConn(lambda sql, params: [liveness_row("id1", "sj1")] if "select" in sql else [])
        cache = BoardCache(ttl_seconds=100, now_fn=lambda: 0.0)
        assert liveness.verify_single(conn, "id1", cache=cache) is False
        assert len(conn.sql_containing("status = 'CLOSED'")) == 1

    def test_fallback_status_code_alone_is_never_evidence(self, monkeypatch):
        adapter = CountingAdapter({}, fail=True)
        monkeypatch.setattr(liveness, "_get_adapter", lambda platform: adapter)
        monkeypatch.setattr(
            liveness.httpx,
            "get",
            lambda url, **kw: SimpleNamespace(status_code=404, text="not found page"),
        )
        conn = FakeConn(lambda sql, params: [liveness_row("id1", "sj1")] if "select" in sql else [])
        cache = BoardCache(ttl_seconds=100, now_fn=lambda: 0.0)
        # 404 body has no closure phrase → alive, nothing closed
        assert liveness.verify_single(conn, "id1", cache=cache) is True
        assert conn.sql_containing("status = 'CLOSED'") == []

    def test_fallback_page_fetch_failure_treated_as_alive(self, monkeypatch):
        adapter = CountingAdapter({}, fail=True)
        monkeypatch.setattr(liveness, "_get_adapter", lambda platform: adapter)

        def network_down(url, **kw):
            raise OSError("network down")

        monkeypatch.setattr(liveness.httpx, "get", network_down)
        conn = FakeConn(lambda sql, params: [liveness_row("id1", "sj1")] if "select" in sql else [])
        cache = BoardCache(ttl_seconds=100, now_fn=lambda: 0.0)
        # board down AND apply page unreachable → unverifiable is not closed
        assert liveness.verify_single(conn, "id1", cache=cache) is True
        assert conn.sql_containing("status = 'CLOSED'") == []

    def test_unknown_job_id(self):
        assert liveness.verify_single(FakeConn(), "missing") is False


# --------------------------------------------------------------------------
# pipeline


def details_row(job_id, *, is_remote=False, remote_region=None, **overrides):
    base = {
        "job_id": job_id,
        "title_original": "Senior Engineer",
        "company": "Acme",
        "location_city": "Bengaluru",
        "location_country": "IN",
        "is_remote": is_remote,
        "remote_region": remote_region,
        "seniority_outcome": "SENIOR_EXPLICIT",
        "posted_at": datetime(2026, 8, 1, tzinfo=UTC),
        "posted_at_precision": "exact",
        "last_verified_at": datetime(2026, 8, 24, tzinfo=UTC),
        "apply_url": f"https://boards.example.com/acme/{job_id}",
    }
    base.update(overrides)
    return base


@pytest.fixture
def pipeline_conn(monkeypatch):
    """Wire pipeline.get_conn to a FakeConn serving the details query."""
    detail_rows = {}
    conn = FakeConn(
        lambda sql, params: (
            [detail_rows[i] for i in params["ids"] if i in detail_rows]
            if "posted_at_precision" in sql
            else []
        )
    )

    @contextmanager
    def fake_get_conn():
        yield conn

    monkeypatch.setattr(pipeline, "get_conn", fake_get_conn)
    return conn, detail_rows


class TestRunMatch:
    def test_empty_retrieval_returns_thin_and_writes_no_session(self, pipeline_conn, monkeypatch):
        conn, _ = pipeline_conn
        monkeypatch.setattr(pipeline, "retrieve", lambda c, p: [])
        results, timings = pipeline.run_match(make_profile())
        assert results == []
        assert timings["thin"] is True
        assert timings["rerank_ms"] == 0 and timings["verify_ms"] == 0
        assert set(timings) == {"retrieval_ms", "rerank_ms", "verify_ms", "total_ms", "thin"}
        # Session persistence belongs to routes.refine_match — a pipeline-owned
        # insert would shadow the envelope row and break next-best (§12.3).
        assert conn.sql_containing("insert into match_sessions") == []

    def test_dead_job_dropped_and_next_promoted(self, pipeline_conn, monkeypatch):
        conn, detail_rows = pipeline_conn
        for jid in ("a", "b", "c"):
            detail_rows[jid] = details_row(jid)
        monkeypatch.setattr(
            pipeline, "retrieve", lambda c, p: [make_card(j) for j in ("a", "b", "c")]
        )
        monkeypatch.setattr(
            pipeline,
            "rerank",
            lambda p, cards: [
                RankedJob(job_id="a", rank=1, match_score=95, reasoning="r"),
                RankedJob(job_id="b", rank=2, match_score=90, reasoning="r"),
                RankedJob(job_id="c", rank=3, match_score=85, reasoning="r"),
            ],
        )
        # b is dead: dropped, c promoted to rank 2
        monkeypatch.setattr(
            pipeline, "verify_jobs", lambda c, ids: {"a": True, "b": False, "c": True}
        )

        results, timings = pipeline.run_match(make_profile())

        assert [r.job_id for r in results] == ["a", "c"]
        assert [r.rank for r in results] == [1, 2]
        assert [r.match_score for r in results] == [95, 85]
        assert timings["thin"] is True  # 2 < min_display (20)
        assert conn.sql_containing("insert into match_sessions") == []

    def test_display_max_caps_results(self, pipeline_conn, monkeypatch):
        _, detail_rows = pipeline_conn
        ids = [f"j{i}" for i in range(35)]
        for jid in ids:
            detail_rows[jid] = details_row(jid)
        monkeypatch.setattr(pipeline, "retrieve", lambda c, p: [make_card(j) for j in ids])
        monkeypatch.setattr(
            pipeline,
            "rerank",
            lambda p, cards: [
                RankedJob(job_id=j, rank=i + 1, match_score=90, reasoning="r")
                for i, j in enumerate(ids)
            ],
        )
        monkeypatch.setattr(pipeline, "verify_jobs", lambda c, i: {j: True for j in ids})

        results, timings = pipeline.run_match(make_profile())
        assert len(results) == 30  # display_max from matching.yaml
        assert timings["thin"] is False

    @pytest.mark.parametrize(
        "is_remote,remote_region,expected",
        [
            (True, None, True),  # remote, region unstated → confirm eligibility
            (True, "IN", False),  # remote with stated region
            (False, None, False),  # onsite: region null is meaningless
        ],
    )
    def test_eligibility_flag_only_when_remote_and_region_null(
        self, pipeline_conn, monkeypatch, is_remote, remote_region, expected
    ):
        _, detail_rows = pipeline_conn
        detail_rows["a"] = details_row("a", is_remote=is_remote, remote_region=remote_region)
        monkeypatch.setattr(pipeline, "retrieve", lambda c, p: [make_card("a")])
        monkeypatch.setattr(
            pipeline,
            "rerank",
            lambda p, cards: [RankedJob(job_id="a", rank=1, match_score=90, reasoning="r")],
        )
        monkeypatch.setattr(pipeline, "verify_jobs", lambda c, i: {"a": True})

        results, _ = pipeline.run_match(make_profile())
        assert results[0].eligibility_unconfirmed is expected

    def test_pipeline_never_writes_a_session_row(self, pipeline_conn, monkeypatch):
        # The {profile, results, meta} envelope is written by routes.refine_match
        # into the caller's existing session row; a second bare-profile row here
        # would win the newest-session lookup and null out next_best (§12.3).
        conn, detail_rows = pipeline_conn
        detail_rows["a"] = details_row("a")
        monkeypatch.setattr(pipeline, "retrieve", lambda c, p: [make_card("a")])
        monkeypatch.setattr(
            pipeline,
            "rerank",
            lambda p, cards: [RankedJob(job_id="a", rank=1, match_score=90, reasoning="r")],
        )
        monkeypatch.setattr(pipeline, "verify_jobs", lambda c, i: {"a": True})

        results, _ = pipeline.run_match(make_profile())
        assert [r.job_id for r in results] == ["a"]
        assert conn.sql_containing("insert into match_sessions") == []
        assert conn.sql_containing("update match_sessions") == []
