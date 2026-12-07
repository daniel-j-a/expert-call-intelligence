-- ============================================================================
-- Disagreement spotting: claim_links (spec v0.2 §3.12, §4.4 Triangulation)
-- ============================================================================
-- Run in the Supabase SQL editor. Safe to re-run.
--
-- For a claim, find related claims from OTHER experts (shared commodity or regulation, or
-- close in meaning), have Claude classify each pair, and store the result here.
-- Contradictions go to the review queue as leads (spec: "treat these alerts as leads, not
-- errors"); a reviewer accepts (real disagreement) or rejects (false alarm).
--
-- Departures from the spec, both small:
--   - 'unrelated' is also stored, so a pair is never classified (and paid for) twice; the UI
--     hides it. The spec only stores the five meaningful kinds.
--   - one row per pair of claims (either direction), not per (pair, kind).
--   - settle_by: for a confident contradiction, what observation would settle it (§4.4 asks
--     for it in the model output; here it gets its own column).
-- ============================================================================

do $$ begin
  create type claim_link_kind as enum ('corroborates','contradicts','refines','supersedes','duplicates','unrelated');
exception when duplicate_object then null; end $$;

create table if not exists claim_links (
  id            uuid primary key default gen_random_uuid(),
  from_claim_id uuid not null references claims(id) on delete cascade,   -- the claim being triangulated
  to_claim_id   uuid not null references claims(id) on delete cascade,   -- the existing claim it was compared with
  kind          claim_link_kind not null,
  confidence    numeric(4,3),
  rationale     text,
  settle_by     text,
  agent_run_id  uuid references agent_runs(id),
  review_state  review_state not null default 'pending',
  reviewed_by   text,
  reviewed_at   timestamptz,
  created_at    timestamptz not null default now(),
  check (from_claim_id <> to_claim_id)
);
create unique index if not exists claim_links_pair_idx
  on claim_links (least(from_claim_id, to_claim_id), greatest(from_claim_id, to_claim_id));
create index if not exists claim_links_from_idx on claim_links(from_claim_id);
create index if not exists claim_links_to_idx   on claim_links(to_claim_id);
create index if not exists claim_links_kind_idx on claim_links(kind) where kind <> 'unrelated';

alter table claim_links enable row level security;


-- Candidates for one claim (§4.4 step 1): other experts' live claims from the same world
-- (synthetic with synthetic, real with real), said within 24 months of each other, that either
-- share a commodity (same top-level category) or regulation tag, or are close in meaning.
-- Discovery calls are left out on both sides. Ordered by meaning similarity. Pairs already
-- classified are left out.
create or replace function claim_link_candidates(
  p_claim         uuid,
  match_count     int   default 15,
  months          int   default 24,
  min_similarity  float default 0.35,
  untagged_min    float default 0.6
)
returns table (claim_id uuid, similarity float, shared_subject boolean)
language sql stable
as $$
  with me as (
    select c.id, c.expert_id, c.embedding, t.is_synthetic,
           coalesce(c.observed_at, g.call_date) as said_on
    from claims c
    join transcripts t on t.id = c.transcript_id
    left join engagements g on g.id = c.engagement_id
    where c.id = p_claim and g.kind is distinct from 'discovery'
  ),
  my_subjects as (
    select case when n.kind = 'commodity' then 'c:' || split_part(n.path, '/', 1)
                else 'r:' || n.path end as subj
    from claim_taxonomy ct join taxonomy_nodes n on n.id = ct.node_id
    where ct.claim_id = p_claim and n.kind in ('commodity', 'derivative', 'regulation_certification')
  ),
  pool as (
    select c.id, 1 - (c.embedding <=> me.embedding) as sim,
           exists (select 1 from claim_taxonomy ct join taxonomy_nodes n on n.id = ct.node_id
                   where ct.claim_id = c.id
                     and n.kind in ('commodity', 'derivative', 'regulation_certification')
                     and (case when n.kind = 'commodity' then 'c:' || split_part(n.path, '/', 1)
                               else 'r:' || n.path end) in (select subj from my_subjects)) as shared
    from me
    join claims c on c.id <> me.id and c.expert_id is distinct from me.expert_id
    join transcripts t on t.id = c.transcript_id
    left join engagements g on g.id = c.engagement_id
    where c.review_state <> 'rejected' and t.state <> 'rejected'
      and g.kind is distinct from 'discovery'          -- customer-research calls aren't market claims
      and t.is_synthetic = me.is_synthetic
      and c.embedding is not null and me.embedding is not null
      and (me.said_on is null or coalesce(c.observed_at, g.call_date) is null
           or abs(coalesce(c.observed_at, g.call_date) - me.said_on) <= months * 31)
      and not exists (select 1 from claim_links l
                      where (l.from_claim_id = me.id and l.to_claim_id = c.id)
                         or (l.from_claim_id = c.id and l.to_claim_id = me.id))
  )
  select id, sim::float, shared from pool
  where (shared and sim >= min_similarity) or sim >= untagged_min
  order by sim desc
  limit match_count
$$;

revoke execute on function claim_link_candidates(uuid, int, int, float, float) from public, anon, authenticated;
grant execute on function claim_link_candidates(uuid, int, int, float, float) to service_role;
