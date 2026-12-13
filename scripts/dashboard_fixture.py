"""Isolated test data for the real dashboard, Windows helper and Personio worker."""

import threading
import json
from contextlib import ExitStack
from functools import partial
from html import escape
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pypdf import PdfWriter

import claim_job as queue
from scripts import build_docs, static_cv
from scripts.config_loader import get_pdf_filenames, load_candidate_config
from scripts.direct_autofill import BrowserWorker, DirectAutofill, PROFILE, ROOT
from scripts.screening_settings import write_json
from scripts.verify_cv_facts import load_allowed_employers


def personio_html():
    fields = "".join(
        f'<p><label for="field-{field["name"]}">{escape(field["label"])}</label> '
        f'<input id="field-{field["name"]}" name="{field["name"]}" type="{field["type"]}"'
        f'{" required" if field["required"] else ""}></p>'
        for field in PROFILE["fields"].values()
    )
    documents = "".join(
        f'<p><label for="{control["id"]}">{escape(control["label"])}</label> '
        f'<input type="file" id="{control["id"]}" name="{control["name"]}" '
        f'aria-label="{escape(control["label"])}" accept=".pdf,.docx" multiple></p>'
        for control in PROFILE["uploads"].values()
    )
    return ('<!doctype html><meta charset="utf-8"><title>Applier synthetic Personio form</title>'
            '<h1>Synthetic application</h1><p>Local diagnostic form. Submission is disabled.</p>'
            f'<form>{fields}{documents}'
            '<p><label>Unreviewed question <input required name="unreviewed"></label></p>'
            '<p><label>Talent pool consent <input type="checkbox" name="talent_pool"></label></p>'
            '<button type="submit" disabled>Submit disabled for testing</button></form>').encode()


def run(port, server_class, *, native_approval=False):
    if not 1 <= port <= 65535:
        raise ValueError("The synthetic dashboard needs a fixed loopback port.")
    destination = f"http://127.0.0.1:{port}/application"
    parent = ROOT / ".chrome_profile"
    parent.mkdir(exist_ok=True)
    if parent.is_symlink() or parent.is_junction():
        raise ValueError("The synthetic data directory must be local.")
    with TemporaryDirectory(prefix="synthetic-dashboard-", dir=parent) as temporary, ExitStack() as stack:
        storage = Path(temporary)
        config_path = storage / "candidate_config.json"
        sample = ROOT / "scripts" / "fixtures" / "sample_candidate"
        fixture_config = json.loads((sample / "candidate_config.json").read_text(encoding="utf-8"))
        fixture_config["candidate"]["file_slug"] = "Applier_Synthetic"
        write_json(config_path, fixture_config)
        config = load_candidate_config(config_path)
        stack.enter_context(patch.multiple(
            queue, QUEUE_FILE=storage / "queue.json", BOARD_FILE=storage / "BOARD.md",
            LOCK_FILE=storage / ".queue.lock", APPS_DIR=storage / "applications",
            LOG_DIR=storage / "logs", PIPELINE_LOG=storage / "logs/pipeline.jsonl",
            SCREENING_SOURCE=storage / "screening_answers.json",
        ))
        for module in ("claim_job", "scripts.application_approval", "scripts.verify_cv_facts", "scripts.build_docs",
                       "scripts.document_editor", "scripts.config_loader"):
            stack.enter_context(patch(f"{module}.load_candidate_config", partial(load_candidate_config, config_path)))
        templates = storage / "cv"
        templates.mkdir()
        for name in ("cover_letter.tex", "cover_letter_de.tex"):
            copyfile(ROOT / "cv" / name, templates / name)
        stack.enter_context(patch.object(build_docs, "CV_DIR", templates))
        stack.enter_context(patch.object(static_cv, "CV_DIR", templates))
        for language, name in static_cv.SOURCES.items():
            pdf = PdfWriter()
            pdf.add_blank_page(width=200, height=200)
            pdf.add_metadata({"/Title": f"Synthetic standard CV {language}"})
            pdf.write(templates / name)
        stack.enter_context(patch("scripts.verify_cv_facts.load_allowed_employers",
                                  partial(load_allowed_employers, profile_path=sample / "profile.md")))
        # The dashboard is __main__ when opened from the standard launcher.
        stack.enter_context(patch(f"{server_class.__module__}.get_pdf_filenames",
                                  partial(get_pdf_filenames, cfg=config)))
        safe_url = getattr(__import__(server_class.__module__, fromlist=["safe_url"]), "safe_url")
        stack.enter_context(patch(f"{server_class.__module__}.safe_url",
                                  lambda value: value if isinstance(value, str) and value in {
                                      destination, destination + "/second", destination + "/opportunity",
                                  } else safe_url(value)))
        stack.enter_context(patch.object(queue, "application_snapshot",
                                        partial(queue.application_snapshot, fixture_destination=destination)))

        job = {"id": "job_1", "status": "TAILORED", "company": "Synthetic Personio",
               "title": "Local Autofill Test", "url": destination, "application_url": destination,
               "location": "Localhost only", "language": "EN", "fit_score": 4.9,
               "responsibilities": ["Build test software."], "requirements": ["Basic programming."]}
        second = {**job, "id": "job_2", "company": "Synthetic Follow-up", "fit_score": 4.1, "language": "DE_B1",
                  "url": destination + "/second", "application_url": destination + "/second"}
        opportunity = {**job, "id": "job_3", "company": "Synthetic Opportunity", "status": "NEW",
                       "url": destination + "/opportunity", "application_url": destination + "/opportunity"}
        queue.save_queue({"jobs": [job, second, opportunity]})
        directory = queue.APPS_DIR / job["id"]
        for item, subject, greeting, paragraph in (
            (job, "Synthetic cover letter", "Dear Hiring Team,", "Synthetic cover letter for a local test."),
            (second, "Synthetisches Anschreiben", "Guten Tag,", "Dieses Anschreiben dient einem lokalen Test."),
        ):
            target = queue.APPS_DIR / item["id"]
            target.mkdir(parents=True)
            write_json(target / "tailor_patch.json", {
                "include_cover_letter": True, "cl_subject": subject, "cl_greeting": greeting, "cl_body": [paragraph],
            })
            ok, report = build_docs._build_documents(item, app_dir=target)
            if not ok:
                raise RuntimeError(report)
        values = {"Vorname": "Synthetic", "Nachname": "Candidate", "Email": "candidate@example.invalid",
                  "Telefon": None, "Verfügbar ab": "01.03.2027", "Gehaltsvorstellung (brutto/Jahr)": None}
        write_json(directory / "screening_review.json", {
            "application_url": destination, "screening_answers": values,
            "field_requirements": {name: "required" if field["required"] else "optional"
                                   for name, field in PROFILE["fields"].items()},
        })
        backend = DirectAutofill(worker=BrowserWorker(fixture=destination, profile=storage / "chrome"),
                                 fixture=destination, dashboard_authorization=not native_approval)
        if backend.dashboard_authorization:
            backend.probe()
        else:
            threading.Thread(target=backend.probe, daemon=True).start()
        try:
            with server_class(port, autofill=backend) as server:
                print(f"Synthetic Applier {server.build}: http://127.0.0.1:{port}/", flush=True)
                server.serve_forever()
        finally:
            backend.worker.close()
