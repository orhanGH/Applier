---
name: find-xing
description: Scouts fresh jobs on xing.com/jobs in target cities using Codex's built-in browser (/find-xing).
---

# XING Scouting Skill (`/find-xing`)

Scouts `https://www.xing.com/jobs` sequentially using Codex's built-in browser.

## Authentication Check
1. Open `https://www.xing.com/jobs` and inspect with the built-in browser.
2. If redirected to XING login or blocked by an anti-bot challenge, stop and use the built-in browser handoff.

## Search & Filters
Read target cities, keywords, and employment types from `candidate_config.json` and `profile.md`, then filter sequentially on `xing.com/jobs` sorted by **Newest / Datum**.

## Per-Listing Extraction & Qualification
Open each matching job sequentially and capture the **full job description** (`description`) and direct ATS/XING URL (`url`). Enforce all eligibility, location, language, contract, domain, and blacklist rules from `candidate_config.json`, `profile.md`, and `blacklisted_companies.json`.

## Ingest (Unified Schema)
```json
[
  {
    "title": "Job Title",
    "company": "Company Name",
    "location": "Berlin, Germany",
    "url": "https://www.xing.com/jobs/...",
    "apply_type": "EXTERNAL_PORTAL",
    "easy_apply": false,
    "source": "xing",
    "description": "Full job description text..."
  }
]
```
```bash
.venv/bin/python claim_job.py add xing_batch.json --source xing
```
(`claim_job.py add` automatically detects `EN` vs `DE_B1`, runs `fit_scorer.py`, fuzzy-dedups companies, saves `applications/<job_id>/job_description.txt`, and renders `BOARD.md`.)
