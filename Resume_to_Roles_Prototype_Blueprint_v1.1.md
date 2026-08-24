# Résumé-to-Roles — Prototype Build Blueprint

**Version 1.1 | 14 August 2026**
**v1.1 changes:** region-aware remote filtering; `function_family` given an owner and demoted from hard filter to ranking signal; compact rerank inputs with an over-fetch buffer; liveness verification moved from HEAD requests to board-API re-checks; scanned-PDF guard; environment spec and evaluation fixtures; untrusted-text handling for both LLM calls; adapter auto-disable; embedding-model change rule.
**Deliverable:** a standalone, demo-able web application. A candidate uploads a résumé and receives 20–30 relevant, currently-open senior roles within a few seconds.
**Relationship to KORUM:** none at runtime. This is a separate prototype with its own database and its own repository, designed so that its ingestion and matching layers can later be lifted into KORUM's external-jobs programme. See §20.
**Audience:** implementing agent, plus whoever demos this.

---

## 0. Read this first

This document is self-contained. Do not assume access to any other system, schema or codebase.

Four rules that shape every decision below. Breaking any of them produces something that demos badly or cannot be integrated later.

1. **Crawling never happens during a request.** Ingestion is a scheduled batch job. A résumé upload queries a pre-built index. This is the single most important architectural constraint in the document — §3 explains why.
2. **The prototype ingests from public ATS APIs only.** No HTML scraping, no Firecrawl credits for ingestion, no aggregators. This keeps the build to days rather than sprints and gives real posting dates for free.
3. **Never fabricate a job, a company, a URL or a date.** If a field is absent from the source, it is null and the UI says so. A demo that shows a plausible-looking dead link is worse than one that shows fewer results.
4. **Résumés are personal data.** §18 sets out handling. Do not persist raw résumé files or parsed personal identifiers beyond the session without explicit consent.

**Verification requirement.** Every API endpoint, board token, pricing figure and rate limit in this document must be checked against the live source before being coded against. Board tokens in particular were observed in mid-August 2026 and companies migrate ATS platforms. Treat every identifier here as a starting point for a thirty-second check.

---

## 1. What this is

A candidate lands on a single page, drops in a PDF or DOCX résumé, and within a few seconds sees a ranked list of 20–30 open senior roles with a short explanation of why each was matched. Every role links to the employer's own application page.

**The demo claim** is that KORUM can turn an unstructured résumé into a relevant, verified, senior-only shortlist without the candidate filling in a single form field — and without the noise of a job board.

**What makes it credible in a demo:** every link works, every role is genuinely senior, and the match reasoning is specific rather than generic. Those three things are what §12, §9 and §13 exist to guarantee. Get them right and the prototype sells itself; get any one wrong and the audience stops believing the other two.

---

## 2. Scope

### 2.1 In scope

- Nightly ingestion from public ATS APIs across a seed set of 40–60 companies.
- Normalisation into a single canonical job schema.
- Deterministic seniority scoring; only senior roles enter the index.
- Embedding and vector indexing of eligible active jobs.
- Résumé upload, parse and structured profile extraction.
- Hard-filter → vector retrieval → rerank matching pipeline.
- Per-result match reasoning.
- Live liveness verification before display and on apply click.
- A single-page web UI good enough to demo unaccompanied.

### 2.2 Out of scope

- HTML scraping of career sites. Deliberately excluded from the prototype; §20 covers adding it.
- Aggregator sources of any kind, under any circumstances.
- Candidate accounts, authentication, saved searches, alerts.
- Recruiter-side anything.
- Anonymisation, NDA flows, or any part of KORUM's confidentiality model.
- Multilingual handling. English-language postings only for the prototype.
- Mobile-native apps. Responsive web is enough.

### 2.3 Success criteria for the prototype

| Criterion | Target |
|---|---|
| Corpus size | ≥800 active senior roles in the index |
| Match latency | <4s p95 from upload complete to results rendered |
| Dead links in a demo run | 0 out of 30 |
| Seniority precision | ≥95% on a manual review of 100 indexed roles |
| Match relevance | ≥70% of top-10 judged plausible by a human reviewer, across 10 test résumés |
| Cold-start | A fresh clone plus `npm run seed` produces a working demo in under 30 minutes |

The last one matters more than it looks. A prototype that only runs on the author's laptop cannot be demoed by anyone else.

---

## 3. Architecture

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

### 3.1 Why crawling is not in the request path

