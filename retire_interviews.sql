-- ============================================================================
-- Retire the prototype `interviews` table (2026-12-04)
-- ============================================================================
-- Run in the Supabase SQL editor. Nothing in Tier 1 reads or writes this table any more:
--   - the pipeline stopped writing it (deployed 2026-12-04)
--   - the app's search runs on the Tier 1 tables
--   - the weekly eval takes its answer key from transcripts.profile_jsonb (checked identical,
--     same people for all 7 questions)
-- Only the old prototype scripts (rag_*.py, hybrid_search.py, eval_rag.py, ...) used it, and they
-- will stop working. migrate_tier1.py read it once, for the migration that's already done.
--
-- STEP 1 (run now): reversible. Closes public access and renames the table, keeping the data.
-- STEP 2 (run in a week or two, if nothing broke): permanent. Deletes the table.
-- ============================================================================

-- STEP 1 ---------------------------------------------------------------------
begin;

-- the policy that let the publishable (anon) key read every row
drop policy if exists "Public read access" on interviews;
revoke all on table interviews from anon, authenticated;

-- the prototype's search function, callable with the publishable key
drop function if exists search_interviews;

-- out of the way, data kept
alter table interviews rename to interviews_retired;

commit;

-- Check: should return one row, interviews_retired, with rowsecurity = true
-- select tablename, rowsecurity from pg_tables where tablename like 'interviews%';

-- To undo step 1:
--   alter table interviews_retired rename to interviews;
--   then re-run rls_policies.sql and search_function.sql


-- STEP 2 (later) -------------------------------------------------------------
-- drop table interviews_retired;
