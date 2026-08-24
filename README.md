# Résumé-to-Roles

A candidate lands on a single page, drops in a PDF or DOCX résumé, and within a
few seconds sees a ranked list of 20–30 open senior roles with a short, specific
explanation of why each was matched. Every role links to the employer's own
application page, is verified live against the source ATS board before display,
and is genuinely senior — only roles that pass a deterministic seniority scorer
enter the index at all. **The demo claim:** KORUM can turn an unstructured
résumé into a relevant, verified, senior-only shortlist without the candidate
filling in a single form field — and without the noise of a job board.

This is a standalone prototype with its own database and repository. It has no
runtime relationship to KORUM; its ingestion and matching layers are designed to
lift into KORUM's external-jobs programme later. The authoritative spec is
[`Resume_to_Roles_Prototype_Blueprint_v1.1.md`](Resume_to_Roles_Prototype_Blueprint_v1.1.md);
module interfaces are in [`docs/CONTRACTS.md`](docs/CONTRACTS.md).

## Architecture

Two lanes: an amortised nightly batch that builds the index, and a request path
that only ever queries it. Crawling never happens during a request.

```
┌─ NIGHTLY (batch, amortised across all candidates) ──────────────┐
│                                                                  │
│  ATS APIs ──▶ normalise ──▶ seniority score ──▶ embed ──▶ index  │
│  (Greenhouse, Lever, Ashby)                                      │
│                                                                  │
└──────────────────────────────────────────────────────────────────┘
                                 │
                                 ▼
┌─ ON REQUEST (<4s) ───────────────────────────────────────────────┐
│                                                                  │
│  résumé upload                                                   │
│    └─▶ parse to structured profile           (LLM, ~2s)          │
│         └─▶ hard SQL filters                 (<50ms)             │
│              country · seniority · status                        │
│              └─▶ vector retrieval, top ~50   (<100ms)            │
│                   └─▶ rerank to 20–30        (LLM, ~1s)          │
│                        └─▶ liveness check    (parallel, ~500ms)  │
│                                                                  │
└──────────────────────────────────────────────────────────────────┘
```

*Diagram from the build blueprint, §3.*

Stack: Supabase (Postgres + pgvector) · Python 3.12 backend (FastAPI, plain
scripts for ingestion) · Next.js + Tailwind frontend · OpenAI (gpt-5-mini) for résumé parse
and rerank · Voyage `voyage-3` (1024 dims) for embeddings.

## Quickstart

The cold-start bar (blueprint §15.1): **fresh clone → fill `.env` →
`npm run seed` → `npm run dev` → working demo in under 30 minutes.**

### Prerequisites

