---
name: scout
description: Multi-platform job scouting router (/scout) that runs python-jobspy first for Indeed, LinkedIn, and Glassdoor, then uses Codex's built-in browser sub-skills for StepStone, XING, englishjobs.de, and browser fallbacks.
---

# Multi-Platform Job Scouting Router (`/scout`)

Discovers fresh matching jobs based on target cities, domains, contract types, and language settings in `candidate_config.json` and `profile.md`, saving full JDs into `applications/<job_id>/job_description.txt`.

## Usage & Routing
| Trigger | Execution Path |
|---|---|
| `/scout` or `/scout all` | 1) `scripts/scout_jobspy.py` (`indeed linkedin glassdoor`) → 2) `/find-stepstone` → 3) `/find-xing` → 4) `/find-english` |
| `/scout fast` or `/scout jobspy` | `scripts/scout_jobspy.py` only (`indeed`, `linkedin`, `glassdoor`) |
| `/scout stepstone` | Delegate to `/find-stepstone` |
| `/scout xing` | Delegate to `/find-xing` |
| `/scout english` | Delegate to `/find-english` |
| `/scout linkedin` | `scripts/scout_jobspy.py --sites linkedin` (fallback to `/find-linkedin` if rate-limited) |
| `/scout glassdoor` | `scripts/scout_jobspy.py --sites glassdoor` (fallback to `/find-glassdoor` if throttled) |

## Step 1: Fast Hybrid Scrape (Zero Browser Tokens)
Run targeted queries derived from `profile.md` / `candidate_config.json` via `scripts/scout_jobspy.py`:
```bash
.venv/bin/python scripts/scout_jobspy.py --sites indeed linkedin glassdoor --search "Target role" --location ALL --hours-old 168 --results 15
```
- With a configured radius, `--location ALL` uses the configured centre and radius for boards that support it. It also searches configured secondary and remote locations. Confirm the office location, remote eligibility, and attendance in the actual vacancy. For an unfamiliar local city, verify its straight-line distance from the search centre and record `distance_from_search_center_km` before importing.
- Check the existing queue and the temporary employer pause list. Verify availability, the required degree and language levels, and any fixed start deadline against the candidate profile before adding a vacancy.
- When one job per employer is enabled, collect verified results from employer sites and job boards in a single batch. Applier ranks eligible vacancies by fit, then early-career level, direct apply route and posting date. The best role for each new employer is added. Employers in any part of the queue, including past applications, are skipped. Confirm corporate aliases in candidate settings when the brand or legal name differs.

## Step 2: Browser-Only Boards (Codex's built-in browser, Sequential)
Execute sequentially with 1 browser worker:
1. **`/find-stepstone`**: `stepstone.de` (target postal codes from `profile.md`, sorted by date).
2. **`/find-xing`**: `xing.com/jobs` (target cities from `candidate_config.json`).
3. **`/find-english`**: `englishjobs.de` (target region).
4. Browser fallbacks (`/find-linkedin`, `/find-glassdoor`) ONLY if `scout_jobspy.py` is rate-limited or returns 0 listings.

## Step 3: Post-Scout Summary
```bash
.venv/bin/python claim_job.py render
.venv/bin/python claim_job.py status
```
Report newly added jobs (`id`, `company`, `title`, `location`, `source`, `language`, `fit_score`), updated `BOARD.md` counts.
