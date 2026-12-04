#!/usr/bin/env python3
"""
Phase 3: Extract Structured Data from Bronze Transcripts

Reads each .txt transcript from bronze/raw/, extracts structured expert data
using Claude Haiku API, validates against schema and commodity taxonomy,
and writes JSON to silver/.

Usage:
    python scripts/extract_silver.py [--dry-run] [--limit N]

Options:
    --dry-run      Preview what would happen without calling API
    --limit N      Extract only first N transcripts (useful for testing)
"""

import os
import sys
import json
import csv
import logging
from pathlib import Path
from datetime import datetime
import argparse
from typing import Optional, Dict, Any, List
import time

try:
    import anthropic
    import jsonschema
except ImportError:
    print("Missing dependencies. Install with: pip install anthropic jsonschema")
    sys.exit(1)

# ============================================================================
# CONFIGURATION
# ============================================================================

PROJECT_DIR = Path(__file__).parent.parent
BRONZE_DIR = PROJECT_DIR / "bronze" / "raw"
SILVER_DIR = PROJECT_DIR / "silver"
SCHEMA_FILE = PROJECT_DIR / "extraction_schema.json"
PROMPT_FILE = PROJECT_DIR / "extraction_prompt.md"
TAXONOMY_FILE = PROJECT_DIR / "commodity_taxonomy.json"
MANIFEST_FILE = BRONZE_DIR / "manifest.csv"

# API Configuration
MODEL = "claude-haiku-4-5-20251001"  # Cheaper model (Haiku 4.5)
API_TIMEOUT = 60
MAX_RETRIES = 2

# Extraction Configuration
EXTRACTION_VERSION = "1.0"
VERIFY_FIRST_N = 2  # Number of extractions to verify before full run

# ============================================================================
# LOGGING SETUP
# ============================================================================

def setup_logging():
    """Configure logging to file and console."""
    log_dir = SILVER_DIR
    log_dir.mkdir(parents=True, exist_ok=True)

    log_file = log_dir / f"extraction_run_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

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
# SCHEMA & TAXONOMY VALIDATION
# ============================================================================

