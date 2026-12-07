-- ============================================================================
-- User-defined eval questions (Ops dashboard > Weekly eval > Your questions)
-- ============================================================================
-- Run in the Supabase SQL editor. Safe to re-run.
-- Each question is a search question plus the experts who SHOULD come back for it.
-- The Monday eval runs every active, non-synthetic question next to the built-in seven
-- and reports them separately (metrics.custom). Synthetic ones (added in demo mode)
-- only run when someone presses "Try now" in the demo.
create table if not exists eval_questions (
  id                  uuid primary key default gen_random_uuid(),
  query               text not null,
  expected_expert_ids uuid[] not null default '{}',
  is_synthetic        boolean not null default false,
  active              boolean not null default true,
  created_by          text,
  created_at          timestamptz not null default now()
);
alter table eval_questions enable row level security;
