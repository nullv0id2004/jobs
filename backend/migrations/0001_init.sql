-- 0001_init.sql — Résumé-to-Roles prototype schema (blueprint §5)
create extension if not exists vector;

-- companies -------------------------------------------------------
create table if not exists companies (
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
create table if not exists jobs (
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

create index if not exists jobs_active_senior on jobs (status, seniority_outcome)
  where status = 'ACTIVE';
create index if not exists jobs_country on jobs (location_country) where status = 'ACTIVE';
create index if not exists jobs_req on jobs (company_id, external_req_id)
  where external_req_id is not null;
create index if not exists jobs_apply_norm on jobs (apply_url_normalized) where status = 'ACTIVE';

-- embeddings ------------------------------------------------------
create table if not exists job_embeddings (
  job_id      uuid primary key references jobs(id) on delete cascade,
  embedding   vector(1024) not null,
  model       text not null,
  created_at  timestamptz not null default now()
);

create index if not exists job_embeddings_hnsw on job_embeddings
  using hnsw (embedding vector_cosine_ops);

-- ingestion observability ----------------------------------------
create table if not exists ingest_runs (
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

-- match sessions (ephemeral; blueprint §18) -----------------------
create table if not exists match_sessions (
  id                uuid primary key default gen_random_uuid(),
  created_at        timestamptz not null default now(),
  expires_at        timestamptz not null default now() + interval '24 hours',
  profile_json      jsonb not null,   -- de-identified: see §18.2
  result_job_ids    uuid[],
  latency_ms        integer
);

-- §5.1 embedding lifecycle: drop vector synchronously on close ----
create or replace function drop_embedding_on_close()
returns trigger language plpgsql as $$
begin
  if new.status in ('CLOSED','REVIEW') and old.status = 'ACTIVE' then
    delete from job_embeddings where job_id = new.id;
  end if;
  return new;
end $$;

drop trigger if exists trg_drop_embedding_on_close on jobs;
create trigger trg_drop_embedding_on_close
  after update of status on jobs
  for each row execute function drop_embedding_on_close();

-- migration bookkeeping ------------------------------------------
create table if not exists schema_migrations (
  filename    text primary key,
  applied_at  timestamptz not null default now()
);
