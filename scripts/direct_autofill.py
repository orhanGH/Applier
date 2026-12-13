"""Job-specific Windows verification and a private Playwright worker."""

import base64
import hashlib
import json
import logging
import os
import secrets
import shutil
import subprocess
import threading
from pathlib import Path
from queue import Empty, Queue
from time import monotonic, time

import claim_job as queue
from scripts.autofill_plan import PERSONIO as PROFILE, adapter_for, document_assignment, document_category


ROOT = Path(__file__).resolve().parent.parent
RUNNER = "Playwright"
MAX_BYTES = 20_000_000
CONFIRMATION_SECONDS = 120
AUTHORIZATION_SECONDS = 120
PHASES = {"Opening application page", "Verifying form", "Filling personal information", "Attaching documents"}
LOGGER = logging.getLogger("applier.autofill")


def personio_fields(destination):
    return PROFILE["fields"] if destination == PROFILE["destination"] else {}


def windows_path(path):
    return subprocess.check_output(["wslpath", "-w", str(path)], text=True, timeout=5).strip()


def windows_tool(tool, fallback):
    path = Path(shutil.which(tool) or fallback)
    if not os.environ.get("WSL_DISTRO_NAME") or not path.is_file():
        raise ValueError(f"{tool} is unavailable to the dashboard.")
    return path


class WindowsHello:
    def command(self):
        executable = windows_tool(
            "powershell.exe", "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
        )
        return [str(executable), "-NoProfile", "-NoLogo", "-STA", "-WindowStyle", "Hidden",
                "-File", windows_path(ROOT / "browser/confirm.ps1")]

    def availability(self):
        result = subprocess.run(self.command() + ["-Probe"], capture_output=True, timeout=15, check=False)
        if result.returncode:
            return "Windows Hello could not be checked."
        state = result.stdout.decode("utf-8", errors="replace").strip()
        return {
            "Available": "",
            "Unavailable:1": "Windows Hello has no available verification device in this session.",
            "Unavailable:2": "Windows Hello is not configured for this Windows user.",
            "Unavailable:3": "Windows policy disables this verification method.",
            "Unavailable:4": "Windows Hello is busy.",
        }.get(state, "Windows Hello is unavailable.")

    def confirm(self, prompt, binding):
        encoded = base64.b64encode(prompt.encode("utf-8")).decode("ascii")
        result = subprocess.run(self.command() + ["-Binding", binding, "-Prompt64", encoded],
                                capture_output=True, timeout=100, check=False)
        return result.returncode == 0 and result.stdout.decode("utf-8", errors="replace").strip() == f"Verified:{binding}"


class WindowsPassphrase:
    def __init__(self, *, synthetic=False):
        self.synthetic = synthetic
        self.health = "Checking the Windows helper."

    def invoke(self, mode, *, payload=b"", timeout=15, progress=None):
        executable = windows_tool(
            "powershell.exe", "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
        )
        command = [str(executable), "-NoProfile", "-NoLogo", "-STA", "-WindowStyle", "Hidden",
                   "-File", windows_path(ROOT / "browser/passphrase.ps1"), "-Mode", mode]
        if self.synthetic:
            command.append("-Synthetic")
        try:
            with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL) as process:
                # The helper only returns fixed status codes and a successful binding on this pipe.
                timer = threading.Timer(timeout, process.kill)
                timer.start()
                try:
                    process.stdin.write(payload)
                    process.stdin.close()
                    result = ""
                    for line in process.stdout:
                        value = line.decode("utf-8", errors="replace").strip()
                        if value.startswith("Event:"):
                            event = value.removeprefix("Event:")
                            if progress is not None and event in {"Foreground", "Visible", "Incorrect"}:
                                progress(event)
                        elif value:
                            result = value
                    code = process.wait()
                finally:
                    timer.cancel()
        except (BrokenPipeError, OSError):
            raise ValueError("The dashboard could not communicate with the Windows helper.") from None
        if code < 0:
            raise ValueError("The Windows helper timed out. Look for an Applier window on the taskbar.")
        if code == 2 or not result or result in {"Unavailable", "NoInteractiveDesktop"}:
            messages = {
                "NoInteractiveDesktop": "The Windows helper has no interactive desktop. Start Applier from your signed-in Windows session.",
                "InvalidRequest": "The Windows helper could not read the approval request from WSL.",
                "Unavailable:UnauthorizedAccessException": "The Windows helper could not access the local approval store.",
                "Unavailable:IOException": "The Windows approval store is busy or could not be read.",
            }
            raise ValueError(messages.get(result, f"The Windows passphrase helper stopped unexpectedly (exit {code})."))
        return code, result

    def state(self):
        try:
            result = {(0, "Configured"): "configured", (0, "SetupRequired"): "setup_required"}[self.invoke("Probe")]
        except (ValueError, KeyError) as exc:
            self.health = str(exc) if isinstance(exc, ValueError) else "The Windows helper did not return a setup status."
            return "unavailable"
        self.health = "Available in the interactive Windows session."
        return result

    def configure(self, progress=None):
        result = self.invoke("Setup", timeout=285, progress=progress)
        if result == (0, "Configured"):
            return True
        if result == (1, "Expired"):
            raise ValueError("The native setup window expired. Click Set Applier passphrase to start again.")
        return False

    def confirm(self, prompt, binding, progress=None):
        # This private pipe carries the review and challenge. The typed passphrase stays in the dialog.
        payload = binding.encode("ascii") + b"\n" + base64.b64encode(prompt.encode("utf-8")) + b"\n"
        result = self.invoke("Confirm", payload=payload, timeout=CONFIRMATION_SECONDS, progress=progress)
        if result == (1, "RateLimited"):
            raise ValueError("Too many incorrect passphrases. Try again after the five-minute cooldown.")
        if result == (1, "Expired"):
            raise ValueError("The native confirmation expired. Request a fresh review.")
        if result == (1, "Cancelled"):
            raise ValueError("Native confirmation was cancelled. No autofill was authorized.")
        return result == (0, f"Verified:{binding}")


