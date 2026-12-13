#!/usr/bin/env python3
"""
scripts/fit_scorer.py — Pre-Application Fit Scoring & JD Language Classifier

Dynamically configured via candidate_config.json + blacklisted_companies.json:
- Target cities, regions, and distant reject cities
- Work mode filter (Office/Hybrid only vs. remote allowed)
- Contract filters (Werkstudent / Voluntary Internship / Part-Time vs. Pflichtpraktikum / Full-Time)
- Language gate (optional hard-reject for fluent / C1+ German)
- Domain keywords & disqualifying roles
- Dynamic company blacklist
"""

import json
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from scripts.config_loader import load_candidate_config

BLACKLIST_FILE = BASE_DIR / "blacklisted_companies.json"
FULL_REMOTE = re.compile(
    r"100\s*%\s*(?:remote|homeoffice)|\b(?:fully[- ]remote|remote[- ]first|remote[- ]only|vollständig remote|"
    r"deutschlandweit remote|remote (?:in|aus) (?:germany|deutschland))\b|\bremote \((?:germany|deutschland)\)",
    re.I,
)


def _named_city(city, location):
    return bool(re.search(rf"(?<!\w){re.escape(city)}(?!\w)", location))


def _location_preference(job, filters, location, description):
    country = str(job.get("country") or "").strip().casefold()
    if country and country not in {"de", "deu", "germany", "deutschland"}:
        return None, 0.0, ""
    workplace = str(job.get("workplace") or "").casefold()
    declared = f"{location} {workplace}"
    on_site = re.search(r"\b(?:hybrid|präsenz|vor ort|on[- ]?site|office only)\b", declared)
    remote_unconfirmed = re.search(
        r"\b(?:not remote|no remote|kein homeoffice|kein\w*(?:\s+[\w-]+){0,3}\s+remote|"
        r"remote[-\w ]{0,30}\bnicht (?:ausdrücklich )?bestätigt)\b", declared,
    )
    remote = (not remote_unconfirmed
              and (FULL_REMOTE.search(declared + " " + description)
                   or (not on_site and (job.get("is_remote") is True or _named_city("remote", declared)))))
    if remote:
        weight = 1.25 if filters.get("prefer_remote") else 0.8
        return "Remote", weight, "Remote work advertised. Verify eligibility to work from Germany."

    distance = job.get("distance_from_search_center_km")
    if isinstance(distance, (int, float)) and distance >= 0:
        if distance <= filters["search_radius_km"]:
            return location, 0.8, f"{distance:g} km from the configured search centre."
    else:
        for city, weight in filters.get("target_cities", {}).items():
            if _named_city(city.casefold(), location):
                return city, float(weight), "Regional location in the configured search area."

    for place in filters.get("secondary_scout_locations", []):
        city = place.split(",")[0].strip().casefold()
        if _named_city(city, location):
            return city, 0.6, "Secondary city; confirm office attendance."
    return None, 0.0, ""

# Disjoint high-signal stopwords for JD body language classification
GERMAN_STOPWORDS = {
    "und", "der", "die", "das", "für", "fuer", "mit", "von", "zu", "im",
    "den", "des", "auf", "bei", "ein", "eine", "einer", "eines", "einem",
    "wir", "sie", "dich", "dein", "deine", "deinen", "deiner", "unser",
    "unsere", "unserem", "unserer", "als", "auch", "oder", "sowie", "über",
    "ueber", "nach", "aus", "ist", "sind", "werden", "wird", "kann", "können",
    "koennen", "haben", "hast", "ihr", "ihre", "du", "bist", "suchen",
    "aufgaben", "profil", "bieten", "studium", "kenntnisse", "erfahrung",
    "bereich", "unterstützung", "unterstuetzung", "zusammenarbeit",
    "verantwortung", "sofort", "woche", "stunden", "unternehmen",
}

ENGLISH_STOPWORDS = {
    "and", "the", "for", "with", "of", "to", "on", "at", "a", "an",
    "we", "you", "your", "our", "as", "or", "about", "from", "is", "are",
    "will", "be", "can", "have", "has", "their", "this", "that", "which",
    "who", "what", "by", "responsibilities", "requirements", "qualifications",
    "experience", "skills", "role", "position", "support", "working",
    "student", "opportunity", "apply", "join", "strong", "knowledge",
    "company", "hours", "week", "looking", "degree", "ability",
}

