#!/usr/bin/env python3
"""
Phase 4: Load Silver (Extracted JSON) into Supabase

Reads all silver/EX00*.json files and loads them into Supabase interviews table.
- Flattens nested arrays (commodity_l2, functions_tier_1, etc) for queryability
- Preserves complete JSON in extraction_jsonb column
- Handles validation errors gracefully
- Creates indexes on first load

Usage:
    python scripts/load_silver.py [--dry-run] [--supabase-url URL] [--supabase-key KEY]

Environment:
    SUPABASE_URL     — Supabase project URL
    SUPABASE_KEY     — Supabase anon/service key
"""

import os
import sys
import json
import logging
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, Optional, List
import argparse

try:
    from supabase import create_client, Client
except ImportError:
    print("Missing supabase dependency. Install with: pip install supabase")
    sys.exit(1)

# ============================================================================
# CONFIGURATION
# ============================================================================

PROJECT_DIR = Path(__file__).parent.parent
SILVER_DIR = PROJECT_DIR / "silver"
SCHEMA_FILE = PROJECT_DIR / "supabase_schema.sql"

# ============================================================================
# LOGGING
# ============================================================================

def setup_logging():
    """Configure logging"""
    log_file = SILVER_DIR / f"load_run_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(levelname)s] %(message)s',
        handlers=[
            logging.FileHandler(log_file),
            logging.StreamHandler()
        ]
    )

    return logging.getLogger(__name__)

logger = setup_logging()

# ============================================================================
# DATA EXTRACTION & FLATTENING
# ============================================================================

def flatten_commodities(commodities: Dict[str, Any]) -> tuple[List[str], List[str], List[str]]:
    """Extract and flatten commodity arrays from nested structure"""
    l1 = []
    l2 = []
    l3 = []

    if not commodities:
        return l1, l2, l3

    # L1 categories
    for item in commodities.get('level_1_categories', []):
        if 'category' in item:
            l1.append(item['category'])

    # L2 commodities
    for item in commodities.get('level_2_commodities', []):
        if 'commodity' in item:
            l2.append(item['commodity'])

    # L3 derivatives
    for item in commodities.get('level_3_derivatives', []):
        if 'derivative' in item:
            l3.append(item['derivative'])

    return l1, l2, l3

def flatten_value_chain(value_chain: Dict[str, Any]) -> List[str]:
    """Extract value chain stages"""
    stages = []
    for item in value_chain.get('stages', []):
        if 'stage' in item:
            stages.append(item['stage'])
    return stages

def flatten_functions(functions: Dict[str, Any]) -> tuple[List[str], List[str], List[str]]:
    """Extract function arrays from nested structure"""
    tier_1 = []
    tier_2 = []
    thematics = []

    # Tier 1
    for item in functions.get('tier_1', []):
        if 'function' in item:
            tier_1.append(item['function'])

    # Tier 2
    for item in functions.get('tier_2', []):
        if 'function' in item:
            tier_2.append(item['function'])

    # Thematics
    for item in functions.get('thematics', []):
        if 'thematic' in item:
            thematics.append(item['thematic'])

    return tier_1, tier_2, thematics

def flatten_companies(companies: List[Dict[str, Any]]) -> List[str]:
    """Extract company names"""
    names = []
    for company in companies:
        if 'company_name' in company:
            names.append(company['company_name'])
    return names

def valid_timestamp(value: Optional[str]) -> Optional[str]:
    """Return value only if it parses as an ISO timestamp (early runs stored Claude message IDs here)"""
    if not value:
        return None
    try:
        datetime.fromisoformat(value)
        return value
    except ValueError:
        return None

