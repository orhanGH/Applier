#!/usr/bin/env python3
"""
claim_job.py — Job Application Pipeline State Manager

Features:
- Exclusive file locking on .queue.lock (fcntl.flock)
- Single source of truth for company dedup: queue.json (APPLIED/ALREADY_APPLIED) + data/legacy_applied_companies.json
- Fuzzy company deduplication (normalized suffix stripping + SequenceMatcher >= 0.86 + token-subset matching)
- URL integrity check (--allow-no-url to bypass) & automatic job_description.txt persistence
- Integrated fit_scorer.py (filters configured via candidate_config.json + blacklisted_companies.json)
- Reconciled BOARD.md rendering where sum(status buckets) == total jobs
- Human approval of the exact application packet before claiming or recording submission
- Reserved submission attempts and channel-specific proof before APPLIED
- next-tailor [--limit N] command for batch LLM tailoring
"""

import datetime
import difflib
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import urllib.parse
from pathlib import Path
from time import time as unix_time
from typing import Dict, List, Optional, Set, Tuple

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from scripts.config_loader import get_pdf_filenames, load_candidate_config
from scripts.application_approval import APPLICATION_ACTIONS, application_snapshot
from scripts.verify_cv_facts import verify_application_assets

try:
    from scripts.fit_scorer import detect_jd_language, score_job
except ImportError:
    score_job = None
    detect_jd_language = None

QUEUE_FILE = BASE_DIR / "queue.json"
BOARD_FILE = BASE_DIR / "BOARD.md"
LOCK_FILE = BASE_DIR / ".queue.lock"
BLACKLIST_FILE = BASE_DIR / "blacklisted_companies.json"
LEGACY_COMPANIES_FILE = BASE_DIR / "data" / "legacy_applied_companies.json"
APPS_DIR = BASE_DIR / "applications"
LOG_DIR = BASE_DIR / "logs"
PIPELINE_LOG = LOG_DIR / "pipeline.jsonl"
SCREENING_SOURCE = BASE_DIR / "scripts" / "screening_answers.json"

KNOWN_STATUSES = {
    "NEW", "BUILDING", "CLAIMED", "TAILORED", "AWAITING_APPROVAL", "APPROVED", "AWAITING_MANUAL_SUBMISSION", "SUBMISSION_PENDING", "APPLIED", "ALREADY_APPLIED", "INTERVIEW",
    "MANUAL_ACTION", "MANUAL_NEEDED", "MANUAL_REQUIRED",
    "FAILED", "REJECTED", "EXPIRED", "SITE_ERROR", "BLACKLISTED",
    "SKIPPED_MISSING_DOCS", "NEW_EMAIL_DIRECT", "EMAIL_DIRECT", "EXTERNAL_PORTAL", "ARCHIVED", "OFFER", "WITHDRAWN",
}
APPROVAL_STATUSES = {"AWAITING_APPROVAL", "APPROVED", "CLAIMED"}
PROTECTED_STATUSES = APPROVAL_STATUSES | {"BUILDING", "ALREADY_APPLIED", "AWAITING_MANUAL_SUBMISSION", "SUBMISSION_PENDING", "INTERVIEW", "ARCHIVED", "OFFER", "WITHDRAWN"}

LEGAL_AND_REGIONAL_TOKENS = {
    "gmbh", "ag", "se", "kg", "ohg", "mbh", "mbb", "co", "e", "v", "ev",
    "inc", "ltd", "llc", "ggmbh", "eg", "sarl", "limited", "corp", "corporation",
    "aktiengesellschaft", "partnerschaft", "kommanditgesellschaft",
    "deutschland", "germany", "group", "holding", "international", "services",
}

GENERIC_SINGLE_TOKENS = {
    "deutsche", "german", "global", "europe", "finance", "consulting",
    "media", "digital", "capital", "bank", "energy", "research",
    "partner", "partners", "management", "solutions", "systems",
    "advisory", "ventures", "trading", "logistics", "mobility",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.datetime.now().isoformat()


def _log_event(event: str, job_id: str, agent: str = "", old_status: str = "", new_status: str = "", notes: str = "") -> None:
    LOG_DIR.mkdir(exist_ok=True)
    record = {
        "timestamp": _now_iso(),
        "event": event,
        "job_id": job_id,
        "agent": agent,
        "old_status": old_status,
        "new_status": new_status,
        "notes": notes,
    }
    with open(PIPELINE_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _job_num(job: Dict) -> int:
    try:
        return int(str(job.get("id", "job_0")).replace("job_", ""))
    except Exception:
        return 0


def is_blacklisted(company_name: str) -> Tuple[bool, str]:
    if not company_name:
        return False, ""
    comp_lower = company_name.lower()
    if BLACKLIST_FILE.exists():
        try:
            bl = json.loads(BLACKLIST_FILE.read_text(encoding="utf-8"))
            for item in bl:
                for kw in item.get("keywords", []):
                    if kw and kw.lower() in comp_lower:
                        return True, item.get("reason", "Company is blacklisted")
        except Exception:
            pass
    return False, ""


def get_lock():
    lock_fd = open(LOCK_FILE, "w")
    fcntl.flock(lock_fd, fcntl.LOCK_EX)
    return lock_fd


def release_lock(lock_fd) -> None:
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        lock_fd.close()
    except Exception:
        pass


def load_queue() -> Dict:
    if not QUEUE_FILE.exists():
        return {"jobs": []}
    try:
        return json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"jobs": []}


def save_queue(data: Dict) -> None:
    pending = QUEUE_FILE.with_name(f".{QUEUE_FILE.name}.{secrets.token_hex(8)}.tmp")
    try:
        pending.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        pending.replace(QUEUE_FILE)
    finally:
        pending.unlink(missing_ok=True)
    render_board(data)


# ---------------------------------------------------------------------------
# Fuzzy Company & URL Deduplication
# ---------------------------------------------------------------------------

def normalize_company(name: str) -> str:
    """Normalize company name by removing parentheticals, punctuation, and legal/regional suffixes."""
    if not name:
        return ""
    s = name.lower().strip()
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"[^\w\s]", " ", s, flags=re.UNICODE)
    s = s.replace("_", " ")
    tokens = [t for t in s.split() if t and t not in LEGAL_AND_REGIONAL_TOKENS]
    return " ".join(tokens).strip()


