-- ============================================================================
-- Tier 1 schema (spec v0.2 sections 3 and 14)
-- ============================================================================
-- Run once in the Supabase SQL editor. Safe to re-run: every statement is
-- "if not exists" / "or replace". Nothing here changes or drops the existing
-- `interviews` table, so the current search app keeps working.
--
-- Tier 1 departures from spec section 3 (see section 14): embeddings are 512-dim
-- (Voyage voyage-3-lite), taxonomy path is text not ltree, no consent/referral/
-- resolution tables yet, transcript text is stored in the table (internal only,
-- no sanitisation).
--
-- Access: RLS is ON for every table and there are NO anon policies. Everything is
-- read and written server-side with the Supabase secret key, which bypasses RLS.
-- The publishable key in the scripts can't read these tables.
-- ============================================================================

create extension if not exists pgcrypto;
create extension if not exists vector;
create extension if not exists pg_trgm;

do $$ begin
  create type taxonomy_kind as enum ('commodity','derivative','value_chain_position','function',
    'region','thematic','organisation_type','regulation_certification');
exception when duplicate_object then null; end $$;
do $$ begin
  create type claim_kind as enum ('fact','estimate','forecast','mechanism','opinion');
exception when duplicate_object then null; end $$;
do $$ begin
  create type review_state as enum ('pending','in_review','accepted','rejected','escalated');
exception when duplicate_object then null; end $$;
do $$ begin
  create type engagement_kind as enum ('direct','opinion','counsel','internal','discovery');
exception when duplicate_object then null; end $$;
do $$ begin
  create type horizon_source as enum ('stated','inferred','confirmed');
exception when duplicate_object then null; end $$;

-- ---------------------------------------------------------------------------
-- Taxonomy: stable ids, hierarchy by parent_id and a slash-delimited path
-- ---------------------------------------------------------------------------
create table if not exists taxonomy_nodes (
  id          uuid primary key default gen_random_uuid(),
  kind        taxonomy_kind not null,
  parent_id   uuid references taxonomy_nodes(id),
  label       text not null,
  path        text not null,                 -- e.g. 'Oilseeds/Palm Oil/Crude palm oil (CPO)'
  synonyms    text[] not null default '{}',
  is_active   boolean not null default true,
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now(),
  unique (kind, path)
);
create index if not exists taxonomy_nodes_parent_idx on taxonomy_nodes(parent_id);
create index if not exists taxonomy_nodes_label_trgm on taxonomy_nodes using gin (label gin_trgm_ops);

-- ---------------------------------------------------------------------------
-- Organisations and experts
-- ---------------------------------------------------------------------------
create table if not exists organisations (
  id            uuid primary key default gen_random_uuid(),
  name          text not null unique,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now()
);

create table if not exists experts (
  id                uuid primary key default gen_random_uuid(),
  full_name         text not null,
  current_org_id    uuid references organisations(id),
  current_title     text,
  seniority         text,
  is_active         boolean not null default true,
  is_synthetic      boolean not null default false,
  profile_summary   text,
  profile_embedding vector(512),
  search_doc        text,                    -- profile + interview notes, for keyword search
  search_tsv        tsvector generated always as (to_tsvector('simple', coalesce(search_doc,''))) stored,
  deleted_at        timestamptz,
  created_at        timestamptz not null default now(),
  updated_at        timestamptz not null default now(),
  unique (full_name, current_org_id)
);
create index if not exists experts_tsv_idx on experts using gin (search_tsv);
create index if not exists experts_emb_idx on experts using hnsw (profile_embedding vector_cosine_ops);

-- ---------------------------------------------------------------------------
-- Engagements (calls) and transcripts
-- ---------------------------------------------------------------------------
create table if not exists engagements (
  id            uuid primary key default gen_random_uuid(),
  kind          engagement_kind not null,
  call_date     date,
  title         text,
  created_at    timestamptz not null default now()
);

create table if not exists engagement_experts (
  engagement_id uuid not null references engagements(id) on delete cascade,
  expert_id     uuid not null references experts(id),
  role          text not null default 'respondent',
  primary key (engagement_id, expert_id)
);

create table if not exists transcripts (
  id                  uuid primary key default gen_random_uuid(),
  engagement_id       uuid references engagements(id) on delete cascade,
  legacy_interview_id text unique,           -- EX001.. / SYN001..
  source              text not null default 'drive',
  source_file_id      text,                  -- Google Drive file id
  source_filename     text,
  content_hash        text unique,           -- sha256 of the file, for dedupe
  language            char(2),
  text                text,                  -- internal-only Tier 1: full text kept here
  profile_jsonb       jsonb,                 -- tag/profile extraction (former silver JSON)
  state               text not null default 'received',
    -- received | converting | extracting | review | live | quarantined
  quarantine_reason   text,
  is_synthetic        boolean not null default false,
  created_at          timestamptz not null default now(),
  updated_at          timestamptz not null default now()
);
create index if not exists transcripts_state_idx on transcripts(state);

