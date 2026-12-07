-- ============================================================================
-- Experts directory and profile (spec v0.2 §3.4, §3.5, §3.8, adapted for Tier 1)
-- ============================================================================
-- Run in the Supabase SQL editor. Safe to re-run.
--
-- Adds:
--   experts            location, LinkedIn, languages, analyst notes, do-not-use, open to Counsel
--   expert_coverage    "claimed" expertise next to the existing "from calls" tags (spec §3.5):
--                      level 0-3, source, who and when. Pipeline writes never touch these columns.
--   expert_employment_history   (spec §3.4) source: manual | transcript | linkedin_pdf | cv | vendor
--   engagements        service line status, schedule, lead analyst, client, Counsel placement
--                      fields, Google Calendar event id
--   expert_imports     LinkedIn PDF / CV / vendor imports waiting for an analyst to approve
--   taxonomy           region and organisation-type tags (none were loaded before)
--
-- Departure from the spec: no email/phone on experts yet (not needed internally; keeps
-- personal data down). Client is free text for now (no clients table until Tier 2), and is
-- hidden in demo mode.
-- ============================================================================

-- Experts --------------------------------------------------------------------
alter table experts add column if not exists country_code   char(2);
alter table experts add column if not exists city           text;
alter table experts add column if not exists linkedin_url   text;
alter table experts add column if not exists languages      text[] not null default '{}';
alter table experts add column if not exists analyst_notes  text;      -- written by a person (spec: profile summary is analyst-written)
alter table experts add column if not exists do_not_use     boolean not null default false;
alter table experts add column if not exists do_not_use_reason text;
alter table experts add column if not exists open_to_counsel boolean not null default false;  -- willing to take a Counsel placement
alter table experts add column if not exists enriched_at    timestamptz;  -- last LinkedIn / CV import applied
alter table experts add column if not exists updated_by     text;

-- Coverage: claimed next to demonstrated --------------------------------------
-- Existing columns (confidence, evidence, source_transcript_id) are the "from calls" side.
alter table expert_coverage add column if not exists claimed_level  smallint check (claimed_level between 0 and 3);
alter table expert_coverage add column if not exists claimed_source text
  check (claimed_source in ('analyst','cv','linkedin','self','vendor'));
alter table expert_coverage add column if not exists claimed_by     text;
alter table expert_coverage add column if not exists claimed_at     timestamptz;
alter table expert_coverage add column if not exists claimed_note   text;

-- Employment history ------------------------------------------------------------
create table if not exists expert_employment_history (
  id          uuid primary key default gen_random_uuid(),
  expert_id   uuid not null references experts(id) on delete cascade,
  org_id      uuid references organisations(id),
  org_name    text not null,
  title       text,
  started_on  date,
  ended_on    date,
  is_current  boolean not null default false,
  source      text not null default 'manual'
                check (source in ('manual','transcript','linkedin_pdf','cv','vendor')),
  source_ref  text,                         -- transcript id, import id, file name
  created_by  text,
  created_at  timestamptz not null default now()
);
create index if not exists eeh_expert_idx on expert_employment_history(expert_id);
-- one transcript-derived row per expert/org, so the backfill can be re-run
create unique index if not exists eeh_transcript_uniq on expert_employment_history(expert_id, lower(org_name))
  where source = 'transcript';
alter table expert_employment_history enable row level security;

-- Engagements -------------------------------------------------------------------
-- kind (existing enum): direct = Expert Call, opinion = Expert Opinion,
-- counsel = Expert Placement (placement), internal, discovery.
alter table engagements add column if not exists status        text not null default 'completed'
  check (status in ('scheduled','completed','cancelled','no_show','active'));   -- active: Counsel placement under way
alter table engagements add column if not exists scheduled_at  timestamptz;
alter table engagements add column if not exists duration_min  int;
alter table engagements add column if not exists lead_analyst  text;   -- from the sign-in allowlist
alter table engagements add column if not exists client_name   text;   -- sensitive: hidden in demo mode
alter table engagements add column if not exists start_on      date;   -- Counsel placements
alter table engagements add column if not exists end_on        date;
alter table engagements add column if not exists days_per_week numeric(3,1);
alter table engagements add column if not exists notes         text;
alter table engagements add column if not exists gcal_event_id text;
alter table engagements add column if not exists created_by    text;
alter table engagements add column if not exists updated_at    timestamptz not null default now();
create unique index if not exists engagements_gcal_uniq on engagements(gcal_event_id) where gcal_event_id is not null;
-- engagement_experts.role: 'lead_expert' or 'respondent' (shown as "Regular")

