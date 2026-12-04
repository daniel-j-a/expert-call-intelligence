#!/usr/bin/env python3
"""
Human-in-the-loop step: apply reviewer-approved mappings to silver extractions.

Reads review/mapping_review.csv, applies every row whose decision is 'approve'
(or 'change', using your_value as the target; 'reject' drops the tag), then
re-validates each touched file with the same schema/taxonomy validators and
status rules as extract_silver.py. Applied mapping IDs are recorded in each
silver file under 'human_review' for the audit trail.

Usage:
    python scripts/apply_review.py [--dry-run]
"""

import csv
import json
import sys
import argparse
from datetime import datetime

from extract_silver import SchemaValidator, TaxonomyValidator, SCHEMA_FILE, TAXONOMY_FILE, SILVER_DIR, PROJECT_DIR

REVIEW_FILE = PROJECT_DIR / "review" / "mapping_review.csv"

# Review 'field' value -> (path to the list in the extraction, key holding the value)
COMMODITY_FIELDS = {
    'commodity L1': ('level_1_categories', 'category'),
    'commodity L2': ('level_2_commodities', 'commodity'),
    'commodity L3': ('level_3_derivatives', 'derivative'),
}


def target_list(data, field):
    """Return (list, key) holding the value a review row refers to"""
    taxonomy = data.setdefault('taxonomy', {})
    if field in COMMODITY_FIELDS:
        list_name, key = COMMODITY_FIELDS[field]
        return taxonomy.setdefault('commodities', {}).setdefault(list_name, []), key
    if field == 'function tier_1':
        return taxonomy.setdefault('functions', {}).setdefault('tier_1', []), 'function'
    if field == 'service feedback category':
        return data.setdefault('research_context', {}).setdefault('service_level_feedback', []), 'category'
    if field == 'company relationship':
        return taxonomy.setdefault('companies', []), 'relationship'
    raise ValueError(f"Unknown review field: {field}")


def apply_row(data, row):
    """Apply one approved mapping. Returns number of items changed."""
    items, key = target_list(data, row['field'])
    matches = [item for item in items if item.get(key) == row['extracted_value']]

    action, target = row['action'], row['target']
    if row['decision'] == 'change':
        target = row['your_value']
    elif row['decision'] == 'reject':
        action = 'drop'

    for item in matches:
        if action == 'rename':
            item[key] = target
        elif action == 'drop':
            items.remove(item)
        elif action == 'move_to_l1':
            items.remove(item)
            l1 = data['taxonomy']['commodities'].setdefault('level_1_categories', [])
            if not any(c.get('category') == target for c in l1):
                l1.append({'category': target, 'confidence': item.get('confidence'), 'evidence': item.get('evidence')})
        elif action == 'move_to_tier_2':
            items.remove(item)
            data['taxonomy']['functions'].setdefault('tier_2', []).append(item)
        else:
            raise ValueError(f"Unknown action '{action}' in {row['id']}")

    # Renamed tags can collide (e.g. two items now both 'Palm Kernel'); keep the first.
    # Only for tag lists: feedback items and companies legitimately share values.
    if row['field'] in COMMODITY_FIELDS or row['field'] == 'function tier_1':
        seen, deduped = set(), []
        for item in items:
            if item.get(key) in seen:
                continue
            seen.add(item.get(key))
            deduped.append(item)
        items[:] = deduped

    return len(matches)


def revalidate(record, schema_validator, taxonomy_validator):
    """Same status rules as ExtractionEngine.extract"""
    data = record['data']
    schema_valid, schema_error = schema_validator.validate(data)
    taxonomy_errors = taxonomy_validator.validate_commodities(data.get('taxonomy', {}).get('commodities', {}))

    record['validation']['schema_valid'] = schema_valid
    record['validation']['schema_errors'] = [schema_error] if schema_error else []
    record['validation']['taxonomy_valid'] = not taxonomy_errors
    record['validation']['taxonomy_errors'] = taxonomy_errors

    if schema_valid and not taxonomy_errors:
        record['status'] = 'success'
    elif taxonomy_errors:
        record['status'] = 'manual_review_needed'
    else:
        record['status'] = 'partial'


def main():
    parser = argparse.ArgumentParser(description="Apply approved review mappings to silver extractions")
    parser.add_argument('--dry-run', action='store_true', help='Show results without writing files')
    args = parser.parse_args()

    with open(REVIEW_FILE, encoding='utf-8') as f:
        rows = [r for r in csv.DictReader(f) if r['decision'] in ('approve', 'change', 'reject')]
    pending = sum(1 for r in csv.DictReader(open(REVIEW_FILE, encoding='utf-8')) if not r['decision'])
    if pending:
        print(f"Note: {pending} review rows have no decision yet and are skipped")

    schema_validator = SchemaValidator(SCHEMA_FILE)
    taxonomy_validator = TaxonomyValidator(TAXONOMY_FILE)

    by_interview = {}
    for row in rows:
        by_interview.setdefault(row['interview_id'], []).append(row)

    for interview_id, interview_rows in sorted(by_interview.items()):
        path = SILVER_DIR / f"{interview_id}.json"
        record = json.load(open(path, encoding='utf-8'))
        before = record['status']

        applied = []
        for row in interview_rows:
            changed = apply_row(record['data'], row)
            if changed == 0:
                print(f"  ! {row['id']}: '{row['extracted_value']}' not found in {interview_id}")
            applied.append(row['id'])

        revalidate(record, schema_validator, taxonomy_validator)
        record.setdefault('human_review', []).append({
            'applied_mappings': applied,
            'review_file': str(REVIEW_FILE.relative_to(PROJECT_DIR)),
            'applied_at': datetime.now().isoformat(),
        })

        remaining = record['validation']['schema_errors'] + record['validation']['taxonomy_errors']
        print(f"{interview_id}: {before} -> {record['status']}  ({', '.join(applied)})")
        for issue in remaining:
            print(f"    remaining: {issue[:110]}")

        if not args.dry_run:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(record, f, indent=2, ensure_ascii=False)


if __name__ == '__main__':
    sys.exit(main())
