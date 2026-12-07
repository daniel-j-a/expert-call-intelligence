-- ============================================================================
-- Forecast outcomes: claim_resolutions (spec v0.2 §3.13, Tier 1 manual resolution §14.3)
-- ============================================================================
-- Run in the Supabase SQL editor. Safe to re-run.
--
-- Tier 1 resolves by hand: an analyst checks a confirmed forecast whose horizon has passed
-- against public data, records the outcome, the evidence and (where one exists) what the
-- consensus said at the time of the call. A resolution entered by a person is the human
-- acceptance the spec requires, so it is stored as review_state 'accepted' with who made it.
-- Automated resolution (Tier 2) will write 'pending' rows that go through the review queue.
--
-- Scoring follows the spec: held 1.0, partially held 0.5, failed 0.0; unresolvable and
-- expired_no_data carry no score. beat_baseline = score - baseline_score, clipped to [0,1].
-- ============================================================================

do $$ begin
  create type resolution_outcome as enum ('held','partially_held','failed','unresolvable','expired_no_data');
exception when duplicate_object then null; end $$;

create table if not exists claim_resolutions (
  id             uuid primary key default gen_random_uuid(),
  claim_id       uuid not null references claims(id) on delete cascade,
  outcome        resolution_outcome not null,
  score          numeric(4,3),          -- 1.0 held, 0.5 partial, 0.0 failed, null otherwise
  baseline_kind  text,                  -- official_forecast | futures_curve | no_change | expert_consensus
  baseline_value numeric,               -- what the baseline said at observed_at, if numeric
  baseline_score numeric(4,3),          -- the baseline scored with the same tolerance rule
  beat_baseline  numeric(4,3),          -- score - baseline_score, clipped to [0,1]; null if no baseline
  method         text not null default 'analyst_manual',   -- external_data | expert_consensus | analyst_manual
  evidence       jsonb not null default '{}',              -- source_url, observed_value, observed_on, note
  tolerance_note text,                  -- which tolerance rule was applied and how
  resolved_on    date not null default current_date,
  agent_run_id   uuid references agent_runs(id),
  review_state   review_state not null default 'pending',
  reviewed_by    text,
  created_at     timestamptz not null default now(),
  updated_at     timestamptz not null default now(),
  unique (claim_id),
  check (score is null or score in (0, 0.5, 1)),
  check (baseline_score is null or baseline_score in (0, 0.5, 1))
);
create index if not exists claim_resolutions_state_idx on claim_resolutions(review_state);

-- Same access model as the other Tier 1 tables: RLS on, no anon policies, secret key only
alter table claim_resolutions enable row level security;
