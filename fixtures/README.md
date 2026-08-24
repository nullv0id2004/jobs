# Evaluation fixtures

The ten résumés in `resumes/` are entirely synthetic: every person, employer, school and
phone number is invented, and any resemblance to a real individual or company is
coincidental (blueprint §15.2 / §18 — real résumés are deliberately not used during
development). Each `resumes/<stem>.txt` is paired with `golden/<stem>.json` stating the
expected parsed `function_family`, `seniority_band` and `country`, plus two or three
companies from `backend/config/companies_seed.yaml` whose roles should plausibly appear in
the top results. To run the regression net — which needs live `ANTHROPIC_API_KEY`,
`VOYAGE_API_KEY` and a seeded `DATABASE_URL`, and exits 2 with a clear message when any
are missing — use `cd backend && uv run python scripts/fixture_run.py`; it runs
extract → parse → match for every fixture, reports per-field parse mismatches, latency and
whether a plausible company appears in the top 10, and exits 1 on any parse mismatch.
