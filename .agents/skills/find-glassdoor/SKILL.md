---
name: find-glassdoor
description: Slow-paced browser fallback scouting skill for glassdoor.de (/find-glassdoor) using Codex's built-in browser when python-jobspy is throttled, extracting full JDs and apply flow types.
---

# Glassdoor Browser Fallback Scouting Skill (`/find-glassdoor`)

Browser fallback for `https://www.glassdoor.de/Job/` when `scripts/scout_jobspy.py --sites glassdoor` is throttled or returns empty results. Uses Codex's built-in browser.

## Pacing & Anti-Bot Guardrails
- Glassdoor aggressively rate-limits automated browsing. Pause 3–6 seconds between listing clicks and inspect at most 15 listings per run.
- If a Cloudflare / login wall appears, **stop and use the built-in browser handoff**.

## Search Queries (Newest First)
Read target roles and cities from `candidate_config.json` and `profile.md`, then search on `https://www.glassdoor.de/Job/index.htm` sorted by **Datum / Most Recent** (last 3–7 days).

## Per-Listing Extraction & Ingest
1. Open each qualifying listing and extract full `description`, `company`, `title`, `location`, canonical `url`, and `apply_type` (`"EXTERNAL_PORTAL"` or `"GLASSDOOR_EASY_APPLY"`).
2. Enforce all filters from `candidate_config.json`, `profile.md`, and `blacklisted_companies.json`.
3. Ingest via `claim_job.py add`:
```json
[
  {
    "title": "Werkstudent Controlling (m/w/d)",
    "company": "Example GmbH",
    "location": "Berlin, Germany",
    "url": "https://www.glassdoor.de/job-listing/...",
    "apply_type": "EXTERNAL_PORTAL",
    "easy_apply": false,
    "source": "glassdoor",
    "description": "Full job description text..."
  }
]
```
```bash
.venv/bin/python claim_job.py add glassdoor_batch.json --source glassdoor
```