-- ---------------------------------------------------------------------------
-- Coverage (demonstrated, from tags on expert calls; discovery calls excluded)
-- ---------------------------------------------------------------------------
create table if not exists expert_coverage (
  id                   uuid primary key default gen_random_uuid(),
  expert_id            uuid not null references experts(id) on delete cascade,
  node_id              uuid not null references taxonomy_nodes(id),
  confidence           numeric(4,3),
  evidence             text,
  source_transcript_id uuid references transcripts(id) on delete set null,
  updated_at           timestamptz not null default now(),
  unique (expert_id, node_id)
);
create index if not exists expert_coverage_node_idx on expert_coverage(node_id);

-- ---------------------------------------------------------------------------
-- Agent runs (lineage) and the review queue
-- ---------------------------------------------------------------------------
create table if not exists agent_runs (
  id             uuid primary key default gen_random_uuid(),
  agent          text not null,              -- convert | profile | claims | embed | pipeline
  version        text not null,              -- prompt/version tag
  model          text,
  trigger_ref    text,                       -- transcript id, file id, cron name
  input_tokens   int,
  output_tokens  int,
  cost_usd       numeric(10,6),
  latency_ms     int,
  state          text not null default 'running',   -- running | succeeded | failed
  error          text,
  started_at     timestamptz not null default now(),
  ended_at       timestamptz
);

-- ---------------------------------------------------------------------------
-- Claims
-- ---------------------------------------------------------------------------
create table if not exists claims (
  id                    uuid primary key default gen_random_uuid(),
  transcript_id         uuid not null references transcripts(id) on delete cascade,
  expert_id             uuid references experts(id),
  engagement_id         uuid references engagements(id),
  claim_text            text not null,
  verbatim_span         text,
  kind                  claim_kind not null,
  is_falsifiable        boolean not null default false,
  polarity              text check (polarity in ('assertive','hedged','speculative')),
  stated_confidence     text,
  subject_entity        text,
  quantity_value        numeric,
  quantity_unit         text,
  quantity_basis        text,
  horizon_start         date,
  horizon_end           date,
  horizon_source        horizon_source,
  observed_at           date,
  language              char(2),
  sensitivity           text not null default 'standard',
  extraction_confidence numeric(4,3),
  embedding             vector(512),
  search_tsv            tsvector generated always as
                          (to_tsvector('simple', coalesce(claim_text,'') || ' ' || coalesce(subject_entity,''))) stored,
  agent_run_id          uuid references agent_runs(id),
  review_state          review_state not null default 'pending',
  reviewed_by           text,
  reviewed_at           timestamptz,
  created_at            timestamptz not null default now()
);
create index if not exists claims_transcript_idx on claims(transcript_id);
create index if not exists claims_expert_idx on claims(expert_id);
create index if not exists claims_horizon_idx on claims(horizon_end) where is_falsifiable;
create index if not exists claims_review_idx on claims(review_state) where review_state = 'pending';
create index if not exists claims_tsv_idx on claims using gin (search_tsv);
create index if not exists claims_emb_idx on claims using hnsw (embedding vector_cosine_ops);

create table if not exists claim_taxonomy (
  claim_id   uuid not null references claims(id) on delete cascade,
  node_id    uuid not null references taxonomy_nodes(id),
  weight     numeric(4,3) not null default 1.0,
  primary key (claim_id, node_id)
);
create index if not exists claim_taxonomy_node_idx on claim_taxonomy(node_id);

create table if not exists review_queue (
  id             uuid primary key default gen_random_uuid(),
  item_type      text not null,   -- claim | extraction | transcript
  item_id        uuid not null,
  reason         text,
  priority       smallint not null default 3,
  assigned_to    text,
  state          review_state not null default 'pending',
  sla_due_at     timestamptz,
  opened_at      timestamptz not null default now(),
  closed_at      timestamptz,
  decision_note  text,
  unique (item_type, item_id)
);
create index if not exists review_queue_open_idx on review_queue(state, priority, sla_due_at)
  where state in ('pending','in_review');

-- ---------------------------------------------------------------------------
-- Search log (every question, which search path served it, and the rating)
-- ---------------------------------------------------------------------------
create table if not exists search_log (
  id             uuid primary key default gen_random_uuid(),
  query          text not null,
  search_path    text not null,             -- hybrid | vector | keyword | keyword (vector failed)
  result_ids     uuid[] not null default '{}',
  matched_by     jsonb,                      -- e.g. {"both":3,"vector":1,"keyword":1}
  latency_ms     int,
  answer_cost_usd numeric(10,6),
  rating         smallint check (rating in (-1, 1)),
  created_at     timestamptz not null default now()
);
create index if not exists search_log_created_idx on search_log(created_at desc);

-- ---------------------------------------------------------------------------
-- RLS on, no anon policies (server-side secret key only)
-- ---------------------------------------------------------------------------
alter table taxonomy_nodes     enable row level security;
alter table organisations      enable row level security;
alter table experts            enable row level security;
alter table engagements        enable row level security;
alter table engagement_experts enable row level security;
alter table transcripts        enable row level security;
alter table expert_coverage    enable row level security;
alter table agent_runs         enable row level security;
alter table claims             enable row level security;
alter table claim_taxonomy     enable row level security;
alter table review_queue       enable row level security;
alter table search_log         enable row level security;
