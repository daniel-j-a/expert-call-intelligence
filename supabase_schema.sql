-- ============================================================================
-- Phase 4: Supabase Schema for Interview Extraction Data
-- ============================================================================
--
-- This schema stores extracted expert interview data in a hybrid model:
-- - Denormalized columns for common queries (expert_name, commodity_l2, etc)
-- - JSONB column for complete extracted data preservation
-- - Indexes for fast filtering on arrays and quality metrics
--
-- Created: 2026-09-01
-- Version: 1.0

-- ============================================================================
-- Main Interviews Table
-- ============================================================================

CREATE TABLE IF NOT EXISTS interviews (
  -- Primary Key
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),

  -- Identifiers & Source Tracking
  interview_id text UNIQUE NOT NULL,      -- EX001, EX002, etc
  bronze_source text NOT NULL,            -- Original .txt filename

  -- Expert Information (denormalized for fast access)
  expert_name text,
  expert_title text,
  expert_seniority text,                  -- Individual Contributor, Manager, Director, VP, C-Level
  expert_organization text,
  expert_location text,

  -- Extraction Metadata
  extraction_timestamp timestamptz,
  extraction_status text,                 -- success, partial, manual_review_needed, failed
  api_model text,                         -- Which Claude model was used
  api_tokens_input integer,               -- Input tokens consumed
  api_tokens_output integer,              -- Output tokens consumed
  api_cost_usd numeric(10,6),             -- Cost in USD for this extraction

  -- Quality & Validation Tracking
  avg_taxonomy_confidence numeric(3,2),   -- 0.00-1.00 average confidence
  manual_review_needed boolean DEFAULT false,
  schema_valid boolean,
  taxonomy_valid boolean,
  extraction_ambiguities text[],          -- Array of flagged ambiguities

  -- Derived Arrays (for fast querying without parsing JSONB)
  commodity_l1 text[],                    -- L1 categories: ['Grains', 'Oilseeds']
  commodity_l2 text[],                    -- L2 commodities: ['Wheat', 'Soybean']
  commodity_l3 text[],                    -- L3 derivatives: ['Soy protein isolate']
  value_chain_stages text[],              -- ['Primary Production', 'Trading & Distribution']
  functions_tier_1 text[],                -- ['Strategy & M&A', 'Procurement & Sourcing']
  functions_tier_2 text[],                -- ['Finance', 'Operations']
  functions_thematics text[],             -- ['Climate & ESG', 'Regulation & Policy']
  company_names text[],                   -- ['Acme Trading', 'Example Research']
  regulations_certifications text[],      -- ['EUDR', 'RSPO']

  -- Complete Extracted Data (for detailed analysis)
  extraction_jsonb jsonb,                 -- Full extraction from silver/EX00*.json

  -- Audit Trail
  created_at timestamptz DEFAULT now(),
  updated_at timestamptz DEFAULT now()
);

-- ============================================================================
-- Indexes for Performance
-- ============================================================================

-- Unique constraint on interview_id
CREATE UNIQUE INDEX IF NOT EXISTS idx_interview_id ON interviews(interview_id);

-- Common filter columns
CREATE INDEX IF NOT EXISTS idx_expert_seniority ON interviews(expert_seniority);
CREATE INDEX IF NOT EXISTS idx_manual_review_needed ON interviews(manual_review_needed);
CREATE INDEX IF NOT EXISTS idx_avg_confidence ON interviews(avg_taxonomy_confidence DESC);
CREATE INDEX IF NOT EXISTS idx_extraction_status ON interviews(extraction_status);

-- Array queries (GIN indexes for fast ANY/ALL checks)
CREATE INDEX IF NOT EXISTS idx_commodity_l2_gin ON interviews USING GIN(commodity_l2);
CREATE INDEX IF NOT EXISTS idx_commodity_l1_gin ON interviews USING GIN(commodity_l1);
CREATE INDEX IF NOT EXISTS idx_functions_tier_1_gin ON interviews USING GIN(functions_tier_1);
CREATE INDEX IF NOT EXISTS idx_company_names_gin ON interviews USING GIN(company_names);
CREATE INDEX IF NOT EXISTS idx_regulations_certifications_gin ON interviews USING GIN(regulations_certifications);
CREATE INDEX IF NOT EXISTS idx_value_chain_gin ON interviews USING GIN(value_chain_stages);

-- JSONB queries (for complex nested searches)
CREATE INDEX IF NOT EXISTS idx_extraction_jsonb_gin ON interviews USING GIN(extraction_jsonb);
CREATE INDEX IF NOT EXISTS idx_extraction_jsonb_path_ops ON interviews USING GIN(extraction_jsonb jsonb_path_ops);

