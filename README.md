# Applier

Applier scouts and scores jobs, deduplicates vacancies, pairs private standard CVs with optional tailored one-page cover letters, and tracks local progress in the dashboard and Markdown board. Codex desktop uses its built-in browser for public listings and application review.

## First run on Windows

1. Clone the private Git repository or extract its ZIP to a writable Windows folder. GitHub downloads require access to the private repository.
2. With Ubuntu 24.04 under WSL 2 installed, double-click `Start-Applier.cmd`. The launcher installs the Python dependencies into `.venv` on the first run, creates blank local settings, starts the dashboard and opens Chrome when installed. The dashboard is at <http://127.0.0.1:8767/>.
3. Open **Candidate Settings** and enter your confirmed answers. Add a verified profile in `profile.md` and search filters under `filters` in `candidate_config.json`. Place your own CV PDFs in `cv/` as described below. Put any supporting documents in `candidate_source/`. Open the project in Codex desktop when you want to use its scouting and drafting workflows.

The dashboard opens with an empty application queue. The tracked `.example` files are blank starter templates. Git ignores the candidate settings created from them, the CV PDFs, supporting documents, application history, credentials, logs and browser profiles. Keep a separate local backup of your candidate files and queue. In a checkout on a Windows-mounted drive, `.venv` links to a dedicated Python environment in your WSL user directory so installation runs on the Linux filesystem.

If system packages are missing on Ubuntu 24.04, run the following in Ubuntu. Ubuntu supplies the Python virtual environment and LaTeX packages. TeX Live is needed when you generate a cover letter.

```bash
sudo apt update
sudo apt install python3 python3-venv texlive-latex-extra texlive-lang-german texlive-fonts-recommended
```

From Ubuntu at the project root, run `bash scripts/setup.sh` followed by `.venv/bin/python -m scripts.dashboard` for the same setup. Use WSL Python for queue operations because they use `fcntl`. If your distro has a different name, set `APPLIER_WSL_DISTRO` before running the Windows launcher. If another copy is running, choose a different loopback port by setting `APPLIER_PORT` before launching. In PowerShell, for example, set `$env:APPLIER_PORT = '8877'` and then run `.\Start-Applier.cmd`.

The guard suite uses fictional fixtures under `scripts/fixtures/` and temporary job directories. Run it with `.venv/bin/python -m unittest discover -s scripts -p 'test_*.py' -v`.

## Standard CVs and cover letters

Use `cv/lebenslauf.pdf` for German (`DE_B1`) and `cv/cv.pdf` for English (`EN`). Applier copies the selected original to the job upload directory and verifies its SHA-256. Correct the language in the dashboard and review the cover letter in that language before preparing the new packet. Keep the two source PDFs private.

The cover letter templates `cv/cover_letter_de.tex` and `cv/cover_letter.tex` use the configured candidate contact details and compile only the job-specific letter. The letter editor supports revisions, regeneration and a previous version. Use the [writing guidelines](.agents/skills/tailor/COVER_LETTER_GUIDELINES.md) for drafting.

## Codex workflows

Ask Codex to scout, tailor shortlisted jobs, prepare an application review for a specific job, or generate interview prep. The hunt workflow combines scouting, tailoring and local tracking. See [AGENTS.md](AGENTS.md) for approval limits, WSL commands and where to find the workflow files.

| Component | Purpose |
|---|---|
| `scripts/scout_jobspy.py` | JobSpy scouting for Indeed, LinkedIn and Glassdoor. Use the built-in browser for StepStone, XING, EnglishJobs and board fallbacks. |
| `scripts/fit_scorer.py` | Eligibility scoring, blacklist checks and English/German job description classification. |
| `claim_job.py` | Queue ingestion, vacancy deduplication, claiming, status updates and board rendering. |
| `scripts/build_docs.py` | Copies the static CV and uses pdflatex to compile a cover letter when selected, verifies the upload set, stores the PDFs in `applications/<job_id>/upload/` and marks the job `TAILORED`. |
| `scripts/verify_cv_facts.py` | Checks page counts and configured employer, language, date and document rules. |
| `scripts/generate_interview_prep.py` | Builds a local STAR briefing for a specified job. |