class SchemaValidator:
    """Validates extracted JSON against extraction_schema.json"""

    def __init__(self, schema_path: Path):
        with open(schema_path) as f:
            self.schema = json.load(f)

    def validate(self, data: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        """
        Validate data against schema.
        Returns: (is_valid, error_message)
        """
        try:
            jsonschema.validate(instance=data, schema=self.schema)
            return True, None
        except jsonschema.ValidationError as e:
            return False, f"Schema validation error: {e.message}"
        except Exception as e:
            return False, f"Validation error: {str(e)}"


class TaxonomyValidator:
    """Validates extracted commodities against commodity_taxonomy.json"""

    def __init__(self, taxonomy_path: Path):
        with open(taxonomy_path) as f:
            data = json.load(f)
            self.taxonomy = data['taxonomy']

        # Build flat lists for quick lookup
        self.valid_l1 = set(self.taxonomy.keys())
        self.valid_l2_by_l1 = {
            cat: set(k for k in commodities.keys()
                    if not k.startswith('All'))
            for cat, commodities in self.taxonomy.items()
        }
        self.valid_l3_by_l2 = {}
        for cat, commodities in self.taxonomy.items():
            for l2, derivatives in commodities.items():
                if isinstance(derivatives, list):
                    self.valid_l3_by_l2[l2] = set(derivatives)

    def validate_commodities(self, commodities: Dict[str, Any]) -> List[str]:
        """
        Validate commodity extractions.
        Returns: list of validation issues (empty if valid)
        """
        issues = []

        # Check L1 categories
        if 'level_1_categories' in commodities:
            for item in commodities['level_1_categories']:
                cat = item.get('category')
                if cat and cat not in self.valid_l1:
                    issues.append(f"Invalid L1 category: '{cat}' (not in taxonomy)")

        # Check L2 commodities
        if 'level_2_commodities' in commodities:
            for item in commodities['level_2_commodities']:
                l2 = item.get('commodity')
                if l2:
                    # Check if L2 exists in any L1 category
                    found = False
                    for l1, l2_set in self.valid_l2_by_l1.items():
                        if l2 in l2_set:
                            found = True
                            break
                    if not found:
                        issues.append(f"Invalid L2 commodity: '{l2}' (not in taxonomy)")

        # Check L3 derivatives
        if 'level_3_derivatives' in commodities:
            for item in commodities['level_3_derivatives']:
                l3 = item.get('derivative')
                if l3:
                    # Check if L3 exists in any L2 commodity
                    found = False
                    for l2, l3_set in self.valid_l3_by_l2.items():
                        if l3 in l3_set:
                            found = True
                            break
                    if not found:
                        issues.append(f"Invalid L3 derivative: '{l3}' (not in taxonomy)")

        return issues


# ============================================================================
# EXTRACTION ENGINE
# ============================================================================

class ExtractionEngine:
    """Handles transcript extraction via Claude API"""

    def __init__(self, api_key: Optional[str] = None, workspace_id: Optional[str] = None):
        # Initialize client with workspace ID for identity-linked API keys
        if workspace_id:
            self.client = anthropic.Anthropic(
                api_key=api_key,
                default_headers={"anthropic-workspace-id": workspace_id}
            )
        else:
            self.client = anthropic.Anthropic(api_key=api_key)
        self.model = MODEL
        self.schema_validator = SchemaValidator(SCHEMA_FILE)
        self.taxonomy_validator = TaxonomyValidator(TAXONOMY_FILE)

        # Load extraction prompt
        with open(PROMPT_FILE) as f:
            self.extraction_prompt = f.read()

    def extract(self, interview_id: str, transcript_text: str, dry_run: bool = False) -> Dict[str, Any]:
        """
        Extract structured data from transcript.

        Returns: extraction result dict with status, data, and metadata
        """
        result = {
            'interview_id': interview_id,
            'status': 'pending',
            'extraction': None,
            'validation': {
                'schema_valid': False,
                'schema_errors': [],
                'taxonomy_valid': False,
                'taxonomy_errors': [],
                'warnings': []
            },
            'api': {
                'model': self.model,
                'tokens_input': 0,
                'tokens_output': 0,
                'cost_estimate_usd': 0.0
            },
            'timestamp': datetime.now().isoformat()
        }

        if dry_run:
            logger.info(f"{interview_id}: DRY RUN (would extract {len(transcript_text)} chars)")
            result['status'] = 'dry_run'
            return result

        # Prepare extraction prompt
        system_prompt = self.extraction_prompt
        user_message = f"""Extract structured data from this interview transcript.

Interview ID: {interview_id}

TRANSCRIPT:
{transcript_text}

Return ONLY valid JSON conforming to the extraction_schema.json. No markdown, no explanation."""

        try:
            # Call Claude API
            logger.info(f"{interview_id}: Calling {self.model}...")
            response = self.client.messages.create(
                model=self.model,
                max_tokens=16000,  # 4096 truncated long transcripts mid-JSON
                temperature=0,  # Deterministic for structured extraction
                system=system_prompt,
                messages=[
                    {"role": "user", "content": user_message}
                ]
            )

            # Extract response
            response_text = response.content[0].text
            result['api']['tokens_input'] = response.usage.input_tokens
            result['api']['tokens_output'] = response.usage.output_tokens

            # Estimate cost (Haiku pricing)
            input_cost = (response.usage.input_tokens / 1_000_000) * 0.80
            output_cost = (response.usage.output_tokens / 1_000_000) * 4.00
            result['api']['cost_estimate_usd'] = input_cost + output_cost

            logger.info(
                f"{interview_id}: API response received. "
                f"Input: {response.usage.input_tokens} tokens, "
                f"Output: {response.usage.output_tokens} tokens, "
                f"Cost: ${result['api']['cost_estimate_usd']:.4f}"
            )

            if response.stop_reason == 'max_tokens':
                result['status'] = 'failed'
                result['validation']['schema_errors'].append(
                    f"Output truncated at {response.usage.output_tokens} tokens (max_tokens hit)"
                )
                logger.error(f"{interview_id}: Output truncated, not parsing")
                return result

            # Parse JSON (handle markdown code blocks and common escaping issues)
            try:
                # Strip markdown code blocks if present
                json_text = response_text.strip()
                if json_text.startswith('```'):
                    # Remove markdown wrapper: ```json\n...\n```
                    json_text = json_text.split('\n', 1)[1]  # Remove first line with ```json
                    json_text = json_text.rsplit('\n', 1)[0]  # Remove last line with ```

                # Try to parse directly
                try:
                    extraction_data = json.loads(json_text)
                except json.JSONDecodeError as parse_error:
                    # If parsing fails, try to fix common escaping issues
                    # Handle unescaped quotes inside strings (e.g., evidence fields)
                    import re

                    # Fix pattern: word"quote"word → word\"quote\"word (within value context)
                    # This is a best-effort fix for common issues
                    fixed_json = re.sub(r'(["\w])"([^"]*)"(["\w])', r'\1\\\"\2\\\"\3', json_text)

                    try:
                        extraction_data = json.loads(fixed_json)
                    except json.JSONDecodeError:
                        # If fix didn't work, raise original error
                        raise parse_error
            except json.JSONDecodeError as e:
                result['status'] = 'failed'
                result['validation']['schema_errors'].append(
                    f"JSON parse error: {str(e)}\nResponse: {response_text[:500]}"
                )
                logger.error(f"{interview_id}: Failed to parse JSON response")
                return result

            result['extraction'] = extraction_data

            # Validate schema
            schema_valid, schema_error = self.schema_validator.validate(extraction_data)
            result['validation']['schema_valid'] = schema_valid
            if schema_error:
                result['validation']['schema_errors'].append(schema_error)
                logger.warning(f"{interview_id}: Schema validation failed: {schema_error}")

            # Validate taxonomy (if commodities present)
            if 'taxonomy' in extraction_data and 'commodities' in extraction_data['taxonomy']:
                taxonomy_errors = self.taxonomy_validator.validate_commodities(
                    extraction_data['taxonomy']['commodities']
                )
                result['validation']['taxonomy_valid'] = len(taxonomy_errors) == 0
                result['validation']['taxonomy_errors'] = taxonomy_errors
                if taxonomy_errors:
                    logger.warning(f"{interview_id}: Taxonomy validation issues:")
                    for issue in taxonomy_errors:
                        logger.warning(f"  - {issue}")
            else:
                result['validation']['taxonomy_valid'] = True

            # Check avg confidence
            if 'quality_flags' in extraction_data:
                avg_conf = extraction_data['quality_flags'].get('avg_taxonomy_confidence', 0)
                if avg_conf < 0.6:
                    result['validation']['warnings'].append(
                        f"Low average confidence: {avg_conf:.2f} (< 0.6)"
                    )
                    extraction_data['quality_flags']['manual_review_needed'] = True

            # Set overall status
            if schema_valid and result['validation']['taxonomy_valid']:
                result['status'] = 'success'
            elif taxonomy_errors:
                result['status'] = 'manual_review_needed'
            else:
                result['status'] = 'partial'

            logger.info(f"{interview_id}: Extraction complete. Status: {result['status']}")
            return result

        except anthropic.APIError as e:
            result['status'] = 'failed'
            result['validation']['schema_errors'].append(f"API error: {str(e)}")
            logger.error(f"{interview_id}: API error: {str(e)}")
            return result
        except Exception as e:
            result['status'] = 'failed'
            result['validation']['schema_errors'].append(f"Unexpected error: {str(e)}")
            logger.error(f"{interview_id}: Unexpected error: {str(e)}")
            return result

# ============================================================================
# FILE OPERATIONS
# ============================================================================

def load_manifest() -> Dict[str, str]:
    """Load EX-code to filename mapping from manifest.csv"""
    manifest = {}
    with open(MANIFEST_FILE) as f:
        reader = csv.DictReader(f)
        for row in reader:
            manifest[row['ex_code']] = row['original_filename']
    return manifest

def get_unprocessed_interviews() -> List[tuple[str, Path]]:
    """
    Find unprocessed interviews.
    Returns: list of (ex_code, path) tuples
    """
    processed = set()
    if SILVER_DIR.exists():
        for json_file in SILVER_DIR.glob('*.json'):
            if json_file.name.startswith('EX'):
                ex_code = json_file.name.split('_')[0]
                processed.add(ex_code)

    unprocessed = []
    for txt_file in sorted(BRONZE_DIR.glob('EX*.txt')):
        ex_code = txt_file.name.split('_')[0]
        if ex_code not in processed:
            unprocessed.append((ex_code, txt_file))

    return unprocessed

def read_transcript(path: Path) -> str:
    """Read transcript text from file"""
    with open(path, 'r', encoding='utf-8') as f:
        return f.read()

def write_extraction(ex_code: str, result: Dict[str, Any]) -> Path:
    """Write extraction result to silver/EX0xx.json"""
    SILVER_DIR.mkdir(parents=True, exist_ok=True)

    output_file = SILVER_DIR / f"{ex_code}.json"

    # Only write extraction data if present
    output_data = {
        'interview_id': result['interview_id'],
        'extraction_timestamp': result['timestamp'],
        'extractor_version': EXTRACTION_VERSION,
        'api_model': result['api']['model'],
        'api_tokens': {
            'input': result['api']['tokens_input'],
            'output': result['api']['tokens_output'],
            'cost_usd': result['api']['cost_estimate_usd']
        },
        'validation': result['validation'],
        'status': result['status']
    }

    # Include extracted data if present
    if result['extraction']:
        output_data['data'] = result['extraction']

    with open(output_file, 'w', encoding='utf-8') as f:
        json.dump(output_data, f, indent=2, ensure_ascii=False)

    return output_file

def write_extraction_log(results: List[Dict[str, Any]]) -> Path:
    """Write JSONL extraction log"""
    log_file = SILVER_DIR / "extraction_log.jsonl"

    with open(log_file, 'a', encoding='utf-8') as f:
        for result in results:
            log_entry = {
                'interview_id': result['interview_id'],
                'status': result['status'],
                'timestamp': result['timestamp'],
                'validation': result['validation'],
                'api': result['api']
            }
            f.write(json.dumps(log_entry) + '\n')

    return log_file

def write_manifest() -> Path:
    """Write silver/manifest.csv"""
    SILVER_DIR.mkdir(parents=True, exist_ok=True)
    manifest_file = SILVER_DIR / "manifest.csv"

    with open(manifest_file, 'w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['ex_code', 'status', 'schema_valid', 'taxonomy_valid', 'timestamp'])

        # Read all extraction logs
        log_file = SILVER_DIR / "extraction_log.jsonl"
        if log_file.exists():
            with open(log_file) as lf:
                for line in lf:
                    if line.strip():
                        entry = json.loads(line)
                        writer.writerow([
                            entry['interview_id'],
                            entry['status'],
                            entry['validation']['schema_valid'],
                            entry['validation']['taxonomy_valid'],
                            entry['timestamp']
                        ])

    return manifest_file

# ============================================================================
# MAIN EXECUTION
# ============================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Phase 3: Extract structured data from bronze transcripts"
    )
    parser.add_argument('--dry-run', action='store_true',
                       help='Preview extraction without calling API')
    parser.add_argument('--limit', type=int, default=None,
                       help='Extract only first N transcripts')
    parser.add_argument('--all', action='store_true',
                       help='Re-extract every bronze transcript, even if silver output exists')
    parser.add_argument('--verify-only', action='store_true',
                       help=f'Extract only first {VERIFY_FIRST_N} for verification')

    args = parser.parse_args()

    logger.info("=" * 80)
    logger.info("Phase 3: Extraction Agent Started")
    logger.info(f"Model: {MODEL} (Haiku 4.5 - cheaper)")
    logger.info(f"Bronze source: {BRONZE_DIR}")
    logger.info(f"Silver output: {SILVER_DIR}")
    logger.info("=" * 80)

    # Check prerequisites
    if not SCHEMA_FILE.exists():
        logger.error(f"Schema file not found: {SCHEMA_FILE}")
        sys.exit(1)
    if not PROMPT_FILE.exists():
        logger.error(f"Prompt file not found: {PROMPT_FILE}")
        sys.exit(1)
    if not TAXONOMY_FILE.exists():
        logger.error(f"Taxonomy file not found: {TAXONOMY_FILE}")
        sys.exit(1)
    if not BRONZE_DIR.exists():
        logger.error(f"Bronze directory not found: {BRONZE_DIR}")
        sys.exit(1)

    # Load manifest
    manifest = load_manifest()
    logger.info(f"Loaded manifest: {len(manifest)} interviews")

    # Get unprocessed interviews
    if args.all:
        # One transcript per EX-code, as recorded in the bronze manifest
        with open(BRONZE_DIR / 'manifest.csv') as f:
            unprocessed = [(row['ex_code'], BRONZE_DIR / row['txt_filename']) for row in csv.DictReader(f)]
    else:
        unprocessed = get_unprocessed_interviews()
    logger.info(f"Interviews to extract: {len(unprocessed)}")

    if not unprocessed:
        logger.info("No unprocessed interviews found. All done!")
        return

    # Apply limits
    if args.verify_only:
        unprocessed = unprocessed[:VERIFY_FIRST_N]
        logger.info(f"Verification mode: extracting first {len(unprocessed)} only")
    elif args.limit:
        unprocessed = unprocessed[:args.limit]
        logger.info(f"Limit applied: extracting {len(unprocessed)} interviews")

    # Initialize extraction engine
    workspace_id = os.environ.get('ANTHROPIC_WORKSPACE_ID')
    engine = ExtractionEngine(workspace_id=workspace_id)

    # Run extraction
    results = []
    total_cost = 0.0

    for idx, (ex_code, txt_path) in enumerate(unprocessed, 1):
        logger.info(f"\n[{idx}/{len(unprocessed)}] Processing {ex_code}...")

        # Read transcript
        transcript = read_transcript(txt_path)

        # Extract
        result = engine.extract(ex_code, transcript, dry_run=args.dry_run)
        results.append(result)
        total_cost += result['api']['cost_estimate_usd']

        # Write output
        if not args.dry_run:
            output_file = write_extraction(ex_code, result)
            logger.info(f"  Written to: {output_file}")

        # Sleep between API calls to avoid rate limiting
        if idx < len(unprocessed) and not args.dry_run:
            time.sleep(1)

    # Write logs
    if not args.dry_run:
        log_file = write_extraction_log(results)
        manifest_file = write_manifest()
        logger.info(f"\nExtraction log: {log_file}")
        logger.info(f"Manifest: {manifest_file}")

    # Summary
    logger.info("\n" + "=" * 80)
    logger.info("EXTRACTION SUMMARY")
    logger.info("=" * 80)

    status_counts = {}
    for result in results:
        status = result['status']
        status_counts[status] = status_counts.get(status, 0) + 1

    for status, count in sorted(status_counts.items()):
        logger.info(f"  {status}: {count}")

    logger.info(f"\nTotal cost (USD): ${total_cost:.2f}")
    logger.info(f"Average cost per interview: ${total_cost / len(results):.4f}")

    # Highlight issues
    issues = [r for r in results if r['status'] in ['failed', 'manual_review_needed']]
    if issues:
        logger.warning(f"\n⚠ {len(issues)} interviews need manual review:")
        for result in issues:
            logger.warning(f"  - {result['interview_id']}: {result['status']}")
            for error in result['validation']['schema_errors']:
                logger.warning(f"    Schema: {error}")
            for error in result['validation']['taxonomy_errors']:
                logger.warning(f"    Taxonomy: {error}")

    logger.info("=" * 80)
    logger.info("Phase 3 Extraction Complete")
    logger.info("=" * 80)

if __name__ == '__main__':
    main()
