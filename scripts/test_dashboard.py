import http.client
import json
import threading
import time
import unittest
from unittest.mock import patch

from scripts import dashboard
from scripts import static_cv
from scripts.autofill_plan import PORTALS, document_assignment, make_plan
from scripts.direct_autofill import DirectAutofill, PROFILE, WindowsPassphrase
from scripts import test_application_approval as fixture
from scripts.screening import field_details


class PortalPlanTests(unittest.TestCase):
    def test_attachment_slots_match_portals_and_preserve_unassigned_files(self):
        documents = [{"category": role} for role in ("cv", "cover_letter", "supporting", "supporting")]
        expected = {
            "factorial": {0: "cv", 1: "cover_letter", 2: "supporting"},
            "reply": {0: "cv", 2: "other"},
            "msg": {0: "documents", 1: "documents", 2: "documents", 3: "documents"},
        }
        for name, assigned in expected.items():
            with self.subTest(portal=name):
                plan = make_plan(PORTALS[name]["destination"], {}, {}, {})
                self.assertEqual(document_assignment(documents, plan), assigned)
        with self.assertRaisesRegex(ValueError, "no enabled"):
            make_plan(PORTALS["deloitte"]["destination"], {}, {}, {})

    def test_confirmed_values_do_not_answer_consent_or_guess_dropdown_values(self):
        defaults = {"german": "B1", "travel": True, "earliest_start": "2027-03-01",
                    "annual_salary_eur": 50000, "professional_link": "https://example.invalid/me"}
        config = {"candidate": {"first_name": "Synthetic", "phone": "+49 151 23456789"}}
        draft = {"screening_answers": {"Datenschutzrichtlinie": "Ja", "Wohnort": "Teststadt"}}
        factorial = make_plan(PORTALS["factorial"]["destination"], draft, {"defaults": defaults}, config)
        self.assertEqual(factorial["answers"]["Deutschkenntnisse"], "B1")
        self.assertEqual(factorial["answers"]["Wohnort"], "Teststadt")
        self.assertEqual(factorial["answers"]["Verfügbar ab (TT.MM.JJJJ)"], "01.03.2027")
        self.assertNotIn("Datenschutzrichtlinie", factorial["answers"])
        self.assertNotIn("Link zum LinkedIn-Profil", factorial["answers"])
        msg = make_plan(PORTALS["msg"]["destination"], draft, {"defaults": defaults}, config)
        self.assertEqual(msg["answers"]["Gehaltsvorstellung"], "50.000 EUR brutto pro Jahr")
        self.assertNotIn("Deutschkenntnisse", msg["answers"])
        self.assertNotIn("Reisebereitschaft", msg["answers"])
        self.assertIn("Deutschkenntnisse", msg["remaining"])