def companies_match(name_a: str, name_b: str) -> bool:
    """Return True if two company names refer to the same organization."""
    na = normalize_company(name_a)
    nb = normalize_company(name_b)
    if not na or not nb:
        return False
    if na == nb:
        return True

    if difflib.SequenceMatcher(None, na, nb).ratio() >= 0.86:
        return True

    ta = set(na.split())
    tb = set(nb.split())
    if len(ta) <= len(tb):
        smaller_str, smaller_toks, larger_toks = na, ta, tb
    else:
        smaller_str, smaller_toks, larger_toks = nb, tb, ta

    if len(smaller_str) >= 5 and smaller_toks.issubset(larger_toks):
        if len(smaller_toks) == 1 and smaller_str in GENERIC_SINGLE_TOKENS:
            return False
        return True

    return False


def scout_employer_key(name: str, filters: Dict) -> str:
    """Group legal-name variations and confirmed brand aliases for scouting."""
    normalized = normalize_company(name).replace(" ", "")
    if not normalized:
        return ""
    for brand, aliases in filters.get("scout_employer_aliases", {}).items():
        if normalized in {normalize_company(alias).replace(" ", "") for alias in aliases}:
            return normalize_company(brand).replace(" ", "")
    return normalized


def scout_rank(job: Dict) -> tuple:
    title = str(job.get("title", "")).casefold()
    early_career = bool(re.search(r"\b(?:junior\w*|trainee\w*|graduate|berufseinstieg|werkstudent\w*|working student)\b", title))
    direct = bool(job.get("application_url") or job.get("job_url_direct") or job.get("source") == "careers")
    try:
        posted = datetime.date.fromisoformat(str(job.get("date_posted", ""))[:10]).toordinal()
    except ValueError:
        posted = 0
    score = job.get("fit_score")
    return (-score if isinstance(score, (int, float)) else 0, not early_career, not direct, -posted, str(job.get("url", "")))


def select_scout_jobs(items, existing_jobs, filters):
    seen_roles = set().union(*(vacancy_keys(job) for job in existing_jobs))
    unique_employers = filters.get("one_job_per_employer", False)
    seen_employers = {scout_employer_key(job.get("company", ""), filters) for job in existing_jobs}
    for item in sorted(items, key=scout_rank) if unique_employers else items:
        keys = vacancy_keys(item)
        employer = scout_employer_key(item.get("company", ""), filters)
        if unique_employers and not employer:
            yield item, "employer is not identified"
        elif not keys.isdisjoint(seen_roles):
            yield item, "already in queue or selected in this batch"
        elif unique_employers and employer and employer in seen_employers:
            yield item, "employer already in queue or selected in this batch"
        else:
            seen_roles.update(keys)
            seen_employers.add(employer)
            yield item, ""


def load_applied_company_pool(jobs: List[Dict]) -> List[str]:
    """Build combined applied company list from queue.json + data/legacy_applied_companies.json."""
    pool: List[str] = []
    seen_raw: Set[str] = set()

    for j in jobs:
        if j.get("status") in {"APPLIED", "ALREADY_APPLIED"}:
            comp = (j.get("company") or "").strip()
            if comp and comp.lower() not in seen_raw:
                pool.append(comp)
                seen_raw.add(comp.lower())

    if LEGACY_COMPANIES_FILE.exists():
        try:
            legacy = json.loads(LEGACY_COMPANIES_FILE.read_text(encoding="utf-8"))
            if isinstance(legacy, list):
                for c in legacy:
                    cs = str(c).strip()
                    if cs and cs.lower() not in seen_raw:
                        pool.append(cs)
                        seen_raw.add(cs.lower())
        except Exception:
            pass

    return pool


def find_matching_applied_company(company: str, applied_pool: List[str]) -> Optional[str]:
    for existing in applied_pool:
        if companies_match(company, existing):
            return existing
    return None


def normalize_key(job: Dict) -> str:
    url = (job.get("url") or "").strip()
    if "indeed.com" in url and "jk=" in url:
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        if "jk" in qs and qs["jk"]:
            return f"indeed_jk_{qs['jk'][0]}"
    if "linkedin.com/jobs/view/" in url:
        m = re.search(r"linkedin\.com/jobs/view/(\d+)", url)
        if m:
            return f"linkedin_id_{m.group(1)}"
    clean_url = url.split("?")[0].rstrip("/").lower()
    if clean_url:
        return f"url_{clean_url}"
    comp = normalize_company(job.get("company", ""))
    title = re.sub(r"[^a-z0-9]", "", (job.get("title") or "").lower())
    return f"{comp}_{title}"


def is_valid_url(url: str) -> bool:
    if not url or not isinstance(url, str):
        return False
    u = url.strip()
    return u.startswith("http://") or u.startswith("https://")


# ---------------------------------------------------------------------------
# BOARD.md rendering (reconciled counts == total)
# ---------------------------------------------------------------------------

