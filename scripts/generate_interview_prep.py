#!/usr/bin/env python3
"""
scripts/generate_interview_prep.py — On-Demand Tailored STAR Interview Prep CLI

Invoked ONLY on demand via /prep <job_id>:
    python3 scripts/generate_interview_prep.py --job-id <job_id>

Reads candidate_config.json (interview_prep section), applications/<job_id>/job_description.txt,
and applications/<job_id>/tailor_patch.json to generate applications/<job_id>/interview_prep.md
with honest, interview-defensible STAR stories.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from scripts.config_loader import load_candidate_config

APPS_DIR = BASE_DIR / "applications"
QUEUE_FILE = BASE_DIR / "queue.json"


def _format_star_stories(stories: List[Dict], is_german: bool) -> str:
    if not stories:
        if is_german:
            return "_Noch keine STAR-Beispiele in `candidate_config.json` unter `interview_prep.star_stories_de` hinterlegt._"
        return "_No STAR stories configured yet in `candidate_config.json` under `interview_prep.star_stories_en`._"

    blocks: List[str] = []
    for idx, s in enumerate(stories, start=1):
        title = s.get("title", f"Story {idx}")
        blocks.append(
            f"### STAR {idx}: {title}\n"
            f"- **Situation**: {s.get('situation', '')}\n"
            f"- **Task**: {s.get('task', '')}\n"
            f"- **Action**: {s.get('action', '')}\n"
            f"- **Result**: {s.get('result', '')}"
        )
    return "\n\n".join(blocks)


def _format_talking_points(points: List[str]) -> str:
    if not points:
        return "1. Update `interview_prep.talking_points_en` / `talking_points_de` in `candidate_config.json`."
    return "\n".join(f"{idx}. {pt}" for idx, pt in enumerate(points, start=1))


def generate_prep_sheet(job_id: str, job_info: Dict, job_desc: str = "", patch: Dict = None) -> str:
    cfg = load_candidate_config()
    cand = cfg.get("candidate", {})
    prep_cfg = cfg.get("interview_prep", {})
    patch = patch or {}

    title = job_info.get("title", "Working Student")
    company = job_info.get("company", "Company")
    default_city = cand.get("city", "Berlin")
    default_country = cand.get("country", "Germany")
    location = job_info.get("location", f"{default_city}, {default_country}")
    lang = job_info.get("language", "EN")
    is_german = lang == "DE_B1"

    matched_kw: List[str] = patch.get("matched_keywords") or []
    kw_line = ", ".join(matched_kw) if matched_kw else "(Extract keywords from job_description.txt)"
    default_headlines = cand.get("default_headline", {})
    tailored_headline = patch.get("headline") or default_headlines.get(lang) or default_headlines.get("EN") or ""
    jd_snippet = (job_desc[:900].strip() + ("..." if len(job_desc) > 900 else "")) if job_desc else "(No job_description.txt saved)"

    if is_german:
        lang_profile = prep_cfg.get("language_profile_de", "Siehe profile.md")
        stories_md = _format_star_stories(prep_cfg.get("star_stories_de") or [], is_german=True)
        points_md = _format_talking_points(prep_cfg.get("talking_points_de") or [])
        return f"""# Interview-Vorbereitung: {title} @ {company}

**Job ID**: `{job_id}`\\
**Position**: {title}\\
**Unternehmen**: {company}\\
**Standort**: {location}\\
**Sprachprofil**: {lang_profile}\\
**Positionierung (CV-Headline)**: {tailored_headline}\\
**Fokus-Keywords aus Stellenanzeige**: {kw_line}

---

## 1. Kernpunkte der Stellenanzeige (Auszug)
> {jd_snippet.replace(chr(10), chr(10) + '> ')}

---

## 2. Authentische STAR-Beispiele (100% verifizierbar im Gespräch)

{stories_md}

---

## 3. Kurze Antworten auf Standardfragen
{points_md}
"""

    lang_profile = prep_cfg.get("language_profile_en", "See profile.md")
    stories_md = _format_star_stories(prep_cfg.get("star_stories_en") or [], is_german=False)
    points_md = _format_talking_points(prep_cfg.get("talking_points_en") or [])
    return f"""# Interview Preparation Guide: {title} @ {company}

**Job ID**: `{job_id}`\\
**Role**: {title}\\
**Company**: {company}\\
**Location**: {location}\\
**Language Profile**: {lang_profile}\\
**CV Positioning**: {tailored_headline}\\
**Target JD Keywords**: {kw_line}

---

## 1. Job Description Excerpt
> {jd_snippet.replace(chr(10), chr(10) + '> ')}

---

## 2. Authentic, Interview-Proof STAR Stories

{stories_md}

---

## 3. Core Talking Points
{points_md}
"""


def generate_prep_for_job(job_id: str) -> bool:
    app_dir = APPS_DIR / job_id
    app_dir.mkdir(parents=True, exist_ok=True)

    cfg = load_candidate_config()
    cand = cfg.get("candidate", {})
    default_loc = f"{cand.get('city', 'Berlin')}, {cand.get('country', 'Germany')}"

    job_info = {"id": job_id, "title": "Working Student", "company": "Company", "location": default_loc, "language": "EN"}
    if QUEUE_FILE.exists():
        data = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
        for j in data.get("jobs", []):
            if j.get("id") == job_id:
                job_info = j
                break

    desc_file = app_dir / "job_description.txt"
    job_desc = desc_file.read_text(encoding="utf-8") if desc_file.exists() else ""

    patch_file = app_dir / "tailor_patch.json"
    patch = json.loads(patch_file.read_text(encoding="utf-8")) if patch_file.exists() else {}

    content = generate_prep_sheet(job_id, job_info, job_desc, patch)
    prep_path = app_dir / "interview_prep.md"
    prep_path.write_text(content, encoding="utf-8")
    print(f"[{job_id}] Generated on-demand interview prep -> {prep_path}")
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="On-demand STAR interview prep generator")
    parser.add_argument("--job-id", help="Job ID (e.g. job_1)")
    parser.add_argument("positional_job_id", nargs="?", help="Optional positional job ID")
    args = parser.parse_args()
    jid = args.job_id or args.positional_job_id
    if not jid:
        parser.print_help()
        sys.exit(1)
    ok = generate_prep_for_job(jid)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