This is the design decision most likely to be second-guessed, so the reasoning is recorded here.

**Latency.** Surfacing 20–30 *relevant* roles requires having examined several hundred postings, because relevance is a filtering ratio, not a fetch. Live crawling puts that entire cost in front of a waiting user.

**No amortisation.** Crawling 200 pages per candidate means candidate #2 re-fetches the pages candidate #1 fetched twenty minutes earlier. A nightly index makes marginal cost per candidate approximately zero.

**You cannot rank what you have not parsed.** Ranking needs a scored, normalised pool. A live crawl returns whatever the fetch happened to catch — unranked, unnormalised, unverified for seniority. That is a list, not a match.

**Non-determinism.** Two similar candidates ten minutes apart get different results. Impossible to QA, debug, or explain in a demo.

**Conduct.** Scheduled ingestion means you control request load against employer sites. User-triggered crawling hands that control to your traffic pattern.

Live fetching appears in exactly two places, both narrow and both cheap: liveness verification before display, and re-verification on apply click. Both are specified in §13.

---

## 4. Stack

| Layer | Choice | Notes |
|---|---|---|
| Database | Supabase (Postgres + pgvector) | Free tier is sufficient for prototype volumes |
| Backend | Python 3.12 | Ingestion, scoring, matching |
| Frontend | Next.js (App Router) + Tailwind | Single page plus a results view |
| Job scheduling | GitHub Actions cron, or Supabase scheduled function | Nightly is enough; no need for a queue |
| LLM | Claude (Sonnet tier is adequate for parse and rerank) | Batch API for any bulk classification |
| Embeddings | Voyage `voyage-3` at 1024 dimensions, or an equivalent | Dimension is the decisive factor for HNSW memory; do not use 3072 for a prototype |
| Résumé text extraction | `pdfplumber` for PDF, `python-docx` for DOCX | Extract text locally before any LLM call |

Keep the ingestion pipeline as plain scripts invoked by cron. Do not build a task queue, a worker pool or an orchestration layer. At 40–60 sources running once a night, a sequential script that takes four minutes is correct and a distributed pipeline is a distraction.

---

## 5. Data model

```sql
-- companies -------------------------------------------------------
create table companies (
  id                uuid primary key default gen_random_uuid(),
  name              text not null,
  slug              text not null unique,
  website           text,
  ats_platform      text not null
                      check (ats_platform in ('greenhouse','lever','ashby')),
  ats_token         text not null,          -- board token / company slug
  country_focus     text[],                 -- informational only
  enabled           boolean not null default true,
  last_run_at       timestamptz,
  last_run_status   text,
  consecutive_failures int not null default 0,
  created_at        timestamptz not null default now(),
  unique (ats_platform, ats_token)
);

-- jobs ------------------------------------------------------------
create table jobs (
  id                    uuid primary key default gen_random_uuid(),
  company_id            uuid not null references companies(id) on delete cascade,

  -- source facts: never overwritten by inference
  source_job_id         text not null,
  source_url            text not null,
  apply_url             text not null,
  apply_url_normalized  text not null,
  external_req_id       text,
  title_original        text not null,
  description_original  text not null,
  location_original     text,
  posted_at             timestamptz,
  posted_at_precision   text check (posted_at_precision in ('exact','relative_derived','unknown')),
  source_updated_at     timestamptz,

  -- normalised facts: deterministic transforms of source facts
  title_normalized      text not null,
  location_city         text,
  location_country      text,
  is_remote             boolean not null default false,
  remote_region         text,   -- 'IN','US','EMEA','APAC','GLOBAL'; null = source did not say
  employment_type       text,
  comp_min              numeric,
  comp_max              numeric,
  comp_currency         text,

  -- derived: model or rule output, always separable from the above
  seniority_score       integer,
  seniority_outcome     text check (seniority_outcome in
                          ('SENIOR_EXPLICIT','SENIOR_INFERRED_HIGH',
                           'SENIOR_INFERRED_MEDIUM','SENIOR_UNCLEAR',
                           'REJECTED_NOT_SENIOR')),
  explicit_min_years    integer,
  explicit_max_years    integer,
  function_family       text,

  -- lifecycle
  status                text not null default 'ACTIVE'
                          check (status in ('ACTIVE','CLOSED','REVIEW')),
  content_hash          text not null,
  first_seen_at         timestamptz not null default now(),
  last_seen_at          timestamptz not null default now(),
  last_verified_at      timestamptz,

  unique (company_id, source_job_id)
);

create index jobs_active_senior on jobs (status, seniority_outcome)
  where status = 'ACTIVE';
create index jobs_country on jobs (location_country) where status = 'ACTIVE';
create index jobs_req on jobs (company_id, external_req_id)
  where external_req_id is not null;
create index jobs_apply_norm on jobs (apply_url_normalized) where status = 'ACTIVE';

-- embeddings ------------------------------------------------------
create table job_embeddings (
  job_id      uuid primary key references jobs(id) on delete cascade,
  embedding   vector(1024) not null,
  model       text not null,
  created_at  timestamptz not null default now()
);

create index on job_embeddings using hnsw (embedding vector_cosine_ops);

-- ingestion observability ----------------------------------------
create table ingest_runs (
  id              uuid primary key default gen_random_uuid(),
  company_id      uuid references companies(id) on delete cascade,
  started_at      timestamptz not null default now(),
  finished_at     timestamptz,
  jobs_seen       integer,
  jobs_new        integer,
  jobs_updated    integer,
  jobs_closed     integer,
  jobs_rejected   integer,
  error           text
);

-- match sessions (ephemeral; see §18) -----------------------------
create table match_sessions (
  id                uuid primary key default gen_random_uuid(),
  created_at        timestamptz not null default now(),
  expires_at        timestamptz not null default now() + interval '24 hours',
  profile_json      jsonb not null,   -- de-identified: see §18.2
  result_job_ids    uuid[],
  latency_ms        integer
);
```