class BrowserWorker:
    def __init__(self, *, fixture=None, profile=None):
        self.process = None
        self.fixture = fixture
        self.profile = profile or ROOT / ".chrome_profile/applier-direct"
        self.session = "Chrome has not been opened."
        self.events = None

    def executable(self):
        return windows_tool("node.exe", "/mnt/c/Program Files/nodejs/node.exe")

    def check(self):
        self.executable()
        if not (ROOT / "browser/node_modules/playwright/package.json").is_file():
            return "The Windows Playwright dependency is unavailable."
        return ""

    def start(self):
        if self.process is None or self.process.poll() is not None:
            command = [str(self.executable()), windows_path(ROOT / "browser/worker.cjs"), windows_path(self.profile)]
            if self.fixture:
                command.append(self.fixture)
            self.process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                encoding="utf-8", bufsize=1,
            )
            self.events = Queue()
            threading.Thread(target=self.read_events, args=(self.process, self.events), daemon=True).start()
        return self.process

    def read_events(self, process, events):
        try:
            for line in process.stdout:
                event = json.loads(line)
                if event.get("browser") in {"Opening Chrome", "Chrome is open", "Chrome is closed"}:
                    self.session = event["browser"]
                else:
                    events.put(event)
        except (ValueError, OSError, AttributeError):
            pass
        finally:
            self.session = "Chrome worker is stopped."
            events.put(None)

    def run(self, destination, progress, authorize):
        progress("Opening application page")
        process = self.start()

        def send(value):
            process.stdin.write(json.dumps(value, ensure_ascii=True) + "\n")
            process.stdin.flush()

        send({"start": True, "destination": destination})
        deadline = monotonic() + AUTHORIZATION_SECONDS
        while True:
            try:
                event = self.events.get(timeout=max(0, deadline - monotonic()))
            except Empty:
                self.close()
                raise ValueError("The Chrome worker timed out. Inspect the browser before retrying.") from None
            if event is None:
                break
            if event.get("phase") in PHASES:
                progress(event["phase"])
            elif event.get("authorize") in {"fill_form", "upload"}:
                action = event["authorize"]
                try:
                    value = authorize(action)
                except (ValueError, OSError, KeyError, SystemExit) as exc:
                    send({"action": action, "allowed": False})
                    # Read the worker's terminal event before leaving a reusable process.
                    try:
                        self.events.get(timeout=5)
                    except Empty:
                        self.close()
                    raise ValueError(str(exc)) from None
                else:
                    send({"action": action, "allowed": True, "value": value})
            elif "error" in event:
                raise ValueError(event["error"])
            elif event.get("ready") is True:
                return event
        raise ValueError("The browser worker stopped. Inspect the browser before retrying.")

    def close(self):
        if self.process and self.process.poll() is None:
            self.process.stdin.close()


