#!/usr/bin/env python3
"""
Convert DOCX transcripts to plain TXT files.

Reads all .docx files from raw_transcripts/, extracts paragraph text,
and writes to bronze/raw/ with EX-codes assigned in alphabetical order.

Creates a manifest.csv mapping EX-codes to original filenames.
"""

import os
import re
import csv
from pathlib import Path
from docx import Document

# Directories
PROJECT_DIR = Path(__file__).parent.parent
SOURCE_DIR = PROJECT_DIR / "raw_transcripts"
OUTPUT_DIR = PROJECT_DIR / "bronze" / "raw"
MANIFEST_FILE = OUTPUT_DIR / "manifest.csv"

# Ensure output directory exists
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

def sanitize_filename(filename: str) -> str:
    """Sanitize filename for safe filesystem use."""
    # Remove .docx extension if present
    if filename.endswith('.docx'):
        filename = filename[:-5]
    # Replace spaces with underscores
    filename = filename.replace(' ', '_')
    # Remove brackets and other special chars, keep alphanumeric, underscores, hyphens
    filename = re.sub(r'[^\w\-]', '', filename)
    return filename

def extract_text_from_docx(docx_path: str) -> str:
    """Extract all paragraph text from a DOCX file."""
    doc = Document(docx_path)
    text_lines = [paragraph.text for paragraph in doc.paragraphs if paragraph.text.strip()]
    return '\n'.join(text_lines)

def main():
    # List all .docx files in source directory
    docx_files = sorted([f for f in SOURCE_DIR.glob('*.docx')])

    if not docx_files:
        print(f"No .docx files found in {SOURCE_DIR}")
        return

    print(f"Found {len(docx_files)} .docx files. Converting...")

    manifest = []
    converted_count = 0
    skipped_count = 0

    for idx, docx_path in enumerate(docx_files, start=1):
        ex_code = f"EX{idx:03d}"
        original_name = docx_path.name
        sanitized = sanitize_filename(original_name)
        output_filename = f"{ex_code}_{sanitized}.txt"
        output_path = OUTPUT_DIR / output_filename

        # Skip if already converted
        if output_path.exists():
            print(f"  {ex_code}: SKIP (already exists)")
            skipped_count += 1
            manifest.append({
                'ex_code': ex_code,
                'original_filename': original_name,
                'txt_filename': output_filename
            })
            continue

        # Extract text and write to output
        try:
            text = extract_text_from_docx(str(docx_path))
            with open(output_path, 'w', encoding='utf-8') as f:
                f.write(text)
            print(f"  {ex_code}: {original_name}")
            converted_count += 1
            manifest.append({
                'ex_code': ex_code,
                'original_filename': original_name,
                'txt_filename': output_filename
            })
        except Exception as e:
            print(f"  {ex_code}: ERROR - {e}")

    # Write manifest
    with open(MANIFEST_FILE, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=['ex_code', 'original_filename', 'txt_filename'])
        writer.writeheader()
        writer.writerows(manifest)

    print(f"\n✓ Converted: {converted_count}")
    print(f"✓ Skipped: {skipped_count}")
    print(f"✓ Total: {len(manifest)}")
    print(f"✓ Manifest written to: {MANIFEST_FILE}")

if __name__ == '__main__':
    main()
