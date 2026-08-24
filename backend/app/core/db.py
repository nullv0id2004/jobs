"""Postgres access via psycopg3 + pgvector. One module owns connections."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row

from app.core.config import MIGRATIONS_DIR, database_url


def connect() -> psycopg.Connection:
    conn = psycopg.connect(database_url(), row_factory=dict_row)
    try:
        register_vector(conn)
    except psycopg.ProgrammingError:
        # Fresh database: vector extension not created yet. Migrations create it;
        # connections opened after that get the adapter.
        pass
    return conn


@contextmanager
def get_conn() -> Iterator[psycopg.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def run_migrations() -> list[str]:
    """Apply migrations/*.sql in filename order, once each. Returns applied filenames."""
    applied: list[str] = []
    with get_conn() as conn:
        conn.execute(
            "create table if not exists schema_migrations "
            "(filename text primary key, applied_at timestamptz not null default now())"
        )
        done = {
            r["filename"]
            for r in conn.execute("select filename from schema_migrations").fetchall()
        }
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            if path.name in done:
                continue
            conn.execute(path.read_text())
            conn.execute(
                "insert into schema_migrations (filename) values (%s)", (path.name,)
            )
            applied.append(path.name)
    return applied
