"""Seed the database: migrate, upsert seed companies, run a full ingestion
(CONTRACTS.md: scripts/seed.py; blueprint §15.1 `npm run seed` target).

Usage: uv run python scripts/seed.py
"""

from __future__ import annotations

import sys
from pathlib import Path

# Make `app.*` importable regardless of how the script is invoked.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    from app.core.config import companies_seed
    from app.core.db import get_conn, run_migrations
    from app.ingest.run import format_summary, run_ingestion
    from app.models import INDEXABLE_OUTCOMES

    try:
        applied = run_migrations()
    except Exception as exc:
        print(f"migration failed: {exc}", file=sys.stderr)
        return 1
    print(f"migrations: {len(applied)} applied" if applied
          else "migrations: schema up to date")

    try:
        entries = companies_seed()
        with get_conn() as conn:
            for entry in entries:
                # Re-seeding an existing board re-enables it: a human running
                # seed.py is the "look at the token" step after an auto-disable.
                conn.execute(
                    "insert into companies (name, slug, website, ats_platform, "
                    "ats_token, enabled) values (%s, %s, %s, %s, %s, true) "
                    "on conflict (ats_platform, ats_token) do update set "
                    "name = excluded.name, slug = excluded.slug, enabled = true",
                    (entry["name"], entry["slug"], entry.get("website"),
                     entry["platform"], entry["token"]),
                )
        print(f"seeded {len(entries)} companies")
    except Exception as exc:
        print(f"seeding companies failed: {exc}", file=sys.stderr)
        return 1

    try:
        summary = run_ingestion()
    except Exception as exc:
        print(f"ingestion failed: {exc}", file=sys.stderr)
        return 1

    print(format_summary(summary))

    with get_conn() as conn:
        row = conn.execute(
            "select count(*) as n from jobs "
            "where status = 'ACTIVE' and seniority_outcome = any(%s)",
            (list(INDEXABLE_OUTCOMES),),
        ).fetchone()
    print(f"corpus size (active senior roles): {row['n']}")

    companies = summary["companies"]
    if companies and all(c["status"] == "error" for c in companies):
        print("every company failed — nothing ingested", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