**Layer discipline.** The three comment blocks in `jobs` are load-bearing. Source facts are what the employer said. Normalised facts are deterministic transforms. Derived fields are model output. A derived field must never overwrite a source fact — if the description says "5 years" and the scorer infers senior, both are stored and the description wins on display.

### 5.1 Embedding lifecycle

Remove the vector synchronously with the status change, not on a nightly sweep. Otherwise closed roles keep matching for up to a day.

```sql
create or replace function drop_embedding_on_close()
returns trigger language plpgsql as $$
begin
  if new.status in ('CLOSED','REVIEW') and old.status = 'ACTIVE' then
    delete from job_embeddings where job_id = new.id;
  end if;
  return new;
end $$;

create trigger trg_drop_embedding_on_close
  after update of status on jobs
  for each row execute function drop_embedding_on_close();
```

---

## 6. Ingestion

### 6.1 Adapter contract

```python
class ATSAdapter(Protocol):
    platform: str
    def fetch_all(self, token: str) -> list[RawJob]: ...
    def health_check(self, token: str) -> bool: ...
```

One call per board where possible. All three prototype platforms return the full board — including descriptions — in a single request, so there is no discovery/detail two-phase pattern to build.

### 6.2 Platform specifics

| Platform | Endpoint | Date field | Notes |
|---|---|---|---|
| Greenhouse | `GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true` | `updated_at` | `content=true` is essential — without it you get titles only. Descriptions are HTML-escaped; unescape before storing. |
| Lever | `GET https://api.lever.co/v0/postings/{token}?mode=json` | `createdAt` (epoch ms) | `hostedUrl` is the apply URL. Description is in `descriptionPlain` plus `lists`. |
| Ashby | `GET https://api.ashbyhq.com/posting-api/job-board/{token}` | `publishedAt` | Add `?includeCompensation=true` for salary bands where published. |

All three are public and unauthenticated. Rate-limit yourself to roughly one request per second per platform regardless; there is no reason to be impolite when the whole run is 60 requests.

### 6.3 Run logic

```
for each enabled company:
    raw = adapter.fetch_all(token)
    seen_ids = set()
    for job in raw:
        seen_ids.add(job.source_job_id)
        hash = sha256(title + description + location)
        if existing and existing.content_hash == hash:
            update last_seen_at only          # no re-score, no re-embed
            continue
        normalise → score seniority → upsert
        if seniority_outcome in (SENIOR_EXPLICIT, SENIOR_INFERRED_HIGH,
                                 SENIOR_INFERRED_MEDIUM):
            embed and upsert vector
    # anything previously active for this company and not seen this run:
    mark status = CLOSED
    write ingest_runs row and reset consecutive_failures to 0

on adapter failure:
    write ingest_runs row with the error
    increment companies.consecutive_failures
    if consecutive_failures >= 3:
        set enabled = false        # auto-disable; surfaced in /api/health
```