-- ============================================================================
-- Optional: Companies Table (for normalization, Phase 5+)
-- ============================================================================
-- Uncomment if you want to normalize company data across interviews

/*
CREATE TABLE IF NOT EXISTS companies (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  company_name text UNIQUE NOT NULL,
  company_type text,                      -- Financial, Technology, Food Manufacturer, etc
  company_size text,                      -- SME, Mid-Market, Corporate, Multinational
  first_seen_interview_id text,           -- Which interview first mentioned this company
  created_at timestamptz DEFAULT now()
);

CREATE TABLE IF NOT EXISTS interview_companies (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  interview_id text NOT NULL,             -- FK to interviews.interview_id
  company_name text NOT NULL,             -- FK to companies.company_name
  relationship text,                      -- Current Employer, Client, Competitor, etc
  confidence numeric(3,2),                -- Extraction confidence
  UNIQUE(interview_id, company_name),
  FOREIGN KEY (interview_id) REFERENCES interviews(interview_id) ON DELETE CASCADE,
  FOREIGN KEY (company_name) REFERENCES companies(company_name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_ic_interview ON interview_companies(interview_id);
CREATE INDEX IF NOT EXISTS idx_ic_company ON interview_companies(company_name);
CREATE INDEX IF NOT EXISTS idx_ic_relationship ON interview_companies(relationship);
*/

-- ============================================================================
-- Example Queries
-- ============================================================================

/*
-- 1. Find all experts working with Wheat
SELECT interview_id, expert_name, expert_organization, avg_taxonomy_confidence
FROM interviews
WHERE 'Wheat' = ANY(commodity_l2)
ORDER BY avg_taxonomy_confidence DESC;

-- 2. Find Strategy & M&A experts with high confidence
SELECT interview_id, expert_name, expert_organization, avg_taxonomy_confidence
FROM interviews
WHERE 'Strategy & M&A' = ANY(functions_tier_1)
  AND avg_taxonomy_confidence >= 0.7
ORDER BY avg_taxonomy_confidence DESC;

-- 3. Flag interviews needing manual review
SELECT interview_id, expert_name, avg_taxonomy_confidence, extraction_ambiguities
FROM interviews
WHERE manual_review_needed = true
ORDER BY avg_taxonomy_confidence ASC;

-- 4. Count extractions by status
SELECT extraction_status, COUNT(*) as count
FROM interviews
GROUP BY extraction_status;

-- 5. Find experts in financial companies
SELECT interview_id, expert_name, expert_organization
FROM interviews
WHERE 'Acme Trading' = ANY(company_names)
   OR 'Financial' = ANY(commodity_l1);

-- 6. Complex JSONB query: find experts with research insights
SELECT interview_id, expert_name,
       extraction_jsonb -> 'data' -> 'research_context' -> 'client_demand_insights' as insights
FROM interviews
WHERE extraction_jsonb -> 'data' -> 'research_context' -> 'client_demand_insights' IS NOT NULL
LIMIT 5;
*/

-- ============================================================================
-- Notes
-- ============================================================================
--
-- DENORMALIZED COLUMNS:
--   - expert_name, expert_seniority, functions_tier_1, commodity_l2, etc
--   - Stored as text and text[] for direct SQL querying
--   - Flattened from nested JSONB structure for performance
--
-- FULL DATA PRESERVATION:
--   - extraction_jsonb stores complete silver/EX00*.json data
--   - Use for detailed analysis without re-extraction
--   - Can reconstruct original format from this column
--
-- ARRAY QUERIES:
--   - WHERE 'Wheat' = ANY(commodity_l2) — find any interview mentioning Wheat
--   - WHERE commodity_l2 && ARRAY['Wheat', 'Corn'] — interviews with Wheat OR Corn
--   - WHERE commodity_l2 @> ARRAY['Wheat', 'Corn'] — interviews with BOTH Wheat AND Corn
--
-- CONFIDENCE TRACKING:
--   - avg_taxonomy_confidence: 0.0-1.0 (lower = less confident extraction)
--   - Sort by confidence to identify reliable vs uncertain extractions
--   - Use as filter: WHERE avg_taxonomy_confidence >= 0.7
--
-- MANUAL REVIEW FLAG:
--   - manual_review_needed = true when extraction has issues:
--     * avg_confidence < 0.6
--     * Taxonomy validation errors
--     * Schema validation errors
--   - Query: WHERE manual_review_needed = true to find problematic extractions
--
-- API COST TRACKING:
--   - api_tokens_input, api_tokens_output, api_cost_usd
--   - Calculate total cost: SELECT SUM(api_cost_usd) FROM interviews;
--   - Track efficiency: SELECT AVG(api_cost_usd) FROM interviews WHERE extraction_status = 'success';
