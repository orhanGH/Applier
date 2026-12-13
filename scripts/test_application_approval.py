"""Verify the approval state machine entirely against synthetic local packets."""

import contextlib
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfWriter

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import claim_job as queue
from scripts import build_docs, static_cv
from scripts.config_loader import get_pdf_filenames, load_candidate_config
from scripts.migrate_static_cvs import migrate


DESTINATION = "https://careers.example.invalid/jobs/123/apply"


class ApplicationApprovalTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fixture = queue.BASE_DIR / "scripts" / "fixtures" / "sample_candidate" / "candidate_config.json"
        self.cfg = load_candidate_config(fixture)
        self.names = get_pdf_filenames("EN", self.cfg)
        for module in ("claim_job", "scripts.application_approval", "scripts.verify_cv_facts", "scripts.build_docs",
                       "scripts.document_editor", "scripts.config_loader"):
            self.enterContext(patch(f"{module}.load_candidate_config", return_value=self.cfg))
        self.enterContext(patch.multiple(
            queue,
            QUEUE_FILE=root / "queue.json",
            BOARD_FILE=root / "BOARD.md",
            LOCK_FILE=root / ".queue.lock",
            APPS_DIR=root / "applications",
            LOG_DIR=root / "logs",
            PIPELINE_LOG=root / "logs" / "pipeline.jsonl",
            SCREENING_SOURCE=root / "screening_answers.json",
        ))
        self.job = {
            "id": "job_1",
            "status": "TAILORED",
            "company": "Synthetic Company",
            "title": "Synthetic Position",
            "url": "https://careers.example.invalid/jobs/123",
            "language": "EN",
        }
        queue.save_queue({"jobs": [self.job]})
        queue.SCREENING_SOURCE.write_text("{}", encoding="utf-8")
        self.directory = queue.APPS_DIR / "job_1"
        self.upload = self.directory / "upload"
        self.upload.mkdir(parents=True)
        self.packet_path = self.directory / "application_packet.json"
        self.source = root / "candidate_source"
        self.packet = {
            "destination": DESTINATION,
            "actions": ["upload", "fill_form"],
            "screening_answers": {"Synthetic question": "Reviewed answer"},
        }
        self.write_packet()
        cv_dir = root / "cv"
        cv_dir.mkdir()
        self.enterContext(patch.object(static_cv, "CV_DIR", cv_dir))
        for language, name in static_cv.SOURCES.items():
            writer = PdfWriter()
            writer.add_blank_page(width=595.28, height=841.89)
            writer.add_metadata({"/Title": f"Synthetic CV {language}"})
            writer.write(cv_dir / name)
        (self.upload / self.names[0]).write_bytes(static_cv.source_bytes("EN"))
        writer = PdfWriter()
        writer.add_blank_page(width=595.28, height=841.89)
        writer.write(self.upload / self.names[1])
        (self.directory / "cover_letter.pdf").write_bytes((self.upload / self.names[1]).read_bytes())
        (self.directory / "cover_letter.tex").write_text("Synthetic example cover letter.", encoding="utf-8")

    def write_packet(self):
        self.packet_path.write_text(json.dumps(self.packet), encoding="utf-8")

    def status(self):
        return queue.load_queue()["jobs"][0]["status"]

    def request(self):
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            queue.cmd_request_approval("job_1")
        return json.loads(stdout.getvalue())

    def confirm(self, request_id, phrase=None):
        if phrase is None:
            phrase = f"APPROVE job_1 {request_id}"
        with (
            contextlib.redirect_stdout(io.StringIO()),
            patch.object(sys.stdin, "isatty", return_value=True),
            patch.object(sys.stdout, "isatty", return_value=True),
            patch("builtins.input", return_value=phrase),
        ):
            queue.cmd_approve("job_1", request_id)

    def claim(self):
        with contextlib.redirect_stdout(io.StringIO()):
            queue.cmd_claim("Codex", "job_1")

    def approve_and_claim(self):
        self.confirm(self.request()["request_id"])
        self.claim()

    def check(self, action="upload", destination=DESTINATION, job_id="job_1"):
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            queue.cmd_check_approval(job_id, action, destination)
        return json.loads(stdout.getvalue())

    def test_missing_approval_blocks_claim_preflight_and_submission(self):
        self.request()
        self.assertEqual(self.status(), "AWAITING_APPROVAL")
        (self.directory / "confirmation.png").write_bytes(b"synthetic stale proof")
        for command, args in [
            (queue.cmd_claim, ("Codex", "job_1")),
            (self.check, ()),
            (queue.cmd_update, (["job_1", "APPLIED"],)),
            (queue.cmd_update, (["job_1", "APPLIED", "--no-proof"],)),
        ]:
            with self.subTest(command=command.__name__), self.assertRaises(SystemExit):
                command(*args)
        self.assertEqual(self.status(), "AWAITING_APPROVAL")

    def test_approval_requires_interactive_exact_confirmation_for_this_request(self):
        pending = self.request()
        self.assertEqual(pending["company"], self.job["company"])
        self.assertEqual(pending["position"], self.job["title"])
        self.assertEqual(len(pending["documents"]), 2)
        with patch.object(sys.stdin, "isatty", return_value=False), self.assertRaisesRegex(SystemExit, "interactive"):
            queue.cmd_approve("job_1", pending["request_id"])
        with self.assertRaisesRegex(SystemExit, "exact review"):
            self.confirm("wrong-request")
        with self.assertRaisesRegex(SystemExit, "not explicit"):
            self.confirm(pending["request_id"], "yes")
        self.assertEqual(self.status(), "AWAITING_APPROVAL")

    def test_documents_changed_after_approval_invalidate_and_require_new_review(self):
        old = self.request()["request_id"]
        self.confirm(old)
        pdf = self.upload / self.names[0]
        with pdf.open("ab") as stream:
            stream.write(b"\n% revised PDF\n")
        with self.assertRaisesRegex(SystemExit, "changed"):
            self.claim()
        self.assertEqual(self.status(), "AWAITING_APPROVAL")
        with self.assertRaisesRegex(SystemExit, "current standard CV"):
            self.request()
        pdf.write_bytes(static_cv.source_bytes("EN"))
        self.assertNotEqual(self.request()["request_id"], old)
        with self.assertRaisesRegex(SystemExit, "exact review"):
            self.confirm(old)

    def test_changed_answers_invalidate_even_after_claim(self):
        self.approve_and_claim()
        self.packet["screening_answers"]["Synthetic question"] = "Different answer"
        self.write_packet()
        with self.assertRaisesRegex(SystemExit, "changed"):
            self.check("fill_form")
        self.assertEqual(self.status(), "AWAITING_APPROVAL")

    def test_static_cv_migration_backs_up_live_copies_and_preserves_submitted_files(self):
        approval = self.request()
        self.confirm(approval["request_id"])
        data = queue.load_queue()
        data["jobs"].append({**self.job, "id": "job_2", "status": "APPLIED"})
        queue.save_queue(data)
        name, _ = self.names
        old_cv = (self.upload / name).read_bytes()
        submitted = queue.APPS_DIR / "job_2" / "upload" / name
        submitted.parent.mkdir(parents=True)
        submitted.write_bytes(old_cv)
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.add_metadata({"/Title": "Replacement standard CV"})
        writer.write(static_cv.CV_DIR / static_cv.SOURCES["EN"])
        backup, changed, errors = migrate()
        self.assertEqual((changed, errors), (["job_1"], []))
        self.assertEqual((backup / "applications" / "job_1" / "upload" / name).read_bytes(), old_cv)
        self.assertEqual(submitted.read_bytes(), old_cv)
        self.assertEqual((self.upload / name).read_bytes(), static_cv.source_bytes("EN"))
        self.assertEqual(self.status(), "TAILORED")
        self.assertNotIn("approval", queue.load_queue()["jobs"][0])

    def test_change_during_confirmation_cannot_approve_the_new_packet(self):
        request_id = self.request()["request_id"]

        def change_answers(_prompt):
            self.packet["screening_answers"]["Synthetic question"] = "Changed while reviewing"
            self.write_packet()
            return f"APPROVE job_1 {request_id}"

        with (
            contextlib.redirect_stdout(io.StringIO()),
            patch.object(sys.stdin, "isatty", return_value=True),
            patch.object(sys.stdout, "isatty", return_value=True),
            patch("builtins.input", side_effect=change_answers),
            self.assertRaisesRegex(SystemExit, "changed"),
        ):
            queue.cmd_approve("job_1", request_id)
        self.assertEqual(self.status(), "AWAITING_APPROVAL")
        self.assertNotEqual(self.request()["request_id"], request_id)

    def test_rebuild_requires_revoking_the_review(self):
        self.approve_and_claim()
        (self.directory / "tailor_patch.json").write_text("{}", encoding="utf-8")
        with patch.object(build_docs, "APPS_DIR", queue.APPS_DIR):
            ok, message = build_docs.build_job("job_1")
        self.assertFalse(ok)
        self.assertIn("CLAIMED", message)
        self.assertEqual(self.status(), "CLAIMED")
        with contextlib.redirect_stdout(io.StringIO()):
            queue.cmd_update(["job_1", "TAILORED"])
        self.assertEqual(self.status(), "TAILORED")
        self.assertNotIn("approval", queue.load_queue()["jobs"][0])

    def test_shared_screening_changes_and_changed_company_invalidate_review(self):
        self.approve_and_claim()
        queue.SCREENING_SOURCE.write_text('{"changed": true}', encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "changed"):
            self.check()
        self.approve_and_claim()
        data = queue.load_queue()
        data["jobs"][0]["company"] = "Different Company"
        queue.save_queue(data)
        with self.assertRaisesRegex(SystemExit, "changed"):
            self.check()

    def test_wrong_job_destination_and_action_are_denied(self):
        data = queue.load_queue()
        data["jobs"].append({**self.job, "id": "job_2", "title": "Another Position"})
        queue.save_queue(data)
        self.packet["actions"] = ["upload"]
        self.write_packet()
        self.approve_and_claim()
        self.check()
        with self.assertRaisesRegex(SystemExit, "not approved"):
            self.check("fill_form")
        with self.assertRaisesRegex(SystemExit, "not approved"):
            self.check(destination=DESTINATION + "/other")
        with self.assertRaisesRegex(SystemExit, "claimed, approved"):
            self.check(job_id="job_2")
        with self.assertRaisesRegex(SystemExit, "not approved"):
            queue.cmd_check_approval("job_1", "fill_form", DESTINATION, handoff=True)

    def test_approval_requires_a_complete_packet_and_answers(self):
        self.packet["screening_answers"]["Synthetic question"] = None
        self.write_packet()
        with self.assertRaisesRegex(SystemExit, "final question-to-answer"):
            self.request()
        self.packet["screening_answers"] = {}
        self.write_packet()
        (self.upload / self.names[1]).unlink()
        with self.assertRaisesRegex(SystemExit, "exactly the final CV and cover letter"):
            self.request()
        self.assertEqual(self.status(), "TAILORED")

    def test_cv_only_job_reviews_exact_two_page_cv_without_a_letter(self):
        data = queue.load_queue()
        data["jobs"][0]["include_cover_letter"] = False
        queue.save_queue(data)
        (self.upload / self.names[1]).unlink()
        writer = PdfWriter()
        for _ in range(2):
            writer.add_blank_page(width=100, height=100)
        writer.write(static_cv.CV_DIR / static_cv.SOURCES["EN"])
        (self.upload / self.names[0]).write_bytes(static_cv.source_bytes("EN"))
        review = self.request()
        self.assertEqual(len(review["documents"]), 1)
        self.assertTrue(review["documents"][0]["path"].endswith(self.names[0]))
        self.confirm(review["request_id"])
        self.claim()
        self.assertEqual(self.check()["documents"], review["documents"])

    def test_manual_email_approval_binds_message_and_cannot_authorize_web_action(self):
        destination = "mailto:careers@example.invalid"
        self.packet.update(destination=destination, actions=["gmail_draft"], screening_answers={})
        self.write_packet()
        draft = self.directory / "email_draft.txt"
        draft.write_text("To: careers@example.invalid\nSubject: Application\n\nReviewed body.\n", encoding="utf-8")
        review = self.request()
        self.assertEqual(review["email"]["subject"], "Application")
        self.confirm(review["request_id"])
        self.claim()
        self.assertEqual(self.check("gmail_draft", destination)["email"]["body"], "Reviewed body.\n")
        with self.assertRaisesRegex(SystemExit, "not approved"):
            self.check("fill_form", destination)
        draft.write_text("To: careers@example.invalid\nSubject: Application\n\nChanged body.\n", encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "changed"):
            self.check("gmail_draft", destination)
        self.assertEqual(self.status(), "AWAITING_APPROVAL")

    def test_generic_status_updates_and_import_cannot_forge_approval(self):
        for status in ("AWAITING_APPROVAL", "APPROVED", "CLAIMED", "ALREADY_APPLIED"):
            with self.subTest(status=status), self.assertRaises(SystemExit):
                queue.cmd_update(["job_1", status])
        listing = {
            **self.job,
            "url": "https://careers.example.invalid/jobs/456",
            "status": "APPROVED",
            "approval_review": {"request_id": "forged", "digest": "forged"},
            "approval": "forged",
        }
        with contextlib.redirect_stdout(io.StringIO()):
            queue.cmd_add(json.dumps(listing), force=True)
        imported = queue.load_queue()["jobs"][1]
        self.assertEqual(imported["status"], "NEW")
        self.assertNotIn("approval", imported)
        self.assertNotIn("approval_review", imported)

    def test_bare_batch_claim_and_legacy_staging_are_rejected_by_cli(self):
        for args in (["claim", "Codex"], ["claim", "Codex", "job_1", "--stage-sandbox", "unused"]):
            with self.subTest(args=args):
                result = subprocess.run(
                    [sys.executable, str(queue.BASE_DIR / "claim_job.py"), *args],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn("Usage: claim", result.stderr)

    def test_reset_revokes_approval(self):
        self.approve_and_claim()
        with contextlib.redirect_stdout(io.StringIO()):
            queue.cmd_reset()
        self.assertEqual(self.status(), "NEW")
        self.assertNotIn("approval", queue.load_queue()["jobs"][0])

    def test_applied_requires_valid_approval_and_proof_from_current_claim(self):
        proof = self.directory / "confirmation.png"
        proof.write_bytes(b"\x89PNG\r\n\x1a\nsynthetic prior confirmation")
        self.approve_and_claim()
        self.check("upload")
        with self.assertRaisesRegex(SystemExit, "reserved"):
            queue.cmd_update(["job_1", "Codex", "APPLIED"])
        self.check("fill_form")
        with contextlib.redirect_stdout(io.StringIO()):
            queue.cmd_check_approval("job_1", "fill_form", DESTINATION, handoff=True)
        with self.assertRaises(SystemExit):
            queue.cmd_check_approval("job_1", "fill_form", DESTINATION, handoff=True)
        with contextlib.redirect_stdout(io.StringIO()):
            data = queue.load_queue()
            queue.report_manual_submission(data, data['jobs'][0])
        with self.assertRaisesRegex(SystemExit, "new confirmation"):
            queue.cmd_update(["job_1", "Codex", "APPLIED"])
        (self.directory / "confirmation.jpg").write_bytes(b"\xff\xd8\xffsynthetic current confirmation")
        with contextlib.redirect_stdout(io.StringIO()):
            queue.cmd_update(["job_1", "Codex", "APPLIED"])
        self.assertEqual(self.status(), "APPLIED")
        self.assertEqual(queue.load_queue()["jobs"][0]["submission_evidence"]["file"], "confirmation.jpg")
        with self.assertRaises(SystemExit):
            self.check("fill_form")

    def test_email_submission_requires_matching_receipt_and_blocks_retry(self):
        destination = "mailto:careers@example.invalid"
        self.packet.update(destination=destination, actions=["gmail_draft"], screening_answers={})
        self.write_packet()
        (self.directory / "email_draft.txt").write_text(
            "To: careers@example.invalid\nSubject: Application\n\nReviewed body.\n", encoding="utf-8"
        )
        self.approve_and_claim()
        self.check("gmail_draft", destination)
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            queue.cmd_check_approval("job_1", "gmail_draft", destination, handoff=True)
        attempt = json.loads(stdout.getvalue())
        self.assertEqual(self.status(), "AWAITING_MANUAL_SUBMISSION")
        with contextlib.redirect_stdout(io.StringIO()):
            data = queue.load_queue()
            queue.report_manual_submission(data, data['jobs'][0])
        self.assertEqual(self.status(), "SUBMISSION_PENDING")
        with self.assertRaises(SystemExit):
            queue.cmd_check_approval("job_1", "gmail_draft", destination, handoff=True)
        with self.assertRaises(SystemExit):
            queue.cmd_update(["job_1", "TAILORED"])
        with self.assertRaisesRegex(SystemExit, "Gmail Sent"):
            queue.cmd_update(["job_1", "APPLIED"])
        receipt = {
            "attempt_id": attempt["attempt_id"], "message_id": "abc123", "label_ids": ["SENT"],
            "from": attempt["email"]["from"], "to": "wrong@example.invalid", "subject": attempt["email"]["subject"],
        }
        file = self.directory / "email_confirmation.json"
        file.write_text(json.dumps(receipt), encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "matching Gmail Sent"):
            queue.cmd_update(["job_1", "APPLIED"])
        receipt["to"] = "careers@example.invalid"
        file.write_text(json.dumps(receipt), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            queue.cmd_update(["job_1", "APPLIED"])
        self.assertEqual(queue.load_queue()["jobs"][0]["submission_evidence"]["message_id"], "abc123")

    def add_attachment(self):
        source = self.source / "education" / "synthetic.pdf"
        source.parent.mkdir(parents=True)
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.write(source)
        (self.source / "inventory.json").write_text(json.dumps({
            "education/synthetic.pdf": {
                "type": "Synthetic diploma",
                "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            },
        }), encoding="utf-8")
        self.packet["attachments"] = [{
            "path": "candidate_source/education/synthetic.pdf",
            "employer_request": "Portal field: Proof of degree",
        }]
        self.write_packet()
        return source

    def test_attachment_is_opt_in_and_reviewed_by_exact_path_and_hash(self):
        source = self.add_attachment()
        review = self.request()
        self.assertEqual(len(review["documents"]), 3)
        entry = review["documents"][-1]
        self.assertEqual(entry["path"], "candidate_source/education/synthetic.pdf")
        self.assertEqual(entry["employer_request"], "Portal field: Proof of degree")
        self.assertEqual(entry["sha256"], hashlib.sha256(source.read_bytes()).hexdigest())
        self.confirm(review["request_id"])
        self.claim()
        self.assertEqual(self.check()["documents"], review["documents"])
        self.assertFalse((self.upload / source.name).exists())
        source.write_bytes(b"replacement")
        with self.assertRaisesRegex(SystemExit, "differs from the verified original"):
            self.check()
        self.assertEqual(self.status(), "AWAITING_APPROVAL")

    def test_adding_an_attachment_invalidates_prior_approval(self):
        self.approve_and_claim()
        self.add_attachment()
        with self.assertRaisesRegex(SystemExit, "changed"):
            self.check()
        self.assertEqual(self.status(), "AWAITING_APPROVAL")

    def test_unrequested_unlisted_and_traversal_attachments_are_rejected(self):
        self.add_attachment()
        attachment = self.packet["attachments"][0]
        for path, reason, error in [
            ("candidate_source/education/synthetic.pdf", "", "actual request"),
            ("candidate_source/education/unlisted.pdf", "Requested", "verified inventory"),
            ("candidate_source/../secret.pdf", "Requested", "inside candidate_source"),
        ]:
            with self.subTest(path=path, reason=reason), self.assertRaisesRegex(SystemExit, error):
                attachment.update(path=path, employer_request=reason)
                self.write_packet()
                self.request()


if __name__ == "__main__":
    unittest.main(verbosity=2)