- [uv](https://docs.astral.sh/uv/) (manages Python 3.12 and backend deps)
- Node.js 20+
- A [Supabase](https://supabase.com) project (free tier is sufficient)

### Steps

```bash
git clone <this-repo> && cd job_proto
cp .env.example .env        # then fill in the three keys below
npm install                 # root dev tooling (concurrently)
npm run setup               # backend uv sync + frontend npm install
npm run seed                # migrations + seed ~60 companies + one full ingestion pass
npm run dev                 # backend on :8010, frontend on :3010 (override with BACKEND_PORT / FRONTEND_PORT)
```

Then open http://localhost:3010 and drop in a résumé.

### Where each `.env` key comes from

| Variable | Where to get it |
|---|---|
| `DATABASE_URL` | Supabase dashboard → your project → **Project Settings → Database → Connection string** (URI form; the transaction pooler URI or the direct URI both work). Server-side only — never shipped to the client. |
| `OPENAI_API_KEY` | [platform.openai.com](https://platform.openai.com/api-keys) → API keys. Used for résumé parse, rerank, and residual function-family classification. |
| `VOYAGE_API_KEY` | [dash.voyageai.com](https://dash.voyageai.com) → API keys. Used for embeddings. |

`npm run seed` runs the migrations (including pgvector setup), loads the seed
company list from `backend/config/companies_seed.yaml`, and executes one full
ingestion pass — expect it to take a few minutes for the first corpus.

## npm scripts

| Script | What it does |
|---|---|
| `npm run setup` | `uv sync` in `backend/` and `npm install` in `frontend/` |
| `npm run seed` | Migrations + upsert seed companies + one full ingestion run |
| `npm run ingest` | One ingestion run (what the nightly schedule calls) |
| `npm run backend` | FastAPI backend via uvicorn on port 8010 (BACKEND_PORT to override) |
| `npm run frontend` | Next.js dev server on port 3010 (FRONTEND_PORT to override) |
| `npm run dev` | Backend and frontend together (concurrently) |
| `npm run fixtures` | Evaluation-fixture regression run (needs live keys + seeded DB) |
| `npm run test` | Backend unit tests (pytest; no network, no DB) |

## Nightly scheduling

Ingestion is a scheduled batch job, never part of a request. Nightly is enough;
there is no queue or worker pool by design. Two options:

### Option A — GitHub Actions cron (shipped)

This repo includes [`.github/workflows/nightly-ingest.yml`](.github/workflows/nightly-ingest.yml),
which runs `npm run ingest` at 03:30 UTC every night:

```yaml
name: Nightly ingest

on:
  schedule:
    - cron: "30 3 * * *" # 03:30 UTC nightly
  workflow_dispatch: {} # manual runs for testing

jobs:
  ingest:
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: "20"
      - uses: astral-sh/setup-uv@v5
        with:
          python-version: "3.12"
      - name: Run nightly ingestion
        run: npm run ingest
        env:
          DATABASE_URL: ${{ secrets.DATABASE_URL }}
          OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
          VOYAGE_API_KEY: ${{ secrets.VOYAGE_API_KEY }}
```

To enable it, add three repository secrets under **Settings → Secrets and
variables → Actions**: `DATABASE_URL`, `OPENAI_API_KEY`, `VOYAGE_API_KEY`.

### Option B — Supabase scheduled function

Alternatively, schedule the run inside Supabase: wrap the ingestion in an Edge
Function (or a small job runner it triggers) and invoke it nightly with
`pg_cron`. See the Supabase guide on
[scheduling Edge Functions](https://supabase.com/docs/guides/functions/schedule-functions).
Not shipped here — the GitHub Actions workflow above is the default.

## Pre-demo check: `/api/health`

Before **every** demo, hit the health endpoint and confirm the corpus is fresh
and no adapters are failing:

```bash
curl http://localhost:8010/api/health
```

It reports corpus size (active senior roles), the last ingest run, per-company
adapter status, and any auto-disabled companies (an adapter that fails three
consecutive nights is disabled automatically and surfaced here — usually a
migrated board token). A stale corpus or a list of disabled companies is your
cue to fix tokens and run `npm run ingest` before anyone is watching.

Full API surface (blueprint §13): `POST /api/match` (multipart upload →
session + parsed profile), `POST /api/match/:id/refine` (edited profile →
matching), `GET /api/match/:id/results`, `POST /api/jobs/:id/apply` (liveness
re-check → redirect target), `GET /api/health`.

## Evaluation fixtures

`fixtures/` contains ten synthetic résumés spanning functions and seniority
bands (engineering IC, data leader, enterprise sales, finance director,
operations head, a career-changer, …), each paired with a golden file stating
the expected parsed profile and companies that should plausibly appear in the
top results. No real people — safe to commit and demo.

```bash
npm run fixtures
```

runs the full pipeline (extract → parse → match) against all ten and reports
parse mismatches, latency, and must-appear misses. It requires live API keys
and a seeded database — it is the regression net for every seniority-weight
change in `backend/config/seniority.yaml`, not a unit test. Without it, weight
tuning is vibes.

## Résumé data handling

Résumés are personal data (blueprint §18):

- The uploaded file is never persisted. Text is extracted in memory, parsed,
  and discarded; raw résumé text is not stored either.
- Sessions store the **structured profile only**, de-identified: name, email,
  phone, and current employer are stripped before write (the parse prompt is
  told not to return them; anything returned anyway is stripped defensively).
- Sessions expire after 24 hours, enforced by an active sweep.
- Demoing with a real person's résumé requires their agreement first; a
  synthetic résumé should be labelled as synthetic on screen.

## Conduct rules

Carried over from KORUM's programme, not relaxed for the prototype (§19):

- Public ATS APIs only. No aggregator scraping, ever; no HTML scraping in the
  prototype.
- Never bypass CAPTCHA, authentication, or rate limits (we self-limit to ~1
  request/second per platform).
- No fake accounts or shared credentials.
- Every job keeps its source attribution and official apply URL, and is
  labelled an external opportunity — never as posted by KORUM.
- No `JobPosting` structured data published for other employers' jobs.
- No recruiter or candidate personal data collected as part of ingestion.

## Cost envelope

From blueprint §17 — the whole thing runs for a few dollars a month, a direct
consequence of being API-only:

| Item | Prototype cost |
|---|---|
| Supabase | Free tier |
| ATS API calls | Free |
| Firecrawl | **Zero.** Not used in the prototype. |
| Embeddings | ~2,000 jobs at 1024 dims — cents, one time, plus deltas |
| Résumé parse | One LLM call per upload |
| Rerank | One LLM call per match |
| Nightly ingestion | ~60 HTTP requests |

## Known limitations

- **English only.** No multilingual handling; scope patterns and parsing assume
  English-language postings and résumés.
- **Three ATS platforms.** Greenhouse, Lever, and Ashby. Companies on Workday,
  SmartRecruiters, etc. are invisible to the prototype.
- **~60 seed companies.** The corpus is whatever those boards publish; thin
  results for some profiles are expected and the UI says so rather than
  padding.
- **Senior roles only.** Junior, graduate, and internship roles are rejected at
  ingest by design; `SENIOR_INFERRED_MEDIUM` roles are auto-indexed rather than
  human-reviewed, so the corpus is slightly noisier than production would be.
- No candidate accounts, no saved searches, no alerts, no recruiter side.
  Responsive web only.
