"""Editable job-specific text and staging for verified PDF builds."""

import json
import re
import shutil
import tempfile
from pathlib import Path

import claim_job as queue
from scripts import build_docs, screening_settings, static_cv
from scripts.config_loader import get_pdf_filenames, load_candidate_config

FILES = ("tailor_patch.json", "cover_letter.tex", "cover_letter.pdf")


def _text(path):
    if path.is_symlink() or path.is_junction():
        raise ValueError(f"Linked document editor paths are unavailable: {path.name}.")
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _patch(root):
    return json.loads(_text(root / "tailor_patch.json") or "{}")


def editor_view(job):
    if job.get("status") not in {"NEW", "TAILORED", "AWAITING_APPROVAL", "APPROVED"} or not screening_settings.eligible(job):
        return None
    root = queue.APPS_DIR / job["id"]
    if root.is_symlink() or root.is_junction():
        return None
    if not (root / "tailor_patch.json").is_file():
        return None
    patch = _patch(root)
    lang = job.get("language", "EN")
    name = load_candidate_config()["candidate"]["full_name"]
    greeting, paragraphs = build_docs.letter_parts(patch, name)
    previous = root / ".previous-cover-letter"
    return {
        "cl_recipient_team": patch.get("cl_recipient_team", ""), "cl_subject": patch.get("cl_subject", ""),
        "cl_greeting": greeting, "cl_body": paragraphs, "include_cover_letter": patch.get("include_cover_letter", True),
        "email": _text(root / "email_draft.txt"), "instruction": _text(root / "revision_request.txt"),
        "pending": bool(job.get("document_edits_pending")), "language": lang,
        "language_pending": job.get("document_language", lang) != lang,
        "can_restore": previous.is_dir() and not previous.is_symlink() and not previous.is_junction()
        and (previous / "state.json").is_file(),
    }


def _checked_text(value, limit=4000):
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise ValueError(f"Enter text of at most {limit:,} characters.")
    return value.strip()


def _copy_bundle(source, target, files):
    for name in files:
        origin = static_cv.local_path(source / name)
        destination = static_cv.local_path(target / name)
        if origin.is_file():
            static_cv.write_copy(destination, origin.read_bytes())
        else:
            destination.unlink(missing_ok=True)


def _save_patch(patch, updates):
    text_fields = {"cl_recipient_team", "cl_subject", "cl_greeting"}
    if not isinstance(updates, dict) or not set(updates) <= text_fields | {
        "cl_body", "include_cover_letter", "email",
    }:
        raise ValueError("Invalid document editor fields. Standard CVs are read-only.")
    for key in set(updates) & text_fields:
        patch[key] = _checked_text(updates[key])
    if "include_cover_letter" in updates:
        if not isinstance(updates["include_cover_letter"], bool):
            raise ValueError("Choose whether to include a cover letter.")
        patch["include_cover_letter"] = updates["include_cover_letter"]
    if "cl_body" in updates:
        patch["cl_body"] = [part for part in _checked_text(updates["cl_body"], 9000).split("\n\n") if part.strip()]


def change_language(data, job, payload):
    if not screening_settings.eligible(job):
        raise ValueError("Only an active, unsubmitted application can change language.")
    language = payload.get("language")
    if language not in static_cv.SOURCES:
        raise ValueError("Choose German or English.")
    old_language = job.get("language", "EN")
    if language == old_language:
        return "The selected language is already in use."
    job.setdefault("document_language", old_language)
    job["language"] = language
    job["document_edits_pending"] = True
    screening_settings.revoke_review(data, job)
    queue.save_queue(data)
    return "Language updated. Review the cover letter in the selected language and prepare the documents."


def change(data, job, action, payload):
    current = editor_view(job)
    if current is None:
        raise ValueError("Only a prepared, unsubmitted application can be edited.")
    if payload.get("editor_revision") != screening_settings.revision(current):
        raise ValueError("The document editor changed. Reopen it before making edits.")
    root = queue.APPS_DIR / job["id"]
    previous = static_cv.local_path(root / ".previous-cover-letter")
    language = current["language"]
    cv_name, letter_name = get_pdf_filenames(language)
    if action == "save_revision_request":
        static_cv.local_path(root / "revision_request.txt").write_text(
            _checked_text(payload.get("instruction")), encoding="utf-8")
        return "Revision request saved locally for Codex."
    if action == "restore_documents":
        if not current["can_restore"]:
            raise ValueError("There is no saved cover letter version to restore.")
        saved = json.loads(_text(previous / "state.json"))
        if saved.pop("language", None) != language or current["language_pending"]:
            raise ValueError("The previous cover letter belongs to a different application language.")
        _copy_bundle(previous, root, FILES)
        build_docs.publish_cover_letter(root, previous, letter_name, saved["include_cover_letter"])
        job.update(saved)
        shutil.rmtree(previous)
        message = "Previous cover letter restored."
    elif action == "regenerate_documents":
        if current["language_pending"]:
            raise ValueError("Use Prepare Selected Language after reviewing the cover letter text.")
        static_cv.verify_copy(language, root / "upload" / cv_name)
        with tempfile.TemporaryDirectory(prefix=".build-", dir=root) as place:
            staging = Path(place)
            included = build_docs._build_cover_letter(job, _patch(root), staging, load_candidate_config())
            build_docs.publish_cover_letter(root, staging, letter_name, included)
            job["include_cover_letter"] = included
        job["document_edits_pending"] = False
        message = "Cover letter PDF regenerated." if included else "Cover letter excluded."
    elif action == "prepare_document_language":
        if not current["language_pending"]:
            raise ValueError("The document language already matches this application.")
        ok, report = build_docs._build_documents(job, app_dir=root)
        if not ok:
            raise ValueError(report)
        job["document_language"] = language
        job["document_edits_pending"] = False
        if job["status"] == "NEW":
            queue._approval_transition(data, job, "TAILORED", "documents_prepared")
        message = report
    else:
        updates = payload.get("values")
        patch = _patch(root)
        before = dict(patch)
        _save_patch(patch, updates)
        email = _checked_text(updates.get("email", current["email"]), 16000)
        if "email" in updates and (not current["email"] or not re.fullmatch(r"To: [^\s@]+@[^\s@]+\nSubject: [^\n]+\n\n[\s\S]+", email)):
            raise ValueError("Enter one email recipient, a subject and an email message.")
        if current["language_pending"] or "language" in patch:
            if set(updates) & {"cl_body", "include_cover_letter"}:
                patch["language"] = language
        if patch == before and ("email" not in updates or email == current["email"].strip()):
            return "No document changes to save."
        if patch != before:
            if not current["pending"] or not current["can_restore"]:
                previous.mkdir(exist_ok=True)
                _copy_bundle(root, previous, FILES)
                screening_settings.write_json(previous / "state.json", {
                    "language": job.get("document_language", language),
                    "include_cover_letter": job.get("include_cover_letter", True),
                    "document_edits_pending": current["pending"],
                })
            screening_settings.write_json(root / "tailor_patch.json", patch)
            job["document_edits_pending"] = True
        if "email" in updates:
            static_cv.local_path(root / "email_draft.txt").write_text(email + "\n", encoding="utf-8")
        message = "Changes saved. Regenerate the cover letter to use the edited text." if patch != before else "Email draft saved locally."
    screening_settings.revoke_review(data, job)
    queue.save_queue(data)
    return message