def render_board(data: Optional[Dict] = None) -> Dict[str, int]:
    if data is None:
        data = load_queue()
    jobs = data.get("jobs", [])
    cfg = load_candidate_config()
    cand = cfg.get("candidate", {})
    cand_name = cand.get("full_name", "Candidate")
    target_summary = cand.get("target_summary", "Configure target_summary in candidate_config.json")

    total = len(jobs)
    buckets = {
        "APPLIED": 0,
        "ALREADY_APPLIED": 0,
        "TAILORED": 0,
        "BUILDING": 0,
        "AWAITING_APPROVAL": 0,
        "APPROVED": 0,
        "SUBMISSION_PENDING": 0,
        "AWAITING_MANUAL_SUBMISSION": 0,
        "INTERVIEW": 0,
        "CLAIMED": 0,
        "NEW": 0,
        "EXTERNAL_PORTAL": 0,
        "MANUAL": 0,
        "NEW_EMAIL_DIRECT": 0,
        "EXPIRED_ERROR": 0,
        "SKIPPED_MISSING_DOCS": 0,
        "BLACKLISTED": 0,
        "FAILED_REJECTED": 0,
        "OTHER": 0,
    }

    for j in jobs:
        s = (j.get("status") or "NEW").upper()
        if s == "APPLIED":
            buckets["APPLIED"] += 1
        elif s == "ALREADY_APPLIED":
            buckets["ALREADY_APPLIED"] += 1
        elif s == "TAILORED":
            buckets["TAILORED"] += 1
        elif s in {"BUILDING", "AWAITING_APPROVAL", "APPROVED", "AWAITING_MANUAL_SUBMISSION", "SUBMISSION_PENDING", "INTERVIEW"}:
            buckets[s] += 1
        elif s == "CLAIMED":
            buckets["CLAIMED"] += 1
        elif s == "NEW":
            buckets["NEW"] += 1
        elif s == "EXTERNAL_PORTAL":
            buckets["EXTERNAL_PORTAL"] += 1
        elif s in {"MANUAL_ACTION", "MANUAL_NEEDED", "MANUAL_REQUIRED"}:
            buckets["MANUAL"] += 1
        elif s in {"NEW_EMAIL_DIRECT", "EMAIL_DIRECT"}:
            buckets["NEW_EMAIL_DIRECT"] += 1
        elif s in {"EXPIRED", "SITE_ERROR"}:
            buckets["EXPIRED_ERROR"] += 1
        elif s == "SKIPPED_MISSING_DOCS":
            buckets["SKIPPED_MISSING_DOCS"] += 1
        elif s == "BLACKLISTED":
            buckets["BLACKLISTED"] += 1
        elif s in {"FAILED", "REJECTED"}:
            buckets["FAILED_REJECTED"] += 1
        else:
            buckets["OTHER"] += 1

    summary_parts = [
        f"Total: `{total}`",
        f"**Applied**: `{buckets['APPLIED']}`",
        f"**Already Applied**: `{buckets['ALREADY_APPLIED']}`",
        f"**Tailored**: `{buckets['TAILORED']}`",
        f"**Building**: `{buckets['BUILDING']}`",
        f"**Awaiting Approval**: `{buckets['AWAITING_APPROVAL']}`",
        f"**Approved**: `{buckets['APPROVED']}`",
        f"**Submission pending**: `{buckets['SUBMISSION_PENDING']}`",
        f"**Awaiting manual submission**: `{buckets['AWAITING_MANUAL_SUBMISSION']}`",
        f"**Interviews**: `{buckets['INTERVIEW']}`",
        f"**Claimed**: `{buckets['CLAIMED']}`",
        f"**New**: `{buckets['NEW']}`",
        f"**External Portals**: `{buckets['EXTERNAL_PORTAL']}`",
        f"**Manual Action**: `{buckets['MANUAL']}`",
        f"**Pending Email (Not Applied)**: `{buckets['NEW_EMAIL_DIRECT']}`",
        f"**Expired/Error**: `{buckets['EXPIRED_ERROR']}`",
        f"**Skipped (Docs)**: `{buckets['SKIPPED_MISSING_DOCS']}`",
        f"**Blacklisted**: `{buckets['BLACKLISTED']}`",
    ]
    if buckets["FAILED_REJECTED"] > 0:
        summary_parts.append(f"**Failed/Rejected**: `{buckets['FAILED_REJECTED']}`")
    if buckets["OTHER"] > 0:
        summary_parts.append(f"**Other**: `{buckets['OTHER']}`")

    lines = [
        "# Job Application Pipeline Board",
        "",
        f"**Candidate**: {cand_name} | **Target**: {target_summary}",
        f"**Last Updated**: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "**Summary**: " + " | ".join(summary_parts),
        "",
    ]

    # --- Needs Human Action table ---
    action_jobs = [
        j for j in jobs
        if (j.get("status") or "").upper() in {"AWAITING_APPROVAL", "SUBMISSION_PENDING", "MANUAL_ACTION", "MANUAL_NEEDED", "MANUAL_REQUIRED", "EXTERNAL_PORTAL", "NEW_EMAIL_DIRECT", "EMAIL_DIRECT"}
    ]
    if action_jobs:
        lines += [
            "## Needs Human Action",
            "",
            "| Job ID | Company | Role | Status | Blocker | URL | CV Path | Cover Letter Path |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for j in action_jobs:
            jid = j.get("id", "")
            company = (j.get("company") or "").replace("|", "-")
            title = (j.get("title") or "").replace("|", "-")
            status = j.get("status", "")
            notes = (j.get("notes") or "").replace("|", "-")
            if status == "SUBMISSION_PENDING":
                notes = "Submission reserved. Check the outcome before any retry."
            url = j.get("url", "#")
            lang = j.get("language", "EN")
            cv_name, cl_name = get_pdf_filenames(lang, cfg)
            base_rel = f"applications/{jid}/upload" if (APPS_DIR / jid / "upload" / cv_name).exists() else f"applications/{jid}"
            cv_path = f"`{base_rel}/{cv_name}`"
            cl_path = f"`{base_rel}/{cl_name}`"
            link_str = f"[Link]({url})" if is_valid_url(url) else "-"
            lines.append(f"| `{jid}` | {company} | {title} | `{status}` | {notes} | {link_str} | {cv_path} | {cl_path} |")
        lines.append("")

    # --- Full jobs table ---
    lines += [
        "## All Jobs",
        "",
        "| Job ID | Title | Company | Location | Source | Lang | Fit | Easy Apply | Status | Claimed By | Link | Review |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]

    for job in jobs:
        jid = job.get("id", "N/A")
        title = (job.get("title") or "").replace("|", "-")
        company = (job.get("company") or "").replace("|", "-")
        location = (job.get("location") or "").replace("|", "-")
        source = job.get("source", job.get("platform", "indeed"))
        lang = job.get("language", "EN")
        fit_score = job.get("fit_score")
        fit_str = f"`{fit_score}/5`" if fit_score is not None else "-"
        easy_apply = "Yes" if (job.get("easy_apply") or job.get("apply_type") in {"INDEED_EASY_APPLY", "LINKEDIN_EASY_APPLY", "STEPSTONE_QUICK_APPLY"}) else "No"
        status = job.get("status", "NEW")
        claimed_by = job.get("claimed_by", "-") or "-"
        url = job.get("url", "")
        link_str = f"[View]({url})" if is_valid_url(url) else "-"
        review = f"[Open](applications/{jid}/REVIEW.md)" if (APPS_DIR / jid / "REVIEW.md").is_file() else "-"
        lines.append(f"| `{jid}` | **{title}** | {company} | {location} | {source} | {lang} | {fit_str} | {easy_apply} | `{status}` | {claimed_by} | {link_str} | {review} |")

    lines.append("")
    BOARD_FILE.write_text("\n".join(lines), encoding="utf-8")
    return buckets


# ---------------------------------------------------------------------------
# Application approval
# ---------------------------------------------------------------------------

def _find_job(data: Dict, job_id: str) -> Dict:
    job = next((job for job in data.get("jobs", []) if job.get("id") == job_id), None)
    if job is None:
        sys.exit(f"ERROR: Job {job_id} not found.")
    return job


def _clear_approval(job: Dict) -> None:
    for key in ("approval_review", "approval", "proof_before_claim", "submission_preflight",
                "submission_attempt", "submission_evidence", "autofill_task", "preparation_checks", "native_autofill"):
        job.pop(key, None)
    job["claimed_by"] = None
    job["claimed_at"] = None


def _approval_transition(data: Dict, job: Dict, status: str, event: str) -> None:
    old_status = job["status"]
    job["status"] = status
    job["updated_at"] = _now_iso()
    save_queue(data)
    _log_event(event, job["id"], agent=job.get("claimed_by") or "", old_status=old_status, new_status=status)


def _browser_confirmation_files(job_id: str) -> Dict[str, str]:
    result = {}
    for filename, signature in (("confirmation.jpg", b"\xff\xd8\xff"), ("confirmation.png", b"\x89PNG\r\n\x1a\n")):
        path = APPS_DIR / job_id / filename
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as stream:
                if stream.read(len(signature)) == signature:
                    stream.seek(0)
                    result[filename] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def _submission_evidence(job: Dict, jobs: List[Dict]) -> Dict:
    attempt = job["submission_attempt"]
    if attempt["action"] == "submit":
        for filename, digest in _browser_confirmation_files(job["id"]).items():
            if digest not in attempt["prior_proof"].values():
                return {"channel": "browser", "file": filename, "sha256": digest}
        sys.exit("ERROR: Save new confirmation.jpg or confirmation.png proof from this submission attempt.")

    path = APPS_DIR / job["id"] / "email_confirmation.json"
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError("Confirmation file missing.")
        receipt = json.loads(path.read_text(encoding="utf-8"))
        message_id = receipt.get("message_id") if isinstance(receipt, dict) else None
        if (
            not isinstance(message_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", message_id)
            or receipt.get("attempt_id") != attempt["id"]
            or receipt.get("to") != attempt["destination"].removeprefix("mailto:")
            or receipt.get("from") != attempt["sender"]
            or receipt.get("subject") != attempt["subject"]
            or not isinstance(receipt.get("label_ids"), list) or "SENT" not in receipt["label_ids"]
        ):
            raise ValueError("A matching Gmail Sent message is required.")
    except (OSError, ValueError) as exc:
        sys.exit(f"ERROR: Save Gmail Sent confirmation in email_confirmation.json. {exc}")
    if any((other.get("submission_evidence") or {}).get("message_id") == message_id for other in jobs):
        sys.exit("ERROR: This Gmail message already confirms another application.")
    return {"channel": "email", "file": "email_confirmation.json", "message_id": message_id}


def _require_current_review(data: Dict, job: Dict, *, approved: bool) -> Tuple[Dict, Dict]:
    review = job.get("approval_review")
    try:
        snapshot, digest = application_snapshot(job, APPS_DIR, SCREENING_SOURCE)
        if not isinstance(review, dict) or not review.get("request_id") or review.get("digest") != digest:
            raise ValueError("The reviewed packet is missing or has changed.")
        if approved and job.get("approval") != review["request_id"]:
            raise ValueError("Explicit approval of this review is missing.")
    except (OSError, ValueError) as exc:
        _clear_approval(job)
        _approval_transition(data, job, "AWAITING_APPROVAL", "approval_invalidated")
        sys.exit(f"ERROR: {exc} Run request-approval for a fresh human review.")
    return snapshot, review


def request_review(data: Dict, job: Dict) -> Dict:
    if job.get("document_edits_pending"):
        raise ValueError("Regenerate the edited PDFs before requesting application approval.")
    """Validate and enqueue a review with the queue lock held."""
    if job.get("status") not in {"TAILORED", "AWAITING_APPROVAL"}:
        raise ValueError("Only TAILORED or AWAITING_APPROVAL jobs can request approval.")
    job_id = job["id"]
    snapshot, digest = application_snapshot(job, APPS_DIR, SCREENING_SOURCE)
    verified, report = verify_application_assets(
        APPS_DIR / job_id, job.get("language", "EN"),
        include_cover_letter=job.get("include_cover_letter") is not False,
    )
    if not verified:
        raise ValueError("Application verification failed:\n" + "\n".join(report))

    review = job.get("approval_review")
    if (
        job.get("status") == "TAILORED" or not isinstance(review, dict)
        or review.get("digest") != digest or not review.get("request_id")
    ):
        _clear_approval(job)
        review = {"request_id": secrets.token_hex(8), "digest": digest}
        job["approval_review"] = review
        job["autofill_task"] = {"requested_at": _now_iso(), "request_id": review["request_id"]}
        _approval_transition(data, job, "AWAITING_APPROVAL", "approval_requested")
    return {**snapshot, "request_id": review["request_id"]}


def cmd_request_approval(job_id: str) -> None:
    lock = get_lock()
    try:
        data = load_queue()
        print(json.dumps(request_review(data, _find_job(data, job_id)), ensure_ascii=False, indent=2))
    except (OSError, ValueError) as exc:
        sys.exit(f"ERROR: {exc}")
    finally:
        release_lock(lock)


def cmd_approve(job_id: str, request_id: str) -> None:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        sys.exit("ERROR: Only the candidate may approve, from an interactive terminal.")
    lock = get_lock()
    try:
        data = load_queue()
        job = _find_job(data, job_id)
        if job.get("status") != "AWAITING_APPROVAL":
            sys.exit("ERROR: Job must be AWAITING_APPROVAL.")
        snapshot, review = _require_current_review(data, job, approved=False)
        if request_id != review["request_id"]:
            sys.exit("ERROR: Use the request ID for this exact review.")
    finally:
        release_lock(lock)

    print(json.dumps(snapshot, ensure_ascii=False, indent=2))
    phrase = f"APPROVE {job_id} {request_id}"
    try:
        answer = input(f"To approve only this packet, type {phrase}: ")
    except (EOFError, KeyboardInterrupt):
        sys.exit("ERROR: Approval cancelled.")
    if answer != phrase:
        sys.exit("ERROR: Approval was not explicit. Job remains AWAITING_APPROVAL.")

    lock = get_lock()
    try:
        data = load_queue()
        job = _find_job(data, job_id)
        if job.get("status") != "AWAITING_APPROVAL":
            sys.exit("ERROR: Job no longer awaits this approval.")
        _, current = _require_current_review(data, job, approved=False)
        if current != review:
            sys.exit("ERROR: Review changed during confirmation. Review the current request.")
        job["approval"] = request_id
        _approval_transition(data, job, "APPROVED", "approval_recorded")
        print(f"Approved {job_id} for the exact reviewed packet.")
    finally:
        release_lock(lock)


def check_application(job_id: str, action: str, destination: str, *, handoff: bool = False,
                      runner: Optional[str] = None, request_id: Optional[str] = None,
                      native_token: Optional[str] = None) -> Dict:
    lock = get_lock()
    try:
        data = load_queue()
        job = _find_job(data, job_id)
        if job.get("status") != "CLAIMED" or (runner and job.get("claimed_by") != runner):
            sys.exit("ERROR: External actions require a claimed, approved job.")
        if "native_autofill" in job:
            lease = job["native_autofill"]
            if not isinstance(lease, dict) or not native_token or not hmac.compare_digest(
                hashlib.sha256(native_token.encode("ascii")).hexdigest(), lease.get("token_hash", "")
            ):
                sys.exit("ERROR: The native approval belongs to its original browser worker.")
            if unix_time() >= lease["expires_at"]:
                sys.exit("ERROR: Native approval expired. Request a fresh review.")
        snapshot, review = _require_current_review(data, job, approved=True)
        if request_id and review["request_id"] != request_id:
            sys.exit("ERROR: This worker no longer owns the current review.")
        if action not in snapshot["actions"] or destination != snapshot["destination"]:
            sys.exit("ERROR: This action or destination was not approved.")
        if handoff:
            try:
                ensure_unique_submission(data, job)
            except ValueError as exc:
                sys.exit(f"ERROR: {exc}")
            is_email = action == "gmail_draft"
            if not is_email and action != "fill_form":
                sys.exit("ERROR: Handoff requires a filled form or a prepared email.")
            if not is_email and (
                "fill_form" not in job.get("preparation_checks", [])
                or "upload" not in job.get("preparation_checks", [])
            ):
                sys.exit("ERROR: Check form entry and files before handing off.")
            if is_email and "gmail_draft" not in job.get("preparation_checks", []):
                sys.exit("ERROR: Check the approved email before handing off the draft.")
            attempt = {"id": secrets.token_hex(16), "action": "send_email" if is_email else "submit",
                       "destination": destination, "request_id": review["request_id"]}
            if is_email:
                attempt.update(sender=snapshot["email"]["from"], subject=snapshot["email"]["subject"])
            else:
                attempt["prior_proof"] = _browser_confirmation_files(job_id)
            job["submission_attempt"] = attempt
            job.pop("native_autofill", None)
            _approval_transition(data, job, "AWAITING_MANUAL_SUBMISSION", "manual_handoff_ready")
            snapshot["attempt_id"] = attempt["id"]
        else:
            checks = job.setdefault("preparation_checks", [])
            if "native_autofill" in job:
                if action in checks:
                    sys.exit("ERROR: This native approval step has already been used.")
                if action == "upload" and "fill_form" not in checks:
                    sys.exit("ERROR: Check form entry before attaching reviewed files.")
            if action == "gmail_draft" and action in checks:
                sys.exit("ERROR: A Gmail draft has already been authorized for this claim. Check Drafts before continuing.")
            if action not in checks:
                checks.append(action)
                save_queue(data)
            _log_event(f"approval_checked_{action}", job_id, agent=job.get("claimed_by") or "")
        return snapshot
    finally:
        release_lock(lock)


def cmd_check_approval(job_id: str, action: str, destination: str, *, handoff: bool = False) -> None:
    print(json.dumps(check_application(job_id, action, destination, handoff=handoff), ensure_ascii=False, indent=2))


def has_submission(job: Dict) -> bool:
    return bool(job.get("user_submission") or job.get("submission_evidence") or
                job.get("status") in {"APPLIED", "ALREADY_APPLIED", "INTERVIEW", "OFFER", "WITHDRAWN"})


def vacancy_keys(job: Dict) -> set[str]:
    keys = {normalize_key(job)}
    company = normalize_company(job.get("company", ""))
    for label in ("requisition_id", "external_job_id"):
        if job.get(label):
            keys.add(f"requisition_{company}_{job[label]}")
    url = urllib.parse.urlsplit(job.get("url") or "")
    if re.fullmatch(r"[^.]+\.jobs\.personio\.(?:de|com)", url.hostname or ""):
        personio = re.match(r"/job/(\d+)(?:/|$)", url.path)
        if personio:
            keys.add(f"personio_{url.hostname.split('.')[0]}_{personio[1]}")
    title = re.sub(r"\s*\((?:m/w/d|f/m/d|w/m/d|all genders)\)", "", (job.get("title") or "").lower())
    title = re.sub(r"[^\w]+", " ", title).strip()
    location = re.sub(r"[^\w]+", " ", (job.get("location") or "").lower()).strip()
    if company and title and location and len(keys) == 1:
        keys.add(f"role_{company}_{title}_{location}")
    return keys


def ensure_unique_submission(data: Dict, job: Dict, *, include_pending: bool = True) -> None:
    pending = {"AWAITING_MANUAL_SUBMISSION", "SUBMISSION_PENDING"} if include_pending else set()
    identity = vacancy_keys(job)
    if any(other["id"] != job["id"] and not identity.isdisjoint(vacancy_keys(other)) and (
        other.get("status") in pending or has_submission(other)
    ) for other in data.get("jobs", [])):
        raise ValueError("The same vacancy is already prepared for manual submission or recorded as submitted.")


def report_manual_submission(data: Dict, job: Dict) -> None:
    """Record the candidate's report. Only verified evidence can advance to APPLIED."""
    if job.get("status") != "AWAITING_MANUAL_SUBMISSION" or not job.get("submission_attempt"):
        raise ValueError("This job is not ready for a manual submission report.")
    _approval_transition(data, job, "SUBMISSION_PENDING", "manual_submission_reported")


def cmd_autofill_tasks() -> None:
    lock = get_lock()
    try:
        jobs = load_queue().get("jobs", [])
        tasks = [{**{key: job.get(key) for key in ("id", "company", "title", "status")},
                  **job["autofill_task"]}
                 for job in jobs if job.get("autofill_task") and job.get("status") in APPROVAL_STATUSES]
        print(json.dumps(tasks, ensure_ascii=False, indent=2))
    finally:
        release_lock(lock)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_add(raw_arg: str, source: Optional[str] = None, force: bool = False, allow_no_url: bool = False,
            *, allow_existing_employer: bool = False) -> Dict[str, int]:
    """Add new jobs from JSON string or file path."""
    lock = get_lock()
    try:
        if os.path.exists(raw_arg):
            new_items = json.loads(Path(raw_arg).read_text(encoding="utf-8"))
        else:
            new_items = json.loads(raw_arg)

        if isinstance(new_items, dict) and "jobs" in new_items:
            new_items = new_items["jobs"]
        if isinstance(new_items, dict):
            new_items = [new_items]
        if not isinstance(new_items, list):
            print("Error: expected a JSON array of jobs")
            return {"added": 0, "skipped": 0}

        data = load_queue()
        existing_jobs = data.get("jobs", [])
        filters = load_candidate_config().get("filters", {})
        if allow_existing_employer:
            filters = {**filters, "one_job_per_employer": False}

        added = skipped = 0
        eligible = []
        for item in new_items:
            if source:
                item["source"] = source
            elif "source" not in item:
                item["source"] = str(item.get("platform", "indeed")).lower()

            url = (item.get("url") or "").strip()
            if not is_valid_url(url) and not allow_no_url:
                print(f"  SKIPPED (missing/invalid URL): {item.get('company')} — {item.get('title')}")
                skipped += 1
                continue
            item["url"] = url

            bl, bl_reason = is_blacklisted(item.get("company", ""))
            if bl and not force:
                print(f"  SKIPPED (blacklisted: {bl_reason}): {item.get('company')} — {item.get('title')}")
                skipped += 1
                continue

            desc = (item.get("description") or item.get("snippet") or "").strip()
            if detect_jd_language and (desc or not item.get("language")):
                item["language"] = detect_jd_language(item.get("title", ""), desc)
            elif not item.get("language"):
                item["language"] = "EN"

            if score_job:
                fit_res = score_job(item)
                item["fit_score"] = fit_res.get("score", 3.0)
                item["fit_action"] = fit_res.get("decision", "APPLY")
                if not fit_res.get("passed", True) and not force:
                    print(f"  SKIPPED (Fit rejected: {fit_res.get('reason')}): {item.get('company')} — {item.get('title')}")
                    skipped += 1
                    continue

            eligible.append(item)

        for item, reason in select_scout_jobs(eligible, existing_jobs, filters):
            if reason:
                print(f"  SKIPPED ({reason}): {item.get('company')} — {item.get('title')}")
                skipped += 1
                continue
            desc = (item.get("description") or item.get("snippet") or "").strip()
            next_num = (max((_job_num(j) for j in existing_jobs), default=0)) + 1
            new_id = f"job_{next_num}"

            if desc:
                job_dir = APPS_DIR / new_id
                job_dir.mkdir(parents=True, exist_ok=True)
                (job_dir / "job_description.txt").write_text(desc, encoding="utf-8")

            item["id"] = new_id
            item["status"] = "NEW"
            item.pop("include_cover_letter", None)
            _clear_approval(item)
            item["added_at"] = _now_iso()

            existing_jobs.append(item)
            added += 1

            _log_event("add", new_id, notes=f"{item.get('company')} — {item.get('title')} [{item.get('source', '?')}]")
            print(f"  ADDED {new_id} ({item['language']}, fit {item.get('fit_score', '-')}/5): {item.get('company')} — {item.get('title')}")

        data["jobs"] = existing_jobs
        save_queue(data)
        print(f"Added {added} new job(s), skipped {skipped}. Total in queue: {len(existing_jobs)}")
        return {"added": added, "skipped": skipped}
    finally:
        release_lock(lock)


def claim_approved_locked(data: Dict, job: Dict, agent_name: str) -> None:
    job["claimed_by"] = agent_name
    job["claimed_at"] = _now_iso()
    _approval_transition(data, job, "CLAIMED", "claim")


def cmd_claim(agent_name: str, target_id: str) -> None:
    """Claim the specific job whose final application packet the candidate approved."""
    lock = get_lock()
    try:
        data = load_queue()
        target_job = _find_job(data, target_id)
        if target_job.get("status") != "APPROVED":
            sys.exit("ERROR: Claiming requires explicit approval for this job.")
        if "native_autofill" in target_job:
            sys.exit("ERROR: This approval is reserved for its native browser worker.")
        try:
            ensure_unique_submission(data, target_job)
        except ValueError as exc:
            sys.exit(f"ERROR: {exc}")
        _require_current_review(data, target_job, approved=True)
        claim_approved_locked(data, target_job, agent_name)
        print(f"Claimed {target_id}. Run check-approval immediately before each external action.")
    finally:
        release_lock(lock)


def cmd_next_tailor(limit: int = 5) -> None:
    """List NEW jobs (LIFO order) that do not yet have applications/<job_id>/tailor_patch.json."""
    data = load_queue()
    jobs = data.get("jobs", [])
    candidates = [
        j for j in jobs
        if j.get("status") == "NEW" and not (APPS_DIR / j.get("id", "") / "tailor_patch.json").exists()
    ]
    candidates.sort(key=_job_num, reverse=True)
    selected = candidates[:max(1, limit)]
    out = [
        {
            "id": j.get("id"),
            "company": j.get("company"),
            "title": j.get("title"),
            "location": j.get("location"),
            "language": j.get("language", "EN"),
            "source": j.get("source", ""),
            "url": j.get("url", ""),
            "has_jd_file": (APPS_DIR / j.get("id", "") / "job_description.txt").exists(),
        }
        for j in selected
    ]
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_update(args: List[str]) -> None:
    """Update status without bypassing the required approval transitions."""
    if "--no-proof" in args:
        sys.exit("ERROR: Confirmation proof is mandatory.")

    if len(args) < 2:
        print("Error: usage: update <job_id> [agent_name] <status> [notes]")
        sys.exit(1)

    job_id = args[0]
    agent_name = None
    status = None
    notes = ""

    if len(args) == 2:
        status = args[1].upper()
    elif len(args) == 3:
        if args[1].upper() in KNOWN_STATUSES:
            status = args[1].upper()
            notes = args[2]
        else:
            agent_name = args[1]
            status = args[2].upper()
    else:
        if args[1].upper() in KNOWN_STATUSES:
            status = args[1].upper()
            notes = " ".join(args[2:])
        else:
            agent_name = args[1]
            status = args[2].upper()
            notes = " ".join(args[3:])

    if status not in KNOWN_STATUSES or status in PROTECTED_STATUSES:
        sys.exit(f"ERROR: Status {status} cannot be set with update.")

    lock = get_lock()
    try:
        data = load_queue()
        job = _find_job(data, job_id)
        old_status = job.get("status", "")
        if old_status in {"ARCHIVED", "BUILDING", "AWAITING_MANUAL_SUBMISSION"} or has_submission(job) or (
            old_status == "SUBMISSION_PENDING" and status != "APPLIED"
        ):
            sys.exit(f"ERROR: Cannot update a job in {old_status}.")
        if status == "APPLIED":
            attempt = job.get("submission_attempt")
            if (
                old_status != "SUBMISSION_PENDING" or not isinstance(attempt, dict)
                or not attempt.get("request_id") or attempt["request_id"] != job.get("approval")
            ):
                sys.exit("ERROR: A reserved approved submission is required before recording APPLIED.")
            if agent_name and agent_name != job.get("claimed_by"):
                sys.exit("ERROR: Only the current claimant may record APPLIED.")
            job["submission_evidence"] = _submission_evidence(job, data.get("jobs", []))
            job["applied_at"] = _now_iso()
        else:
            _clear_approval(job)
        job["status"] = status
        job["updated_at"] = _now_iso()
        if notes:
            job["notes"] = notes
        save_queue(data)
        _log_event("update", job_id, agent=agent_name or "", old_status=old_status, new_status=status, notes=notes)
        print(f"Updated {job_id} -> {status} (notes: '{notes}')")
    finally:
        release_lock(lock)


def cmd_reset(target_status: Optional[str] = None) -> None:
    lock = get_lock()
    try:
        data = load_queue()
        jobs = data.get("jobs", [])
        count = 0
        for j in jobs:
            s = j.get("status")
            if s in {"ARCHIVED", "BUILDING", "SUBMISSION_PENDING", "AWAITING_MANUAL_SUBMISSION"} or has_submission(j):
                continue
            if not target_status or s == target_status.upper():
                old = j.get("status", "")
                j["status"] = "NEW"
                _clear_approval(j)
                _log_event("reset", j["id"], old_status=old, new_status="NEW")
                count += 1
        save_queue(data)
        print(f"Reset {count} jobs back to NEW (applied jobs, pending submissions, and active builds untouched).")
    finally:
        release_lock(lock)


def cmd_score() -> None:
    if not score_job:
        print("Error: fit_scorer module not available.")
        sys.exit(1)
    lock = get_lock()
    try:
        data = load_queue()
        jobs = data.get("jobs", [])
        for j in jobs:
            res = score_job(j)
            j["fit_score"] = res["score"]
            j["fit_action"] = res["decision"]
        save_queue(data)
        print(f"Scored {len(jobs)} jobs. BOARD.md updated.")
    finally:
        release_lock(lock)


def cmd_status() -> None:
    data = load_queue()
    jobs = data.get("jobs", [])
    print(f"Total jobs: {len(jobs)}")
    statuses: Dict[str, int] = {}
    for j in jobs:
        s = (j.get("status") or "NEW").upper()
        statuses[s] = statuses.get(s, 0) + 1
    for s, c in sorted(statuses.items()):
        print(f"  {s}: {c}")
    print(f"Reconciled sum: {sum(statuses.values())} == {len(jobs)}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(
            "Usage: claim_job.py [add <json_or_file> [--source <src>] [--force] [--allow-no-url] [--allow-existing-employer] "
            "| request-approval <job_id> | approve <job_id> <request_id> "
            "| claim <agent_name> <job_id> | check-approval <job_id> <fill_form|upload|gmail_draft> <destination> "
            "| ready-for-human <job_id> <fill_form|gmail_draft> <destination> "
            "| autofill-tasks "
            "| next-tailor [--limit 5] "
            "| update <job_id> [agent] <status> [notes] "
            "| status | render | score | reset [status]]"
        )
        sys.exit(1)

    cmd = sys.argv[1].lower()

    if cmd == "add":
        if len(sys.argv) < 3:
            print("Error: missing json data or file path")
            sys.exit(1)
        raw = sys.argv[2]
        source_val = None
        force_val = False
        allow_no_url_val = False
        allow_employer_val = False
        i = 3
        while i < len(sys.argv):
            if sys.argv[i] == "--source" and i + 1 < len(sys.argv):
                source_val = sys.argv[i + 1]
                i += 2
            elif sys.argv[i] == "--force":
                force_val = True
                i += 1
            elif sys.argv[i] == "--allow-no-url":
                allow_no_url_val = True
                i += 1
            elif sys.argv[i] == "--allow-existing-employer":
                allow_employer_val = True
                i += 1
            else:
                i += 1
        cmd_add(raw, source=source_val, force=force_val, allow_no_url=allow_no_url_val,
                allow_existing_employer=allow_employer_val)

    elif cmd == "request-approval":
        if len(sys.argv) != 3:
            sys.exit("Usage: request-approval <job_id>")
        cmd_request_approval(sys.argv[2])

    elif cmd == "approve":
        if len(sys.argv) != 4:
            sys.exit("Usage: approve <job_id> <request_id>")
        cmd_approve(sys.argv[2], sys.argv[3])

    elif cmd == "claim":
        if len(sys.argv) != 4 or sys.argv[2].startswith("-") or sys.argv[3].startswith("-"):
            sys.exit("Usage: claim <agent_name> <approved_job_id>")
        cmd_claim(sys.argv[2], sys.argv[3])

    elif cmd in {"check-approval", "ready-for-human"}:
        actions = {"fill_form", "gmail_draft"} if cmd == "ready-for-human" else APPLICATION_ACTIONS
        if len(sys.argv) != 5 or sys.argv[3] not in actions:
            sys.exit(f"Usage: {cmd} <job_id> <{'|'.join(sorted(actions))}> <destination>")
        cmd_check_approval(sys.argv[2], sys.argv[3], sys.argv[4], handoff=cmd == "ready-for-human")

    elif cmd == "autofill-tasks":
        cmd_autofill_tasks()

    elif cmd in ("next-tailor", "tailor-queue"):
        limit_val = 5
        i = 2
        while i < len(sys.argv):
            if sys.argv[i] == "--limit" and i + 1 < len(sys.argv):
                limit_val = int(sys.argv[i + 1])
                i += 2
            else:
                i += 1
        cmd_next_tailor(limit=limit_val)

    elif cmd == "update":
        if len(sys.argv) < 3:
            print("Error: usage: update <job_id> [agent_name] <status> [notes]")
            sys.exit(1)
        cmd_update(sys.argv[2:])

    elif cmd == "status":
        cmd_status()

    elif cmd == "render":
        buckets = render_board()
        total = sum(buckets.values())
        print(f"BOARD.md updated. Reconciled total: {total} jobs.")

    elif cmd == "score":
        cmd_score()

    elif cmd == "reset":
        target = sys.argv[2] if len(sys.argv) > 2 else None
        cmd_reset(target)

    else:
        print(f"Unknown command: {cmd}")
        sys.exit(1)
