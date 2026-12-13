---
name: find-linkedin
description: Browser-based LinkedIn job scouting skill (/find-linkedin) using Codex's built-in browser with standardized freshness filters (r259200 default 3 days, r86400 for --fresh) and full JD extraction.
---

# LinkedIn Scouting Skill (`/find-linkedin`)

Uses Codex's built-in browser. Use `scripts/scout_jobspy.py --sites linkedin` first; invoke this skill when browser-level Easy Apply inspection or fallback scouting is needed.

## Authentication Check
1. Open `https://www.linkedin.com/jobs/search/`.
2. If not signed in, **stop and use the built-in browser handoff**.

## Standardized Search Queries (Newest First)
- Default freshness: **`f_TPR=r259200`** (last 3 days / 72 hours)
- `--fresh` mode: **`f_TPR=r86400`** (last 24 hours)
- Sort: **`sortBy=DD`** (most recent first)

Build search URLs using the candidate's target roles and cities from `candidate_config.json` / `profile.md`:
```
https://www.linkedin.com/jobs/search/?keywords=<URL_ENCODED_QUERY>&location=<CITY>&f_TPR=r259200&sortBy=DD
```

## Extraction & Qualification
- Pace gently (max 20–25 listings inspected per run to avoid LinkedIn throttling).
- Click each listing to capture the **full job description** (`description`) and canonical `/jobs/view/<id>/` URL (`url`).
- Tag `apply_type`:
  - `"LINKEDIN_EASY_APPLY"` (`easy_apply: true`) when LinkedIn **Easy Apply / Einfach bewerben** button is present.
  - `"EXTERNAL_PORTAL"` (`easy_apply: false`) when it redirects to an external ATS.
- Enforce all filters from `candidate_config.json`, `profile.md`, and `blacklisted_companies.json`.

## Ingest (Unified Schema)
```json
[
  {
    "title": "Working Student Finance (m/f/d)",
    "company": "Example GmbH",
    "location": "Berlin, Germany",
    "url": "https://www.linkedin.com/jobs/view/1234567890/",
    "apply_type": "LINKEDIN_EASY_APPLY",
    "easy_apply": true,
    "source": "linkedin",
    "description": "Full job description text..."
  }
]
```
```bash
.venv/bin/python claim_job.py add linkedin_batch.json --source linkedin
```
(`claim_job.py add` runs `detect_jd_language`, `fit_scorer.py`, fuzzy company dedup, saves `applications/<job_id>/job_description.txt`, and renders `BOARD.md`.)