```bash
.venv/bin/python claim_job.py add listings.json --source manual
.venv/bin/python claim_job.py next-tailor --limit 5
.venv/bin/python scripts/build_docs.py --job-id job_1
.venv/bin/python claim_job.py render
.venv/bin/python claim_job.py status
```

Applier keeps authoritative tracking state in `queue.json`, rendered tracking in `BOARD.md`, and queue events in `logs/pipeline.jsonl`. During setup, use only a local browser fixture and synthetic candidate data.

## Local dashboard

Double-click `Start-Applier.cmd` from Windows. It starts the loopback server and opens Chrome if installed, or your default browser otherwise. Close the server console or press Ctrl+C when finished.

1. Select a prepared application and choose **Review Documents**. **Open Application Page** opens the employer portal for manual work.
2. Choose **Apply & Autofill**. The review shows the exact employer, destination and answers, plus which documents Chrome can attach. Click **Apply & Autofill** in the review to authorize that transfer. Chrome opens a visible tab. Check the dashboard for the answers or documents that still need your attention.
3. Use **Open Application Page** and the reviewed documents for unsupported portals. The optional **Review manual fallback** is available for a terminal-authorized Codex handoff. For email use **Open Gmail** and the local draft controls, or the approved Codex Gmail handoff when its integration can access the attachments.
4. Inspect the prepared form or draft. Edit or complete any remaining fields yourself. You click Submit or Send.
5. After submitting, click **Mark as Applied** on the dashboard and confirm the files you sent. This records a user-confirmed submission. Track an interview or rejection from the same view.

Approval binds the job, destination, exact answers and document hashes. The local review expires after five minutes and can be used once. The browser worker has two minutes to check the packet and prepare the form. A changed reviewed value or document requires a fresh review. The server binds to 127.0.0.1, restricts local files and checks Host, Origin and CSRF. A dashboard click records intent, but software controlling your browser or running as your Windows user could also operate it. Use the dashboard on a trusted machine. A pending attempt blocks another handoff for that vacancy until the outcome is resolved.

For a custom local packet use actions ["fill_form","upload"] for browser or ["gmail_draft"] for email. For email use one mailto: destination, empty screening_answers, and an email_draft.txt containing To and Subject lines, a blank line and the message. There is no automated final-submit or send action in the approval CLI.

### Candidate Settings and screening reviews

Open Candidate Settings to edit the shared answers and view unanswered questions grouped by equivalent labels. Check **Apply matching defaults to existing unsubmitted applications** and choose **Preview affected applications** to see each change before applying it with **Save Settings**. Terminal users can preview with `.venv/bin/python -m scripts.screening_settings` and apply the current defaults with `.venv/bin/python -m scripts.screening_settings --apply`.

Shared screening preferences and custom answers live in the ignored `scripts/screening_answers.json`. Candidate identity comes from `candidate_config.json`. The settings editor can also use its verified education as the initial answer for matching education fields. An empty value needs candidate input. Custom labels match the recorded wording and do not supply legal or consent answers.

For a future job, record the exact observed employer question labels in the local `screening_review.json`, with null values when unanswered. The dashboard proposes confirmed defaults automatically for the fields recorded there. For known form formats, add a `field_formats` entry for the exact label with `number`, `iso_date`, `german_date`, or `true_false` as appropriate. Confirm the form's actual fields before final review. Legacy fields marked as conditional stay out of the packet unless confirmed in `observed_fields`. Save an individual answer for the job only, or save an applicable answer as a reusable candidate default.

