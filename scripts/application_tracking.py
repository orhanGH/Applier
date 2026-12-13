"""Local records of submissions reported by the candidate."""

import datetime as dt
import re
import secrets
from hashlib import sha256
from urllib.parse import urlsplit

import claim_job as queue
from scripts.application_approval import _sha256

PREPARED = {"TAILORED", "AWAITING_APPROVAL", "APPROVED",
            "AWAITING_MANUAL_SUBMISSION", "SUBMISSION_PENDING"}
OUTCOMES = {
    "Awaiting response": "APPLIED",
    "Interview invitation": "INTERVIEW",
    "Interview completed": "INTERVIEW",
    "Rejected": "REJECTED",
    "Offer received": "OFFER",
    "Withdrawn": "WITHDRAWN",
}


def category(job):
    status = job.get("status")
    if status == "ARCHIVED":
        return "archived"
    if status == "REJECTED":
        return "rejected"
    if status == "INTERVIEW":
        return "interviews"
    if queue.has_submission(job):
        return "applied"
    if status in PREPARED | {"CLAIMED"}:
        return "ready"
    return "opportunities"


def can_mark_applied(job):
    return (category(job) in {"opportunities", "ready"}
            and job.get("status") not in {"CLAIMED", "BUILDING"}
            and not queue.has_submission(job))


def _when(value, now):
    if value is None:
        return now
    try:
        result = dt.datetime.fromisoformat(value)
        if result.tzinfo is None or result > now + dt.timedelta(minutes=1):
            raise ValueError
        return result
    except (TypeError, ValueError):
        raise ValueError("Enter a valid submission date and time in the past.") from None


def _snapshot(job, view, paths, selected, now, supplied_time, *, historical=False):
    if not isinstance(selected, list) or any(not isinstance(key, str) for key in selected):
        raise ValueError("Select the documents you actually submitted.")
    by_token = {urlsplit(doc["url"]).path.rsplit("/", 1)[-1]: doc
                for doc in view["documents"] if doc.get("url") and not doc.get("problem")}
    if len(set(selected)) != len(selected) or not set(selected).issubset(by_token):
        raise ValueError("The submitted-document selection is out of date. Reload the application.")
    submitted_at = None if historical and supplied_time is None else _when(supplied_time, now).isoformat()
    job_root = queue.APPS_DIR / job["id"]
    if job_root.is_symlink() or job_root.is_junction():
        raise ValueError("The vacancy archive must be a local directory.")
    root = job_root / ("submitted-" + secrets.token_hex(8))
    docs = []
    for key in selected:
        source, doc = paths[key], by_token[key]
        content = source.read_bytes()
        if sha256(content).hexdigest() != doc["sha256"]:
            raise ValueError("A document changed while recording the submission. Review it again.")
        docs.append(({key: doc[key] for key in ("name", "category", "role", "sha256", "reason") if key in doc}, content))
    root.mkdir(parents=True, exist_ok=False)
    saved = []
    for index, (doc, content) in enumerate(docs):
        (root / f"document-{index}.pdf").write_bytes(content)
        saved.append(doc)
    saved_files = {}
    for key in ("saved-ad", "description"):
        if key in paths:
            name = paths[key].name
            (root / name).write_bytes(paths[key].read_bytes())
            saved_files[key] = name
    return {
        "kind": "user_confirmed", "recorded_at": now.isoformat(),
        "submitted_at": submitted_at, "directory": root.name, "copies_confirmed": not historical,
        "listing": view["listing"], "portal": view["portal"],
        "email": view["email"], "description": view["description"], "job_information": view["job_information"],
        "documents": saved, "saved_files": saved_files,
    }


