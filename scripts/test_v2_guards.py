#!/usr/bin/env python3
"""
scripts/test_v2_guards.py — Unit & Dry-Run Verification Suite for applier

Verifies:
1. Fuzzy company deduplication (legal suffixes, acronyms, non-collisions).
2. fit_scorer.py hard-rejects fluent/C1+ German (when reject_fluent_german is enabled in candidate_config.json).
3. detect_jd_language classifies an English JD titled 'Werkstudent Finance (m/f/d)' as 'EN'.
4. verify_cv_facts.py catches a hallucinated employer, forbidden graduation year, German overclaim, and forbidden document claim.
5. Dry-run compilation of 1 mock EN job and 1 mock DE_B1 job via scripts/build_docs.py:
   - Exit code 0 for both
   - Strictly 1 page for CV & Cover Letter
   - upload/ contains ONLY the 2 exact stealth filenames derived from candidate_config.json
   - Cleans up mock jobs cleanly afterward so queue.json and BOARD.md stay untouched.
6. Git ignore rules cover private applicant data and runtime files.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from pypdf import PdfWriter

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from claim_job import companies_match, normalize_company, select_scout_jobs
from scripts.config_loader import get_pdf_filenames, load_candidate_config as read_config
from scripts.static_cv import SOURCES
from scripts.fit_scorer import detect_jd_language, score_job
from scripts.verify_cv_facts import get_pdf_page_count, load_allowed_employers, verify_tex_content

FIXTURE_DIR = BASE_DIR / "scripts" / "fixtures" / "sample_candidate"


def load_candidate_config():
    return read_config(FIXTURE_DIR / "candidate_config.json")


class TestPipelineGuards(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("scripts.fit_scorer.load_candidate_config", load_candidate_config))
        self.enterContext(patch("scripts.verify_cv_facts.load_candidate_config", load_candidate_config))
        self.enterContext(patch("scripts.verify_cv_facts.load_allowed_employers",
                                lambda: load_allowed_employers(FIXTURE_DIR / "profile.md")))

    def test_fuzzy_company_dedup(self):
        self.assertTrue(companies_match("Deutsche Welthungerhilfe e. V.", "Welthungerhilfe (WHH)"))
        self.assertTrue(companies_match("Deloitte GmbH", "Deloitte"))
        self.assertTrue(companies_match("METRO AG", "Metro Deutschland GmbH"))
        self.assertFalse(companies_match("Deutsche Bank", "Deutsche Post"))
        self.assertFalse(companies_match("Uniper SE", "Allianz SE"))
        self.assertEqual(normalize_company("Deloitte GmbH"), "deloitte")

    def test_radius_remote_priority_and_employer_pause(self):
        cfg = {"filters": {"search_radius_km": 200, "prefer_remote": True, "target_cities": {"bonn": 1.0},
                           "secondary_scout_locations": ["Berlin, Germany", "Hamburg, Germany"],
                           "paused_scout_employers": ["Previous Employer"],
                           "domain_keywords": {"high": ["software engineer"]}}}
        job = {"title": "Junior Software Engineer", "company": "New Employer", "country": "Germany"}
        with patch("scripts.fit_scorer.load_candidate_config", return_value=cfg):
            nearby = score_job({**job, "location": "Regional office", "distance_from_search_center_km": 199})
            remote = score_job({**job, "location": "Leipzig, Remote (Deutschland)"})
            berlin = score_job({**job, "location": "Berlin", "workplace": "Hybrid"})
            berlin_unknown = score_job({**job, "location": "Berlin", "workplace": "Keine bestätigte Remote-Zusage"})
            self.assertTrue(nearby["passed"])
            self.assertGreater(remote["score"], nearby["score"])
            self.assertTrue(berlin["passed"])
            self.assertEqual(berlin_unknown["score"], berlin["score"])
            for other in (
                {**job, "location": "Regional office", "distance_from_search_center_km": 201},
                {**job, "location": "Leipzig", "description": "Unser Hauptsitz ist in Bonn."},
                {**job, "location": "Remote", "country": "USA"},
            ):
                self.assertEqual(score_job(other)["reason"], "OUT_OF_AREA")
            paused = score_job({**job, "company": "Previous Employer GmbH", "location": "Bonn"})
            self.assertEqual(paused["reason"], "EMPLOYER_PAUSED")

    def test_scout_selects_best_vacancy_per_new_employer(self):
        config = {"one_job_per_employer": True, "scout_employer_aliases": {"Northstar": ["Northstar Engineering"]}}
        def vacancy(company, title, score, suffix):
            return {"company": company, "title": title, "fit_score": score, "url": f"https://careers.example.invalid/{suffix}"}
        historical = [vacancy("Former Employer GmbH", "Analyst", 4, "past") | {"status": "REJECTED"}]
        low = vacancy("Northstar GmbH", "Developer", 3.8, "weak")
        best = vacancy("Northstar Engineering Ltd.", "Junior Engineer", 4.7, "best")
        other = vacancy("Northern Star GmbH", "Engineer", 4.0, "other")
        existing = vacancy("Former Employer AG", "Junior Developer", 5, "old-company")
        batch = [low, other, existing, best]
        forward = [item["url"] for item, reason in select_scout_jobs(batch, historical, config) if not reason]
        backward = [item["url"] for item, reason in select_scout_jobs(batch[::-1], historical, config) if not reason]
        self.assertEqual(forward, [best["url"], other["url"]])
        self.assertEqual(forward, backward)
        without_preference = [item for item, reason in select_scout_jobs(batch, historical, {}) if not reason]
        self.assertEqual(without_preference, batch)

    def test_fluent_german_hard_reject(self):
        cfg = load_candidate_config()
        if not cfg.get("filters", {}).get("reject_fluent_german", False):
            self.skipTest("reject_fluent_german is disabled in candidate_config.json")
        target_city = next(iter((cfg.get("filters", {}).get("target_cities") or {"berlin": 1.0}).keys())).capitalize()
        job = {
            "title": "Werkstudent Finance (m/w/d)",
            "company": "Example Finance GmbH",
            "location": f"{target_city}, Germany",
            "easy_apply": True,
            "description": (
                f"Wir suchen einen Werkstudenten im Bereich Finance & Controlling in {target_city} (Hybrid). "
                "Du unterstützt unser Team bei KPI-Reporting, Kostenanalyse und Excel-Modellen. "
                "Voraussetzungen: Studium der Wirtschaftswissenschaften sowie fließende Deutschkenntnisse (C1) "
                "und sehr gute MS Excel Kenntnisse."
            ),
        }
        res = score_job(job)
        self.assertFalse(res["passed"])
        self.assertEqual(res["decision"], "REJECT")
        self.assertEqual(res["score"], 0.0)
        self.assertEqual(res["reason"], "REQUIRES_FLUENT_GERMAN")

    def test_english_jd_with_werkstudent_title_detected_as_en(self):
        cfg = load_candidate_config()
        target_city = next(iter((cfg.get("filters", {}).get("target_cities") or {"berlin": 1.0}).keys())).capitalize()
        title = "Werkstudent Finance (m/f/d)"
        description = (
            f"We are looking for a motivated Working Student to join our Finance team in {target_city} (Hybrid). "
            "Your responsibilities include supporting monthly financial reporting, variance analysis, "
            "and building KPI dashboards in Excel. You are enrolled in Economics or Finance with strong "
            "analytical skills and fluent English. German B1 is a plus."
        )
        self.assertEqual(detect_jd_language(title, description), "EN")
        res = score_job({
            "title": title,
            "company": "EuroMetrics GmbH",
            "location": target_city,
            "easy_apply": True,
            "description": description,
        })
        self.assertTrue(res["passed"], f"Expected PASS, got {res}")
        self.assertEqual(res["language"], "EN")

    def test_verify_cv_facts_catches_violations(self):
        cfg = load_candidate_config()
        ver = cfg.get("verification", {})

        # 1. Hallucinated employer in Experience section
        fake_emp_tex = r"""
        \section*{Relevant Experience}
        \entry{Jan. 2024 -- present}{Finance Intern}{Nonexistent MegaBank Corp, Zurich}{%
          \begin{itemize}\item Built models.\end{itemize}
        }
        """
        errs_emp = verify_tex_content(fake_emp_tex, "main.tex", is_cover_letter=False)
        self.assertTrue(any("Unverified/hallucinated employer" in e for e in errs_emp), f"Expected employer violation, got {errs_emp}")

        # 2. Invalid graduation date (uses first configured forbidden year)
        forb_years = ver.get("forbidden_graduation_years") or []
        if forb_years:
            bad_year = forb_years[-1]
            bad_grad_tex = (
                "\\section*{Education}\n"
                f"\\simpleentry{{Oct. 2025 -- Expected 09/{bad_year}}}{{Master of Science (M.Sc.), Economics}}{{Sample University}}\n"
            )
            errs_grad = verify_tex_content(bad_grad_tex, "main.tex", is_cover_letter=False)
            self.assertTrue(any("Invalid graduation year" in e for e in errs_grad), f"Expected graduation violation, got {errs_grad}")

        # 3. C1 German overclaim (when enforce_german_max_b1 is enabled)
        if ver.get("enforce_german_max_b1", False):
            bad_lang_tex = r"""
            \section*{Skills}
            \textbf{Languages} & English (C1), German (C1 -- Fluent)
            """
            errs_lang = verify_tex_content(bad_lang_tex, "main.tex", is_cover_letter=False)
            self.assertTrue(any("German language claimed above B1" in e for e in errs_lang), f"Expected German violation, got {errs_lang}")

        # 4. Forbidden document claim in Cover Letter (when enforce_no_extra_doc_claims is enabled)
        if ver.get("enforce_no_extra_doc_claims", False):
            bad_doc_cl = "Please find my Immatrikulationsbescheinigung and grade transcript attached."
            errs_doc = verify_tex_content(bad_doc_cl, "cover_letter.tex", is_cover_letter=True)
            self.assertTrue(any("Forbidden/unavailable document" in e for e in errs_doc), f"Expected doc violation, got {errs_doc}")

    def test_dry_run_compile_mock_en_and_de_jobs(self):
        cfg = load_candidate_config()
        cand = cfg.get("candidate", {})
        city = cand.get("city", "Berlin")
        en_cv, en_cl = get_pdf_filenames("EN", cfg)
        de_cv, de_cl = get_pdf_filenames("DE_B1", cfg)

        workspace = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copytree(FIXTURE_DIR, workspace, dirs_exist_ok=True)
        for language, name in SOURCES.items():
            pdf = PdfWriter()
            pdf.add_blank_page(width=200, height=200)
            pdf.add_metadata({"/Title": f"Synthetic {language} CV"})
            pdf.write(workspace / "cv" / name)
        for name in ("cover_letter.tex", "cover_letter_de.tex"):
            shutil.copyfile(BASE_DIR / "cv" / name, workspace / "cv" / name)
        shutil.copy2(BASE_DIR / "claim_job.py", workspace)
        shutil.copytree(BASE_DIR / "scripts", workspace / "scripts",
                        ignore=shutil.ignore_patterns("test_*.py", "fixtures", "__pycache__", "screening_answers.json"))
        queue_path = workspace / "queue.json"
        queue_path.write_text('{"jobs": []}\n', encoding="utf-8")
        orig_queue_bytes = queue_path.read_bytes()
        apps_dir = workspace / "applications"
        mock_en_id = "job_9991"
        mock_de_id = "job_9992"

        try:
            data = json.loads(orig_queue_bytes.decode("utf-8"))
            orig_count = len(data["jobs"])

            data["jobs"].append({
                "id": mock_en_id,
                "title": "Werkstudent Finance (m/f/d)",
                "company": "MockEn Analytics GmbH",
                "location": f"{city}, Germany",
                "url": "https://example.com/mock-en",
                "language": "EN",
                "source": "indeed",
                "status": "NEW",
            })
            data["jobs"].append({
                "id": mock_de_id,
                "title": "Werkstudent Controlling (m/w/d)",
                "company": "MockDe Controlling GmbH",
                "location": f"{city}, Germany",
                "url": "https://example.com/mock-de",
                "language": "DE_B1",
                "source": "stepstone",
                "status": "NEW",
            })
            queue_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

            en_dir = apps_dir / mock_en_id
            en_dir.mkdir(parents=True, exist_ok=True)
            (en_dir / "tailor_patch.json").write_text(json.dumps({
                "headline": "Finance, Controlling & Data Analytics | M.Sc. Economics",
                "summary": (
                    "Analytical M.Sc. Economics student with practical experience in KPI reporting, "
                    "variance analysis, and ledger reconciliation using **MS Excel, SQL, and Python**."
                ),
                "skills": [
                    {"category": "Finance & Controlling", "items": "Financial & Commercial KPI Analysis, Variance Analysis, Cost Monitoring, Account Reconciliation"},
                    {"category": "Data & Tools", "items": "**MS Excel** (Pivot Tables, XLOOKUP, Financial Modeling), **SQL**, **Python**, MS PowerPoint, LaTeX"},
                ],
                "cl_subtitle": "Finance, Controlling & Data Analytics | M.Sc. Economics",
                "cl_recipient_team": "Hiring Team",
                "cl_recipient_company": "MockEn Analytics GmbH",
                "cl_recipient_location": f"{city}, Germany",
                "cl_subject": "Application for Werkstudent Finance (m/f/d)",
                "cl_body": [
                    "Dear Hiring Team,",
                    "As an enrolled M.Sc. Economics student with hands-on experience in financial analysis and KPI automation, I am applying for the Werkstudent Finance role at MockEn Analytics GmbH.",
                    "In my practical roles, I have reconciled vendor ledgers, built automated SQL and Python variance scripts, and prepared structured MS Excel dashboards for monthly reporting.",
                    "I am available up to 20 hours per week during the semester and can start immediately. I look forward to discussing how I can contribute to your team.",
                    "Sincerely,",
                ],
                "matched_keywords": ["Finance", "KPI", "Variance Analysis", "Excel", "SQL"],
            }, indent=2, ensure_ascii=False), encoding="utf-8")

            de_dir = apps_dir / mock_de_id
            de_dir.mkdir(parents=True, exist_ok=True)
            (de_dir / "tailor_patch.json").write_text(json.dumps({
                "headline": "Finanzen, Controlling & Datenanalyse | M.Sc. Economics",
                "summary": (
                    "Analytische/r Masterstudent/in im Studiengang M.Sc. Economics mit Praxiserfahrung in "
                    "KPI-Reporting, Kostenanalyse und Kontenabstimmung mit **MS Excel, SQL und Python**."
                ),
                "skills": [
                    {"category": "Controlling & Finanzen", "items": "KPI-Reporting, Kostenanalyse, Soll-Ist-Abgleich, Kontenabstimmung, Monatsabschluss"},
                    {"category": "Daten & Tools", "items": "**MS Excel** (Finanzmodelle, Pivot-Tabellen, XVERWEIS), **SQL**, **Python**, MS PowerPoint, LaTeX"},
                ],
                "cl_subtitle": "Finanzen, Controlling & Datenanalyse | M.Sc. Economics",
                "cl_recipient_team": "Recruiting-Team",
                "cl_recipient_company": "MockDe Controlling GmbH",
                "cl_recipient_location": f"{city}, Deutschland",
                "cl_subject": "Bewerbung als Werkstudent Controlling (m/w/d)",
                "cl_body": [
                    "Sehr geehrtes Recruiting-Team,",
                    "als Masterstudent/in im Studiengang M.Sc. Economics mit Praxiserfahrung in Datenanalyse und Finanzreporting bewerbe ich mich um die Stelle als Werkstudent Controlling bei der MockDe Controlling GmbH.",
                    "In meinen bisherigen Tätigkeiten habe ich wöchentliche KPI-Auswertungen mit SQL, Python und MS Excel automatisiert sowie Kontenabstimmungen und Monatsabschlüsse unterstützt.",
                    "Ich stehe ab sofort für bis zu 20 Stunden pro Woche im Semester zur Verfügung und freue mich auf ein persönliches Gespräch.",
                    "Mit freundlichen Grüßen",
                ],
                "matched_keywords": ["Controlling", "Kostenanalyse", "KPI-Reporting", "MS Excel"],
            }, indent=2, ensure_ascii=False), encoding="utf-8")

            for jid, language, cv, cover in [
                (mock_en_id, "EN", en_cv, en_cl),
                (mock_de_id, "DE_B1", de_cv, de_cl),
            ]:
                proc = subprocess.run(
                    [sys.executable, str(workspace / "scripts" / "build_docs.py"), "--job-id", jid],
                    capture_output=True, text=True,
                )
                self.assertEqual(proc.returncode, 0, f"build_docs failed for {jid}:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")

                upload_dir = apps_dir / jid / "upload"
                actual_files = {p.name for p in upload_dir.iterdir() if p.is_file()}
                self.assertEqual(actual_files, {cv, cover}, f"Unexpected upload/ files for {jid}: {actual_files}")
                self.assertEqual((upload_dir / cv).read_bytes(), (workspace / "cv" / SOURCES[language]).read_bytes())
                self.assertFalse((apps_dir / jid / "main.tex").exists())
                self.assertFalse((apps_dir / jid / "photo.jpg").exists(), "photo.jpg should NOT be copied into app_dir")
                for fname in (cv, cover):
                    self.assertFalse(fname.startswith("job_"), f"job_id prefix leaked in {fname}")
                    pages = get_pdf_page_count(upload_dir / fname)
                    self.assertEqual(pages, 1, f"{upload_dir / fname} has {pages} pages, expected 1")
            en_patch = en_dir / "tailor_patch.json"
            patch_data = json.loads(en_patch.read_text(encoding="utf-8"))
            patch_data["include_cover_letter"] = False
            en_patch.write_text(json.dumps(patch_data), encoding="utf-8")
            command = [sys.executable, str(workspace / "scripts" / "build_docs.py"), "--job-id", mock_en_id]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual({path.name for path in (en_dir / "upload").iterdir()}, {en_cv})
            (workspace / "cv" / SOURCES["EN"]).unlink()
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Standard CV missing", result.stdout)

            updated = json.loads(queue_path.read_text(encoding="utf-8"))["jobs"]
            by_id = {j["id"]: j for j in updated}
            self.assertEqual(by_id[mock_en_id]["status"], "TAILORED")
            self.assertEqual(by_id[mock_de_id]["status"], "TAILORED")
            self.assertEqual(len(updated), orig_count + 2)
        finally:
            queue_path.write_bytes(orig_queue_bytes)
            for jid in (mock_en_id, mock_de_id):
                shutil.rmtree(apps_dir / jid, ignore_errors=True)

    @unittest.skipUnless(shutil.which("git"), "Git is required to verify ignore rules")
    def test_git_ignores_local_candidate_and_application_data(self):
        private_paths = [
            ".env.local", "portal_accounts.md", "candidate_config.json", "profile.md", "queue.json", "BOARD.md",
            "scripts/screening_answers.json", "cv/cv.pdf", "cv/main.tex", "candidate_source/certificate.png",
            "applications/job_13/email_draft.txt", "data/legacy_applied_companies.json", "logs/pipeline.jsonl",
            "browser/personio.local.json", ".chrome_profile/Default/Cookies", ".venv/bin/python",
        ]
        with tempfile.TemporaryDirectory() as repo:
            subprocess.run(["git", "init", "--quiet"], cwd=repo, check=True)
            shutil.copyfile(BASE_DIR / ".gitignore", Path(repo) / ".gitignore")
            ignored = subprocess.run(["git", "check-ignore", *private_paths], cwd=repo, check=True,
                                     capture_output=True, text=True)
            self.assertEqual(set(ignored.stdout.splitlines()), set(private_paths))
            templates = subprocess.run(["git", "check-ignore", "candidate_config.example.json",
                                        "profile.example.md", "scripts/screening_answers.example.json",
                                        "cv/cover_letter.tex"], cwd=repo, capture_output=True, text=True)
            self.assertEqual(templates.returncode, 1, templates.stdout + templates.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
