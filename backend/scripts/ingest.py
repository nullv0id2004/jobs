"""Run one full ingestion pass (CONTRACTS.md: scripts/ingest.py).

Usage: uv run python scripts/ingest.py [--company SLUG]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Make `app.*` importable regardless of how the script is invoked.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    parser = argparse.ArgumentParser(description="Nightly ingestion run")
    parser.add_argument(
        "--company", default=None,
        help="slug (or name) of a single company to ingest; default: all enabled")
    args = parser.parse_args()

    from app.ingest.run import format_summary, run_ingestion

    try:
        summary = run_ingestion(only_company=args.company)
    except Exception as exc:  # readable failure, non-zero exit (contract)
        print(f"ingestion failed: {exc}", file=sys.stderr)
        return 1

    print(format_summary(summary))

    companies = summary["companies"]
    if args.company and not companies:
        print(f"no enabled company matched {args.company!r}", file=sys.stderr)
        return 1
    # Individual board failures are recorded and auto-disable handles repeats;
    # hard failure here means the run achieved nothing at all.
    if companies and all(c["status"] == "error" for c in companies):
        print("every company failed — nothing ingested", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