# Hard-reject patterns for fluent / C1+ German requirements (enabled via candidate_config.json)
FLUENT_GERMAN_PATTERNS = [
    r"\b(?:flie(?:ß|ss)end\w*|verhandlungssicher\w*|muttersprach\w*|perfekt\w*|ausgezeichnet\w*|sehr\s+gut\w*|exzellent\w*)\s+(?:mündliche\s+und\s+schriftliche\s+|schriftliche\s+und\s+mündliche\s+)?(?:in\s+)?deutsch(?:kenntnisse|sprach\w*)?\b",
    r"\b(?:flie(?:ß|ss)end\w*|verhandlungssicher\w*|muttersprach\w*|sehr\s+gut\w*|ausgezeichnet\w*)\s+deutsch\s*[-–/]\s*und\s+englisch\w*",
    r"\bdeutsch(?:kenntnisse|sprach\w*)?\s*(?:auf\s+|ab\s+|niveau\s+)?(?:mind(?:estens)?\.?\s*)?(?:\(\s*)?(?:c1|c2|flie(?:ß|ss)end\w*|verhandlungssicher\w*|muttersprach\w*|sehr\s+gut\w*|in\s+wort\s+und\s+schrift)(?:\s*\))?",
    r"\bdeutsch(?:kenntnisse)?\s*[:\-–]\s*(?:mind(?:estens)?\.?\s*)?(?:c1|c2|sehr\s+gut\w*|flie(?:ß|ss)end\w*|verhandlungssicher\w*|muttersprach\w*)\b",
    r"\bdeutsch\s+und\s+englisch\s+(?:flie(?:ß|ss)end\w*|verhandlungssicher\w*|sehr\s+gut\w*|in\s+wort\s+und\s+schrift|auf\s+(?:c1|c2))",
    r"\b(?:c1|c2)\s*(?:[-–/]\s*niveau\s+|level\s+)?(?:in\s+)?(?:deutsch|german)\b",
    r"\bgerman\s*(?:language\s*)?(?:skills?\s*|proficiency\s*)?(?:at\s+|of\s+|level\s+)?(?:\(\s*)?(?:c1|c2|fluent|native|business\s+fluent|proficient|excellent)(?:\s*\))?",
    r"\b(?:fluent|excellent|native|business[- ]fluent|near[- ]native|c1|c2)\s+(?:in\s+)?(?:written\s+and\s+spoken\s+|spoken\s+and\s+written\s+)?german\b",
    r"\bgerman\s+and\s+english\s+(?:at\s+)?(?:fluent|business\s+fluent|c1|c2|native)\b",
]


