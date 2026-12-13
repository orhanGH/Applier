---
name: find-stepstone
description: Scouts fresh jobs on stepstone.de by target postal code / city using Codex's built-in browser, capturing full JDs and quick-apply vs external-portal tags (/find-stepstone).
---

# StepStone Scouting Skill (`/find-stepstone`)

Scouts `https://www.stepstone.de` sequentially via Codex's built-in browser.

## Search Strategy (By Postal Code / City, Newest First)
Read target roles, cities, and postal codes from `candidate_config.json` and `profile.md`. Run sequentially (radius `25`–`30` km, sorted by date / `Neueste zuerst`).

Example URL pattern:
```
https://www.stepstone.de/jobs/<role-slug>/in-<postal-code-or-city>?radius=30&sort=2&ag=age_7
```

## Workflow
1. Open the board in the built-in browser, accept/dismiss cookie consent banner once.
2. Inspect listings with the built-in browser. Open promising roles one at a time and extract the **full job description text** (`description`).
3. Pre-filter strictly against `candidate_config.json`, `profile.md`, and `blacklisted_companies.json`.
4. Detect apply flow:
   - `"STEPSTONE_QUICK_APPLY"` (`easy_apply: true`) if **Schnellbewerbung / In 1 Minute bewerben** is available.
   - `"EXTERNAL_PORTAL"` (`easy_apply: false`) if applying redirects to an external ATS.
5. Ingest via `claim_job.py add` (writes `queue.json` + `applications/<job_id>/job_description.txt` + runs `fit_scorer.py` & fuzzy company dedup):
```json
[
  {
    "title": "Werkstudent Controlling (m/w/d)",
    "company": "Example GmbH",
    "location": "Berlin",
    "url": "https://www.stepstone.de/stellenangebote--...",
    "apply_type": "STEPSTONE_QUICK_APPLY",
    "easy_apply": true,
    "source": "stepstone",
    "description": "Full raw job description text..."
  }
]
```
```bash
.venv/bin/python claim_job.py add stepstone_batch.json --source stepstone
```
6. Report newly added job IDs and updated `BOARD.md` counts.
