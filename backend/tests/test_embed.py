"""Unit tests for app.ingest.embed: document composition (§9 shape), word-boundary
truncation, vector storage, and the model-change re-embed rule. DB and the
embedding client are faked; app.ingest.normalize (built concurrently by another
module) is injected as a stub."""

from __future__ import annotations

import sys
import types

import pytest

import app.ingest.embed as embed_mod
from app.models import CandidateProfile

LIMIT = embed_mod.DESCRIPTION_CHAR_LIMIT


# --- fakes ------------------------------------------------------------------


class _Cursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class FakeConn:
    """Captures every executed statement; serves canned rows keyed by a
    distinctive SQL substring (matched on whitespace-normalized lowercase)."""

    def __init__(self, results: dict | None = None):
        self.executed: list[tuple[str, tuple | None]] = []
        self._results = results or {}

    def execute(self, sql, params=None):
        norm = " ".join(sql.split()).lower()
        self.executed.append((norm, params))
        for needle, rows in self._results.items():
            if needle in norm:
                return _Cursor(rows)
        return _Cursor([])


@pytest.fixture
def fake_embed_texts(monkeypatch):
    """Replace the Voyage call inside app.ingest.embed; records inputs and
    returns one distinct 4-dim vector per text."""
    calls: list[dict] = []

    def fake(texts, input_type):
        calls.append({"texts": list(texts), "input_type": input_type})
        return [[float(i)] * 4 for i in range(len(texts))]

    monkeypatch.setattr(embed_mod, "embed_texts", fake)
    return calls


@pytest.fixture
def fake_normalize(monkeypatch):
    """Stub app.ingest.normalize so reembed's local import never touches the
    real module (it is owned by another build agent)."""
    mod = types.ModuleType("app.ingest.normalize")
    mod.strip_html = lambda html: html.replace("<p>", "").replace("</p>", "")
    monkeypatch.setitem(sys.modules, "app.ingest.normalize", mod)
    return mod


# --- compose_job_document ---------------------------------------------------


def test_job_document_full_shape():
    doc = embed_mod.compose_job_document(
        "senior machine learning engineer",
        "engineering",
        "Bengaluru",
        "IN",
        "Build and deploy ML models at scale.",
        skills_hint="python, pytorch, sql",
    )
    assert doc == (
        "senior machine learning engineer\n"
        "engineering\n"
        "Bengaluru, IN\n"
        "Build and deploy ML models at scale.\n"
        "python, pytorch, sql"
    )


def test_job_document_skips_missing_family_and_skills():
    doc = embed_mod.compose_job_document(
        "senior engineer", None, "Austin", "US", "Ship things."
    )
    assert doc == "senior engineer\nAustin, US\nShip things."


def test_job_document_location_line_skipped_when_both_none():
    doc = embed_mod.compose_job_document(
        "senior engineer", "engineering", None, None, "Ship things."
    )
    assert doc == "senior engineer\nengineering\nShip things."


def test_job_document_partial_location():
    only_city = embed_mod.compose_job_document("t", None, "Berlin", None, "d")
    assert only_city.split("\n")[1] == "Berlin"
    only_country = embed_mod.compose_job_document("t", None, None, "DE", "d")
    assert only_country.split("\n")[1] == "DE"


def test_job_document_blank_skills_hint_skipped():
    doc = embed_mod.compose_job_document("t", None, None, None, "d", skills_hint="   ")
    assert doc == "t\nd"


# --- description truncation -------------------------------------------------


def _description_line(description: str) -> str:
    # Compose with only title + description so line [1] is the description.
    doc = embed_mod.compose_job_document("title", None, None, None, description)
    return doc.split("\n", 1)[1]


def test_truncation_at_word_boundary():
    original = ("alpha bravo charlie delta " * 100)[: LIMIT + 300].rstrip()
    desc = _description_line(original)
    assert len(desc) <= LIMIT
    assert original.startswith(desc)
    assert original[len(desc)].isspace()  # cut fell between words, never inside one


def test_truncation_drops_partial_trailing_word():
    # Char LIMIT lands inside "bcdef": the partial word must be dropped.
    original = "a" * (LIMIT - 2) + " bcdef ghij"
    assert _description_line(original) == "a" * (LIMIT - 2)


def test_word_ending_exactly_at_limit_survives():
    original = "y" * LIMIT + " tail"
    assert _description_line(original) == "y" * LIMIT


