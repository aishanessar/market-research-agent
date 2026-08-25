# Automated Market Research Agent + Demand Calculator

Two Python tools built to speed up primary market research and demand modeling for a real-estate-linked product category:

## `ResearchAuto.py` — automated research pipeline

- Uses **Playwright** to drive a real headless browser (so JS-rendered pages are captured in full, not just raw server HTML).
- Extracts structured data from developer/listing pages using **Google Gemini** with a strict **Pydantic** schema (`ExtractionResult` / `BuildingData`) — the model returns validated JSON, not free text.
- Automatically discovers and crawls linked detail pages from listing pages (e.g. a developer's project index), with safeguards against runaway crawling.
- Handles Gemini rate limits and transient errors with automatic retry/backoff, and stops cleanly (saving partial results) if the daily quota is exhausted.
- Deduplicates the same project when it appears across multiple source sites.
- Feeds extracted quantities straight into a demand-calculation model and exports the result to Excel/CSV.

**What this replaced:** manually opening dozens of developer and listing pages, reading each one, and building the same table by hand — previously an estimated ~2 weeks of work, now a ~5-hour automated run.

## `DemandCalculator.py` — standalone demand model

A small, dependency-free calculator that converts a housing unit count and room-count range into estimated demand for a fixtures/units metric, using a room-count distribution and a per-room-type unit factor. Runs as an interactive CLI.

## Setup

```bash
pip install -r requirements.txt
playwright install chromium
export GEMINI_API_KEY="your-key-here"   # ResearchAuto.py only
python ResearchAuto.py     # or: python DemandCalculator.py
```

## Note on data

The URLs and output examples in `ResearchAuto.py` are configured for a specific market-research use case tied to current work; sample output data is intentionally not included in this repository. The code itself is fully generic — point `URLS` at any set of listing/detail pages and adjust the extraction schema and calculator logic for your own use case.

## Author

Aisha Mokhammad — [linkedin.com/in/aisha-nessar-1b8a74352](https://linkedin.com/in/aisha-nessar-1b8a74352)