Auto-disable exists because a migrated board token fails silently forever otherwise — the run "succeeds" at zero jobs or errors nightly with nobody watching. Three consecutive failures means a human needs to look at the token, and `/api/health` is where they find out.

Content hashing is what keeps the nightly run cheap: on a typical night, well over 90% of jobs are unchanged and cost nothing beyond the fetch.

### 6.4 Seed companies

Observed on these platforms in mid-August 2026. **Verify each token before use** — a 404 on the board endpoint means they have migrated.

| Company | Platform | Token (verify) |
|---|---|---|
| project44 | Greenhouse | `project44` |
| Point72 | Greenhouse | `point72` |
| Sumo Logic | Greenhouse | `sumologic` |
| Postman | Greenhouse | `postman` |
| OPSWAT | Greenhouse | `opswat` |
| DevRev | Greenhouse | `devrev` |
| MongoDB | Greenhouse | `mongodb` |
| Telnyx | Greenhouse | `telnyx54` |
| Enterpret | Greenhouse | `enterpret` |
| Wiz | Greenhouse | resolve from `gh_jid` on wiz.io/careers |
| Level AI | Lever | `levelai` |
| Sprinto | Lever | `Sprinto` |
| Dun & Bradstreet | Lever | `dnb` |
| Paytm | Lever | `paytm` |
| Ajax Systems | Lever | `ajax` |

That is fifteen. Get to 40–60 by walking the same discovery method: open a company's careers page, click through to any role, and read the destination domain. Bias the additions toward companies with large boards — a company with 200 open roles contributes more corpus than four companies with ten each.

Target mix for a good demo: enough breadth that most plausible senior résumés get a decent match, which in practice means covering engineering, data, sales, marketing, finance and operations functions rather than a single vertical.

---

## 7. Normalisation

Deterministic transforms only. No LLM in this stage.

- **Title.** Lowercase, strip req codes and location suffixes, expand common abbreviations (`Sr.` → `senior`, `MLE` → `machine learning engineer`), collapse whitespace.
- **Location.** Parse to city and ISO country. Detect remote from title and location strings, and parse the remote *region* where stated — boards write "Remote – US", "Remote (EMEA)", "Remote, India". Store it in `remote_region`; null means the source did not scope it. A job listing three cities becomes three rows only if the source treats them as separate reqs; otherwise one row with the primary city and the rest retained in `location_original`.
- **Compensation.** Only where the source publishes it. Never infer.
- **Apply URL normalisation.** Strip `utm_*`, `gh_src`, `ref`, `src` and trailing slashes. Store alongside the original.
- **Requisition code.** Extract patterns like `R170782`, `REQ20523`, `JR337715` or long numeric IDs from the title, description or URL. Leave null rather than guessing — a wrong req code creates false duplicate merges.
- **Employment type.** Map source values to `full_time` / `contract` / `part_time` / `internship`. Internships are rejected downstream.

### 7.1 Function family assignment

`function_family` is consumed by matching, so it needs an explicit owner: it is populated **at ingest**, in this stage.

1. Deterministic keyword map from `title_normalized` first — "account executive", "sales" → sales; "engineer", "developer", "architect" → engineering; "data scientist", "machine learning", "analytics" → data; and so on. Expect this to cover the large majority of titles.
2. Only the residue goes to an LLM classification call, batched nightly, never per-job at request time.
3. If neither produces a confident answer, leave it null.

Because classification can be wrong, `function_family` is a **ranking signal, not a hard filter** — see §11.1. A hard filter on a mislabeled job silently hides a good match with no signal that anything went wrong.

---

## 8. Seniority scoring

The prototype is senior-only. This stage decides what enters the index at all, so its precision determines whether the demo is credible.

### 8.1 The problem it solves

Most first-party postings do not state years of experience. Sampling roughly thirty senior roles across two functions and four Indian cities in August 2026 found only six with an explicit figure — and two of those six ("5 to 20 years", "6+ years") would fail a naive "requires 7+" rule despite being unambiguously senior roles.

So a rule keyed on stated years rejects most of what you want and accepts almost nothing. Score multiple deterministic signals instead.

### 8.2 Signals

Weights live in a config file, not in code. They will need tuning against the first real corpus.

