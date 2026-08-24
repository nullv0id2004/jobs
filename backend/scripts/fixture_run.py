"""Fixture regression run (blueprint §15.2).

Executes the full extract → parse → match pipeline over the ten synthetic
résumés in fixtures/resumes/ and compares parse output against the golden
files in fixtures/golden/. This is the regression net for seniority-weight
and matching changes — not a unit test. It needs live API keys and a seeded
database.

Usage:  cd backend && uv run python scripts/fixture_run.py

Exit codes:
  0 — every fixture ran and matched its golden parse fields
  1 — at least one parse-field mismatch or fixture crash
  2 — prerequisites missing (keys / DB / corpus / pipeline modules);
      printed explicitly so CI without secrets skips cleanly
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

# Allow `python scripts/fixture_run.py` from backend/ — put backend/ on the
# path so `app.*` imports resolve, matching the other scripts' convention.
BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

# Importing config loads .env, so the key checks below see .env values too.
from app.core.config import REPO_ROOT

FIXTURES_DIR = REPO_ROOT / "fixtures"
GOLDEN_FIELDS = ("function_family", "seniority_band", "country")
REQUIRED_ENV = ("OPENAI_API_KEY", "VOYAGE_API_KEY", "DATABASE_URL")


def check_prerequisites() -> list[str]:
    """Return human-readable missing prerequisites; empty means ready to run."""
    missing = [f"environment variable {v}" for v in REQUIRED_ENV if not os.environ.get(v)]
    if missing:
        # Without DATABASE_URL/keys there is no point probing further.
        return missing
    try:
        from app.core.db import get_conn

        with get_conn() as conn:
            row = conn.execute(
                "select count(*) as n from jobs "
                "where status = 'ACTIVE' and seniority_outcome in "
                "('SENIOR_EXPLICIT','SENIOR_INFERRED_HIGH','SENIOR_INFERRED_MEDIUM')"
            ).fetchone()
        if not row or row["n"] == 0:
            missing.append("seeded corpus (0 active senior jobs — run scripts/seed.py first)")
    except Exception as exc:  # connection refused, missing tables, bad URL...
        missing.append(f"reachable seeded database ({type(exc).__name__}: {exc})")
    return missing


def load_golden(stem: str) -> dict[str, Any]:
    path = FIXTURES_DIR / "golden" / f"{stem}.json"
    with open(path) as f:
        return json.load(f)


def run_fixture(stem: str, resume_path: Path, extract_text, parse_resume, run_match) -> dict:
    """Run one fixture end to end; returns a report row (never raises)."""
    row: dict[str, Any] = {
        "fixture": stem,
        "mismatches": [],
        "error": None,
        "parse_ms": None,
        "match_ms": None,
        "results": None,
        "plausible_hit": None,
    }
    try:
        golden = load_golden(stem)
    except FileNotFoundError:
        row["error"] = f"missing golden file fixtures/golden/{stem}.json"
        return row

    expect = golden["expect"]
    plausible = {c.lower() for c in golden.get("plausible_companies", [])}

    try:
        text = extract_text(resume_path.name, resume_path.read_bytes())

        t0 = time.perf_counter()
        profile = parse_resume(text)
        row["parse_ms"] = int((time.perf_counter() - t0) * 1000)

        # Per-field comparison against the golden parse expectations.
        for field in GOLDEN_FIELDS:
            got = getattr(profile, field, None)
            want = expect.get(field)
            if (got or "").strip().lower() != (want or "").strip().lower():
                row["mismatches"].append(f"{field}: expected {want!r}, got {got!r}")

        t1 = time.perf_counter()
        results, timings = run_match(profile)
        row["match_ms"] = int((time.perf_counter() - t1) * 1000)
        row["results"] = len(results)
        row["timings"] = timings

        # Does any plausible company appear in the top 10 displayed results?
        hit = next((r.company for r in results[:10] if r.company.lower() in plausible), None)
        row["plausible_hit"] = hit
    except Exception as exc:
        row["error"] = f"{type(exc).__name__}: {exc}"
    return row


def print_row_detail(row: dict) -> None:
    print(f"\n=== {row['fixture']} ===")
    if row["error"]:
        print(f"  ERROR: {row['error']}")
        return
    if row["mismatches"]:
        for m in row["mismatches"]:
            print(f"  PARSE MISMATCH  {m}")
    else:
        print("  parse: all golden fields match")
    timings = row.get("timings") or {}
    stage = "  ".join(f"{k}={v}" for k, v in timings.items())
    print(f"  latency: parse={row['parse_ms']}ms  match={row['match_ms']}ms" + (f"  ({stage})" if stage else ""))
    hit = row["plausible_hit"]
    print(f"  results: {row['results']}  plausible-in-top10: {hit if hit else 'MISS'}")


def print_summary(rows: list[dict]) -> None:
    print("\n" + "=" * 96)
    print("FIXTURE RUN SUMMARY")
    print("=" * 96)
    header = f"{'fixture':<32} {'parse':<10} {'parse_ms':>8} {'match_ms':>8} {'results':>7}  plausible-in-top10"
    print(header)
    print("-" * len(header))
    for r in rows:
        if r["error"]:
            print(f"{r['fixture']:<32} {'ERROR':<10} {'-':>8} {'-':>8} {'-':>7}  {r['error'][:40]}")
            continue
        parse = "OK" if not r["mismatches"] else f"{len(r['mismatches'])} FIELD"
        hit = r["plausible_hit"] or "MISS"
        print(
            f"{r['fixture']:<32} {parse:<10} {r['parse_ms']:>8} {r['match_ms']:>8} "
            f"{r['results']:>7}  {hit}"
        )
    n_mismatch = sum(1 for r in rows if r["mismatches"])
    n_error = sum(1 for r in rows if r["error"])
    n_miss = sum(1 for r in rows if not r["error"] and not r["plausible_hit"])
    print("-" * len(header))
    print(
        f"{len(rows)} fixtures — {n_mismatch} with parse mismatches, "
        f"{n_error} errored, {n_miss} without a plausible company in the top 10"
    )


def main() -> int:
    missing = check_prerequisites()
    if missing:
        print("fixture_run: prerequisites missing — skipping (exit 2). Missing:")
        for m in missing:
            print(f"  - {m}")
        return 2

    # Imported after the prerequisite gate: these pull in anthropic/voyage/DB
    # clients, and may not exist yet mid-build — both are setup problems, not
    # fixture failures.
    try:
        from app.matching.pipeline import run_match
        from app.resume.extract import extract_text
        from app.resume.parse import parse_resume
    except ImportError as exc:
        print(f"fixture_run: pipeline modules not importable — skipping (exit 2): {exc}")
        return 2

    resume_paths = sorted((FIXTURES_DIR / "resumes").glob("*.txt"))
    if not resume_paths:
        print(f"fixture_run: no résumé fixtures under {FIXTURES_DIR / 'resumes'} (exit 1)")
        return 1

    rows = []
    for path in resume_paths:
        row = run_fixture(path.stem, path, extract_text, parse_resume, run_match)
        print_row_detail(row)
        rows.append(row)

    print_summary(rows)

    if any(r["mismatches"] or r["error"] for r in rows):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