def apply_snapshot(job, view, paths, local_file):
    record = job.get("user_submission")
    if not record:
        return
    directory = record["directory"]
    if not re.fullmatch(r"submitted-[0-9a-f]{16}", directory):
        raise ValueError("Invalid submission archive.")
    root = queue.APPS_DIR / job["id"]
    view.update({key: record[key] for key in ("listing", "portal", "description", "email")})
    if "job_information" in record:
        view["job_information"] = record["job_information"]
    for key in ("saved-ad", "description"):
        paths.pop(key, None)
    for key, name in record["saved_files"].items():
        paths[key] = local_file(root, f"{directory}/{name}")
    view["saved_ad"] = f"/files/{job['id']}/saved-ad" if "saved-ad" in paths else None
    view["documents"] = []
    for key in tuple(paths):
        if key.startswith("document-"):
            del paths[key]
    for index, doc in enumerate(record["documents"]):
        token = f"document-{index}"
        try:
            path = local_file(root, f"{directory}/{token}.pdf")
            if _sha256(path) != doc["sha256"]:
                raise ValueError("Document checksum changed")
        except (OSError, ValueError):
            view["documents"].append({**doc, "problem": "Submitted copy missing or changed"})
        else:
            paths[token] = path
            view["documents"].append({**doc, "url": f"/files/{job['id']}/{token}"})


def change(data, job, action, payload, view, paths, *, historical=False):
    if payload.get("tracking_revision") != job.get("tracking_revision", ""):
        raise ValueError("This application was updated. Refresh it before changing its status or notes.")
    old_status = job["status"]
    if action == "save_personal_notes":
        notes = payload.get("notes")
        if not isinstance(notes, str) or len(notes) > 8000:
            raise ValueError("Notes must be text of at most 8,000 characters.")
        job["personal_notes"] = notes
        return _commit(data, job, old_status, "personal_notes_saved", "Notes saved.")
    if old_status in {"CLAIMED", "BUILDING"}:
        raise ValueError("Wait for the current browser or document operation to finish.")
    if action == "undo_tracking":
        previous = job.get("tracking_undo")
        if not previous:
            raise ValueError("There is no recent status change to undo.")
        job.pop("tracking_undo")
        job.update(previous)
        if not job.get("user_submission"):
            job.pop("user_submission", None)
        return _commit(data, job, old_status, "tracking_undone", "Status change undone.")
    previous_status = old_status
    if action == "mark_applied":
        if not can_mark_applied(job):
            raise ValueError("Choose an active vacancy to record a manual submission.")
        if payload.get("revision") != view["revision"]:
            raise ValueError("The documents or application details changed. Review them again.")
        queue.ensure_unique_submission(data, job, include_pending=False)
        now = dt.datetime.now(dt.timezone.utc)
        job["user_submission"] = _snapshot(job, view, paths, payload.get("documents"), now, payload.get("submitted_at"),
                                           historical=historical)
        status, outcome = "APPLIED", "Awaiting response"
        event, message = "user_confirmed_submission", "Marked as applied."
    elif action == "archive_job":
        if queue.has_submission(job) or old_status in {"ARCHIVED", "AWAITING_MANUAL_SUBMISSION", "SUBMISSION_PENDING"}:
            raise ValueError("Only active vacancies without a pending submission can be archived.")
        status, outcome = "ARCHIVED", None
        event, message = "vacancy_archived", "Archived."
    elif action == "set_outcome":
        outcome = payload.get("outcome")
        if not queue.has_submission(job) or not isinstance(outcome, str) or outcome not in OUTCOMES:
            raise ValueError("Choose a valid outcome for a submitted application.")
        status = OUTCOMES[outcome]
        event, message = "outcome_recorded", f"Status updated to {outcome.lower()}."
    else:
        raise ValueError("Unknown tracking action.")
    if action in {"mark_applied", "archive_job"}:
        if old_status in PREPARED:
            previous_status = "TAILORED"
        queue._clear_approval(job)
    previous = {"status": previous_status, "tracking_outcome": job.get("tracking_outcome")}
    if action == "set_outcome":
        previous["user_submission"] = job.get("user_submission")
    else:
        previous["user_submission"] = None
    job["tracking_undo"] = previous
    job.update(status=status, tracking_outcome=outcome)
    return _commit(data, job, old_status, event, message, outcome or "")


def _commit(data, job, old_status, event, message, notes=""):
    job["tracking_revision"] = secrets.token_hex(12)
    job["updated_at"] = queue._now_iso()
    queue.save_queue(data)
    queue._log_event(event, job["id"], old_status=old_status, new_status=job["status"], notes=notes)
    return {"message": message, "category": category(job), "tracking_revision": job["tracking_revision"]}