def test_short_description_unchanged():
    original = "x" * (LIMIT - 5) + " done"  # exactly LIMIT chars
    assert _description_line(original) == original


# --- compose_profile_document -----------------------------------------------


def test_profile_document_mirrors_job_shape():
    profile = CandidateProfile(
        current_title="Senior Machine Learning Engineer",
        function_family="engineering",
        specialisations=["machine learning", "computer vision"],
        skills=["python", "pytorch"],
        locations_of_interest=["Bengaluru", "Hyderabad"],
        country="IN",
    )
    assert embed_mod.compose_profile_document(profile) == (
        "Senior Machine Learning Engineer\n"
        "engineering\n"
        "Bengaluru, Hyderabad, IN\n"
        "machine learning, computer vision, python, pytorch"
    )


def test_profile_document_skips_absent_fields():
    profile = CandidateProfile(function_family="data", skills=["sql"])
    assert embed_mod.compose_profile_document(profile) == "data\nsql"
    assert embed_mod.compose_profile_document(CandidateProfile()) == ""


# --- embed_and_store --------------------------------------------------------


def test_embed_and_store_upserts_vector_with_model(fake_embed_texts, monkeypatch):
    monkeypatch.setenv("EMBEDDING_MODEL", "voyage-test-9")
    conn = FakeConn()

    embed_mod.embed_and_store(conn, "job-123", "some composed document")

    assert fake_embed_texts == [
        {"texts": ["some composed document"], "input_type": "document"}
    ]
    assert len(conn.executed) == 1
    sql, params = conn.executed[0]
    assert "insert into job_embeddings" in sql
    assert "on conflict (job_id) do update" in sql
    assert params[0] == "job-123"
    assert params[1].to_list() == pytest.approx([0.0] * 4)
    assert params[2] == "voyage-test-9"


# --- reembed_if_model_changed -----------------------------------------------


def test_reembed_noop_when_models_match(fake_embed_texts, monkeypatch):
    monkeypatch.setenv("EMBEDDING_MODEL", "voyage-test-9")
    conn = FakeConn({"count(*)": [{"stale": 0}]})

    assert embed_mod.reembed_if_model_changed(conn) == 0

    assert fake_embed_texts == []  # no embedding API traffic
    checks = [sql for sql, _ in conn.executed]
    assert len(checks) == 1 and "count(*)" in checks[0]
    # The staleness check compares against the configured model.
    assert conn.executed[0][1] == ("voyage-test-9",)


def test_reembed_reembeds_every_embedded_job_on_mismatch(
    fake_embed_texts, fake_normalize, monkeypatch
):
    monkeypatch.setenv("EMBEDDING_MODEL", "voyage-test-9")
    jobs = [
        {
            "id": "job-a",
            "title_normalized": "senior data engineer",
            "function_family": "data",
            "location_city": "Pune",
            "location_country": "IN",
            "description_original": "<p>Own the pipeline platform.</p>",
        },
        {
            "id": "job-b",
            "title_normalized": "head of finance",
            "function_family": None,
            "location_city": None,
            "location_country": "GB",
            "description_original": "<p>Lead the finance function.</p>",
        },
    ]
    # One stale vector is enough: BOTH embedded jobs must be redone (§9 —
    # a mixed-model space is corrupt).
    conn = FakeConn({"count(*)": [{"stale": 1}], "from jobs j": jobs})

    assert embed_mod.reembed_if_model_changed(conn) == 2

    # Recomposed documents: HTML stripped, §9 line shape, one embed batch call.
    assert fake_embed_texts == [
        {
            "texts": [
                "senior data engineer\ndata\nPune, IN\nOwn the pipeline platform.",
                "head of finance\nGB\nLead the finance function.",
            ],
            "input_type": "document",
        }
    ]

    select_sql = next(sql for sql, _ in conn.executed if "from jobs j" in sql)
    assert "model" not in select_sql  # every embedded job selected, not just stale ones

    updates = [(sql, p) for sql, p in conn.executed if sql.startswith("update")]
    assert len(updates) == 2
    for (sql, params), job, expected_vec in zip(updates, jobs, ([0.0] * 4, [1.0] * 4)):
        assert "update job_embeddings" in sql
        assert params[0].to_list() == pytest.approx(expected_vec)
        assert params[1] == "voyage-test-9"  # model column stamped with new model
        assert params[2] == job["id"]
