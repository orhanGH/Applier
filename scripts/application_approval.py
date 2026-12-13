"""Build a reviewable application snapshot from the exact files and answers."""

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit
from scripts import static_cv
from scripts.config_loader import get_pdf_filenames, load_candidate_config
from scripts.screening import (
    excluded_labels, form_requirements, needs_confirmation, original_fields, read_object, read_review,
    verified_answers,
)


APPLICATION_ACTIONS = {"fill_form", "upload", "gmail_draft"}


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate application packet key: {key!r}.")
        result[key] = value
    return result


def _sha256(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a local regular file at {path}.")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _review_attachments(attachments: list, source_dir: Path) -> list:
    if not isinstance(attachments, list):
        raise ValueError("attachments must be a list.")
    if not attachments:
        return []
    if source_dir.is_symlink():
        raise ValueError("candidate_source must be a local, non-symlink directory.")
    inventory_file = source_dir / "inventory.json"
    if inventory_file.is_symlink() or not inventory_file.is_file():
        raise ValueError("A local candidate_source/inventory.json is required for supporting documents.")
    inventory = json.loads(inventory_file.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
    if not isinstance(inventory, dict):
        raise ValueError("The document inventory must be keyed by source filename.")

    documents = {}
    for item in attachments:
        if not isinstance(item, dict) or set(item) != {"path", "employer_request"}:
            raise ValueError("Each attachment requires path and employer_request.")
        name, reason = item["path"], item["employer_request"]
        if not isinstance(name, str) or not isinstance(reason, str) or not reason.strip():
            raise ValueError("Record the employer's actual request for each attachment.")
        parts = name.split("/")
        if len(parts) < 2 or parts[0] != "candidate_source" or any(
            not part or part in {".", ".."} or any(char in part for char in "\\:\x00") for part in parts
        ):
            raise ValueError("Attachments must be local files inside candidate_source.")
        if name in documents:
            raise ValueError("An attachment may appear only once.")
        entry = inventory.get("/".join(parts[1:]))
        if not isinstance(entry, dict) or not entry.get("type") or not entry.get("sha256"):
            raise ValueError(f"Attachment is missing from the verified inventory: {name}.")
        path = source_dir.joinpath(*parts[1:])
        if any(parent.is_symlink() for parent in path.parents if parent.is_relative_to(source_dir)):
            raise ValueError("Attachment directories cannot be symlinks.")
        digest = _sha256(path)
        if digest != entry["sha256"]:
            raise ValueError(f"Attachment differs from the verified original: {name}.")
        documents[name] = {
            "path": name,
            "sha256": digest,
            "type": entry["type"],
            "employer_request": reason,
        }
    return [documents[name] for name in sorted(documents)]


def application_snapshot(job: dict, apps_dir: Path, screening_source: Path, *,
                         fixture_destination: str | None = None) -> tuple[dict, str]:
    """Return the packet as presented to the reviewer and its deterministic digest."""
    job_id = job.get("id", "")
    if not re.fullmatch(r"job_[0-9]+", job_id):
        raise ValueError("Invalid job ID for application approval.")
    if any(not isinstance(job.get(field), str) or not job[field].strip() for field in ("company", "title")):
        raise ValueError("A company and position are required for application approval.")

    job_dir = apps_dir / job_id
    packet_path = job_dir / "application_packet.json"
    upload_dir = job_dir / "upload"
    if any(path.is_symlink() for path in (job_dir, packet_path, upload_dir)):
        raise ValueError("The application packet and upload directory must be local, non-symlink paths.")
    try:
        packet = json.loads(packet_path.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
    except FileNotFoundError as exc:
        raise ValueError(f"Missing final application packet: {packet_path}.") from exc
    required = {"destination", "actions", "screening_answers"}
    if not isinstance(packet, dict) or not required <= packet.keys() or packet.keys() - required - {"attachments", "dashboard_autofill"}:
        raise ValueError("Supply destination, actions, screening_answers and optionally attachments.")
    direct = packet.get("dashboard_autofill") is True
    if "dashboard_autofill" in packet and not direct:
        raise ValueError("Invalid dashboard autofill packet.")

    actions = packet["actions"]
    if (
        not isinstance(actions, list) or not actions
        or any(not isinstance(action, str) or action not in APPLICATION_ACTIONS for action in actions)
        or len(actions) != len(set(actions))
    ):
        raise ValueError("Use fill_form and/or upload for a web application, or gmail_draft on its own.")
    destination = packet["destination"]
    if not isinstance(destination, str) or any(char.isspace() for char in destination):
        raise ValueError("Specify the exact application destination.")
    email = "gmail_draft" in actions
    if email:
        if actions != ["gmail_draft"] or not re.fullmatch(r"mailto:[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", destination):
            raise ValueError("Email review requires gmail_draft alone and a single mailto recipient.")
    else:
        url = urlsplit(destination)
        fixture = destination == fixture_destination and re.fullmatch(r"http://127\.0\.0\.1:[0-9]+/application", destination)
        if not fixture and (url.scheme != "https" or not url.hostname
                            or url.username is not None or url.password is not None):
            raise ValueError("Specify the exact HTTPS application destination, without credentials.")
    answers = packet["screening_answers"]
    if not isinstance(answers, dict) or any(
        not question.strip() or not isinstance(answer, str) or not answer.strip() or needs_confirmation(answer)
        for question, answer in answers.items()
    ):
        raise ValueError("Supply the final question-to-answer strings, or {} if there are no answers.")

    cfg = load_candidate_config()
    if cfg.get("candidate", {}).get("templates_ready") is False:
        raise ValueError("Candidate templates must be personalized before application review.")
    language = job.get("language", "EN")
    if job.get("document_edits_pending") or job.get("document_language", language) != language:
        raise ValueError("Prepare the documents in the selected application language before requesting approval.")
    names = get_pdf_filenames(language, cfg)
    if job.get("include_cover_letter") is False:
        names = names[:1]
    if any(Path(name).name != name or "\\" in name for name in names):
        raise ValueError("Invalid configured PDF filenames.")
    if not upload_dir.is_dir() or {path.name for path in upload_dir.iterdir()} != set(names):
        expected = "CV and cover letter" if len(names) == 2 else "CV"
        raise ValueError(f"The upload directory must contain exactly the final {expected}.")
    attachments = _review_attachments(packet.get("attachments", []), apps_dir.parent / "candidate_source")
    if attachments and "upload" not in actions and not email:
        raise ValueError("Supporting attachments require explicit upload or email approval.")

    snapshot = {
        "job_id": job_id,
        "company": job["company"],
        "position": job["title"],
        "listing_url": job.get("url"),
        "destination": destination,
        "actions": sorted(actions),
        "documents": [
            {"path": f"applications/{job_id}/upload/{name}", "sha256": _sha256(upload_dir / name)}
            for name in names
        ] + attachments,
        "screening_answers": answers,
    }
    if snapshot["documents"][0]["sha256"] != static_cv.digest(static_cv.source_bytes(language)):
        raise ValueError("The upload CV changed or differs from the current standard CV. Prepare the documents again.")
    if email:
        draft = job_dir / "email_draft.txt"
        if draft.is_symlink() or not draft.is_file():
            raise ValueError("Save the final email_draft.txt in the job directory.")
        headers, separator, body = draft.read_text(encoding="utf-8").partition("\n\n")
        lines = headers.splitlines()
        if (
            not separator or len(lines) != 2 or lines[0] != f"To: {destination.removeprefix('mailto:')}"
            or not lines[1].startswith("Subject: ") or not lines[1][9:].strip() or not body.strip()
        ):
            raise ValueError("Email draft requires the approved To address, Subject line, and final body.")
        sender = cfg.get("candidate", {}).get("email")
        if not isinstance(sender, str) or not re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", sender):
            raise ValueError("Configure the exact sender address before reviewing an email application.")
        if answers:
            raise ValueError("Include any email screening answers in the reviewed email body.")
        snapshot["email"] = {"from": sender, "subject": lines[1][9:], "body": body}
    inputs = {"snapshot": snapshot}
    schema = read_object(screening_source).get("schema_version")
    if direct:
        from scripts.autofill_plan import current_plan

        if email or set(actions) != {"fill_form", "upload"}:
            raise ValueError("Dashboard autofill applies only to verified browser forms.")
        review = read_review(job_dir)
        expected = review.get("application_url") or job.get("application_url") or job.get("job_url_direct")
        if destination != expected:
            raise ValueError("The reviewed application destination changed.")
        plan = current_plan(destination, review, apps_dir, screening_source, fixture=fixture_destination)
        if answers != plan["answers"] or packet.get("attachments", []) != review.get("proposed_attachments", []):
            raise ValueError("The reviewed answers or attachments changed. Review the current details.")
        snapshot["autofill_plan"] = plan
    elif not email:
        review = read_review(job_dir)
        if "field_requirements" in review:
            recorded, missing = verified_answers(review, original_fields(review), set(review.get("omitted_fields", [])))
            if missing:
                raise ValueError("Required form fields are unanswered or omitted. Queue a fresh review.")
            if answers != recorded:
                raise ValueError("The packet answers differ from the current screening review. Queue a fresh review.")
            inputs["verified_form_requirements"] = form_requirements(review)
        elif schema == 2 and (review or answers):
            excluded = excluded_labels(review) | set(review.get("omitted_fields", []))
            recorded = {key: value for key, value in original_fields(review).items() if key not in excluded}
            if answers != recorded:
                raise ValueError("The packet answers differ from the current screening review. Queue a fresh review.")
    if schema != 2 and not direct:
        # Older records signed the entire legacy file. Keep verifying them with that format.
        inputs["screening_source_sha256"] = _sha256(screening_source) if screening_source.exists() else None
    digest = hashlib.sha256(json.dumps(inputs, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    return snapshot, digest