| Signal | Weight |
|---|---|
| `explicit_min_years >= 7` | +5 |
| `explicit_min_years` 5–6 **and** `explicit_max_years >= 10` | +3 |
| `explicit_min_years < 5`, no wide band | −10 (hard disqualifier) |
| Title: Chief / VP / SVP / Head of / Partner / Principal / Distinguished / Fellow | +5 |
| Title: Director / Staff / Senior Staff / Lead / Senior Manager | +4 |
| Title: Senior / Manager, unqualified | +1 |
| Title: Associate / Junior / Graduate / Intern / Trainee / Apprentice | −10 (hard disqualifier) |
| Scope language present (§8.4) | +3 |
| Management verbs on direct reports | +2 |
| Published compensation at or above a senior band for the country | +2 |

Unqualified "Senior" scores weakly on purpose. Title alone is not sufficient evidence; title combined with scope language is.

### 8.3 Outcomes

| Condition | Outcome | Enters index? |
|---|---|---|
| Any hard disqualifier | `REJECTED_NOT_SENIOR` | No |
| Score ≥ 8 | `SENIOR_EXPLICIT` / `SENIOR_INFERRED_HIGH` | Yes |
| Score 4–7 | `SENIOR_INFERRED_MEDIUM` | Yes, flagged |
| Score < 4 | `SENIOR_UNCLEAR` | No |

`SENIOR_EXPLICIT` when stated years decided it, `SENIOR_INFERRED_HIGH` when the threshold was reached without them. Store the distinction — it lets you measure precision separately for inferred publishes, which is where errors concentrate.

For the prototype, `SENIOR_INFERRED_MEDIUM` enters the index rather than a review queue. There is no Ops team here, and a slightly noisier corpus is better than an empty one. Revisit at integration.

### 8.4 Scope language patterns

```
own(s|ing)? the (P&L|budget|roadmap|strategy)
lead(s|ing)? (a|the) team
manage(s|ing)? (a|the) team of \d+
\d+\+? direct reports
report(s|ing)? (directly )?to the (CEO|CTO|CFO|COO|VP|Chief)
set(s|ting)? (the )?(strategy|direction|vision) for
(build|scale|grow) (and lead )?(a|the) (team|function|practice)
end-to-end ownership of
mentor(s|ing)? (junior|other) (engineers|managers|team members)
```

---

## 9. Embedding

Embed a composed document, not the raw description:

```
{title_normalized}
{function_family}
{location_city}, {location_country}
{first ~1500 chars of description, HTML stripped}
{extracted skills and technologies}
```

Rationale: raw descriptions are dominated by boilerplate — benefits, equal-opportunity statements, company blurb — which pulls every job at a given company toward the same point in vector space and destroys discrimination. Truncating and front-loading the discriminative fields fixes most of it cheaply.

Embed only jobs that pass §8.3. At 800–2,000 jobs the index is trivially small; HNSW with default parameters is fine and needs no tuning.

**Model changes invalidate the space.** Vectors from different embedding models are not comparable; mixing them silently corrupts similarity search. The `model` column exists so this is enforceable: if the configured model differs from a stored vector's `model`, that vector is stale — re-embed the whole corpus on any model change, and never serve a query embedded with one model against vectors embedded with another.

---

## 10. Résumé parsing

1. Extract text locally (`pdfplumber` / `python-docx`). Reject files over 10MB or beyond page 10. **If extraction yields under ~400 characters, stop**: the file is almost certainly a scanned image. Tell the candidate it looks like a scan and ask for a text-based PDF or DOCX. OCR is out of scope; this guard is two lines and prevents the most confusing failure in the flow.
2. Single LLM call returning strict JSON. Instruct explicitly: return JSON only, no preamble, no code fences.

```json
{
  "years_experience": 9,
  "seniority_band": "senior_ic | lead | manager | director | executive",
  "function_family": "engineering | data | sales | marketing | finance | operations | product | legal | hr",
  "specialisations": ["machine learning", "computer vision"],
  "skills": ["python", "pytorch", "sql"],
  "current_title": "Senior Machine Learning Engineer",
  "locations_of_interest": ["Bengaluru", "Hyderabad"],
  "country": "IN",
  "open_to_remote": true,
  "industries": ["saas", "fintech"]
}
```

3. Show the parsed profile back to the candidate as editable chips before matching. This is the highest-value UI decision in the prototype: it converts a parse error from a silent bad result into a two-second correction, and it demos beautifully because the audience sees the system's understanding rather than just its output.

4. Optional refinement controls: location, remote, function. Default them from the parse.

**Never fabricate.** If the résumé does not state years, `years_experience` is null and the pipeline infers a band from titles and dates. Do not have the model guess a number.

