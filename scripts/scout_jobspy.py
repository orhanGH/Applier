#!/usr/bin/env python3
"""
scripts/scout_jobspy.py — Fast Hybrid Job Scraper (Indeed, LinkedIn, Glassdoor)

Uses python-jobspy to scrape fresh jobs with full descriptions (zero browser tokens),
filters them through scripts/fit_scorer.py (configured via candidate_config.json),
checks duplicates, and ingests passing jobs directly via claim_job.py add
(automatically saving applications/<job_id>/job_description.txt).

If invoked with system Python lacking python-jobspy, automatically re-execs under workspace .venv/bin/python.
"""

import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
VENV_DIR = BASE_DIR / ".venv"
VENV_PYTHON = VENV_DIR / "bin" / "python"

try:
    from jobspy import scrape_jobs
except ImportError as exc:
    # The venv executable may be a symlink to the system Python in WSL.
    if VENV_PYTHON.exists() and Path(sys.prefix).resolve() != VENV_DIR.resolve():
        os.execv(str(VENV_PYTHON), [str(VENV_PYTHON), *sys.argv])
    print(f"ERROR: could not import python-jobspy: {exc}", file=sys.stderr)
    print("Run: .venv/bin/python -m pip install -r requirements.txt", file=sys.stderr)
    sys.exit(1)

import argparse
import json
import math
import random
import tempfile
import time
from typing import Any, Dict, List

sys.path.insert(0, str(BASE_DIR))
from claim_job import cmd_add, load_queue, select_scout_jobs
from scripts.config_loader import load_candidate_config
from scripts.fit_scorer import detect_jd_language, score_job

LINKEDIN_MAX_RESULTS = 25


def _clean_val(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and math.isnan(val):
        return ""
    s = str(val).strip()
    return "" if s.lower() == "nan" else s


def _parse_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, float) and math.isnan(val):
        return False
    return str(val).strip().lower() in {"true", "1", "yes"}


def _infer_apply_type(site: str, job_url: str, direct_url: str) -> str:
    s = site.lower()
    if s == "indeed":
        return "INDEED_EASY_APPLY" if not direct_url else "EXTERNAL_PORTAL"
    if s == "linkedin":
        return "LINKEDIN_EASY_APPLY" if not direct_url else "EXTERNAL_PORTAL"
    return "EXTERNAL_PORTAL"


def scrape_location(
    sites: List[str],
    search_term: str,
    location: str,
    hours_old: int,
    results_wanted: int,
    country: str,
    *,
    distance_miles: int | None = None,
    remote_only: bool = False,
) -> List[Dict]:
    """Run jobspy.scrape_jobs with safe per-site caps (LinkedIn <= 25)."""
    rows: List[Dict] = []

    site_batches: List[tuple] = []
    non_li = [s for s in sites if s.lower() != "linkedin"]
    has_li = any(s.lower() == "linkedin" for s in sites)

    if non_li:
        site_batches.append((non_li, results_wanted))
    if has_li:
        site_batches.append((["linkedin"], min(results_wanted, LINKEDIN_MAX_RESULTS)))

    for idx, (batch_sites, cap) in enumerate(site_batches):
        if idx > 0:
            time.sleep(random.uniform(1.5, 3.0))
        try:
            kwargs: Dict[str, Any] = {
                "site_name": batch_sites,
                "search_term": search_term,
                "location": location,
                "results_wanted": cap,
                "hours_old": hours_old,
                "country_indeed": country,
            }
            if "linkedin" in batch_sites:
                kwargs["linkedin_fetch_description"] = True
            if distance_miles is not None:
                kwargs["distance"] = distance_miles
            if remote_only:
                kwargs["is_remote"] = True
            df = scrape_jobs(**kwargs)
            if df is None or df.empty:
                continue
            for _, row in df.iterrows():
                site = _clean_val(row.get("site")) or batch_sites[0]
                job_url = _clean_val(row.get("job_url"))
                direct_url = _clean_val(row.get("job_url_direct"))
                url = job_url or direct_url
                if not url:
                    continue
                title = _clean_val(row.get("title"))
                company = _clean_val(row.get("company"))
                loc = _clean_val(row.get("location"))
                desc = _clean_val(row.get("description"))
                date_posted = _clean_val(row.get("date_posted"))
                is_remote = _parse_bool(row.get("is_remote"))
                apply_type = _infer_apply_type(site, job_url, direct_url)
                rows.append({
                    "title": title,
                    "company": company,
                    "location": loc,
                    "country": _clean_val(row.get("country")),
                    "url": url,
                    "job_url_direct": direct_url,
                    "description": desc,
                    "date_posted": date_posted,
                    "is_remote": is_remote,
                    "source": site.lower(),
                    "apply_type": apply_type,
                    "easy_apply": apply_type in {"INDEED_EASY_APPLY", "LINKEDIN_EASY_APPLY"},
                })
        except Exception as e:
            print(f"  [warn] scrape_jobs failed for sites={batch_sites}, loc='{location}': {e}", file=sys.stderr)
    return rows


