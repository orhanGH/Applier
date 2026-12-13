---
name: find-english
description: Scouts fresh English-speaking jobs in target cities on englishjobs.de using Codex's built-in browser with full JD capture (/find-english).
---

# englishjobs.de Scouting Skill (`/find-english`)

Scouts `https://englishjobs.de` sequentially via Codex's built-in browser.

## Workflow
1. Check target cities, work-mode, contract, and domain filters in `candidate_config.json` and `profile.md`.
2. Navigate to the candidate's target region on `https://englishjobs.de` (e.g., `https://englishjobs.de/in/berlin`) and sort by **Newest** first.
3. Filter/scan for target cities and role types (`Working Student`, `Werkstudent`, `Intern`, `Internship`, `Part-Time`, or whatever is configured in `profile.md`).
4. Open each qualifying listing sequentially and extract the **full job description text** (`description`) and canonical job URL (`url`).
5. Verify strict qualification rules from `candidate_config.json`, `profile.md`, and `blacklisted_companies.json`.

## Ingest (Unified Schema)
```json
[
  {
    "title": "Working Student Finance Analytics (m/f/d)",
    "company": "Company Name",
    "location": "Berlin, Germany",
    "url": "https://englishjobs.de/job/...",
    "apply_type": "EXTERNAL_PORTAL",
    "easy_apply": false,
    "source": "englishjobs",
    "description": "Full job description text..."
  }
]
```
```bash
.venv/bin/python claim_job.py add englishjobs_batch.json --source englishjobs
```
(`claim_job.py add` auto-classifies language from `description`, scores fit, fuzzy-dedups companies, saves `applications/<job_id>/job_description.txt`, and renders `BOARD.md`.)
