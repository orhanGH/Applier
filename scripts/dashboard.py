"""Loopback-only dashboard for the canonical Applier queue."""

import argparse
import hashlib
import json
import logging
import re
import secrets
import subprocess
import sys
import threading
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from time import time

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import claim_job as queue
from scripts.application_approval import _review_attachments, _sha256
from scripts.autofill_plan import current_plan, document_assignment
from scripts.config_loader import get_pdf_filenames
from scripts.approval_window import launch_approval
from scripts.direct_autofill import DirectAutofill, personio_fields, windows_tool
from scripts.screening import (
    canonical_value, field_details, form_requirements, needs_confirmation, original_fields, update_fields,
    verified_answers,
)
from scripts import application_tracking, document_editor, screening_settings, static_cv

ASSETS = Path(__file__).resolve().parent.parent / "dashboard"
WORKSPACE_ID = hashlib.sha256(str(ASSETS.parent).encode()).hexdigest()
VERSION_FILES = (
    "scripts/dashboard.py", "scripts/dashboard_fixture.py", "scripts/direct_autofill.py",
    "scripts/application_approval.py", "scripts/application_tracking.py", "scripts/document_editor.py",
    "scripts/build_docs.py", "scripts/static_cv.py", "scripts/verify_cv_facts.py",
    "scripts/autofill_plan.py", "claim_job.py", "Start-Applier.cmd",
    "dashboard/index.html", "dashboard/dashboard.js", "dashboard/dashboard.css",
    "browser/passphrase.ps1", "browser/ApplierPassphrase.cs", "browser/worker.cjs",
    "browser/autofill.cjs", "browser/personio.cjs", "browser/personio.json", "browser/portals.cjs", "browser/portals.json",
    "browser/profiles.cjs", "scripts/setup.sh",
)
EDITABLE = {"TAILORED", "AWAITING_APPROVAL", "APPROVED"}
LOGGER = logging.getLogger("applier.dashboard")
LABELS = {"NEW": "DISCOVERED", "AWAITING_APPROVAL": "REVIEW_REQUIRED", "APPROVED": "AUTOFILL_APPROVED",
          "CLAIMED": "AUTOFILL_IN_PROGRESS", "NEW_EMAIL_DIRECT": "DISCOVERED"}


def version():
    digest = hashlib.sha256()
    for path in VERSION_FILES:
        digest.update((ASSETS.parent / path).read_bytes())
    return digest.hexdigest()[:12]


def source_stamp():
    return tuple((ASSETS.parent / path).stat().st_mtime_ns for path in VERSION_FILES)


def local_file(root, relative):
    root = Path(root)
    if root.is_symlink() or root.is_junction() or not isinstance(relative, str):
        raise ValueError("Invalid local file path.")
    parts = relative.split("/")
    if any(not part or part in {".", ".."} or any(char in part for char in "\\:\x00") for part in parts):
        raise ValueError("Invalid local file path.")
    path = root
    for part in parts:
        path /= part
        if path.is_symlink() or path.is_junction():
            raise ValueError("Linked paths cannot be served.")
    if not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
        raise FileNotFoundError(relative)
    return path


def read_local(root, name):
    try:
        return local_file(root, name).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return ""


def safe_url(value):
    if not isinstance(value, str) or any(c.isspace() or c == "\\" or ord(c) < 32 or ord(c) == 127 for c in value):
        return ""
    try:
        url = urlsplit(value)
        if url.scheme == "https" and url.hostname and url.username is None:
            return value
    except ValueError:
        pass
    return ""


class ArchivedAdvertisement(HTMLParser):
    """Extract readable text from saved markup without loading it in a browser."""

    skipped_tags = {"script", "style", "svg", "nav", "header", "footer", "noscript", "template"}
    block_tags = {"p", "div", "section", "li", "br", "dd", "dt", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self):
        super().__init__()
        self.active = set()
        self.skipped = []
        self.parts = {tag: [] for tag in ("article", "main", "body")}

    def handle_starttag(self, tag, attrs):
        if tag in self.skipped_tags:
            self.skipped.append(tag)
        if self.skipped:
            return
        if tag in self.parts:
            self.active.add(tag)
        if tag in self.block_tags:
            self.handle_data("\n")

    def handle_endtag(self, tag):
        if self.skipped:
            if self.skipped[-1] == tag:
                self.skipped.pop()
            return
        if tag in self.block_tags:
            self.handle_data("\n")
        self.active.discard(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data):
        if not self.skipped:
            for tag in self.active:
                self.parts[tag].append(re.sub(r"\s+", " ", data) if data != "\n" else data)

    def extract(self, path):
        self.feed(path.read_text(encoding="utf-8", errors="replace"))
        for parts in self.parts.values():
            lines = (" ".join(line.split()) for line in "".join(parts).splitlines())
            text = "\n\n".join(line for line in lines if line)
            if text:
                return text
        return ""


