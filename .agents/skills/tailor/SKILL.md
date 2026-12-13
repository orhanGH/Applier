---
name: tailor
description: Prepares a private standard CV and writes a vacancy-specific cover letter when appropriate.
---

# Tailor

1. Find unprepared vacancies with `.venv/bin/python claim_job.py next-tailor --limit 5`. Read the original posting, `profile.md`, `candidate_config.json` and the supplied private standard CVs.
2. Follow [Cover Letter Guidelines](COVER_LETTER_GUIDELINES.md) for Stage A and Stage B on every initial draft and revision. Only prepare realistically suitable open vacancies. Use German for `DE_B1` and English for `EN`. If needed, correct the job language and use the new language in the patch.
3. Save `applications/<job_id>/tailor_patch.json`. Use `language`, `include_cover_letter` (boolean), and for a letter include `cl_greeting`, `cl_body` (array of plain-text paragraphs), and optional `cl_recipient_team`, `cl_recipient_company`, `cl_recipient_location` and `cl_subject`. The renderer supplies the closing and signature. Keep email text separately in `email_draft.txt` where applicable. When appropriate, set `include_cover_letter` to false for a CV-only application.
4. Run `.venv/bin/python scripts/build_docs.py --job-id <job_id>` or the eligible batch command. A missing or unreadable standard CV blocks that language. A long letter needs shorter text. Read the resulting single A4 page and check the company, job title, language and evidence before reporting readiness.
5. Update local tracking and present the documents for review. Follow the existing per-job approval procedure before autofill or any document transfer. Final submission stays manual.

Store `cv/lebenslauf.pdf` and `cv/cv.pdf` privately. The job upload copy must match its source SHA-256. Legacy CV patch keys have no effect on the static files.
