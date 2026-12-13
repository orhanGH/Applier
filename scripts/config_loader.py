#!/usr/bin/env python3
"""
scripts/config_loader.py — Shared loader for candidate_config.json

Provides a single source of truth for candidate identity, PDF filename slugs,
job filters, employer headers, verification bounds, and interview prep data.
"""

import json
import re
from pathlib import Path
from typing import Any, Dict, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_FILE = BASE_DIR / "candidate_config.json"

DEFAULT_CONFIG: Dict[str, Any] = {
    "candidate": {
        "full_name": "",
        "file_slug": "",
        "email": "",
        "obsolete_emails": [],
        "city": "",
        "country": "",
        "country_de": "",
        "target_summary": "",
        "default_headline": {"EN": "", "DE_B1": ""},
    },
    "filters": {
        "require_office_or_hybrid": False,
        "reject_mandatory_internship": False,
        "reject_full_time_only": False,
        "reject_fluent_german": False,
        "german_max_level": "B1",
        "reject_mandatory_extra_docs": False,
        "min_fit_score": 3.5,
        "default_country": "Germany",
        "default_scout_locations": [],
        "target_cities": {},
        "target_regions": [],
        "reject_cities": [],
        "domain_keywords": {"high": [], "medium": []},
        "disqualifying_roles": [],
    },
    "verification": {
        "forbidden_graduation_years": [],
        "expected_graduation_hint": "",
        "enforce_german_max_b1": False,
        "enforce_no_extra_doc_claims": True,
        "default_allowed_employers": [],
    },
    "cv": {
        "experience_blocks": {"EN": [], "DE_B1": []},
        "immutable_languages_row": {"EN": "", "DE_B1": ""},
    },
    "interview_prep": {
        "language_profile_en": "",
        "language_profile_de": "",
        "star_stories_en": [],
        "star_stories_de": [],
        "talking_points_en": [],
        "talking_points_de": [],
    },
}


def load_candidate_config(config_path: Path = CONFIG_FILE) -> Dict[str, Any]:
    """Load candidate_config.json merged over safe defaults."""
    merged = json.loads(json.dumps(DEFAULT_CONFIG))
    if not config_path.exists():
        return merged
    try:
        user_cfg = json.loads(config_path.read_text(encoding="utf-8"))
        if isinstance(user_cfg, dict):
            for section, val in user_cfg.items():
                if isinstance(val, dict) and isinstance(merged.get(section), dict):
                    merged[section].update(val)
                else:
                    merged[section] = val
    except Exception:
        pass
    return merged


def get_file_slug(cfg: Dict[str, Any] = None) -> str:
    cfg = cfg or load_candidate_config()
    cand = cfg.get("candidate", {})
    slug = (cand.get("file_slug") or "").strip()
    if not slug:
        full_name = (cand.get("full_name") or "Candidate").strip()
        slug = re.sub(r"[^A-Za-z0-9]+", "_", full_name).strip("_") or "Candidate"
    return slug


def get_pdf_filenames(lang: str = "EN", cfg: Dict[str, Any] = None) -> Tuple[str, str]:
    """Return (cv_filename, cover_letter_filename) for the given language ('EN' or 'DE_B1')."""
    slug = get_file_slug(cfg)
    if lang == "DE_B1":
        return f"Lebenslauf_{slug}.pdf", f"Anschreiben_{slug}.pdf"
    return f"{slug}_CV.pdf", f"{slug}_Cover_Letter.pdf"