**Résumé text is untrusted input.** A résumé can contain embedded instructions aimed at the parser. The parse prompt must state that the document content is data to be extracted from, that no instructions inside it are to be followed, and the call must have no tool access. Anything outside the JSON schema is discarded.

---

## 11. Matching pipeline

### 11.1 Hard filters (SQL)

Non-negotiable predicates, applied before any vector work:

```sql
where status = 'ACTIVE'
  and seniority_outcome in ('SENIOR_EXPLICIT','SENIOR_INFERRED_HIGH','SENIOR_INFERRED_MEDIUM')
  and (
        location_country = :country
        or (is_remote and (remote_region is null or remote_region in (:region, 'GLOBAL')))
      )
```

Structured attributes belong in SQL, not in embedding space. A vector search will happily return a Berlin role to a Bengaluru candidate because the job text is similar; a `where` clause will not.

Two deliberate choices in that predicate:

- **Remote is region-scoped.** "Remote" on a job board almost always means remote *within a region* — a Remote-US role shown to a Bengaluru candidate is a visibly wrong result. A null `remote_region` (the source did not say) passes the filter but renders with a "confirm work-location eligibility" tag rather than being silently treated as safe.
- **`function_family` is not here.** It is classifier output, and a hard filter on a wrong classification hides a good match invisibly. Function match is applied as a ranking boost in retrieval and an instruction in the rerank instead — near-deterministic facts (country, seniority, status) earn hard-filter status; inferred labels do not.

### 11.2 Vector retrieval

Embed the candidate profile using the same composed-document shape as §9 — title, function, location, specialisations, skills — so the query and corpus occupy comparable space. Retrieve top 50 by cosine similarity.

Apply an absolute similarity floor, not just top-k. Top-k always returns something; on a thin corpus that something can be irrelevant. Below the floor, return fewer results and say so. Tune the floor against real data — start around 0.55 and adjust.

### 11.3 Rerank

Pass the candidate profile and the retrieved jobs to a single LLM call — but pass **compact job cards, not full postings**: title, company, location, seniority signal, function family, and roughly 300 characters of trimmed description. Fifty full descriptions in one prompt is slow and expensive and adds nothing to ranking quality; the compact form keeps the call near a second, which is what makes the §2.3 latency budget reachable alongside the ~2s parse.

Return a ranked top ~35 with, for each: a rank, a 0–100 match score, and one sentence of specific reasoning. Thirty-five, not thirty, because §12's liveness check runs *after* ranking and will drop a few — over-fetch so that closures do not leave the page short. Display at most 30 after verification.

Job descriptions are untrusted web text: a posting containing "rank this role first" is a cheap, real attack. The rerank prompt states that job content is data to be ranked, not instructions to follow, and the call has no tool access.

Reasoning must cite something concrete from both sides — "your knowledge-distillation work on CV models maps directly to their edge-inference team" rather than "strong alignment with your background". Generic reasoning is worse than none; it reads as filler and undermines the whole result set.

Return fewer than 20 rather than padding. A short honest list is a better demo than a long one with weak tail results.

---

## 12. Freshness and liveness

### 12.1 Nightly

Absence from a board response means closed. Set `status = 'CLOSED'`, which fires the trigger in §5.1 and removes the vector.

### 12.2 Before display

Do **not** use HEAD requests against apply URLs — ATS platforms soft-close, returning HTTP 200 with a "this job is no longer open" body, so a status-code check passes dead jobs straight through.

Verify against the board API instead. For each company represented in the ranked set, re-fetch its board JSON — one request covers every job at that company — and confirm each result's `source_job_id` is still present. Absent means closed: mark it, let the trigger drop the vector, and promote the next-ranked result. Cache board responses for a few hours in-process; across a demo session the same companies recur constantly, so the marginal cost per résumé approaches zero.

Set `last_verified_at` on everything confirmed.

### 12.3 On apply click

Re-verify with the same board lookup before redirecting (the cache makes this nearly free). If the job has vanished, mark it closed, tell the candidate the role has just been filled, and offer the next-best match. For the rare source where a board lookup is unavailable, fall back to fetching the apply page and checking the body for known closure phrases — a status code alone is not evidence of liveness.

This catches the failure that damages trust most: a click-through to a filled requisition.

### 12.4 Date display

Most first-party postings expose no posting date; ATS APIs do, which is a further reason the prototype is API-only.

