"""Apply pending SQL migrations (CONTRACTS.md: scripts/migrate.py).

Usage: uv run python scripts/migrate.py
"""

from __future__ import annotations

import sys
from pathlib import Path

# Make `app.*` importable regardless of how the script is invoked.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    from app.core.db import run_migrations

    try:
        applied = run_migrations()
    except Exception as exc:  # readable failure, non-zero exit (contract)
        print(f"migration failed: {exc}", file=sys.stderr)
        return 1

    if applied:
        print(f"applied {len(applied)} migration(s):")
        for name in applied:
            print(f"  {name}")
    else:
        print("migrations: nothing to apply (schema up to date)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