def application(job):
    job_id = job["id"]
    root = queue.APPS_DIR / job_id
    draft = screening_settings.known_review(job)
    email = read_local(root, "email_draft.txt")
    portal = safe_url(draft.get("application_url") or job.get("application_url") or job.get("job_url_direct"))
    field_info = screening_settings.draft_fields(job, draft, *screening_settings.load_settings()) if not email else {}
    profile_fields = personio_fields(portal)
    if "field_requirements" not in draft:
        for label, field in profile_fields.items():
            if label in field_info and not field_info[label]["unverified"]:
                field_info[label]["requirement"] = "required" if field["required"] else "optional"
    fields = {label: item["value"] for label, item in field_info.items()}
    omitted = draft.get("omitted_fields", [])
    docs = []
    paths = {}
    for role, name in zip(("CV", "Cover letter"), get_pdf_filenames(job.get("language", "EN"))):
        if role == "Cover letter" and job.get("include_cover_letter") is False:
            continue
        try:
            path = local_file(root, f"upload/{name}")
        except FileNotFoundError:
            continue
        token = f"document-{len(paths)}"
        paths[token] = path
        docs.append({"name": name, "role": role, "category": "cv" if role == "CV" else "cover_letter",
                     "url": f"/files/{job_id}/{token}", "sha256": _sha256(path)})
    attachments = draft.get("proposed_attachments", [])
    if any(not isinstance(item, dict) for item in attachments):
        raise ValueError("Invalid supporting document record.")
    # The approval snapshot orders supporting documents by source path as well.
    for item in sorted(attachments, key=lambda record: str(record.get("path", ""))):
        try:
            reviewed = _review_attachments([item], queue.APPS_DIR.parent / "candidate_source")[0]
            paths[f"document-{len(paths)}"] = local_file(queue.APPS_DIR.parent, reviewed["path"])
        except (ValueError, OSError):
            docs.append({"role": "Supporting document", "name": item.get("path", ""), "problem": "Missing or changed"})
            continue
        docs.append({"role": reviewed["type"], "category": "supporting", "name": Path(reviewed["path"]).name,
                     "reason": reviewed["employer_request"], "sha256": reviewed["sha256"],
                     "url": f"/files/{job_id}/document-{len(paths)-1}"})
    for key, name in (("saved-ad", "original_advertisement.html.txt"), ("description", "job_description.txt")):
        try:
            paths[key] = local_file(root, name)
        except FileNotFoundError:
            pass
    content = {"fields": fields, "field_info": field_info, "completion": screening_settings.completion(field_info, draft),
               "omitted": omitted, "documents": docs, "portal": portal, "email": email,
               "listing": safe_url(job.get("url")), "attachments": attachments,
               "identity": [job["id"], job["company"], job["title"], job.get("status"), job.get("approval")]}
    revision = hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    review = job.get("approval_review") or {}
    current = False
    if review and job.get("status") in EDITABLE:
        try:
            _, digest = queue.application_snapshot(job, queue.APPS_DIR, queue.SCREENING_SOURCE)
            current = digest == review.get("digest")
        except (OSError, ValueError):
            pass
    history = []
    if queue.PIPELINE_LOG.is_file() and not queue.PIPELINE_LOG.is_symlink():
        for line in queue.PIPELINE_LOG.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("job_id") == job_id:
                history.append({key: event.get(key) for key in ("event", "timestamp", "old_status", "new_status", "notes")})
    view = {**summary(job), **content, "revision": revision, "request_id": review.get("request_id") if current else None,
            "approval_changed": bool(review and not current and job.get("status") in EDITABLE),
            "description": read_local(root, "job_description.txt"), "saved_ad": f"/files/{job_id}/saved-ad" if "saved-ad" in paths else None,
            "strengths": job.get("scout_fit"), "gaps": job.get("scout_gaps"),
            "notes": draft.get("document_notes"), "review_text": read_local(root, "REVIEW.md"),
            "history": list(reversed(history)), "has_attempt": bool(job.get("submission_attempt")),
            "personal_notes": job.get("personal_notes", job.get("notes", "")),
            "tracking_revision": job.get("tracking_revision", ""), "can_undo": bool(job.get("tracking_undo")),
            "can_mark_applied": application_tracking.can_mark_applied(job),
            "cover_letter_not_required": job.get("include_cover_letter") is False,
            "can_archive": application_tracking.category(job) in {"opportunities", "ready"} and job.get("status")
            not in {"CLAIMED", "BUILDING", "AWAITING_MANUAL_SUBMISSION", "SUBMISSION_PENDING"},
            "job_information": {key: job.get(key) for key in ("workplace", "employment_type", "working_hours",
                                "contract_type", "salary_range", "deadline", "contact_person", "contact_email",
                                "contact_phone", "required_documents", "application_instructions", "last_verified",
                                "responsibilities", "requirements", "desirable_qualifications", "benefits")}}
    if view["category"] in {"opportunities", "ready"}:
        language = job.get("language", "EN")
        problem = None
        try:
            expected = static_cv.digest(static_cv.source_bytes(language))
            if not any(item.get("category") == "cv" and item["sha256"] == expected for item in docs):
                problem = "Prepare the application to copy and verify the standard CV."
        except ValueError as exc:
            problem = str(exc)
        view["static_cv"] = {"language": language, "ready": problem is None, "problem": problem,
                             "can_change_language": screening_settings.eligible(job)}
    view["job_information"]["start"] = job.get("start_date") or job.get("scout_start")
    view["job_information"]["last_verified"] = job.get("last_verified") or job.get("scout_session")
    view["fit_action"] = job.get("fit_action")
    if not view["job_information"]["application_instructions"] and email:
        view["job_information"]["application_instructions"] = "Apply by email using the local draft and the requested attachments."
    if not view["applied_at"] and view["submitted"] and not job.get("user_submission"):
        view["applied_at"] = next((event["timestamp"] for event in history if event.get("new_status") == "APPLIED"), None)
    application_tracking.apply_snapshot(job, view, paths, local_file)
    view["saved_ad_text"] = ArchivedAdvertisement().extract(paths["saved-ad"]) if "saved-ad" in paths else ""
    for key, value in advertisement_sections(view["saved_ad_text"]).items():
        if not view["job_information"].get(key):
            view["job_information"][key] = value
    return view, paths, draft