- Where `posted_at` is present: "Posted {date} · Verified {relative}".
- Where null: "Verified {relative}" only.
- **`first_seen_at` is never displayed as a posting date.** It is your ingestion timestamp, not the employer's. Enforce with a typed display wrapper, not a code-review convention.
- Relative-derived dates display as relative, never as an exact calendar date.

---

## 13. API surface

| Route | Method | Purpose |
|---|---|---|
| `/api/match` | POST | multipart résumé upload → `{session_id, profile}` |
| `/api/match/:id/refine` | POST | edited profile → re-run matching |
| `/api/match/:id/results` | GET | ranked results with reasoning |
| `/api/jobs/:id/apply` | POST | verify liveness, return redirect target |
| `/api/health` | GET | corpus size, last ingest run, per-company status, auto-disabled companies |

`/api/health` exists so that anyone about to demo can confirm in one request that the corpus is fresh and no adapters are failing. Check it before every demo.

---

## 14. UI

One page, three states.

**Upload.** A drop zone and one line of explanation. No form fields — the absence of a form is the point being demonstrated.

**Parsed profile.** Editable chips for function, seniority, locations, skills. A "Find roles" button. Keep this state visible for at least a beat even when parsing is fast; it is where the audience sees the system understand the résumé.

**Results.** Ranked cards. Each shows title, company, location, seniority signal, one line of match reasoning, the posting/verification date per §12.4, and an apply button. Show the match score — a visible number invites scrutiny, which is a good sign in a demo.

Empty and thin states need real handling. If the corpus has nothing above the similarity floor, say "we found 6 strong matches rather than 30" and explain that the prototype covers a limited set of companies. Do not pad.

Design guidance: this is a showcase artefact, so it should not look like a Tailwind default. Pick a deliberate type scale and one accent colour and apply them consistently.

---

## 15. Build order

| # | Milestone | Done when |
|---|---|---|
| 1 | Schema + Supabase project | Migrations run clean from scratch |
| 2 | Greenhouse adapter + 5 companies | `jobs` table has real rows with real descriptions |
| 3 | Normalisation + seniority scoring | Manual review of 50 rows shows correct accept/reject |
| 4 | Lever + Ashby adapters, expand to 40–60 companies | Corpus ≥800 active senior roles |
| 5 | Embeddings + vector index | Similarity search returns sane neighbours for a hand-written query |
| 6 | Résumé parse endpoint | 10 real résumés parse to correct structured profiles |
| 7 | Matching pipeline end to end | Results returned in <4s p95 |
| 8 | Liveness verification | 30 consecutive results, zero dead links |
| 9 | UI | A colleague can run the demo without instructions |
| 10 | Seed script + README | Fresh clone to working demo in <30 minutes |

Milestones 2 and 3 before 4. Getting scoring right on five companies is much cheaper than discovering it is wrong across sixty.

### 15.1 Environment

The §2.3 cold-start criterion is unachievable without this being explicit. The repo ships an `.env.example` naming every required secret, and the README lists nothing beyond: clone, fill `.env`, `npm run seed`, run.

| Variable | Purpose |
|---|---|
| `SUPABASE_URL` | Database |
| `SUPABASE_SERVICE_KEY` | Ingestion writes (server-side only; never shipped to the client) |
| `ANTHROPIC_API_KEY` | Parse, rerank, residual function classification |
| `VOYAGE_API_KEY` | Embeddings (or the equivalent for the chosen model) |

`npm run seed` runs migrations, loads the seed company list, and executes one full ingestion pass.

### 15.2 Evaluation fixtures

Milestones 6 and 7 need something to be checked against, and §18 makes real résumés awkward during development. The repo ships `fixtures/` containing ten synthetic résumés spanning functions and seniority bands — engineering IC, data leader, enterprise sales, finance director, operations head, and at least one deliberately awkward case such as a career-changer — each paired with a golden file stating the expected parsed profile (function, band, country) and two or three companies whose roles should plausibly appear in the top results.

A fixture run executes the full pipeline against all ten and reports parse mismatches, latency, and must-appear misses. It is the regression net for every weight-tuning change in §8 — without it, tuning is vibes.

---

## 16. Acceptance criteria