def main() -> None:
    cfg = load_candidate_config()
    flt = cfg.get("filters", {})
    default_locations: List[str] = flt.get("default_scout_locations") or []
    default_country: str = flt.get("default_country") or "Germany"

    parser = argparse.ArgumentParser(description="Hybrid JobSpy scraper configured via candidate_config.json")
    parser.add_argument("--sites", nargs="+", default=["indeed", "linkedin", "glassdoor"],
                        help="JobSpy sites to query (e.g. indeed linkedin glassdoor)")
    parser.add_argument("--search", required=True, action="append", help="Repeat to rank several job searches together")
    primary_locations = ["ALL"] if flt.get("search_radius_km") else default_locations[:1]
    parser.add_argument("--location", nargs="+", default=primary_locations,
                        help="One or more locations (or pass 'ALL' for all default_scout_locations in candidate_config.json)")
    parser.add_argument("--hours-old", type=int, default=72, help="Max posting age in hours (default: 72)")
    parser.add_argument("--results", type=int, default=25, help="Results wanted per query (LinkedIn capped at 25)")
    parser.add_argument("--country", default=default_country, help=f"Country for Indeed/Glassdoor (default: {default_country})")
    parser.add_argument("--dry-run", action="store_true", help="Score and preview without modifying queue.json")
    args = parser.parse_args()

    searches = []
    centre = flt.get("search_center")
    radius = flt.get("search_radius_km")
    radius_miles = round(radius / 1.609344) if centre and radius else None
    for loc in args.location:
        if loc.strip().upper() == "ALL":
            places = [centre] if radius_miles else default_locations
            for place in places:
                searches.append((place, radius_miles if place == centre else None, False))
            searches.extend((place, None, False) for place in flt.get("secondary_scout_locations", []))
            searches.extend((place, None, True) for place in flt.get("remote_scout_locations", []))
        else:
            place = loc.strip()
            searches.append((place, radius_miles if place == centre else None, False))

    searches = list(dict.fromkeys(searches))
    if not searches:
        parser.error("Set filters.default_scout_locations in candidate_config.json or pass --location.")
    print(f"[scout_jobspy] Sites={args.sites} | Search='{args.search}' | Locations={searches} | Hours={args.hours_old} | Results={args.results} | DryRun={args.dry_run}")

    raw_jobs: List[Dict] = []
    queries = [(term, loc, miles, remote_only) for term in args.search for loc, miles, remote_only in searches]
    for i, (term, loc, miles, remote_only) in enumerate(queries):
        if i > 0:
            time.sleep(random.uniform(1.8, 3.2))
        print(f"  Searching '{term}' in '{loc}'...")
        batch = scrape_location(args.sites, term, loc, args.hours_old, args.results, args.country,
                                distance_miles=miles, remote_only=remote_only)
        print(f"  -> fetched {len(batch)} raw listing(s)")
        raw_jobs.extend(batch)

    q = load_queue()
    existing_jobs = q.get("jobs", [])

    eligible: List[Dict] = []
    rejected_fit = 0
    duplicates = 0
    reject_reasons: Dict[str, int] = {}

    for j in raw_jobs:
        j["language"] = detect_jd_language(j.get("title", ""), j.get("description", ""))
        res = score_job(j)
        j["fit_score"] = res["score"]
        j["fit_action"] = res["decision"]
        if not res["passed"]:
            rejected_fit += 1
            r = res.get("reason") or "LOW_FIT"
            reject_reasons[r] = reject_reasons.get(r, 0) + 1
            continue
        eligible.append(j)

    passing = []
    for job, reason in select_scout_jobs(eligible, existing_jobs, flt):
        if reason:
            duplicates += 1
        else:
            passing.append(job)

    print("\n--- Scout Summary ---")
    print(f"  Raw fetched:    {len(raw_jobs)}")
    print(f"  Duplicate jobs or employers: {duplicates}")
    print(f"  Fit rejected:   {rejected_fit} {reject_reasons if reject_reasons else ''}")
    print(f"  Passing filter: {len(passing)}")

    if args.dry_run:
        for p in passing:
            print(f"  [DRY-RUN PASS] {p['fit_score']}/5 ({p['language']}, {p['source']}): {p['company']} — {p['title']} ({p['location']}) -> {p['url']}")
        print("[scout_jobspy] Dry-run complete (queue.json untouched).")
        return

    if not passing:
        print("[scout_jobspy] No new passing jobs to ingest.")
        return

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(passing, tf, ensure_ascii=False, indent=2)
        tmp_path = tf.name
    try:
        res_add = cmd_add(tmp_path)
        print(f"[scout_jobspy] Ingestion complete: added={res_add['added']}, skipped={res_add['skipped']}")
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


if __name__ == "__main__":
    main()