Existing nonempty job-specific and manually edited answers take precedence. Propagation updates stored defaults and unanswered fields with confirmed matches. A change to a reviewed answer revokes that job's approval. Submitted and confirmation-pending records are excluded, as are applications already handed to the candidate for manual submission. The settings editor makes local changes only.

Direct adapters resolve matching verified fields from current Candidate Settings and saved employer-specific overrides, even when they are absent from the job file. Missing fields remain for you in Chrome. The optional terminal review still uses the job's `field_requirements` entries.

### Playwright pilot in Windows

The pilot runs in a separate Chrome profile and accepts only its synthetic loopback fixture. Run these commands from Windows at the Applier root.

```powershell
npm.cmd --prefix browser ci --ignore-scripts
npm.cmd --prefix browser test
npm.cmd --prefix browser run demo
npm.cmd --prefix browser run demo -- authentication
```

The demo opens Chrome visibly after a typed synthetic confirmation. It can leave the completed fixture open or pause for manual sign-in, a CAPTCHA, an unexpected field, or a declaration. It does not import candidate files or use the real application queue. The isolated browser profile is stored in the ignored `.chrome_profile/` directory.

### Direct browser autofill

Optional direct autofill uses native Windows Node.js (20 or newer), installed Chrome and the Playwright dependency above. It opens an editable Chrome tab per job under `.chrome_profile/applier-direct`. The adapter verifies the exact destination and live controls. During automation it blocks form network writes. Portals that require an immediate upload may need manual attachment after handoff.

The bundled adapter profiles use fictional destinations. Live applications use the dashboard's manual route unless a verified exact destination is configured. To add a verified portal, copy the corresponding profile to the ignored `browser/personio.local.json` or `browser/portals.local.json`. Set the exact HTTPS destination and verify all selectors, labels, upload slots and declaration handling on a synthetic form before enabling the live profile. Restart the dashboard after any profile change.

The review shows which PDFs Applier plans to select. After automation, the dashboard reports which files remain selected in Chrome and which need attention. Portals can parse, reject or transfer a file during their own process. Check the visible attachment list before you submit.

Run `Start-Applier.cmd synthetic` to open the amber **Test environment** dashboard at `http://127.0.0.1:8768/`. It uses fake answers, a required unknown field, a consent checkbox, fake PDFs, and a separate queue and Chrome profile. Production remains at `http://127.0.0.1:8767/` and says **Production** in the header. `npm.cmd --prefix browser test` exercises the four additional adapters with independent loopback forms.

The dashboard prepares the local email and provides **Open Gmail** and copy buttons. Browser-based Gmail drafting would require a signed-in Chrome profile and verification of the account, draft autosave and attachment transfer before enabling it. For an authenticated integration, Gmail's documented `users.drafts.create` accepts a MIME message with attachments and creates an unsent draft. The approved Codex Gmail fallback can create an unsent draft when its connector can read the reviewed files. You send the message yourself.

### Candidate layouts

Use the optional cover-letter fields documented in the [tailor workflow](.agents/skills/tailor/SKILL.md). Set `include_cover_letter` to false for CV-only applications. Approvals still include the standard CV and any specifically requested, indexed attachments.
## Manual application workspace

**Job Opportunities** contains discovered vacancies and prepared applications. **Applied**, **Interviews**, **Rejected** and **Archived** show the rest of the queue. After you submit an application yourself, use **Mark as Applied**, select the files you actually sent and confirm. Applier records the time and keeps read-only copies of the selected documents, the original links and the saved job description. You can update the outcome, save personal notes and undo the last status change.

Use **Edit Documents** on a prepared application to change its CV, cover letter or local email draft. **Save Changes** stores editable text. **Regenerate PDF** compiles and verifies the updated documents before replacing the current PDFs. Submitted records are read-only for document editing. Saved revision instructions are for Codex to read later.

## About me

Hi, I'm **Orhan Ugur** ([@orhanGH](https://github.com/orhanGH)). This repository is part of my work in machine learning, physics, data processing, and software development.