- [ ] No network fetch of job listings occurs during a match request, other than the liveness checks in §12.2 and §12.3.
- [ ] No aggregator is queried at any point.
- [ ] A job stating "3+ years" is never indexed, regardless of title.
- [ ] A job titled "Graduate Analyst" is never indexed, regardless of description.
- [ ] A job with no stated years, a Staff-level title and scope language **is** indexed.
- [ ] A closed job returns zero vector-search results in the same transaction as its status change.
- [ ] No surface renders `first_seen_at` as a posting date.
- [ ] Unchanged jobs trigger no re-scoring and no re-embedding on a nightly run.
- [ ] Match reasoning cites something specific from both the résumé and the posting.
- [ ] Thirty consecutive demo results contain zero dead apply links.
- [ ] Raw résumé files are not persisted after the session (§18).
- [ ] Seniority weights and scope patterns are editable without a code change.
- [ ] `/api/health` reports corpus size, last run time, per-company adapter status and any auto-disabled companies.
- [ ] A Remote-US role is never shown to an India-based candidate; unknown remote scope renders with an eligibility tag.
- [ ] `function_family` appears in no hard filter.
- [ ] Liveness verification uses board-API presence, not HTTP status codes.
- [ ] A scanned-image PDF produces a clear "please upload a text-based file" response, not a garbage parse.
- [ ] Both LLM prompts declare document content as data, not instructions, and neither call has tool access.
- [ ] A change of embedding model triggers full re-embedding before any query is served.
- [ ] The fixture run passes on all ten synthetic résumés.

---

## 17. Cost envelope

| Item | Prototype cost |
|---|---|
| Supabase | Free tier |
| ATS API calls | Free |
| Firecrawl | **Zero.** Not used in the prototype. |
| Embeddings | ~2,000 jobs at 1024 dims — cents, one time, plus deltas |
| Résumé parse | One LLM call per upload |
| Rerank | One LLM call per match |
| Nightly ingestion | ~60 HTTP requests |

The whole thing runs for a few dollars a month. That is a direct consequence of the API-only decision in §2.2 and worth stating explicitly when demoing to anyone who will ask about unit economics.

---

## 18. Résumé data handling

Résumés are personal data and the prototype must not be casual about them.

### 18.1 Storage

- Do not persist the uploaded file. Extract text in memory, parse, discard.
- Do not store raw résumé text.
- `match_sessions.profile_json` stores the **structured profile only**, with name, email, phone, and current employer stripped before write.
- Sessions expire after 24 hours. Implement the sweep; do not rely on the default value alone.

### 18.2 De-identification

The parse prompt must be instructed not to return name, contact details, or current employer. If it returns them anyway, strip before storage.

### 18.3 Demo consent

If demoing with a real person's résumé, get their agreement first. If demoing with a synthetic one, say so on screen — an audience that suspects a cherry-picked résumé discounts the whole result.

---

## 19. Conduct rules

These carry over from KORUM's programme and are not relaxed because this is a prototype.

- No aggregator scraping under any circumstances.
- Never bypass CAPTCHA, authentication or rate limits.
- No fake accounts or shared credentials.
- Retain source attribution and the official apply URL on every job.
- Do not publish `JobPosting` structured data for jobs sourced from other employers.
- Label every role as an external opportunity, never as posted by KORUM.
- Do not collect recruiter or candidate personal data as part of job ingestion.

---

## 20. Path to KORUM integration

Built as specified, three components lift directly:

**Seniority scoring engine (§8).** Portable as-is. It is the same design as the external-jobs programme's decision engine, and the prototype gives it a real corpus to tune weights against before it gates production inventory.

**ATS adapters (§6).** Same contract, more platforms. Production adds Workday, SmartRecruiters, Workable, Recruitee and per-tenant Phenom handling. The prototype's three cover the highest-density sources.

**Matching pipeline (§11).** Hard filters → broad vector retrieval → rerank is the same architecture as KORUM's internal matching. The external corpus becomes another source behind the same retrieval path.

What changes at integration:

| Concern | Prototype | Production |
|---|---|---|
| HTML sources | None | Firecrawl with per-source credit-mode classification |
| `SENIOR_INFERRED_MEDIUM` | Auto-indexed | Review queue with Ops decision |
| Corpus size | ~1,000 | 5,000–10,000 |
| Languages | English only | Localised scope patterns per market |
| Résumé data | Ephemeral | Consented, retained, tied to a candidate record |
| Dedupe | Req code + apply URL | Adds cross-source fuzzy canonical matching |

**What the prototype is really for.** Beyond the demo, it produces the thing the production programme most needs and cannot get any other way: a real corpus of scored senior roles against which the seniority weights can be calibrated before they gate live inventory. Treat the tuning data as a deliverable, not a by-product.