class DashboardTests(unittest.TestCase):
    def setUp(self):
        exemplar = fixture.ApplicationApprovalTests()
        self.addCleanup(exemplar.doCleanups)
        exemplar.setUp()
        self.example = exemplar
        self.enterContext(patch.object(dashboard, "get_pdf_filenames",
                                       side_effect=lambda language: fixture.get_pdf_filenames(language, exemplar.cfg)))
        (exemplar.directory / "screening_review.json").write_text(json.dumps({
            "application_url": fixture.DESTINATION,
            "screening_answers": {"Available from": "March", "Salary": None},
            "field_requirements": {"Available from": "required", "Salary": "required"},
        }), encoding="utf-8")
        self.server = dashboard.DashboardServer(0)
        worker = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02})
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)
        self.host = f"127.0.0.1:{self.server.server_port}"

    def request(self, path, *, payload=None, headers=None):
        with_connection = http.client.HTTPConnection(self.host, timeout=3)
        try:
            method = "POST" if payload is not None else "GET"
            body = json.dumps(payload) if payload is not None else None
            with_connection.request(method, path, body=body, headers=headers or {})
            reply = with_connection.getresponse()
            self.response_headers = reply.headers
            return reply.status, reply.read()
        finally:
            with_connection.close()

    def post(self, payload):
        return self.post_to("/api/jobs/job_1", payload)

    def post_to(self, path, payload):
        return self.request(path, payload=payload, headers={
            "Origin": f"http://{self.host}", "X-Applier-CSRF": self.server.csrf,
            "Content-Type": "application/json",
        })

    def job(self):
        status, body = self.request("/api/jobs/job_1")
        self.assertEqual(status, 200)
        return json.loads(body)

    def request_payload(self):
        return {"action": "queue", "revision": self.job()["revision"], "reviewed": True,
                "answers": {"Available from": "March", "Salary": "50000"}, "omitted": []}

    def test_dashboard_and_pdf_allowlist(self):
        self.assertEqual(self.request("/")[0], 200)
        document = self.job()["documents"][0]["url"]
        status, body = self.request(document + "?view=review&download=1")
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b"%PDF"))
        self.assertTrue(self.response_headers["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(self.request(document + "?download=1&download=0")[0], 200)
        self.assertIsNone(self.response_headers["Content-Disposition"])
        self.assertEqual(self.request("/files/job_1/../../candidate_config.json")[0], 404)
        self.assertEqual(self.request("/files/job_1/screening-review")[0], 404)

    def test_open_chrome_uses_the_saved_destination(self):
        with patch.object(dashboard, "windows_tool", return_value="/test/chrome.exe"), \
                patch.object(dashboard.subprocess, "Popen") as launch:
            self.assertEqual(self.post({"action": "open_chrome", "target": "portal",
                                        "url": "https://example.invalid/unreviewed"})[0], 200)
            self.assertEqual(launch.call_args.args[0], ["/test/chrome.exe", "--new-tab", fixture.DESTINATION])
            self.assertEqual(self.post({"action": "open_chrome", "target": "https://example.invalid/"})[0], 409)
            self.assertEqual(launch.call_count, 1)

    def test_manual_submission_archives_exact_selected_bytes_and_can_be_undone(self):
        job = self.job()
        document = job["documents"][0]
        token = document["url"].rsplit("/", 1)[-1]
        _, original = self.request(document["url"])
        payload = {"action": "mark_applied", "tracking_revision": job["tracking_revision"],
                   "revision": job["revision"], "documents": [token]}
        self.assertEqual(self.post(payload)[0], 200)
        submitted = self.job()
        self.assertEqual(submitted["status"], "APPLIED")
        self.assertEqual(submitted["category"], "applied")
        self.assertEqual(submitted["submission_source"], "user_confirmed")
        self.assertTrue(submitted["applied_at"])
        self.assertEqual(len(submitted["documents"]), 1)
        (self.example.directory / "upload" / document["name"]).write_bytes(b"changed working copy")
        self.assertEqual(self.request(submitted["documents"][0]["url"])[1], original)
        self.assertEqual(self.post(payload)[0], 409)
        self.assertEqual(self.post({"action": "undo_tracking", "tracking_revision": submitted["tracking_revision"]})[0], 200)
        self.assertEqual(self.job()["category"], "ready")
        self.assertFalse(self.job()["submitted"])

    def test_discovered_vacancy_can_be_marked_applied_without_local_pdfs(self):
        state = dashboard.queue.load_queue()
        found = {**state["jobs"][0], "id": "job_2", "status": "NEW"}
        state["jobs"] = [found]
        dashboard.queue.save_queue(state)
        def discovery():
            return json.loads(self.request("/api/jobs/job_2")[1])
        job = discovery()
        self.assertTrue(job["can_mark_applied"])
        self.assertEqual(self.post_to("/api/jobs/job_2", {
            "action": "mark_applied", "tracking_revision": job["tracking_revision"],
            "revision": job["revision"], "documents": [],
        })[0], 200)
        submitted = discovery()
        self.assertEqual(submitted["category"], "applied")
        self.assertEqual(submitted["documents"], [])
        self.assertEqual(self.post_to("/api/jobs/job_2", {
            "action": "undo_tracking", "tracking_revision": submitted["tracking_revision"],
        })[0], 200)
        self.assertEqual(discovery()["status"], "NEW")

    def test_tracking_outcomes_notes_and_archive(self):
        job = self.job()
        for action, extra, category in (
            ("archive_job", {}, "archived"),
            ("undo_tracking", {}, "ready"),
            ("mark_applied", {"documents": [], "revision": job["revision"]}, "ready"),
        ):
            current = self.job()
            if action == "mark_applied":
                self.assertEqual(self.post({"action": action, "tracking_revision": current["tracking_revision"],
                                            **extra, "revision": "stale"})[0], 409)
            else:
                self.assertEqual(self.post({"action": action, "tracking_revision": current["tracking_revision"], **extra})[0], 200)
            self.assertEqual(self.job()["category"], category)
        current = self.job()
        for action, extra, category in (
            ("mark_applied", {"documents": [], "revision": current["revision"]}, "applied"),
            ("set_outcome", {"outcome": "Interview completed"}, "interviews"),
            ("set_outcome", {"outcome": "Rejected"}, "rejected"),
            ("save_personal_notes", {"notes": "Private test note"}, "rejected"),
            ("undo_tracking", {}, "interviews"),
        ):
            current = self.job()
            self.assertEqual(self.post({"action": action, "tracking_revision": current["tracking_revision"], **extra})[0], 200)
            self.assertEqual(self.job()["category"], category)
        self.assertEqual(self.job()["personal_notes"], "Private test note")

    def test_edit_restore_and_submitted_write_protection(self):
        root = self.example.directory
        initial = {"headline": "Intelligent Systems", "cl_body": ["Original wording."]}
        (root / "tailor_patch.json").write_text(json.dumps(initial), encoding="utf-8")
        current = self.job()
        self.assertTrue(current["static_cv"]["ready"])
        self.assertNotIn("headline", current["document_editor"])
        self.assertEqual(self.post({
            "action": "save_document_edits", "editor_revision": current["document_editor"]["revision"],
            "values": {"summary": "Revised wording."},
        })[0], 409)
        original_cv = (root / "upload" / self.example.names[0]).read_bytes()
        self.assertEqual(self.post({
            "action": "save_document_edits", "editor_revision": current["document_editor"]["revision"],
            "values": {"cl_body": "Revised wording."},
        })[0], 200)
        current = self.job()
        self.assertTrue(current["document_editor"]["pending"])
        self.assertEqual(self.post({
            "action": "restore_documents", "editor_revision": current["document_editor"]["revision"],
        })[0], 200)
        current = self.job()
        self.assertFalse(current["document_editor"]["pending"])
        self.assertEqual(current["document_editor"]["cl_body"], ["Original wording."])
        self.assertEqual((root / "upload" / self.example.names[0]).read_bytes(), original_cv)
        self.assertEqual(self.post({
            "action": "mark_applied", "tracking_revision": current["tracking_revision"],
            "revision": current["revision"], "documents": ["document-0"],
        })[0], 200)
        self.assertIsNone(self.job()["document_editor"])
        self.assertEqual(self.post({
            "action": "regenerate_documents", "editor_revision": current["document_editor"]["revision"],
        })[0], 409)

    def test_archived_advertisement_is_shown_as_text(self):
        archive = self.example.directory / "original_advertisement.html.txt"
        archive.write_text(
            "<html><body><nav>Navigation</nav><main><h1>Test job</h1>"
            "<p>Use &amp; maintain Python applications.</p><script>externalTransfer()</script>"
            "</main></body></html>", encoding="utf-8"
        )
        job = self.job()
        self.assertEqual(job["saved_ad_text"], "Test job\n\nUse & maintain Python applications.")
        self.assertEqual(self.request(job["saved_ad"])[1], archive.read_bytes())

    def test_cors_host_and_csrf_protect_dashboard(self):
        self.assertEqual(self.request("/api/jobs", headers={"Host": "external.invalid"})[0], 403)
        self.assertEqual(self.request("/api/jobs", headers={"Origin": "https://external.invalid"})[0], 403)
        self.assertEqual(self.request("/api/jobs/job_1", payload={"action": "report_sent"})[0], 403)
        self.assertEqual(self.request("/api/jobs/job_1", payload=self.request_payload(), headers={
            "Origin": "https://external.invalid", "X-Applier-CSRF": self.server.csrf,
            "Content-Type": "application/json",
        })[0], 403)
        self.assertEqual(self.example.status(), "TAILORED")
        self.assertEqual(self.post({"action": "approve"})[0], 409)

    def test_cross_site_top_level_navigation_only_gets_the_dashboard_shell(self):
        navigation = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate",
                      "Sec-Fetch-Dest": "document", "Referer": "https://external.invalid/"}
        status, body = self.request("/?source=launcher", headers=navigation)
        self.assertEqual(status, 200)
        self.assertIn(b"Applier | Applications", body)
        self.assertNotIn(self.server.csrf.encode(), body)
        self.assertEqual(self.request("/", headers={**navigation, "Host": "external.invalid"})[0], 403)
        self.assertEqual(self.request("/", headers={**navigation, "Sec-Fetch-Dest": "iframe"})[0], 403)
        self.assertEqual(self.request("/api/jobs?source=launcher", headers=navigation)[0], 403)
        self.assertEqual(self.request(self.job()["documents"][0]["url"], headers=navigation)[0], 403)

    def test_private_routes_check_referer_and_accept_local_browser_requests(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertEqual(self.request("/api/jobs", headers={"Referer": "https://external.invalid/"})[0], 403)
        self.assertEqual(self.request("/api/jobs", headers={"Referer": "http://127.0.0.1:8760/"})[0], 403)
        self.assertEqual(self.request("/api/jobs", headers={"Sec-Fetch-Site": "same-site"})[0], 403)
        self.assertEqual(self.request("/api/jobs?source=dashboard", headers={
            "Host": f"localhost:{self.server.server_port}",
            "Referer": f"http://localhost:{self.server.server_port}/?source=launcher",
            "Sec-Fetch-Site": "same-origin",
        })[0], 200)

    def test_queue_requires_review_and_terminal_confirmation(self):
        payload = self.request_payload()
        self.assertEqual(self.post({**payload, "reviewed": False})[0], 409)
        self.assertEqual(self.post({**payload, "answers": {"Available from": "March", "Salary": None}})[0], 409)
        status, body = self.post(payload)
        self.assertEqual(status, 200)
        self.assertIn("claim_job.py approve job_1", json.loads(body)["command"])
        self.assertEqual(self.example.status(), "AWAITING_APPROVAL")
        self.assertEqual(self.post(payload)[0], 409)
        self.assertEqual(self.post({"action": "report_sent"})[0], 409)
        with self.assertRaises(SystemExit):
            self.example.claim()

    def test_preview_identifies_required_fields_and_preserves_partial_reviews(self):
        stored = self.example.directory / "screening_review.json"
        draft = json.loads(stored.read_text())
        draft["screening_answers"].update({"Preferred contact time": None, "Maybe asked": "Local draft suggestion"})
        draft["field_requirements"]["Preferred contact time"] = "optional"
        stored.write_text(json.dumps(draft), encoding="utf-8")
        before = stored.read_bytes()
        job = self.job()
        payload = {"action": "preview", "revision": job["revision"], "answers": job["fields"], "omitted": []}
        status, body = self.post(payload)
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["fields"], ["Salary"])
        unsafe_omit = {**payload, "omitted": ["Salary"]}
        self.assertEqual(self.post(unsafe_omit)[0], 409)
        payload["answers"]["Salary"] = "50000"
        status, body = self.post(payload)
        self.assertEqual(status, 200)
        preview = json.loads(body)
        self.assertEqual(preview["screening_answers"], {"Available from": "March", "Salary": "50000"})
        self.assertEqual(preview["deferred"], ["Maybe asked"])
        self.assertEqual(preview["destination"], fixture.DESTINATION)
        self.assertEqual(stored.read_bytes(), before)
        self.assertEqual(self.example.status(), "TAILORED")
        self.assertEqual(self.post({**payload, "action": "queue", "reviewed": True})[0], 200)
        packet = json.loads(self.example.packet_path.read_text())
        self.assertEqual(packet["screening_answers"], preview["screening_answers"])

    def test_open_approval_launches_the_exact_pending_request_without_approving(self):
        with patch("scripts.dashboard.launch_approval") as launch:
            self.assertEqual(self.post({"action": "open_approval", "request_id": "f" * 16})[0], 409)
            launch.assert_not_called()
            self.assertEqual(self.post(self.request_payload())[0], 200)
            rid = self.job()["request_id"]
            status, body = self.post({"action": "open_approval", "request_id": rid})
            self.assertEqual(status, 200)
            self.assertIn("Approval window opened", json.loads(body)["message"])
            launch.assert_called_once_with(fixture.queue.BASE_DIR, "job_1", rid)
            self.assertEqual(self.example.status(), "AWAITING_APPROVAL")
            with self.assertRaises(SystemExit):
                self.example.claim()

    def setup_direct(self, verifier, worker):
        stored = self.example.directory / "screening_review.json"
        stored.write_text(json.dumps({
            "application_url": PROFILE["destination"],
            "screening_answers": {"Vorname": "Synthetic", "Potential question": None},
        }), encoding="utf-8")
        service = DirectAutofill(verifier=verifier, worker=worker)
        service.method = "applier_passphrase"
        service.probe()
        self.server.autofill = service
        job = self.job()
        return {"action": "approve_autofill", "reviewed": True, "revision": job["revision"],
                "answers": job["fields"], "requirements": {
                    label: info["requirement"] for label, info in job["field_info"].items()
                }, "omitted": []}

    def wait_for_direct(self):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            data = json.loads(self.request("/api/jobs/job_1/autofill")[1])
            if not data["running"]:
                return data
            time.sleep(0.02)
        self.fail("Synthetic direct workflow did not finish")

    def test_dashboard_autofill_uses_current_defaults_without_requiring_every_answer(self):
        from unittest.mock import Mock

        verifier, worker = Mock(), Mock()
        verifier.availability.return_value = ""
        worker.check.return_value = ""
        self.setup_direct(verifier, worker)
        service = self.server.autofill
        service.dashboard_authorization = True
        service.probe()
        fixture.queue.SCREENING_SOURCE.write_text(json.dumps({
            "schema_version": 2, "defaults": {"annual_salary_eur": 50000, "first_name": "Shared"},
        }), encoding="utf-8")
        draft = self.example.directory / "screening_review.json"
        original = draft.read_bytes()

        def finish(_destination, _progress, authorize):
            self.assertEqual(authorize("fill_form"), {
                "Vorname": "Synthetic", "Gehaltsvorstellung (brutto/Jahr)": "50.000 EUR brutto pro Jahr",
            })
            self.assertEqual(len(authorize("upload")), 2)
            return {"manual": True, "remaining": ["Unfamiliar consent"]}

        worker.run.side_effect = finish
        self.assertEqual(self.post({"action": "start_autofill", "transfer_review": "forged"})[0], 409)
        status, body = self.post({"action": "preview_autofill"})
        self.assertEqual(status, 200)
        first = json.loads(body)
        self.assertEqual(first["screening_answers"]["Vorname"], "Synthetic")
        self.assertIn("Nachname", first["remaining"])
        with (self.example.upload / self.example.names[0]).open("ab") as stream:
            stream.write(b"\n% revised synthetic CV")
        self.assertEqual(self.post({"action": "start_autofill", "transfer_review": first["transfer_review"]})[0], 409)
        worker.run.assert_not_called()
        (self.example.upload / self.example.names[0]).write_bytes(static_cv.source_bytes("EN"))
        _, body = self.post({"action": "preview_autofill"})
        token = json.loads(body)["transfer_review"]
        self.assertEqual(self.post({"action": "start_autofill", "transfer_review": token})[0], 202)
        self.assertIn("Unfamiliar consent", self.wait_for_direct()["remaining"])
        self.assertEqual(self.example.status(), "AWAITING_MANUAL_SUBMISSION")
        self.assertEqual(self.post({"action": "start_autofill", "transfer_review": token})[0], 409)
        self.assertEqual(draft.read_bytes(), original)
        verifier.confirm.assert_not_called()

    def test_direct_approval_checks_checkbox_and_native_verifier_before_worker(self):
        from unittest.mock import Mock

        verifier = Mock()
        verifier.availability.return_value = ""
        verifier.confirm.return_value = False
        worker = Mock()
        worker.check.return_value = ""
        payload = self.setup_direct(verifier, worker)
        self.assertEqual(self.request("/api/jobs/job_1", payload=payload)[0], 403)
        self.assertEqual(self.post({**payload, "reviewed": False, "native_verified": True})[0], 409)
        self.assertEqual(self.post({**payload, "native_verified": True})[0], 202)
        self.assertIn("did not verify", self.wait_for_direct()["error"])
        self.assertEqual(self.example.status(), "TAILORED")
        self.assertIsNone(self.job()["request_id"])
        verifier.confirm.assert_called_once()
        worker.run.assert_not_called()

    def test_direct_approval_rechecks_files_after_native_prompt(self):
        from unittest.mock import Mock

        verifier = Mock()
        verifier.availability.return_value = ""
        worker = Mock()
        worker.check.return_value = ""
        payload = self.setup_direct(verifier, worker)

        def changed(_prompt, _binding):
            with (self.example.upload / self.example.names[0]).open("ab") as stream:
                stream.write(b"\n% changed while confirming")
            return True

        verifier.confirm.side_effect = changed
        self.assertEqual(self.post(payload)[0], 202)
        self.assertIn("changed", self.wait_for_direct()["error"])
        self.assertEqual(self.example.status(), "TAILORED")
        self.assertIsNone(self.job()["request_id"])
        worker.run.assert_not_called()

    def test_direct_approval_hands_verified_fields_to_worker_and_never_marks_applied(self):
        from unittest.mock import Mock

        verifier = Mock()
        verifier.availability.return_value = ""
        verifier.confirm.return_value = True
        worker = Mock()
        worker.check.return_value = ""
        payload = self.setup_direct(verifier, worker)

        def browser(destination, progress, authorize):
            self.assertEqual(destination, PROFILE["destination"])
            progress("Opening application page")
            self.assertEqual(authorize("fill_form"), {"Vorname": "Synthetic"})
            documents = authorize("upload")
            self.assertEqual([document["category"] for document in documents], ["cv", "other"])
            return True

        worker.run.side_effect = browser
        self.assertEqual(self.post(payload)[0], 202)
        self.assertEqual(self.wait_for_direct()["phase"], "Manual input required")
        self.assertEqual(self.example.status(), "AWAITING_MANUAL_SUBMISSION")
        self.assertEqual(self.post({"action": "report_sent"})[0], 200)
        self.assertEqual(self.example.status(), "SUBMISSION_PENDING")

    def test_unavailable_native_device_fails_without_staging_a_request(self):
        from unittest.mock import Mock

        verifier = Mock()
        verifier.availability.return_value = "No native verifier available."
        worker = Mock()
        payload = self.setup_direct(verifier, worker)
        self.assertEqual(self.post(payload)[0], 409)
        self.assertEqual(self.example.status(), "TAILORED")
        verifier.confirm.assert_not_called()
        worker.run.assert_not_called()

    def test_native_passphrase_setup_route_accepts_no_browser_data(self):
        from unittest.mock import Mock

        service = Mock()
        service.setup_status.return_value = {"state": "setup_required", "notice": ""}
        self.server.autofill = service
        route = "/api/passphrase/setup"
        self.assertEqual(self.request(route, payload={})[0], 403)
        self.assertEqual(self.post_to(route, {"unexpected": True})[0], 400)
        service.setup.assert_not_called()
        self.assertEqual(self.post_to(route, {})[0], 202)
        service.setup.assert_called_once_with()
        self.assertEqual(self.example.status(), "TAILORED")

    def test_passphrase_receipt_replay_cannot_confirm_a_new_binding(self):
        verifier = WindowsPassphrase()
        with patch.object(verifier, "invoke", return_value=(0, "Verified:" + "a" * 64)) as pipe:
            self.assertTrue(verifier.confirm("Synthetic review", "a" * 64))
            self.assertFalse(verifier.confirm("Synthetic review", "b" * 64))
            self.assertEqual(pipe.call_args.args, ("Confirm",))

    def test_passphrase_setup_enables_personio_without_windows_hello(self):
        from unittest.mock import Mock

        worker = Mock()
        worker.check.return_value = ""
        with patch("scripts.direct_autofill.WindowsHello") as hello, patch("scripts.direct_autofill.WindowsPassphrase") as native:
            hello.return_value.availability.return_value = "Unavailable"
            native.return_value.state.side_effect = ["setup_required", "configured"]
            native.return_value.configure.return_value = True
            service = DirectAutofill(worker=worker)
            service.probe()
            self.assertIn("Set an Applier passphrase", service.capability(PROFILE["destination"]))
            service.setup()
            deadline = time.monotonic() + 4
            while service.setup_status()["state"] == "setting_up" and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(service.setup_status()["state"], "configured")
            self.assertEqual(service.method, "applier_passphrase")
            self.assertEqual(service.capability(PROFILE["destination"]), "")
            self.assertTrue(service.capability("https://test.example.invalid/apply"))
            self.assertTrue(service.capability(PROFILE["destination"], email=True))
            native.return_value.confirm.assert_not_called()
            worker.run.assert_not_called()

    def test_native_worker_grant_expires_before_disclosing_answers(self):
        from unittest.mock import Mock

        verifier = Mock()
        verifier.availability.return_value = ""
        verifier.confirm.return_value = True
        worker = Mock()
        worker.check.return_value = ""
        payload = self.setup_direct(verifier, worker)
        clock = Mock(return_value=1000)

        def browser(_destination, _progress, authorize):
            clock.return_value = 1200
            authorize("fill_form")
            self.fail("An expired grant must not disclose answers")

        worker.run.side_effect = browser
        with patch("scripts.direct_autofill.monotonic", clock):
            self.assertEqual(self.post(payload)[0], 202)
            self.assertIn("expired", self.wait_for_direct()["error"])
        self.assertEqual(self.example.status(), "TAILORED")

    def test_native_worker_cannot_replay_or_share_grant(self):
        from unittest.mock import Mock

        verifier = Mock()
        verifier.availability.return_value = ""
        verifier.confirm.return_value = True
        worker = Mock()
        worker.check.return_value = ""
        payload = self.setup_direct(verifier, worker)

        def browser(destination, _progress, authorize):
            with self.assertRaisesRegex(SystemExit, "original browser worker"):
                fixture.queue.check_application("job_1", "fill_form", destination)
            with self.assertRaisesRegex(SystemExit, "before attaching"):
                authorize("upload")
            self.assertEqual(authorize("fill_form"), {"Vorname": "Synthetic"})
            with self.assertRaisesRegex(SystemExit, "already been used"):
                authorize("fill_form")
            authorize("upload")
            with self.assertRaisesRegex(SystemExit, "already been used"):
                authorize("upload")
            return False

        worker.run.side_effect = browser
        self.assertEqual(self.post(payload)[0], 202)
        self.assertEqual(self.wait_for_direct()["phase"], "Ready for your submission")
        self.assertEqual(self.example.status(), "AWAITING_MANUAL_SUBMISSION")
        self.assertNotIn("native_autofill", fixture.queue.load_queue()["jobs"][0])

    def test_native_worker_denies_document_change_between_fill_and_upload(self):
        from unittest.mock import Mock

        verifier = Mock()
        verifier.availability.return_value = ""
        verifier.confirm.return_value = True
        worker = Mock()
        worker.check.return_value = ""
        payload = self.setup_direct(verifier, worker)

        def browser(_destination, _progress, authorize):
            authorize("fill_form")
            with (self.example.upload / self.example.names[0]).open("ab") as stream:
                stream.write(b"\n% file changed after form entry")
            authorize("upload")
            self.fail("Modified documents must not be sent to the browser worker")

        worker.run.side_effect = browser
        self.assertEqual(self.post(payload)[0], 202)
        self.assertIn("changed", self.wait_for_direct()["error"])
        self.assertEqual(self.example.status(), "AWAITING_APPROVAL")

    def test_changed_pdf_rejects_stale_dashboard_review(self):
        payload = self.request_payload()
        pdf = self.example.upload / self.example.names[0]
        with pdf.open("ab") as stream:
            stream.write(b"\n% changed")
        self.assertEqual(self.post(payload)[0], 409)
        self.assertEqual(self.example.status(), "TAILORED")

    def test_manual_report_does_not_count_as_submitted(self):
        self.assertEqual(self.post(self.request_payload())[0], 200)
        self.example.confirm(self.job()["request_id"])
        self.example.claim()
        self.example.check("fill_form")
        self.example.check("upload")
        fixture.queue.cmd_check_approval("job_1", "fill_form", fixture.DESTINATION, handoff=True)
        self.assertEqual(self.post({"action": "report_sent"})[0], 200)
        self.assertEqual(self.post({"action": "report_sent"})[0], 409)
        self.assertFalse(self.job()["submitted"])
        self.assertEqual(self.post({"action": "INTERVIEW"})[0], 409)

    def test_duplicate_vacancy_is_blocked(self):
        data = fixture.queue.load_queue()
        data["jobs"].append({**data["jobs"][0], "id": "job_2", "status": "APPLIED"})
        fixture.queue.save_queue(data)
        status, body = self.post(self.request_payload())
        self.assertEqual(status, 409)
        self.assertIn("same vacancy", json.loads(body)["error"])

    def test_bilingual_screening_labels_respect_meaning_and_format(self):
        labels = ["Projektbedingte Reisebereitschaft", "Are you willing to travel for work?",
                  "Verfügbar ab (TT.MM.JJJJ)", "Earliest start date", "Verfügbar bis (TT.MM.JJJJ)",
                  "Gross annual salary (EUR)", "Monthly salary expectation",
                  "Verfügbar ab (falls abgefragt)", "Privacy consent", "Talentpool"]
        draft = {"screening_answers": dict.fromkeys(labels), "field_formats": {labels[5]: "number"}}
        settings = {"defaults": {"travel": True, "earliest_start": "2027-03-01", "annual_salary_eur": 50000}}
        fields = field_details(draft, settings, {})
        self.assertEqual([fields[label]["value"] for label in labels],
                         ["Ja", "Yes", "01.03.2027", "2027-03-01", None, "50000", None, None, None, None])
        self.assertTrue(fields[labels[7]]["unverified"])
        self.assertEqual(set(draft["screening_answers"]), set(fields))
        awaiting_selection = {"screening_answers": {"Wunschstandort": "Köln oder Düsseldorf; Auswahl bestätigen"}}
        self.assertEqual(field_details(awaiting_selection, settings, {})["Wunschstandort"]["source"], "unresolved")

    def test_settings_preview_propagation_and_selective_approval_invalidation(self):
        fixture.queue.SCREENING_SOURCE.write_text(json.dumps({
            "schema_version": 2, "defaults": {"annual_salary_eur": 50000}
        }), encoding="utf-8")
        review = self.example.directory / "screening_review.json"
        draft = json.loads(review.read_text(encoding="utf-8"))
        salary_label = "Gross annual salary (EUR)"
        draft["screening_answers"].pop("Salary")
        draft["screening_answers"].update({salary_label: "50000", "Reisebereitschaft": None, "Deutschkenntnisse": "C1"})
        draft["field_sources"] = {salary_label: "candidate_default"}
        draft["field_formats"] = {salary_label: "number"}
        draft["field_requirements"] = {label: "required" for label in draft["screening_answers"]}
        review.write_text(json.dumps(draft), encoding="utf-8")
        payload = {"action": "queue", "revision": self.job()["revision"], "reviewed": True,
                   "answers": {**self.job()["fields"], "Reisebereitschaft": "Nein"}, "omitted": []}
        self.assertEqual(self.post(payload)[0], 200)
        self.example.confirm(self.job()["request_id"])
        self.assertEqual(self.example.status(), "APPROVED")
        snapshot_before = json.loads(review.read_text(encoding="utf-8"))
        data = fixture.queue.load_queue()
        submitted = {**data["jobs"][0], "id": "job_2", "status": "APPLIED"}
        data["jobs"].append(submitted)
        fixture.queue.save_queue(data)
        submitted_dir = fixture.queue.APPS_DIR / "job_2"
        submitted_dir.mkdir()
        submitted_review = submitted_dir / "screening_review.json"
        submitted_review.write_text(review.read_text(encoding="utf-8"), encoding="utf-8")

        def settings_payload(changes):
            settings = json.loads(self.request("/api/settings")[1])
            return {"revision": settings["revision"], "changes": changes, "propagate": True}

        unrelated = settings_payload({"weekly_hours": "32"})
        status, body = self.post_to("/api/settings", {**unrelated, "action": "preview"})
        self.assertEqual(json.loads(body)["applications"], [])
        self.assertEqual(self.post_to("/api/settings", {
            **unrelated, "action": "save", "preview_revision": json.loads(body)["preview_revision"]
        })[0], 200)
        self.assertEqual(self.example.status(), "APPROVED")
        self.assertIsNotNone(self.job()["request_id"])

        changes = settings_payload({"annual_salary_eur": 52000, "travel": True})
        self.assertEqual(self.post_to("/api/settings", {**changes, "action": "save"})[0], 409)
        status, body = self.post_to("/api/settings", {**changes, "action": "preview"})
        plan = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual([(job["id"], job["invalidate"]) for job in plan["applications"]], [("job_1", True)])
        self.assertEqual(plan["applications"][0]["fields"], [{"label": salary_label, "before": "50000", "after": "52000"}])
        self.assertEqual(self.post_to("/api/settings", {
            **changes, "action": "save", "preview_revision": plan["preview_revision"]
        })[0], 200)
        self.assertEqual(self.example.status(), "TAILORED")
        self.assertEqual(self.job()["fields"]["Reisebereitschaft"], "Nein")
        self.assertEqual(self.job()["fields"]["Deutschkenntnisse"], "C1")
        self.assertEqual(json.loads(submitted_review.read_text(encoding="utf-8")), snapshot_before)
        with self.assertRaisesRegex(SystemExit, "differ"):
            self.example.request()

    def test_settings_endpoint_and_unanswered_grouping(self):
        draft = self.example.directory / "screening_review.json"
        draft.write_text(json.dumps({"screening_answers": {
            "Kündigungsfrist": None, "Notice period": None, "Datenschutzeinwilligung": None,
            "Privacy consent": None, "Arbeitserlaubnis / Sponsoring, falls abgefragt": None,
        }}), encoding="utf-8")
        state = json.loads(self.request("/api/settings")[1])
        unresolved = state["unanswered"]
        self.assertEqual(len(next(group for group in unresolved if group["key"] == "notice_period")["applications"]), 2)
        self.assertEqual(len([group for group in unresolved if group["key"] is None]), 3)
        self.assertEqual(self.request("/api/settings", headers={"Origin": "https://external.invalid"})[0], 403)
        self.assertEqual(self.request("/api/settings", payload={"action": "save"})[0], 403)
        self.assertEqual(self.post_to("/api/settings", {"action": "preview", "revision": state["revision"],
            "custom": [{"label": "Privacy consent", "answer": "Yes"}]})[0], 409)

    def test_saved_local_and_reusable_field_sources(self):
        review = self.example.directory / "screening_review.json"
        review.write_text(json.dumps({"screening_answers": {"Reisebereitschaft": None}}), encoding="utf-8")
        job = self.job()
        payload = {"revision": job["revision"], "label": "Reisebereitschaft",
                   "answers": {"Reisebereitschaft": "Ja"}, "omitted": []}
        self.assertEqual(self.post({**payload, "action": "answer_job"})[0], 200)
        self.assertEqual(self.job()["field_info"]["Reisebereitschaft"]["source"], "employer_specific")
        self.assertEqual(self.post({**payload, "revision": self.job()["revision"], "action": "reuse_default"})[0], 200)
        self.assertTrue(json.loads(fixture.queue.SCREENING_SOURCE.read_text())["defaults"]["travel"])
        self.assertEqual(self.job()["field_info"]["Reisebereitschaft"]["source"], "candidate_default")


if __name__ == "__main__":
    unittest.main()
