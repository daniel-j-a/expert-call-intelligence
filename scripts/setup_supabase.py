#!/usr/bin/env python3
"""
Phase 4: Setup Supabase - Create schema and load extracted data

Connects to your Supabase project, creates the interviews table, and loads
all extracted interview data from silver/EX*.json files.
"""

import os
import sys
import json
import logging
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, Optional, List

try:
    from supabase import create_client, Client
except ImportError:
    print("Supabase client not installed. Run: pip install supabase")
    sys.exit(1)

# ============================================================================
# CONFIGURATION
# ============================================================================

PROJECT_DIR = Path(__file__).parent.parent
SILVER_DIR = PROJECT_DIR / "silver"
SCHEMA_FILE = PROJECT_DIR / "supabase_schema.sql"

# Supabase credentials
from llm import load_env  # noqa: E402
load_env()
SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_KEY = os.environ.get("SUPABASE_PUBLISHABLE_KEY", "")

# ============================================================================
# LOGGING
# ============================================================================

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s'
)
logger = logging.getLogger(__name__)

# ============================================================================
# SUPABASE SETUP
# ============================================================================

class SupabaseSetup:
    """Handles Supabase schema creation and data loading"""

    def __init__(self, supabase_url: str, supabase_key: str):
        """Initialize Supabase client"""
        self.client: Client = create_client(supabase_url, supabase_key)
        logger.info(f"✓ Connected to Supabase project")

    def create_schema(self) -> bool:
        """Create interviews table"""
        try:
            logger.info("Creating interviews table...")

            # Create table using raw SQL
            sql = """
            CREATE TABLE IF NOT EXISTS interviews (
              id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
              interview_id text UNIQUE NOT NULL,
              bronze_source text NOT NULL,
              expert_name text,
              expert_title text,
              expert_seniority text,
              expert_organization text,
              expert_location text,
              extraction_timestamp timestamptz,
              extraction_status text,
              api_model text,
              api_tokens_input integer,
              api_tokens_output integer,
              api_cost_usd numeric(10,6),
              avg_taxonomy_confidence numeric(3,2),
              manual_review_needed boolean DEFAULT false,
              schema_valid boolean,
              taxonomy_valid boolean,
              extraction_ambiguities text[],
              commodity_l1 text[],
              commodity_l2 text[],
              commodity_l3 text[],
              value_chain_stages text[],
              functions_tier_1 text[],
              functions_tier_2 text[],
              functions_thematics text[],
              company_names text[],
              extraction_jsonb jsonb,
              created_at timestamptz DEFAULT now(),
              updated_at timestamptz DEFAULT now()
            );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_interview_id ON interviews(interview_id);
            CREATE INDEX IF NOT EXISTS idx_expert_seniority ON interviews(expert_seniority);
            CREATE INDEX IF NOT EXISTS idx_manual_review_needed ON interviews(manual_review_needed);
            CREATE INDEX IF NOT EXISTS idx_avg_confidence ON interviews(avg_taxonomy_confidence DESC);
            CREATE INDEX IF NOT EXISTS idx_extraction_status ON interviews(extraction_status);
            CREATE INDEX IF NOT EXISTS idx_commodity_l2_gin ON interviews USING GIN(commodity_l2);
            CREATE INDEX IF NOT EXISTS idx_extraction_jsonb_gin ON interviews USING GIN(extraction_jsonb);
            """

            # Execute via SQL using Postgres RPC
            self.client.postgrest.auth(self.client.auth.session())
            response = self.client.rpc('exec_sql', {'sql': sql}).execute()

            logger.info("✓ Schema created successfully")
            return True

        except Exception as e:
            # Table might already exist, which is fine
            if "already exists" in str(e).lower():
                logger.info("✓ Schema already exists")
                return True
            logger.warning(f"Note: {str(e)[:100]}")
            logger.info("Continuing with data load (schema may already exist)...")
            return True

    def flatten_commodities(self, commodities: Dict[str, Any]) -> tuple:
        """Extract commodity arrays"""
        l1, l2, l3 = [], [], []

        for item in commodities.get('level_1_categories', []):
            if 'category' in item:
                l1.append(item['category'])

        for item in commodities.get('level_2_commodities', []):
            if 'commodity' in item:
                l2.append(item['commodity'])

        for item in commodities.get('level_3_derivatives', []):
            if 'derivative' in item:
                l3.append(item['derivative'])

        return (l1 if l1 else None, l2 if l2 else None, l3 if l3 else None)

    def flatten_value_chain(self, value_chain: Dict[str, Any]) -> Optional[List[str]]:
        """Extract value chain stages"""
        stages = []
        for item in value_chain.get('stages', []):
            if 'stage' in item:
                stages.append(item['stage'])
        return stages if stages else None

    def flatten_functions(self, functions: Dict[str, Any]) -> tuple:
        """Extract function arrays"""
        tier_1, tier_2, thematics = [], [], []

        for item in functions.get('tier_1', []):
            if 'function' in item:
                tier_1.append(item['function'])

        for item in functions.get('tier_2', []):
            if 'function' in item:
                tier_2.append(item['function'])

        for item in functions.get('thematics', []):
            if 'thematic' in item:
                thematics.append(item['thematic'])

        return (tier_1 if tier_1 else None, tier_2 if tier_2 else None, thematics if thematics else None)

    def flatten_companies(self, companies: List[Dict[str, Any]]) -> Optional[List[str]]:
        """Extract company names"""
        names = []
        for company in companies:
            if 'company_name' in company:
                names.append(company['company_name'])
        return names if names else None

    def extract_interview_record(self, json_data: Dict[str, Any]) -> Dict[str, Any]:
        """Extract and flatten interview record"""
        validation = json_data.get('validation', {})
        data = json_data.get('data', {})

        if not data:
            return None

        expert = data.get('expert', {})
        taxonomy = data.get('taxonomy', {})

        # Flatten arrays
        l1, l2, l3 = self.flatten_commodities(taxonomy.get('commodities', {}))
        vc_stages = self.flatten_value_chain(taxonomy.get('value_chain', {}))
        tier_1, tier_2, thematics = self.flatten_functions(taxonomy.get('functions', {}))
        companies = self.flatten_companies(taxonomy.get('companies', []))

        record = {
            'interview_id': json_data.get('interview_id'),
            'bronze_source': data.get('bronze_source'),
            'expert_name': expert.get('name'),
            'expert_title': expert.get('title'),
            'expert_seniority': expert.get('seniority'),
            'expert_organization': expert.get('organization'),
            'expert_location': expert.get('location'),
            'extraction_timestamp': json_data.get('extraction_timestamp'),
            'extraction_status': json_data.get('status'),
            'api_model': json_data.get('api_model'),
            'api_tokens_input': json_data.get('api_tokens', {}).get('input'),
            'api_tokens_output': json_data.get('api_tokens', {}).get('output'),
            'api_cost_usd': json_data.get('api_tokens', {}).get('cost_usd'),
            'avg_taxonomy_confidence': data.get('quality_flags', {}).get('avg_taxonomy_confidence'),
            'manual_review_needed': data.get('quality_flags', {}).get('manual_review_needed', False),
            'schema_valid': validation.get('schema_valid'),
            'taxonomy_valid': validation.get('taxonomy_valid'),
            'extraction_ambiguities': data.get('quality_flags', {}).get('extraction_ambiguities'),
            'commodity_l1': l1,
            'commodity_l2': l2,
            'commodity_l3': l3,
            'value_chain_stages': vc_stages,
            'functions_tier_1': tier_1,
            'functions_tier_2': tier_2,
            'functions_thematics': thematics,
            'company_names': companies,
            'extraction_jsonb': data,
        }

        # Remove None values
        return {k: v for k, v in record.items() if v is not None}

    def load_data(self) -> tuple[int, int]:
        """Load all silver files into Supabase"""
        silver_files = sorted(SILVER_DIR.glob('EX*.json'))
        logger.info(f"Loading {len(silver_files)} interview files...")

        loaded = 0
        failed = 0

        for silver_file in silver_files:
            ex_code = silver_file.stem

            try:
                with open(silver_file) as f:
                    json_data = json.load(f)

                # Extract record
                record = self.extract_interview_record(json_data)

                if not record:
                    logger.warning(f"  {ex_code}: No extraction data")
                    failed += 1
                    continue

                # Upsert to Supabase
                response = self.client.table('interviews').upsert(
                    record,
                    on_conflict='interview_id'
                ).execute()

                logger.info(f"  ✓ {ex_code}")
                loaded += 1

            except Exception as e:
                logger.error(f"  ✗ {ex_code}: {str(e)[:80]}")
                failed += 1

        return loaded, failed

# ============================================================================
# MAIN
# ============================================================================

def main():
    logger.info("=" * 70)
    logger.info("Phase 4: Supabase Setup Started")
    logger.info("=" * 70)

    try:
        # Initialize Supabase
        setup = SupabaseSetup(SUPABASE_URL, SUPABASE_KEY)

        # Create schema
        setup.create_schema()

        # Load data
        loaded, failed = setup.load_data()

        # Summary
        logger.info("\n" + "=" * 70)
        logger.info("LOAD SUMMARY")
        logger.info("=" * 70)
        logger.info(f"Loaded: {loaded}")
        logger.info(f"Failed: {failed}")
        logger.info(f"Total: {loaded + failed}")
        logger.info("\n✓ Supabase setup complete!")
        logger.info("✓ Visit your Supabase dashboard")
        logger.info("✓ Check 'interviews' table in the SQL Editor")
        logger.info("=" * 70)

    except Exception as e:
        logger.error(f"Setup failed: {str(e)}")
        sys.exit(1)

if __name__ == '__main__':
    main()