def advertisement_sections(text):
    headings = {
        "responsibilities": ("deine aufgaben", "ihre aufgaben", "what you'll do", "your responsibilities", "responsibilities"),
        "requirements": ("dein profil", "ihr profil", "das bringst du mit", "was du mitbringst", "requirements", "qualifications"),
        "desirable_qualifications": ("wünschenswert", "nice to have", "preferred qualifications"),
        "benefits": ("was wir bieten", "das bieten wir", "wir bieten", "benefits", "what we offer"),
        "application_instructions": ("bewerbung", "how to apply", "interesse geweckt"),
    }
    by_heading = {label: key for key, names in headings.items() for label in names}
    sections = {}
    current = None
    for line in text.splitlines():
        label = line.strip().lower().rstrip(":?!")
        if label in by_heading:
            current = by_heading[label]
        elif current and line.strip():
            sections.setdefault(current, []).append(line.strip())
    return {key: "\n".join(lines) for key, lines in sections.items()}


def summary(job):
    submission = job.get("user_submission") or {}
    return {**{key: job.get(key) for key in ("id", "company", "title", "location", "employment_type", "fit_score", "status")},
            "stage": LABELS.get(job.get("status"), job.get("status")),
            "category": application_tracking.category(job), "submitted": queue.has_submission(job),
            "applied_at": submission.get("submitted_at") or job.get("applied_at"),
            "submission_recorded_at": submission.get("recorded_at"),
            "submitted_copies_confirmed": submission.get("copies_confirmed"),
            "submission_source": submission.get("kind") or ("verified_receipt" if job.get("submission_evidence") else None),
            "outcome": job.get("tracking_outcome")}


class MissingRequiredAnswers(ValueError):
    def __init__(self, fields):
        super().__init__("Answer the highlighted required fields before continuing.")
        self.fields = fields