-- Imports waiting for approval ------------------------------------------------------
create table if not exists expert_imports (
  id          uuid primary key default gen_random_uuid(),
  expert_id   uuid not null references experts(id) on delete cascade,
  source      text not null check (source in ('linkedin_pdf','cv','vendor')),
  file_name   text,
  proposed    jsonb not null,               -- what the model read; nothing applied until approved
  state       text not null default 'pending' check (state in ('pending','applied','discarded')),
  agent_run_id uuid references agent_runs(id),
  created_by  text,
  created_at  timestamptz not null default now(),
  decided_by  text,
  decided_at  timestamptz
);
create index if not exists expert_imports_expert_idx on expert_imports(expert_id);
alter table expert_imports enable row level security;

-- Region and organisation-type tags ----------------------------------------------------
insert into taxonomy_nodes (kind, label, path) values
  ('region','Europe','Europe'), ('region','North America','North America'),
  ('region','Latin America','Latin America'), ('region','Africa','Africa'),
  ('region','Middle East','Middle East'), ('region','Asia-Pacific','Asia-Pacific'),
  ('region','CIS / Black Sea','CIS / Black Sea'), ('region','Global','Global')
on conflict (kind, path) do nothing;

insert into taxonomy_nodes (kind, label, path, parent_id)
select 'region', v.label, v.parent || '/' || v.label,
       (select id from taxonomy_nodes p where p.kind = 'region' and p.path = v.parent)
from (values
  ('Europe','European Union'), ('Europe','France'), ('Europe','Germany'), ('Europe','Netherlands'),
  ('Europe','Switzerland'), ('Europe','United Kingdom'), ('Europe','Spain'), ('Europe','Italy'),
  ('North America','United States'), ('North America','Canada'), ('North America','Mexico'),
  ('Latin America','Brazil'), ('Latin America','Argentina'), ('Latin America','Colombia'),
  ('Latin America','Peru'), ('Latin America','Ecuador'),
  ('Africa','West Africa'), ('Africa','Côte d''Ivoire'), ('Africa','Ghana'), ('Africa','Nigeria'),
  ('Africa','Cameroon'), ('Africa','East Africa'), ('Africa','South Africa'),
  ('Middle East','Gulf states'), ('Middle East','Turkey'),
  ('Asia-Pacific','Indonesia'), ('Asia-Pacific','Malaysia'), ('Asia-Pacific','Thailand'),
  ('Asia-Pacific','Vietnam'), ('Asia-Pacific','India'), ('Asia-Pacific','China'),
  ('Asia-Pacific','Japan'), ('Asia-Pacific','Australia'), ('Asia-Pacific','Philippines'),
  ('CIS / Black Sea','Ukraine'), ('CIS / Black Sea','Russia'), ('CIS / Black Sea','Kazakhstan')
) as v(parent, label)
on conflict (kind, path) do nothing;

insert into taxonomy_nodes (kind, label, path) values
  ('organisation_type','Trading house','Trading house'),
  ('organisation_type','Producer / grower','Producer / grower'),
  ('organisation_type','Cooperative','Cooperative'),
  ('organisation_type','Processor / refiner','Processor / refiner'),
  ('organisation_type','Manufacturer / CPG','Manufacturer / CPG'),
  ('organisation_type','Retailer','Retailer'),
  ('organisation_type','Logistics / shipping','Logistics / shipping'),
  ('organisation_type','Bank / commodity finance','Bank / commodity finance'),
  ('organisation_type','Fund / PE / VC','Fund / PE / VC'),
  ('organisation_type','Consultancy / research','Consultancy / research'),
  ('organisation_type','Certification body / NGO','Certification body / NGO'),
  ('organisation_type','Government / regulator','Government / regulator'),
  ('organisation_type','Exchange / broker','Exchange / broker')
on conflict (kind, path) do nothing;
