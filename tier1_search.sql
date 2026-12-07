-- ============================================================================
-- Tier 1 hybrid search (spec v0.2 C6, Tier 1 steps 5 and 7)
-- ============================================================================
-- Run in the Supabase SQL editor. Safe to re-run (create or replace / if not exists).
-- Step 7 added: rejected transcripts drop out of search, search_log.user_email, eval_runs.
--
-- Both functions fuse two rankings with Reciprocal Rank Fusion (k = 60):
--   keyword  ts_rank_cd over search_tsv, query given as a tsquery string built in Python
--            from the question's content words, OR-ed with prefix matching ('palm:* | oil:*')
--   vector   cosine distance over the Voyage voyage-3-lite embedding, only candidates with
--            similarity >= min_similarity (0.3, as in the old search_interviews)
-- score = 1/(k + keyword_rank) + 1/(k + vector_rank); a result found by both ranks first.
-- Either input may be empty/null: keyword-only or vector-only search still works, and the
-- caller logs which path ran.
--
-- Defaults follow the spec: synthetic experts are excluded, and so are people whose only
-- calls are discovery calls (spec v0.2 C5: interest in a commodity as a buyer of research
-- isn't expertise in it).
--
-- Access: the new tables have RLS on and no anon policies. These functions run as the
-- caller (security invoker) and EXECUTE is granted to service_role only, so they can be
-- called with the secret key from server-side code, never with the publishable key.
-- Demo mode (2026-12-04): synthetic_only = true searches the synthetic test calls and nothing
-- else, so a demo never shows real interview data. The functions gained a parameter, so the
-- old signatures are dropped first (otherwise PostgREST sees two candidates).
-- ============================================================================

drop function if exists search_experts_hybrid(text, vector, int, boolean, boolean, float, int);
drop function if exists search_claims_hybrid(text, vector, uuid[], int, boolean, float, int);

create or replace function search_experts_hybrid(
  query_tsquery     text,
  query_embedding   vector(512),
  match_count       int     default 5,
  include_discovery boolean default false,
  include_synthetic boolean default false,
  min_similarity    float   default 0.3,
  rrf_k             int     default 60,
  synthetic_only    boolean default false
)
returns table (
  expert_id      uuid,
  full_name      text,
  organisation   text,
  current_title  text,
  seniority      text,
  score          float,
  keyword_rank   int,
  vector_rank    int,
  similarity     float,
  discovery_only boolean
)
language sql stable
as $$
  with eligible as (
    select e.id,
           not exists (select 1 from engagement_experts ee
                       join engagements g on g.id = ee.engagement_id
                       where ee.expert_id = e.id and g.kind <> 'discovery') as discovery_only
    from experts e
    where e.deleted_at is null and e.is_active
      and (include_synthetic or synthetic_only or not e.is_synthetic)
      and (not synthetic_only or e.is_synthetic)
      -- at least one call whose transcript a reviewer hasn't rejected
      and exists (select 1 from engagement_experts ee
                  join transcripts t on t.engagement_id = ee.engagement_id
                  where ee.expert_id = e.id and t.state <> 'rejected')
  ),
  pool as (
    select * from eligible where include_discovery or not discovery_only
  ),
  vec as (
    select e.id, 1 - (e.profile_embedding <=> query_embedding) as sim,
           row_number() over (order by e.profile_embedding <=> query_embedding) as r
    from experts e join pool p on p.id = e.id
    where query_embedding is not null and e.profile_embedding is not null
      and 1 - (e.profile_embedding <=> query_embedding) >= min_similarity
  ),
  kw as (
    select e.id,
           row_number() over (order by ts_rank_cd(e.search_tsv, to_tsquery('simple', query_tsquery)) desc) as r
    from experts e join pool p on p.id = e.id
    where coalesce(query_tsquery, '') <> ''
      and e.search_tsv @@ to_tsquery('simple', query_tsquery)
  ),
  fused as (
    select coalesce(v.id, k.id) as id, k.r as kr, v.r as vr, v.sim,
           coalesce(1.0 / (rrf_k + k.r), 0) + coalesce(1.0 / (rrf_k + v.r), 0) as score
    from vec v full outer join kw k on k.id = v.id
  )
  select e.id, e.full_name, o.name, e.current_title, e.seniority,
         f.score::float, f.kr::int, f.vr::int, f.sim::float, p.discovery_only
  from fused f
  join experts e on e.id = f.id
  join pool p on p.id = f.id
  left join organisations o on o.id = e.current_org_id
  order by f.score desc, f.sim desc nulls last
  limit match_count
$$;


create or replace function search_claims_hybrid(
  query_tsquery   text,
  query_embedding vector(512),
  expert_ids      uuid[]  default null,     -- restrict to these experts (null = all)
  match_count     int     default 20,
  include_synthetic boolean default false,
  min_similarity  float   default 0.3,
  rrf_k           int     default 60,
  synthetic_only  boolean default false
)
returns table (
  claim_id         uuid,
  expert_id        uuid,
  claim_text       text,
  kind             claim_kind,
  is_falsifiable   boolean,
  horizon_end      date,
  horizon_source   horizon_source,
  observed_at      date,
  review_state     review_state,
  score            float,
  keyword_rank     int,
  vector_rank      int,
  similarity       float
)
language sql stable
as $$
  with pool as (
    select c.* from claims c
    join transcripts t on t.id = c.transcript_id
    where c.review_state <> 'rejected' and t.state <> 'rejected'
      and (include_synthetic or synthetic_only or not t.is_synthetic)
      and (not synthetic_only or t.is_synthetic)
      and (expert_ids is null or c.expert_id = any(expert_ids))
  ),
  vec as (
    select c.id, 1 - (c.embedding <=> query_embedding) as sim,
           row_number() over (order by c.embedding <=> query_embedding) as r
    from pool c
    where query_embedding is not null and c.embedding is not null
      and 1 - (c.embedding <=> query_embedding) >= min_similarity
  ),
  kw as (
    select c.id,
           row_number() over (order by ts_rank_cd(c.search_tsv, to_tsquery('simple', query_tsquery)) desc) as r
    from pool c
    where coalesce(query_tsquery, '') <> ''
      and c.search_tsv @@ to_tsquery('simple', query_tsquery)
  ),
  fused as (
    select coalesce(v.id, k.id) as id, k.r as kr, v.r as vr, v.sim,
           coalesce(1.0 / (rrf_k + k.r), 0) + coalesce(1.0 / (rrf_k + v.r), 0) as score
    from vec v full outer join kw k on k.id = v.id
  )
  select c.id, c.expert_id, c.claim_text, c.kind, c.is_falsifiable, c.horizon_end,
         c.horizon_source, c.observed_at, c.review_state,
         f.score::float, f.kr::int, f.vr::int, f.sim::float
  from fused f join claims c on c.id = f.id
  order by f.score desc, f.sim desc nulls last
  limit match_count
$$;


revoke execute on function search_experts_hybrid(text, vector, int, boolean, boolean, float, int, boolean) from public, anon, authenticated;
revoke execute on function search_claims_hybrid(text, vector, uuid[], int, boolean, float, int, boolean) from public, anon, authenticated;
grant execute on function search_experts_hybrid(text, vector, int, boolean, boolean, float, int, boolean) to service_role;
grant execute on function search_claims_hybrid(text, vector, uuid[], int, boolean, float, int, boolean) to service_role;

-- search_log gets a column for the question's settings, so ratings can be split by them later,
-- and (step 7) the signed-in user who asked
alter table search_log add column if not exists options jsonb;
alter table search_log add column if not exists user_email text;

-- ---------------------------------------------------------------------------
-- Step 7: eval history (the weekly retrieval eval on Modal writes one row per run)
-- ---------------------------------------------------------------------------
create table if not exists eval_runs (
  id          uuid primary key default gen_random_uuid(),
  suite       text not null,                -- e.g. retrieval@tier1
  passed      int not null,
  total       int not null,
  metrics     jsonb not null default '{}',  -- averages and per-question results
  ok          boolean not null,             -- met the pass bar fixed before the first run
  run_at      timestamptz not null default now()
);
create index if not exists eval_runs_suite_idx on eval_runs(suite, run_at desc);
alter table eval_runs enable row level security;