def extract_interview_record(json_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Extract and flatten an interview record from silver JSON.
    Returns a dict ready to insert into Supabase.
    """
    validation = json_data.get('validation', {})
    data = json_data.get('data', {})
    expert = data.get('expert', {})
    taxonomy = data.get('taxonomy', {})

    # Flatten arrays
    l1, l2, l3 = flatten_commodities(taxonomy.get('commodities', {}))
    vc_stages = flatten_value_chain(taxonomy.get('value_chain', {}))
    tier_1, tier_2, thematics = flatten_functions(taxonomy.get('functions', {}))
    companies = flatten_companies(taxonomy.get('companies', []))

    # Build record
    record = {
        'interview_id': json_data.get('interview_id'),
        'bronze_source': data.get('bronze_source'),

        # Expert info
        'expert_name': expert.get('name'),
        'expert_title': expert.get('title'),
        'expert_seniority': expert.get('seniority'),
        'expert_organization': expert.get('organization'),
        'expert_location': expert.get('contact_email'),  # Note: JSON has no explicit location

        # Extraction metadata
        'extraction_timestamp': valid_timestamp(json_data.get('extraction_timestamp')),
        'extraction_status': json_data.get('status'),
        'api_model': json_data.get('api_model'),
        'api_tokens_input': json_data.get('api_tokens', {}).get('input'),
        'api_tokens_output': json_data.get('api_tokens', {}).get('output'),
        'api_cost_usd': json_data.get('api_tokens', {}).get('cost_usd'),

        # Quality flags
        'avg_taxonomy_confidence': data.get('quality_flags', {}).get('avg_taxonomy_confidence'),
        'manual_review_needed': data.get('quality_flags', {}).get('manual_review_needed', False),
        'schema_valid': validation.get('schema_valid'),
        'taxonomy_valid': validation.get('taxonomy_valid'),
        'extraction_ambiguities': data.get('quality_flags', {}).get('extraction_ambiguities'),

        # Flattened arrays
        'commodity_l1': l1 if l1 else None,
        'commodity_l2': l2 if l2 else None,
        'commodity_l3': l3 if l3 else None,
        'value_chain_stages': vc_stages if vc_stages else None,
        'functions_tier_1': tier_1 if tier_1 else None,
        'functions_tier_2': tier_2 if tier_2 else None,
        'functions_thematics': thematics if thematics else None,
        'company_names': companies if companies else None,
        'regulations_certifications': taxonomy.get('regulations_certifications') or None,

        # Complete extracted data
        'extraction_jsonb': data,
    }

    return record

# ============================================================================
# SUPABASE OPERATIONS
# ============================================================================

class SupabaseLoader:
    """Loads silver data into Supabase"""

    def __init__(self, supabase_url: str, supabase_key: str):
        """Initialize Supabase client"""
        self.client: Client = create_client(supabase_url, supabase_key)
        logger.info(f"Connected to Supabase project: {supabase_url.split('/')[-1]}")

    def check_table_exists(self) -> bool:
        """Check if interviews table exists"""
        try:
            self.client.table('interviews').select('id').limit(1).execute()
            return True
        except Exception as e:
            logger.warning(f"Table 'interviews' may not exist: {str(e)}")
            return False

    def create_table_if_needed(self) -> bool:
        """Create interviews table if it doesn't exist"""
        try:
            logger.info("Creating interviews table...")
            with open(SCHEMA_FILE) as f:
                schema_sql = f.read()

            # Execute schema creation
            self.client.rpc('exec_sql', {'sql': schema_sql}).execute()
            logger.info("✓ Table and indexes created")
            return True
        except Exception as e:
            logger.error(f"Failed to create table: {str(e)}")
            logger.info("Note: You may need to run supabase_schema.sql manually in Supabase dashboard")
            return False

    def upsert_interview(self, record: Dict[str, Any]) -> bool:
        """Upsert interview record into Supabase"""
        try:
            # Remove None values to avoid overwriting existing data
            clean_record = {k: v for k, v in record.items() if v is not None}

            self.client.table('interviews').upsert(
                clean_record,
                on_conflict='interview_id'
            ).execute()

            return True
        except Exception as e:
            logger.error(f"Failed to upsert {record.get('interview_id')}: {str(e)}")
            return False

# ============================================================================
# MAIN EXECUTION
# ============================================================================

def main():
    parser = argparse.ArgumentParser(description="Load silver extracted data into Supabase")
    parser.add_argument('--dry-run', action='store_true', help='Preview load without uploading')
    parser.add_argument('--supabase-url', default=os.environ.get('SUPABASE_URL'),
                       help='Supabase project URL')
    parser.add_argument('--supabase-key', default=os.environ.get('SUPABASE_KEY'),
                       help='Supabase anon/service key')

    args = parser.parse_args()

    logger.info("=" * 80)
    logger.info("Phase 4: Load Silver → Supabase Started")
    logger.info("=" * 80)

    # Check prerequisites
    if not SILVER_DIR.exists():
        logger.error(f"Silver directory not found: {SILVER_DIR}")
        sys.exit(1)

    # Get silver files
    silver_files = sorted(SILVER_DIR.glob('EX*.json'))
    logger.info(f"Found {len(silver_files)} silver files to load")

    if not silver_files:
        logger.error("No silver files found. Run Phase 3 extraction first.")
        sys.exit(1)

    # Check Supabase credentials
    if not args.supabase_url or not args.supabase_key:
        logger.error("Supabase credentials not provided. Set SUPABASE_URL and SUPABASE_KEY")
        sys.exit(1)

    # Initialize loader
    if not args.dry_run:
        loader = SupabaseLoader(args.supabase_url, args.supabase_key)

        # Check/create table
        if not loader.check_table_exists():
            logger.info("Attempting to create table...")
            loader.create_table_if_needed()

    # Load records
    loaded = 0
    failed = 0
    skipped = 0

    for silver_file in silver_files:
        ex_code = silver_file.stem
        logger.info(f"\nLoading {ex_code}...")

        try:
            # Read and parse silver file
            with open(silver_file) as f:
                json_data = json.load(f)

            # Only load validated extractions; failed or partial output stays out of Gold
            if json_data.get('status') != 'success':
                logger.warning(f"  Skipped {ex_code}: status is '{json_data.get('status')}'")
                skipped += 1
                continue

            # Extract and flatten
            record = extract_interview_record(json_data)

            if args.dry_run:
                logger.info(f"  DRY RUN: Would insert:")
                logger.info(f"    - interview_id: {record.get('interview_id')}")
                logger.info(f"    - expert_name: {record.get('expert_name')}")
                logger.info(f"    - commodities: {record.get('commodity_l2')}")
                loaded += 1
            else:
                # Upsert to Supabase
                if loader.upsert_interview(record):
                    logger.info(f"  ✓ Loaded {ex_code}")
                    loaded += 1
                else:
                    logger.error(f"  ✗ Failed to load {ex_code}")
                    failed += 1

        except Exception as e:
            logger.error(f"  Error processing {ex_code}: {str(e)}")
            failed += 1

    # Summary
    logger.info("\n" + "=" * 80)
    logger.info("LOAD SUMMARY")
    logger.info("=" * 80)
    logger.info(f"Loaded: {loaded}")
    logger.info(f"Failed: {failed}")
    logger.info(f"Skipped (not success): {skipped}")
    logger.info(f"Total: {loaded + failed + skipped}")

    if not args.dry_run:
        logger.info("\nNext steps:")
        logger.info("  1. Log into Supabase dashboard")
        logger.info("  2. View interviews table data")
        logger.info("  3. Verify all 17 records loaded")
        logger.info("  4. Proceed to Phase 5: Embeddings")

    logger.info("=" * 80)

if __name__ == '__main__':
    main()