def direct_review(data, job, backend):
    if job.get("document_edits_pending"):
        raise ValueError("Regenerate the edited PDFs before authorizing autofill.")
    if job.get("status") not in EDITABLE or not screening_settings.eligible(job):
        raise ValueError("This application cannot start a new autofill attempt.")
    view, _, draft = application(job)
    if not backend or not backend.dashboard_authorization:
        raise ValueError("Dashboard authorization is not enabled on this server.")
    if issue := backend.capability(view["portal"], bool(view["email"])):
        raise ValueError(issue)
    queue.ensure_unique_submission(data, job)
    plan = current_plan(view["portal"], draft, queue.APPS_DIR, queue.SCREENING_SOURCE, fixture=backend.fixture)
    verified, report = queue.verify_application_assets(queue.APPS_DIR / job["id"], job.get("language", "EN"),
                                                  include_cover_letter=job.get("include_cover_letter") is not False)
    if not verified:
        raise ValueError("Application documents need attention. " + " ".join(report))
    if not any(doc["role"] == "CV" for doc in view["documents"]) or any(
        doc.get("problem") for doc in view["documents"]
    ):
        raise ValueError("Check the verified PDFs and all proposed supporting documents before authorizing autofill.")
    documents = []
    assigned = document_assignment(view["documents"], plan)
    for index, doc in enumerate(view["documents"]):
        automatic = index in assigned
        note = ("Will be selected in Chrome" if automatic else
                "Matching upload slot is full" if doc["category"] in plan["slots"] else "No matching upload control")
        documents.append({**doc, "automatic": automatic, "upload_note": note})
    packet = {"destination": view["portal"], "actions": ["fill_form", "upload"],
              "screening_answers": plan["answers"], "attachments": view["attachments"], "dashboard_autofill": True}
    review = {"job_id": job["id"], "company": view["company"], "title": view["title"],
              "destination": view["portal"], "screening_answers": plan["answers"],
              "documents": documents, "remaining": plan["remaining"], "revision": view["revision"],
              "adapter": plan["adapter"], "slots": plan["slots"], "slot_limits": plan["slot_limits"]}
    return packet, review


def request_autofill(data, job, payload):
    if job.get("status") not in EDITABLE or not screening_settings.eligible(job):
        raise ValueError("Only a local prepared application can be edited or queued.")
    view, _, draft = application(job)
    if payload.get("revision") != view["revision"]:
        raise ValueError("The reviewed job, documents, or answers changed. Reload and review them again.")
    answers, omitted = payload.get("answers"), payload.get("omitted")
    if not isinstance(answers, dict) or not isinstance(omitted, list) or not all(isinstance(key, str) for key in omitted):
        raise ValueError("Supply the edited answers and explicitly omitted fields.")
    if set(answers) != set(view["fields"]) or not set(omitted) <= set(answers):
        raise ValueError("The screening fields do not match the reviewed draft.")
    if any(value is not None and (not isinstance(value, str) or len(value) > 4000) for value in answers.values()):
        raise ValueError("Screening answers must be text of at most 4,000 characters.")
    action = payload.get("action")
    if action not in {"save", "preview", "queue", "answer_job", "reuse_default"}:
        raise ValueError("Unknown dashboard action.")
    if not view["email"] and "requirements" in payload:
        draft["field_requirements"] = payload["requirements"]
    requirements = form_requirements(draft)
    sources = {
        label: (info["source"] if info["value"] == answers[label] else "manually_edited")
        for label, info in view["field_info"].items()
    }
    unverified = {label for label, info in view["field_info"].items() if info["unverified"]}
    updated = None
    if action in {"answer_job", "reuse_default"}:
        label = payload.get("label")
        if label not in answers or label in unverified or label in omitted or not answers[label] or not answers[label].strip():
            raise ValueError("Enter an answer for this recorded field first.")
        if needs_confirmation(answers[label]):
            raise ValueError("Replace the pending selection with your answer.")
        stored = original_fields(draft)
        answers = {**stored, label: answers[label]}
        omitted = [name for name in draft.get("omitted_fields", []) if name != label]
        sources = dict(draft.get("field_sources", {}))
        if action == "answer_job":
            sources[label] = "employer_specific"
        else:
            settings, config = screening_settings.load_settings()
            key = view["field_info"][label]["key"]
            if key == "email":
                raise ValueError("Edit the shared sender address in Candidate Settings so you can preview the impact.")
            if key in screening_settings.DEFINITIONS:
                updated = screening_settings.updated_settings(settings, config, {key: canonical_value(key, answers[label])})
            elif key in settings.get("custom", {}):
                settings["custom"][key]["answer"] = answers[label].strip()
                updated = settings, config
            else:
                raise ValueError("This question has no confirmed reusable equivalent.")
            sources[label] = "candidate_default"
            temporary = {"screening_answers": {label: answers[label]}, "field_sources": {label: "candidate_default"},
                         "field_formats": draft.get("field_formats", {}), "observed_fields": draft.get("observed_fields", [])}
            answers[label] = field_details(temporary, *updated, replace_defaults=True)[label]["value"]
    if action in {"preview", "queue"}:
        if action == "queue" and payload.get("reviewed") is not True:
            raise ValueError("Confirm the displayed answers, destination and documents first.")
        final, missing = verified_answers(draft, answers, set(omitted)) if not view["email"] else ({}, [])
        if missing:
            raise MissingRequiredAnswers(missing)
        queue.ensure_unique_submission(data, job)
        if view["email"]:
            destination = "mailto:" + view["email"].splitlines()[0].removeprefix("To: ")
            actions = ["gmail_draft"]
        else:
            destination = view["portal"]
            actions = ["fill_form", "upload"]
        if not destination:
            raise ValueError("The exact application destination is missing. Verify the portal or email recipient first.")
        if not any(doc["role"] == "CV" for doc in view["documents"]) or any(doc.get("problem") for doc in view["documents"]):
            raise ValueError("Verify the exact destination and all proposed documents before queueing.")
        packet = {"destination": destination, "actions": actions, "screening_answers": final,
                  "attachments": view["attachments"]}
        if action == "preview":
            verified, report = queue.verify_application_assets(
                queue.APPS_DIR / job["id"], job.get("language", "EN"),
                include_cover_letter=job.get("include_cover_letter") is not False,
            )
            if not verified:
                raise ValueError("Application documents need attention. " + " ".join(report))
            return {**packet, "company": view["company"], "title": view["title"], "documents": view["documents"],
                    "email": view["email"], "deferred": [label for label, status in requirements.items()
                                                        if status == "unverified"]}
    root = queue.APPS_DIR / job["id"]
    if root.is_symlink() or root.is_junction():
        raise ValueError("Invalid job directory.")
    review_changed = (
        answers != original_fields(draft) or set(omitted) != set(draft.get("omitted_fields", []))
        or requirements != {name: info["requirement"] for name, info in view["field_info"].items()}
    )
    if review_changed or action == "queue":
        screening_settings.revoke_review(data, job)
    if not view["email"]:
        update_fields(draft, answers, sources)
        draft["omitted_fields"] = omitted
        if action == "queue":
            draft["field_requirements"] = requirements
        screening_settings.write_json(root / "screening_review.json", draft)
    if updated is not None:
        settings, config = screening_settings.load_settings()
        if updated[0] != settings:
            screening_settings.write_json(queue.SCREENING_SOURCE, updated[0])
        if updated[1] != config:
            screening_settings.write_json(queue.APPS_DIR.parent / "candidate_config.json", updated[1])
    if action == "queue":
        screening_settings.write_json(root / "application_packet.json", packet)
        review = queue.request_review(data, job)
        rid = review["request_id"]
        return {"message": "Queued for WSL approval.", "request_id": rid,
                "command": f".venv/bin/python claim_job.py approve {job['id']} {rid}",
                "phrase": f"APPROVE {job['id']} {rid}"}
    return {"message": "Saved as a candidate default. Preview and propagate in Candidate Settings." if updated else "Saved locally."}


