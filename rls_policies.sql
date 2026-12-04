-- Row Level Security for the interviews table (2026-11-25)
-- RLS is on. With no policies, the publishable (anon) key sees nothing.
-- This allows READ ONLY for the app (search, eval, demo). No insert/update/delete
-- policies exist, so the publishable key can no longer write.
-- Writes (load_silver.py, generate_embeddings.py) need the secret / service_role key,
-- which bypasses RLS. Keep that key in .env only, never in code or the demo.

ALTER TABLE interviews ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Public read access" ON interviews;
CREATE POLICY "Public read access"
ON interviews
FOR SELECT
TO anon, authenticated
USING (true);