def load_blacklist() -> List[Dict]:
    if not BLACKLIST_FILE.exists():
        return []
    try:
        data = json.loads(BLACKLIST_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def check_blacklist(company: str) -> Tuple[bool, str]:
    if not company:
        return False, ""
    comp_lower = company.lower()
    for item in load_blacklist():
        for kw in item.get("keywords", []):
            if kw and kw.lower() in comp_lower:
                return True, item.get("reason", f"Company '{company}' is blacklisted.")
    return False, ""


def detect_jd_language(title: str, description: str) -> str:
    """Classify JD language strictly from description body stopwords ('EN' or 'DE_B1').

    Never flips an English JD to DE_B1 solely because 'Werkstudent' or 'Praktik' appears in the title.
    """
    desc = (description or "").strip()
    words = re.findall(r"[a-zäöüß]+", desc.lower())
    de_hits = sum(1 for w in words if w in GERMAN_STOPWORDS)
    en_hits = sum(1 for w in words if w in ENGLISH_STOPWORDS)

    if (de_hits + en_hits) >= 3:
        return "DE_B1" if de_hits > en_hits else "EN"

    t_words = re.findall(r"[a-zäöüß]+", (title or "").lower())
    t_de = sum(1 for w in t_words if w in GERMAN_STOPWORDS or w in {
        "rechnungswesen", "buchhaltung", "wirtschaftsprüfung", "steuerberatung",
        "steuern", "einkauf", "vertrieb", "kundenservice", "risikomanagement",
        "unternehmensberatung", "datenmanagement", "hilfskraft",
    })
    t_en = sum(1 for w in t_words if w in ENGLISH_STOPWORDS or w in {
        "working", "intern", "internship", "finance", "accounting", "audit",
        "operations", "analytics", "business", "management", "assistant",
    })
    if t_de > t_en:
        return "DE_B1"
    return "EN"


def requires_fluent_german(text: str) -> Optional[str]:
    lower = text.lower()
    for pat in FLUENT_GERMAN_PATTERNS:
        m = re.search(pat, lower)
        if m:
            return m.group(0)
    return None


def _reject(reason: str, details: str, title: str, company: str, location: str, language: str) -> Dict:
    return {
        "score": 0.0,
        "passed": False,
        "decision": "REJECT",
        "action": "REJECT",
        "reason": reason,
        "details": details,
        "reasons": [details],
        "language": language,
        "matched_city": None,
        "title": title,
        "company": company,
        "location": location,
    }


def score_job(job: dict) -> dict:
    cfg = load_candidate_config()
    flt = cfg.get("filters", {})

    target_cities: Dict[str, float] = {
        str(k).lower(): float(v) for k, v in (flt.get("target_cities") or {}).items()
    }
    target_regions: List[str] = [str(r).lower() for r in (flt.get("target_regions") or [])]
    reject_cities: List[str] = [str(c).lower() for c in (flt.get("reject_cities") or [])]
    domain_keywords = flt.get("domain_keywords") or {"high": [], "medium": []}
    disqualifying_roles: List[str] = [str(r).lower() for r in (flt.get("disqualifying_roles") or [])]

    title = (job.get("title") or "").strip()
    company = (job.get("company") or "").strip()
    location = (job.get("location") or "").strip()
    desc = (job.get("description") or job.get("snippet") or "").strip()
    full_text = f"{title}\n{desc}".lower()
    loc_lower = location.lower()

    detected_lang = detect_jd_language(title, desc)

    # 1. Dynamic Blacklist Check
    for paused in flt.get("paused_scout_employers", []):
        if _named_city(paused.casefold(), company.casefold()):
            return _reject("EMPLOYER_PAUSED", f"Search is paused for {paused}.", title, company, location, detected_lang)
    is_bl, bl_reason = check_blacklist(company)
    if is_bl:
        return _reject("BLACKLISTED", bl_reason, title, company, location, detected_lang)

    # 2. Optional Hard-Reject Fluent / C1+ German
    if flt.get("reject_fluent_german", False):
        fluent_match = requires_fluent_german(full_text)
        if fluent_match:
            max_lvl = flt.get("german_max_level", "B1")
            return _reject(
                "REQUIRES_FLUENT_GERMAN",
                f"Hard-rejected: fluent/C1+ German requirement detected ('{fluent_match}'). Candidate max level is {max_lvl}.",
                title, company, location, detected_lang,
            )

    # 3. Optional Work Mode Check (Office / Hybrid ONLY; hard-reject 100% Remote)
    has_target_city_in_loc = any(c in loc_lower for c in target_cities)
    if flt.get("require_office_or_hybrid", False):
        is_remote_flag = job.get("is_remote") is True
        explicit_100_remote = bool(re.search(
            r"\b(100%\s*remote|full(?:y)?\s*remote|nur\s*homeoffice|pure\s*remote|vollständig\s*remote|komplett\s*remote|remote[- ]only)\b",
            f"{loc_lower} {full_text}",
        ))
        if (explicit_100_remote or (is_remote_flag and not has_target_city_in_loc)) and not re.search(r"\b(hybrid|vor[- ]ort|on[- ]site)\b", full_text):
            return _reject(
                "REMOTE_ONLY",
                "100% Remote / Homeoffice-only role rejected (Office or Hybrid in target region required).",
                title, company, location, detected_lang,
            )

    # 4. Contract Type Checks
    if flt.get("reject_mandatory_internship", False):
        if re.search(r"\b(pflichtpraktik\w*|mandatory\s*internship|pflichtpraktikumsbestätigung)\b", full_text):
            return _reject(
                "MANDATORY_INTERNSHIP",
                "Mandatory internship (Pflichtpraktikum) rejected per candidate_config.json.",
                title, company, location, detected_lang,
            )

    if flt.get("reject_full_time_only", False):
        if re.search(r"\b(40\s*stunden|40\s*h/woche|nur\s*vollzeit|full-time\s*only)\b", full_text) and \
           not re.search(r"\b(werkstudent\w*|teilzeit|working\s*student|part-time|praktik\w*|intern\b|student\w*\s+hilfskraft)\b", full_text):
            return _reject(
                "FULL_TIME_ONLY",
                "Full-Time only (40h/week) rejected per candidate_config.json.",
                title, company, location, detected_lang,
            )

    # 5. Disqualifying Roles Check
    title_lower = title.lower()
    for dr in disqualifying_roles:
        if dr in title_lower:
            return _reject(
                "DISQUALIFYING_ROLE",
                f"Disqualifying role type '{dr}'.",
                title, company, location, detected_lang,
            )

    # 6. Mandatory Extra Documents Check
    if flt.get("reject_mandatory_extra_docs", False):
        if re.search(
            r"\b(immatrikulationsbescheinigung\s*(?:ist\s*)?(?:zwingend|erforderlich|beizufügen|pflicht)"
            r"|notenspiegel\s*(?:ist\s*)?(?:zwingend|erforderlich|beizufügen|pflicht)"
            r"|notenübersicht\s*(?:ist\s*)?(?:zwingend|erforderlich|beizufügen|pflicht)"
            r"|mandatory\s+(?:transcript|enrollment\s+certificate))\b",
            full_text,
        ):
            return _reject(
                "MANDATORY_EXTRA_DOCS",
                "Job explicitly mandates enrollment certificate or grade transcript upload.",
                title, company, location, detected_lang,
            )

    # 7. Location Check
    matched_city = None
    city_weight = 0.0
    if flt.get("search_radius_km"):
        matched_city, city_weight, location_reason = _location_preference(job, flt, loc_lower, full_text)
        if not matched_city:
            return _reject(
                "OUT_OF_AREA", "Verify the advertised workplace against the configured search area and remote preferences.",
                title, company, location, detected_lang,
            )
    elif target_cities:
        for city, weight in target_cities.items():
            if city in loc_lower:
                matched_city = city
                city_weight = weight
                break
        if not matched_city:
            for rc in reject_cities:
                if rc in loc_lower:
                    return _reject(
                        "DISTANT_LOCATION",
                        f"Location '{location}' is in rejected distant city ({rc.capitalize()}).",
                        title, company, location, detected_lang,
                    )
            for city, weight in target_cities.items():
                if re.search(rf"\b{re.escape(city)}\b", full_text):
                    matched_city = city
                    city_weight = weight * 0.9
                    break

    # --- SCORING CALCULATION (1.0 to 5.0) ---
    score = 1.0
    reasons: List[str] = []

    if flt.get("search_radius_km"):
        score += city_weight
        reasons.append(location_reason)
    elif not target_cities:
        score += 1.0
    elif matched_city:
        score += city_weight
    elif any(reg in loc_lower for reg in target_regions):
        score += 0.5
        reasons.append("Generic target region; verify exact commute city.")
    elif not flt.get("require_office_or_hybrid", False) and (job.get("is_remote") is True or "remote" in loc_lower):
        score += 0.8
        reasons.append("Remote role accepted.")
    else:
        return _reject(
            "OUT_OF_AREA",
            f"Location '{location}' does not match configured target_cities in candidate_config.json.",
            title, company, location, detected_lang,
        )

    # Role Type Match (up to 1.5)
    if any(k in title_lower for k in ("werkstudent", "working student", "studentische aushilfe", "student assistant", "student worker")):
        score += 1.5
    elif any(k in title_lower for k in ("praktik", "intern")):
        score += 1.2
    elif any(k in title_lower for k in ("teilzeit", "part-time", "part time")):
        score += 1.0
    else:
        score += 0.8 if not flt.get("reject_full_time_only", False) else 0.4

    # Domain Match (up to 1.5)
    matched_domain = False
    for kw in (domain_keywords.get("high") or []):
        if kw.lower() in title_lower:
            score += 1.5
            matched_domain = True
            break
    if not matched_domain:
        med_list = domain_keywords.get("medium") or []
        domain_hits = sum(1 for kw in med_list if kw.lower() in full_text)
        if domain_hits >= 3:
            score += 1.2
        elif domain_hits >= 1:
            score += 0.8
        else:
            reasons.append("Weak target domain match.")

    # Easy Apply bonus
    if not flt.get("one_job_per_employer") and (
        job.get("easy_apply") or job.get("apply_type") in ("INDEED_EASY_APPLY", "LINKEDIN_EASY_APPLY", "STEPSTONE_QUICK_APPLY")
    ):
        score += 0.5

    min_score = float(flt.get("min_fit_score", 3.5))
    final_score = max(1.0, min(5.0, round(score, 1)))
    passed = final_score >= min_score
    decision = "APPLY" if final_score >= 4.0 else ("BORDERLINE" if passed else "REJECT")

    return {
        "score": final_score,
        "passed": passed,
        "decision": decision,
        "action": decision,
        "reason": "" if passed else "LOW_FIT_SCORE",
        "reasons": reasons,
        "language": detected_lang,
        "matched_city": matched_city,
        "title": title,
        "company": company,
        "location": location,
    }


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python3 scripts/fit_scorer.py '<json_string_or_file>'")
        sys.exit(1)

    raw = sys.argv[1]
    if os.path.exists(raw):
        data = json.loads(Path(raw).read_text(encoding="utf-8"))
    else:
        data = json.loads(raw)

    if isinstance(data, list):
        print(f"Scoring {len(data)} jobs...")
        for j in data:
            res = score_job(j)
            print(f"[{res['decision']}] {res['score']}/5.0 ({res['language']}): {j.get('company')} — {j.get('title')} ({j.get('location')})")
            if res.get("reason"):
                print(f"  Reason: {res['reason']} ({res.get('details', '')})")
    elif isinstance(data, dict):
        res = score_job(data)
        print(json.dumps(res, indent=2, ensure_ascii=False))