class DashboardServer(ThreadingHTTPServer):
    def __init__(self, port=8767, autofill=None):
        super().__init__(("127.0.0.1", port), DashboardHandler)
        self.autofill = autofill
        self.environment = "synthetic" if autofill and autofill.fixture else "production"
        self.started = time()
        self.build = version()
        self.source_stamp = source_stamp()
        self.transfer_reviews = {}
        self.csrf = secrets.token_urlsafe(32)
        self.hosts = {f"{host}:{self.server_port}" for host in ("127.0.0.1", "localhost")}


class DashboardHandler(BaseHTTPRequestHandler):
    def direct_capability(self, destination, email=False):
        if self.server.autofill is None:
            return "Direct browser autofill is unavailable on this server."
        return self.server.autofill.capability(destination, email)
    def log_message(self, *_):
        # Access logs intentionally exclude paths, payloads, and candidate data.
        return

    def respond(self, status, body, mime, *, download=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "img-src 'self'; connect-src 'self'; frame-src 'self'; frame-ancestors 'self'; "
                         "base-uri 'none'; form-action 'none'")
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{download}"')
        try:
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            return

    def result(self, value, status=200):
        self.respond(status, json.dumps(value, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def permitted(self, *, landing=False, write=False):
        hosts = self.headers.get_all("Host", [])
        if (not ip_address(self.client_address[0]).is_loopback or len(hosts) != 1
                or hosts[0].lower() not in self.server.hosts):
            return False
        if (landing and self.headers.get("Sec-Fetch-Mode") == "navigate"
                and self.headers.get("Sec-Fetch-Dest") == "document"):
            # An external link can open the static shell. Its data requests still need local context.
            return True

        expected_origin = f"http://{hosts[0].lower()}"
        if self.headers.get("Sec-Fetch-Site") not in {None, "none", "same-origin"}:
            return False
        origins = self.headers.get_all("Origin", [])
        if origins and [origin.lower() for origin in origins] != [expected_origin]:
            return False
        referers = self.headers.get_all("Referer", [])
        if len(referers) > 1:
            return False
        if referers:
            try:
                referer = urlsplit(referers[0])
            except ValueError:
                return False
            if f"{referer.scheme}://{referer.netloc.lower()}" != expected_origin:
                return False
        if not write:
            return True
        tokens = self.headers.get_all("X-Applier-CSRF", [])
        return bool(origins and len(tokens) == 1
                    and secrets.compare_digest(tokens[0].encode("utf-8"), self.server.csrf.encode("ascii")))

    def do_GET(self):
        route, _, query = self.path.partition("?")
        if not self.permitted(landing=route == "/"):
            return self.result({"error": "Local dashboard access only."}, 403)
        assets = {"/": ("index.html", "text/html"), "/dashboard.css": ("dashboard.css", "text/css"),
                  "/dashboard.js": ("dashboard.js", "text/javascript")}
        if route in assets:
            name, mime = assets[route]
            content = (ASSETS / name).read_bytes()
            if route == "/" and self.server.environment == "synthetic":
                content = content.replace(b'data-applier-environment="production"', b'data-applier-environment="synthetic"')
                content = content.replace("Production · Local workspace".encode(), "Test · Local workspace".encode())
                content = content.replace(b"Applier | Applications", b"Applier | Synthetic test")
            return self.respond(200, content, mime + "; charset=utf-8")
        if route == "/api/passphrase":
            state = self.server.autofill.setup_status() if self.server.autofill else {"state": "unavailable"}
            return self.result(state)
        if route == "/api/health":
            return self.result({"server": "Running on loopback", "version": self.server.build,
                                "environment": self.server.environment, "workspace": WORKSPACE_ID})
        if route == "/api/diagnostics":
            try:
                restart_needed = self.server.source_stamp != source_stamp()
            except OSError:
                restart_needed = True
            return self.result({"server": "Running on loopback", "version": self.server.build,
                                "restart_needed": restart_needed, "started": self.server.started,
                                **(self.server.autofill.diagnostics() if self.server.autofill else {})})
        if route == "/application" and self.server.autofill and getattr(self.server.autofill, "fixture", None):
            from scripts.dashboard_fixture import personio_html
            return self.respond(200, personio_html(), "text/html; charset=utf-8")
        jobs = queue.load_queue().get("jobs", [])
        if route == "/api/settings":
            try:
                return self.result(screening_settings.settings_view({"jobs": jobs}, *screening_settings.load_settings()))
            except (ValueError, OSError) as exc:
                return self.result({"error": str(exc)}, 409)
        if route == "/api/jobs":
            try:
                settings, config = screening_settings.load_settings()
                rows = []
                for job in jobs:
                    draft = screening_settings.known_review(job)
                    fields = screening_settings.draft_fields(job, draft, settings, config)
                    employer = queue.scout_employer_key(job.get("company", ""), config.get("filters", {}))
                    rows.append({**summary(job), "employer_key": employer, "has_attempt": bool(job.get("submission_attempt")),
                                 "completion": screening_settings.completion(fields, draft)})
                return self.result({"jobs": rows, "csrf": self.server.csrf})
            except (ValueError, OSError) as exc:
                return self.result({"error": str(exc)}, 409)
        match = re.fullmatch(r"/(api/jobs|files)/(job_[0-9]+)(?:/([a-z0-9-]+))?", route)
        if not match:
            return self.result({"error": "Not found."}, 404)
        job = next((item for item in jobs if item["id"] == match[2]), None)
        if not job:
            return self.result({"error": "Unknown job."}, 404)
        if match[1] == "api/jobs" and match[3] == "autofill":
            state = self.server.autofill.status(job["id"]) if self.server.autofill else {}
            return self.result(state)
        try:
            view, paths, _ = application(job)
            if match[1] == "api/jobs" and not match[3]:
                view["direct_unavailable"] = self.direct_capability(view["portal"], bool(view["email"]))
                view["direct_supported"] = bool(self.server.autofill and not view["email"]
                                                and self.server.autofill.fields(view["portal"]))
                view["direct_method"] = self.server.autofill.method if self.server.autofill else None
                view["dashboard_authorization"] = bool(self.server.autofill and self.server.autofill.dashboard_authorization)
                view["autofill_progress"] = self.server.autofill.status(job["id"]) if self.server.autofill else {}
                editor = document_editor.editor_view(job)
                view["document_editor"] = {**editor, "revision":screening_settings.revision(editor)} if editor is not None else None
                return self.result(view)
            if match[1] == "files" and match[3] in paths:
                path = paths[match[3]]
                mime = "application/pdf" if path.suffix.lower() == ".pdf" else "text/plain; charset=utf-8"
                name = re.sub(r"[^a-zA-Z0-9._-]", "_", path.name)
                try:
                    flags = parse_qs(query, keep_blank_values=True, max_num_fields=32)
                    download = flags.get("download") == ["1"] or match[3] == "saved-ad"
                except ValueError:
                    return self.result({"error": "Invalid query string."}, 400)
                return self.respond(200, path.read_bytes(), mime, download=name if download else None)
        except (ValueError, OSError):
            return self.result({"error": "This local record could not be read safely."}, 409)
        return self.result({"error": "Not found."}, 404)

    def do_POST(self):
        if not self.permitted(write=True) or self.headers.get_content_type() != "application/json":
            return self.result({"error": "Same-origin dashboard session required."}, 403)
        match = re.fullmatch(r"/api/jobs/(job_[0-9]+)", self.path)
        if not match and self.path not in {"/api/settings", "/api/passphrase/setup"}:
            return self.result({"error": "Not found."}, 404)
        try:
            size = int(self.headers.get("Content-Length", "-1"))
            if not 0 < size <= 100_000:
                raise ValueError("Invalid request size.")
            self.connection.settimeout(5)
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict):
                raise ValueError("Expected a JSON object.")
        except (ValueError, OSError) as exc:
            return self.result({"error": str(exc)}, 400)
        if self.path == "/api/passphrase/setup":
            if payload or not self.server.autofill:
                return self.result({"error": "Use the native Windows dialog for setup."}, 400)
            try:
                self.server.autofill.setup()
                return self.result({"message": "Complete setup in the native Windows dialog."}, 202)
            except ValueError as exc:
                return self.result({"error": str(exc)}, 409)
        if match and payload.get("action") == "open_approval":
            try:
                job = next((item for item in queue.load_queue()["jobs"] if item["id"] == match[1]), None)
                review = (job.get("approval_review") or {}) if job else {}
                request_id = payload.get("request_id")
                if not job or job["status"] != "AWAITING_APPROVAL" or not request_id or request_id != review.get("request_id"):
                    raise ValueError("This approval request is no longer pending. Refresh the application.")
                _, digest = queue.application_snapshot(job, queue.APPS_DIR, queue.SCREENING_SOURCE)
                if digest != review.get("digest"):
                    raise ValueError("The approval packet changed. Prepare a fresh review.")
                launch_approval(queue.BASE_DIR, job["id"], request_id)
                return self.result({"message": "Approval window opened. Confirm the exact review there, then return to the dashboard."})
            except (ValueError, OSError) as exc:
                LOGGER.info("Approval window could not open for %s", match[1])
                return self.result({"error": str(exc)}, 409)
        try:
            lock = queue.get_lock()
        except OSError:
            return self.result({"error": "The dashboard could not lock the application queue."}, 409)
        try:
            data = queue.load_queue()
            if self.path == "/api/settings":
                return self.result(screening_settings.settings_change(data, payload))
            job = next((item for item in data["jobs"] if item["id"] == match[1]), None)
            if job is None:
                return self.result({"error": "Unknown job."}, 404)
            action = payload.get("action")
            if action == "open_chrome":
                view, _, _ = application(job)
                urls = {"listing": view["listing"], "portal": view["portal"],
                        "gmail": "https://mail.google.com/mail/u/0/#drafts" if view["email"] else ""}
                target = payload.get("target")
                if not isinstance(target, str) or not (url := urls.get(target)):
                    raise ValueError("This application has no saved link for that action.")
                chrome = windows_tool("chrome.exe", "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe")
                subprocess.Popen([str(chrome), "--new-tab", url], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return self.result({"message": "Opened in Google Chrome."})
            if action in {"save_document_edits", "regenerate_documents", "restore_documents", "save_revision_request",
                          "set_application_language", "prepare_document_language"}:
                backend = self.server.autofill
                if backend and backend.status(job["id"]).get("running"):
                    raise ValueError("Wait for the current browser operation to finish.")
                if action == "set_application_language":
                    return self.result({"message": document_editor.change_language(data, job, payload)})
                return self.result({"message": document_editor.change(data, job, action, payload)})
            if action in {"mark_applied", "archive_job", "undo_tracking", "set_outcome", "save_personal_notes"}:
                backend = self.server.autofill
                if action != "save_personal_notes" and backend and backend.status(job["id"]).get("running"):
                    raise ValueError("Wait for the current browser operation to finish.")
                view, paths, _ = application(job)
                return self.result(application_tracking.change(data, job, action, payload, view, paths))
            if action in {"preview_autofill", "start_autofill"}:
                backend = self.server.autofill
                packet, preview = direct_review(data, job, backend)
                current = screening_settings.revision(preview)
                if action == "preview_autofill":
                    token = secrets.token_urlsafe(24)
                    self.server.transfer_reviews[job["id"]] = (token, current, time() + 300)
                    return self.result({**preview, "transfer_review": token})
                previous = self.server.transfer_reviews.get(job["id"])
                token = payload.get("transfer_review")
                if (not previous or not isinstance(token, str) or not secrets.compare_digest(previous[0], token)
                        or previous[1] != current or previous[2] <= time()):
                    raise ValueError("This review expired or its details changed. Open Apply & Autofill again.")
                backend.reserve(job["id"], dashboard=True)
                del self.server.transfer_reviews[job["id"]]
                try:
                    screening_settings.revoke_review(data, job)
                    screening_settings.write_json(queue.APPS_DIR / job["id"] / "application_packet.json", packet)
                    result = queue.request_review(data, job)
                    digest = job["approval_review"]["digest"]
                    backend.start(job["id"], result["request_id"], dashboard_digest=digest)
                except (ValueError, OSError, KeyError, SystemExit) as exc:
                    backend.update(job["id"], "Autofill stopped", running=False, error=str(exc))
                    raise
                return self.result({"message": "Opening Chrome with the reviewed application.",
                                    "autofill_progress": backend.status(job["id"])}, 202)
            if action == "queue" and self.server.autofill:
                view, _, _ = application(job)
                if not view["email"] and self.server.autofill.fields(view["portal"]):
                    raise ValueError("This portal uses direct confirmation. Check Diagnostics if it is unavailable.")
            if action == "approve_autofill":
                if self.server.autofill and self.server.autofill.dashboard_authorization:
                    raise ValueError("Use Apply & Autofill to authorize the current review.")
                view, _, _ = application(job)
                unavailable = self.direct_capability(view["portal"], bool(view["email"]))
                if unavailable:
                    raise ValueError(unavailable)
                if payload.get("reviewed") is not True:
                    raise ValueError("Confirm the reviewed answers, documents and destination first.")
                backend = self.server.autofill
                backend.reserve(job["id"])
                try:
                    result = request_autofill(data, job, {**payload, "action": "queue"})
                    backend.start(job["id"], result["request_id"])
                except (ValueError, OSError, KeyError, SystemExit) as exc:
                    backend.update(job["id"], "Manual input required", running=False, error=str(exc))
                    raise
                return self.result({"message": "Review the native Windows dialog to authorize autofill.",
                                    "autofill_progress": backend.status(job["id"])}, 202)
            if action == "report_sent":
                queue.report_manual_submission(data, job)
                value = {"message": "Recorded your report. Confirmation evidence is still required."}
                if self.server.autofill:
                    self.server.autofill.update(job["id"], "Submission confirmation pending", running=False)
            elif action in {"INTERVIEW", "REJECTED"}:
                if job.get("status") not in {"APPLIED", "INTERVIEW", "REJECTED"} or not summary(job)["submitted"]:
                    raise ValueError("Record a verified application before tracking an outcome.")
                queue._approval_transition(data, job, action, "outcome_recorded")
                value = {"message": "Outcome recorded."}
            else:
                value = request_autofill(data, job, payload)
                if action == "preview":
                    portal = value["destination"]
                    value["direct_unavailable"] = self.direct_capability(portal, bool(value["email"]))
                    value["direct_supported"] = bool(self.server.autofill and not value["email"]
                                                     and self.server.autofill.fields(portal))
                    value["direct_method"] = self.server.autofill.method if self.server.autofill else None
            return self.result(value)
        except MissingRequiredAnswers as exc:
            LOGGER.info("Review for %s blocked by %d required fields", match[1], len(exc.fields))
            return self.result({"error": str(exc), "fields": exc.fields}, 409)
        except (ValueError, OSError, KeyError, SystemExit) as exc:
            LOGGER.info("Local dashboard request rejected for %s (%s)", match[1] if match else "settings", type(exc).__name__)
            return self.result({"error": str(exc)}, 409)
        finally:
            queue.release_lock(lock)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int)
    parser.add_argument("--synthetic", action="store_true", help="Run an isolated, loopback-only Personio fixture.")
    parser.add_argument("--native-approval", action="store_true", help="Use the optional legacy Windows confirmation.")
    args = parser.parse_args()
    port = args.port if args.port is not None else (8768 if args.synthetic else 8767)
    if args.synthetic:
        if port == 8767:
            parser.error("Use a separate port for synthetic testing. Port 8767 is reserved for production.")
        from scripts.dashboard_fixture import run
        run(port, DashboardServer, native_approval=args.native_approval)
        sys.exit(0)
    backend = DirectAutofill(dashboard_authorization=not args.native_approval)
    if backend.dashboard_authorization:
        backend.probe()
    else:
        threading.Thread(target=backend.probe, daemon=True).start()
    try:
        with DashboardServer(port, autofill=backend) as server:
            print(f"Applier dashboard {server.build}: http://127.0.0.1:{server.server_port}/", flush=True)
            server.serve_forever()
    finally:
        backend.worker.close()
