# ECtHR Case Law Crawler

A simple crawler for ECtHR judgments from the HUDOC database, focused on English Chamber cases generated with Claude Code.

## Overview

This repository provides a pipeline to:
- collect HUDOC item IDs,
- fetch case metadata,
- download judgment text resources,
- extract structured sections from HTML,
- split legal reasoning into article-related segments,
- and finally build a unified JSONL dataset.

The workflow is designed to keep downloaded files separate from parsed output, so you can rerun extraction or dataset building without re-downloading everything.

## Step-by-step workflow

### 1. Collect HUDOC item IDs

This step searches HUDOC and writes the list of matching item IDs to a text file.

```bash
python3 hudoc_crawler.py list-itemids --output data/itemids.txt
```

The output file contains one HUDOC item ID per line.

### 2. Fetch metadata for the collected IDs

This step downloads metadata for each item ID and saves it as JSONL.

```bash
python3 hudoc_crawler.py fetch-metadata --itemids data/itemids.txt --output data/metadata.jsonl
```

The metadata includes case name, applicants, defendants, articles, conclusion, importance, and more.

### 3. Download judgment PDFs

If you need the original PDF judgments, this step downloads them for each item ID.

```bash
python3 hudoc_crawler.py download-pdfs --itemids data/itemids.txt --output-dir data/pdfs
```

This is useful for archival purposes or when HTML is unavailable.

### 4. Download judgment HTML with PDF fallback

This step attempts to download HTML versions of the judgments. When HTML is unavailable, it falls back to PDF and stores both under `data/html-or-pdf`.

```bash
python3 hudoc_crawler.py download-html --itemids data/itemids.txt
```

A status file is written to `data/html-or-pdf/status.csv` so you can see which downloads succeeded and which fell back to PDF.

### 5. Extract plain-text sections from HTML

This step parses downloaded HTML and extracts the main judgment sections into structured JSONL records.

```bash
python3 hudoc_crawler.py extract-sections --html-dir data/html-or-pdf --output data/sections.jsonl
```

Extracted fields include:
- `facts` from the factual background section,
- `relevant_legal_framework` from the legal framework section,
- `legal_reasoning` from the Court's reasoning section.

### 6. Split legal reasoning into article-based segments

This step takes the extracted section data and produces a record for each segment of legal reasoning tied to specific articles.

```bash
python3 hudoc_crawler.py split-legal-reasoning --itemids data/itemids.txt --html-dir data/html-or-pdf --sections-file data/sections.jsonl --output data/legal_reasoning_segments.jsonl
```

Each segment contains:
- `heading` for the reasoning subsection,
- `articles` referenced in that subsection,
- `text` with the reasoning content.

### 7. Build the unified dataset

This final step merges metadata and extracted sections into a single dataset file.

```bash
python3 hudoc_crawler.py build-dataset --itemids data/itemids.txt --metadata-file data/metadata.jsonl --sections-file data/sections.jsonl --output data/dataset.jsonl
```

The dataset includes:
- `itemid`
- `name`
- `applicants`
- `defendants`
- `judgementdate` normalized to `YYYY-MM-DD`
- `articles`
- `conclusion`
- `violations`
- `importance`
- `separateopinion`
- extracted text fields such as `facts`, `relevant_legal_framework`, and `legal_reasoning`

## Optional command flags

- `--query`: override the default HUDOC search query used by `list-itemids`
- `--batch-size`: control how many IDs are fetched per API page when collecting item IDs
- `--max`: limit the total number of cases fetched for testing or debugging

## Tests

Run the test suite with:

```bash
python3 -m unittest tests.test_hudoc_crawler
```

The tests may rely on HUDOC network access and can skip if the service is unavailable.