def upload_documents(snapshot):
    result = []
    root = queue.APPS_DIR.parent.resolve()
    total = 0
    plan = snapshot.get("autofill_plan")
    assigned = document_assignment(snapshot["documents"], plan) if plan else {}
    for index, document in enumerate(snapshot["documents"]):
        category = assigned.get(index) if plan else ("cv" if index == 0 else "other")
        if category is None:
            continue
        source = (root / document["path"]).resolve()
        if not source.is_relative_to(root) or source.suffix.lower() != ".pdf":
            raise ValueError("This adapter accepts only the reviewed local PDFs.")
        with source.open("rb") as stream:
            content = stream.read(MAX_BYTES - total + 1)
        total += len(content)
        if total > MAX_BYTES or hashlib.sha256(content).hexdigest() != document["sha256"]:
            raise ValueError("A reviewed document changed or the selected files exceed the browser worker's 20 MB limit.")
        result.append({"category": category, "name": source.name,
                       "sha256": document["sha256"], "data": base64.b64encode(content).decode("ascii")})
    return result


class DirectAutofill:
    def __init__(self, verifier=None, worker=None, *, fixture=None, dashboard_authorization=False):
        self.fixture = fixture
        self.dashboard_authorization = dashboard_authorization
        self.passphrase = WindowsPassphrase(synthetic=bool(fixture)) if verifier is None else None
        self.verifier = verifier or WindowsHello()
        self.method = "windows_hello"
        self.worker = worker or BrowserWorker()
        self.unavailable = "Checking native approval and Playwright."
        self.setup_state = "checking" if self.passphrase else "unavailable"
        self.setup_notice = ""
        self.setup_error = False
        self.playwright = "Checking Windows Node and Playwright."
        self.last = {}
        self.active = None
        self.states = {}
        self.guard = threading.Lock()

    def probe(self):
        verifier, method = self.verifier, self.method
        setup_state = "unavailable"
        try:
            issue = None
            if self.dashboard_authorization:
                method = "dashboard_review"
                issue = ""
                setup_state = "optional"
            elif self.passphrase:
                setup_state = self.passphrase.state()
                if setup_state == "configured":
                    verifier = self.passphrase
                    method = "applier_passphrase"
                    issue = ""
                else:
                    if self.fixture:
                        issue = "" if setup_state == "setup_required" else self.passphrase.health
                    else:
                        verifier = WindowsHello()
                        method = "windows_hello"
            if issue is None:
                issue = verifier.availability()
            if setup_state == "setup_required" and (self.fixture or issue):
                issue = "Set an Applier passphrase to enable direct autofill."
        except (ValueError, OSError, subprocess.SubprocessError):
            issue = "Native approval could not be checked."
        try:
            browser_issue = self.worker.check()
        except (ValueError, OSError, subprocess.SubprocessError):
            browser_issue = "Windows Node could not be found or checked."
        with self.guard:
            self.verifier, self.method = verifier, method
            self.setup_state = setup_state
            self.playwright = browser_issue or "Windows Node and Playwright are available."
            self.unavailable = issue or browser_issue

    def setup_status(self):
        with self.guard:
            return {"state": self.setup_state, "notice": self.setup_notice, "error": self.setup_error}

    def diagnostics(self):
        with self.guard:
            return {"passphrase": self.setup_state,
                    "native_helper": ("Dashboard confirmation" if self.dashboard_authorization else
                                      self.passphrase.health if self.passphrase else "Windows Hello"),
                    "playwright": self.playwright, "browser_session": getattr(self.worker, "session", "Unknown"),
                    "adapter": "Synthetic Personio" if self.fixture else "Personio · Deloitte · Factorial · Reply · msg",
                    "adapter_status": self.unavailable or "Available",
                    "last": self.last, "setup_notice": self.setup_notice}

    def record(self, operation, *, error=None):
        self.last = {"operation": operation, "error": error, "timestamp": time()}
        LOGGER.info("%s%s", operation, " (failed)" if error else "")

    def setup(self):
        with self.guard:
            if self.setup_state != "setup_required" or not self.passphrase:
                raise ValueError("Applier passphrase setup is not available.")
            if self.active is not None:
                raise ValueError("Finish the current native approval before setting up a passphrase.")
            self.setup_state = "setting_up"
            self.setup_notice = "Opening the native Windows setup window…"
            self.setup_error = False
            self.record("Opening native passphrase setup")
        threading.Thread(target=self.complete_setup, daemon=True).start()

    def complete_setup(self):
        def shown(event):
            with self.guard:
                self.setup_notice = ("Windows setup dialog is in the foreground." if event == "Foreground" else
                                     "Windows setup dialog is visible. Select Applier on the taskbar if needed.")
                self.record("Native setup dialog " + event.lower())

        try:
            saved = self.passphrase.configure(shown)
            notice = "Applier passphrase saved." if saved else "Native passphrase setup was cancelled."
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            saved = False
            notice = str(exc) if isinstance(exc, ValueError) else "Applier could not open the Windows setup window."
        with self.guard:
            self.setup_notice = notice
            self.setup_error = not saved
            self.record("Native setup completed" if saved else "Native setup stopped", error=None if saved else notice)
        self.probe()

    def fields(self, destination):
        if self.dashboard_authorization:
            _, profile = adapter_for(destination, self.fixture)
            return profile["fields"] if profile else {}
        if self.fixture:
            return PROFILE["fields"] if destination == self.fixture else {}
        return personio_fields(destination)

    def capability(self, destination, email=False):
        if email:
            return "Automatic Gmail drafts are unavailable. Use the existing approved draft handoff."
        if not self.fields(destination):
            return "Automatic filling is unavailable for this portal. Open the application page to proceed manually."
        return self.unavailable

    def status(self, job_id):
        with self.guard:
            return self.states.get(job_id, {})

    def reserve(self, job_id, *, dashboard=False):
        with self.guard:
            if self.active is not None or self.setup_state == "setting_up":
                raise ValueError("Another application is using the approval or browser window.")
            self.active = job_id
            phase = "Starting reviewed autofill" if dashboard else "Opening native confirmation"
            self.states[job_id] = {"phase": phase, "running": True}
            self.record(phase)

    def update(self, job_id, phase, *, running=True, error=None, remaining=None, attached=None):
        with self.guard:
            self.states[job_id] = {"phase": phase, "running": running, "error": error,
                                   "remaining": remaining, "attached": attached}
            self.record(phase, error=error)
            if not running and self.active == job_id:
                self.active = None

    def start(self, job_id, request_id, *, dashboard_digest=None):
        threading.Thread(target=self.run, args=(job_id, request_id, dashboard_digest), daemon=True).start()

    def pending(self, data, job_id, request_id):
        job = queue._find_job(data, job_id)
        review = job.get("approval_review") or {}
        if job["status"] != "AWAITING_APPROVAL" or review.get("request_id") != request_id:
            raise ValueError("This request is no longer waiting for approval.")
        snapshot, digest = queue.application_snapshot(job, queue.APPS_DIR, queue.SCREENING_SOURCE)
        fields = self.fields(snapshot["destination"])
        if not fields or set(snapshot["screening_answers"]) - fields.keys() or review.get("digest") != digest:
            raise ValueError("The reviewed Personio packet changed.")
        if not snapshot["screening_answers"] and "autofill_plan" not in snapshot:
            raise ValueError("Review at least one verified Personio answer before starting autofill.")
        if set(snapshot["actions"]) != {"fill_form", "upload"}:
            raise ValueError("The review does not authorize the required browser actions.")
        return job, snapshot, digest

    def run(self, job_id, request_id, dashboard_digest=None):
        attempted_data = False
        native_token = secrets.token_hex(32)
        method, verifier = self.method, self.verifier
        try:
            lock = queue.get_lock()
            try:
                _, snapshot, digest = self.pending(queue.load_queue(), job_id, request_id)
            finally:
                queue.release_lock(lock)
            binding = hashlib.sha256(f"{job_id}:{request_id}:{digest}:{secrets.token_hex(32)}".encode()).hexdigest()
            header = (f"Authorize autofill and the reviewed attachments. You will submit the form yourself.\n\n"
                      f"{snapshot['company']} — {snapshot['position']}\n{snapshot['destination']}")
            if method == "applier_passphrase":
                answers = "\n".join(f"{key}: {value}" for key, value in snapshot["screening_answers"].items())
                files = "\n".join(f"{Path(doc['path']).name}\nSHA-256 {doc['sha256']}" for doc in snapshot["documents"])
                prompt = f"{header}\n\nReviewed answers\n{answers}\n\nReviewed attachments\n{files}"
            else:
                prompt = (f"{header[:420]}\n{len(snapshot['screening_answers'])} answers · "
                          f"{len(snapshot['documents'])} files · review {digest[:10]}")
            deadline = monotonic() + CONFIRMATION_SECONDS
            if dashboard_digest is not None:
                confirmed = (self.dashboard_authorization and "autofill_plan" in snapshot
                             and secrets.compare_digest(digest, dashboard_digest))
                method = "dashboard_review"
            elif isinstance(verifier, WindowsPassphrase):
                def native_event(event):
                    if event == "Incorrect":
                        self.update(job_id, "Waiting for native approval", error="Incorrect passphrase. Try again in the Windows dialog.")
                    else:
                        self.update(job_id, "Native confirmation " + ("in foreground" if event == "Foreground" else
                                                                      "visible on the Windows taskbar"))

                confirmed = verifier.confirm(prompt, binding, native_event)
            else:
                confirmed = verifier.confirm(prompt, binding)
            if not confirmed:
                raise ValueError("Native confirmation did not verify this review. The application was not authorized.")
            lock = queue.get_lock()
            try:
                if monotonic() >= deadline:
                    raise ValueError("The native confirmation expired. Request a fresh review.")
                data = queue.load_queue()
                job, _, current = self.pending(data, job_id, request_id)
                if current != digest:
                    raise ValueError("The review changed while the native confirmation was open.")
                queue.ensure_unique_submission(data, job)
                job["approval"] = request_id
                job["native_autofill"] = {
                    "token_hash": hashlib.sha256(native_token.encode("ascii")).hexdigest(),
                    "expires_at": time() + AUTHORIZATION_SECONDS,
                }
                deadline = monotonic() + AUTHORIZATION_SECONDS
                queue._approval_transition(data, job, "APPROVED", f"approval_{method}")
                queue.claim_approved_locked(data, job, RUNNER)
            finally:
                queue.release_lock(lock)
            destination = snapshot["destination"]

            def authorize(action, handoff=False):
                nonlocal attempted_data
                if monotonic() >= deadline:
                    raise ValueError("Native approval expired. Request a fresh review.")
                current = queue.check_application(job_id, action, destination, runner=RUNNER, request_id=request_id,
                                                  native_token=native_token, handoff=handoff)
                if handoff:
                    return current
                if action == "upload":
                    documents = upload_documents(current)
                    if monotonic() >= deadline:
                        raise ValueError("Native approval expired. Request a fresh review.")
                    return documents
                attempted_data = True
                return current["screening_answers"]

            result = self.worker.run(destination, lambda phase: self.update(job_id, phase), authorize)
            authorize("fill_form", handoff=True)
            plan = snapshot.get("autofill_plan")
            remaining = list(plan["remaining"]) if plan else []
            if plan:
                assigned = document_assignment(snapshot["documents"], plan)
                for index, doc in enumerate(snapshot["documents"]):
                    if index in assigned:
                        continue
                    category = document_category(index, doc)
                    reason = "Upload slot at capacity: " if category in plan["slots"] else "No matching upload slot: "
                    remaining.append(reason + Path(doc["path"]).name)
            attached = None
            if isinstance(result, dict):
                remaining.extend(result.get("remaining") or [])
                attached = result.get("attached")
                manual = bool(remaining) or result.get("manual") is True
            else:
                manual = bool(result) or bool(remaining)
            self.update(job_id, "Manual input required" if manual else "Ready for your submission", running=False,
                        remaining=list(dict.fromkeys(remaining)), attached=attached)
        except (ValueError, OSError, KeyError, subprocess.SubprocessError, SystemExit) as exc:
            detail = str(exc)
            if attempted_data:
                detail += " The tab may be partly filled. Inspect it before retrying."
            lock = queue.get_lock()
            try:
                data = queue.load_queue()
                stopped = next((candidate for candidate in data["jobs"] if candidate["id"] == job_id), None)
                if (stopped and stopped.get("status") == "AWAITING_APPROVAL"
                        and (stopped.get("approval_review") or {}).get("request_id") == request_id):
                    queue._clear_approval(stopped)
                    queue._approval_transition(data, stopped, "TAILORED", "native_confirmation_stopped")
                elif (stopped and stopped.get("status") == "CLAIMED" and stopped.get("claimed_by") == RUNNER
                      and stopped.get("approval") == request_id):
                    if attempted_data:
                        stopped["native_autofill"]["expires_at"] = 0
                        queue.save_queue(data)
                    else:
                        queue._clear_approval(stopped)
                        queue._approval_transition(data, stopped, "TAILORED", "autofill_stopped_before_data")
            finally:
                queue.release_lock(lock)
            self.update(job_id, "Manual input required", running=False, error=detail)
