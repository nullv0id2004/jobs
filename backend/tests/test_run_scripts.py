"""Tests for the CLI entry points (scripts/migrate.py, seed.py, ingest.py).

The scripts import their dependencies inside main(), so monkeypatching the
source modules' attributes (app.core.db.run_migrations, app.ingest.run.
run_ingestion, ...) is enough — no database, network or sibling modules touched.
Scripts are not a package: they are loaded from file path.
"""

from __future__ import annotations

import importlib.util
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(f"_script_{name}", SCRIPTS_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_summary(companies=None, all_error=False):
    """A run_ingestion() return value accepted by format_summary."""
    if companies is None:
        ok = {"slug": "acme", "name": "Acme", "status": "ok", "jobs_seen": 10,
              "jobs_new": 3, "jobs_updated": 2, "jobs_closed": 1, "jobs_rejected": 4}
        err = {"slug": "badco", "name": "Bad Co", "status": "error",
               "error": "HTTP 404", "consecutive_failures": 3, "disabled": True}
        companies = [err] if all_error else [ok, err]
    n_ok = sum(1 for c in companies if c["status"] == "ok")
    return {
        "companies": companies,
        "totals": {"companies_ok": n_ok,
                   "companies_failed": len(companies) - n_ok,
                   "jobs_seen": 10 * n_ok, "jobs_new": 3 * n_ok,
                   "jobs_updated": 2 * n_ok, "jobs_closed": n_ok,
                   "jobs_rejected": 4 * n_ok},
        "residual_classified": 2, "residual_reembedded": 1,
        "model_reembedded": 0, "sessions_expired": 5,
    }


# ---------------------------------------------------------------------------
# migrate.py
# ---------------------------------------------------------------------------

def test_migrate_prints_applied_migrations(monkeypatch, capsys):
    from app.core import db
    monkeypatch.setattr(db, "run_migrations", lambda: ["0001_init.sql"])

    assert load_script("migrate").main() == 0
    out = capsys.readouterr().out
    assert "applied 1 migration(s)" in out and "0001_init.sql" in out


def test_migrate_up_to_date(monkeypatch, capsys):
    from app.core import db
    monkeypatch.setattr(db, "run_migrations", list)

    assert load_script("migrate").main() == 0
    assert "nothing to apply" in capsys.readouterr().out


def test_migrate_failure_exits_nonzero(monkeypatch, capsys):
    from app.core import db

    def boom():
        raise RuntimeError("connection refused")

    monkeypatch.setattr(db, "run_migrations", boom)
    assert load_script("migrate").main() == 1
    assert "migration failed: connection refused" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# ingest.py
# ---------------------------------------------------------------------------

def test_ingest_script_prints_summary(monkeypatch, capsys):
    import app.ingest.run as run_mod
    seen = {}

    def fake_run(only_company=None):
        seen["only_company"] = only_company
        return make_summary()

    monkeypatch.setattr(run_mod, "run_ingestion", fake_run)
    monkeypatch.setattr(sys, "argv", ["ingest.py"])

    assert load_script("ingest").main() == 0
    assert seen["only_company"] is None
    out = capsys.readouterr().out
    assert "acme" in out and "companies: 1 ok, 1 failed" in out


def test_ingest_script_passes_company_flag(monkeypatch, capsys):
    import app.ingest.run as run_mod
    seen = {}

    def fake_run(only_company=None):
        seen["only_company"] = only_company
        return make_summary(companies=[{"slug": "acme", "name": "Acme",
                                        "status": "ok", "jobs_seen": 1,
                                        "jobs_new": 1, "jobs_updated": 0,
                                        "jobs_closed": 0, "jobs_rejected": 0}])

    monkeypatch.setattr(run_mod, "run_ingestion", fake_run)
    monkeypatch.setattr(sys, "argv", ["ingest.py", "--company", "acme"])

    assert load_script("ingest").main() == 0
    assert seen["only_company"] == "acme"


def test_ingest_script_fails_when_every_company_errors(monkeypatch, capsys):
    import app.ingest.run as run_mod
    monkeypatch.setattr(run_mod, "run_ingestion",
                        lambda only_company=None: make_summary(all_error=True))
    monkeypatch.setattr(sys, "argv", ["ingest.py"])

    assert load_script("ingest").main() == 1
    assert "every company failed" in capsys.readouterr().err


def test_ingest_script_fails_on_unmatched_company(monkeypatch, capsys):
    import app.ingest.run as run_mod
    monkeypatch.setattr(run_mod, "run_ingestion",
                        lambda only_company=None: make_summary(companies=[]))
    monkeypatch.setattr(sys, "argv", ["ingest.py", "--company", "nope"])

    assert load_script("ingest").main() == 1
    assert "no enabled company matched 'nope'" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# seed.py
# ---------------------------------------------------------------------------

class SeedFakeConn:
    """Captures the company upserts and answers the corpus-size query."""

    def __init__(self, corpus_size=42):
        self.corpus_size = corpus_size
        self.upserts = []   # (sql, params)

    def execute(self, sql, params=None):
        q = " ".join(sql.split()).lower()
        if q.startswith("insert into companies"):
            self.upserts.append((q, params))

            class _Cur:
                rowcount = 1
            return _Cur()
        if q.startswith("select count(*) as n from jobs"):
            conn = self

            class _Cur:
                @staticmethod
                def fetchone():
                    return {"n": conn.corpus_size}
            return _Cur()
        raise AssertionError(f"SeedFakeConn received unrouted SQL: {q!r}")


@pytest.fixture
def seed_env(monkeypatch):
    import app.ingest.run as run_mod
    from app.core import config, db

    conn = SeedFakeConn()

    @contextmanager
    def fake_get_conn():
        yield conn

    monkeypatch.setattr(db, "run_migrations", lambda: ["0001_init.sql"])
    monkeypatch.setattr(db, "get_conn", fake_get_conn)
    monkeypatch.setattr(config, "companies_seed", lambda: [
        {"name": "Acme", "slug": "acme", "platform": "greenhouse", "token": "acme"},
        {"name": "Bad Co", "slug": "badco", "website": "https://bad.co",
         "platform": "lever", "token": "badco"},
    ])
    monkeypatch.setattr(run_mod, "run_ingestion",
                        lambda only_company=None: make_summary())
    return conn


def test_seed_upserts_companies_runs_ingestion_and_reports_corpus(seed_env, capsys):
    assert load_script("seed").main() == 0
    out = capsys.readouterr().out

    assert "seeded 2 companies" in out
    assert "acme" in out                                # per-company table
    assert "companies: 1 ok, 1 failed" in out           # totals line
    assert "corpus size (active senior roles): 42" in out

    assert len(seed_env.upserts) == 2
    for sql, params in seed_env.upserts:
        # Conflict target and re-enable semantics per CONTRACTS.md.
        assert "on conflict (ats_platform, ats_token) do update" in sql
        assert "enabled = true" in sql
    assert seed_env.upserts[0][1] == ("Acme", "acme", None, "greenhouse", "acme")
    assert seed_env.upserts[1][1] == (
        "Bad Co", "badco", "https://bad.co", "lever", "badco")


def test_seed_fails_when_every_company_errors(seed_env, monkeypatch, capsys):
    import app.ingest.run as run_mod
    monkeypatch.setattr(run_mod, "run_ingestion",
                        lambda only_company=None: make_summary(all_error=True))

    assert load_script("seed").main() == 1
    assert "every company failed" in capsys.readouterr().err


def test_seed_fails_when_migrations_fail(monkeypatch, capsys):
    from app.core import db

    def boom():
        raise RuntimeError("no database")

    monkeypatch.setattr(db, "run_migrations", boom)
    assert load_script("seed").main() == 1
    assert "migration failed: no database" in capsys.readouterr().err
