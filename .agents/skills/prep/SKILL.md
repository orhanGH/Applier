---
name: prep
description: On-demand STAR interview preparation generator (/prep) invoked only when the candidate receives an interview invitation for a specific job ID.
---

# On-Demand Interview Preparation Skill (`/prep`)

Generates a tailored STAR interview briefing pack ONLY when requested for an invited job (not during bulk document compilation).

## Usage
```bash
.venv/bin/python scripts/generate_interview_prep.py --job-id <job_id>
```

## Workflow
1. Run `.venv/bin/python scripts/generate_interview_prep.py --job-id <job_id>`.
2. The script reads `candidate_config.json`, `queue.json`, `applications/<job_id>/job_description.txt`, and `applications/<job_id>/tailor_patch.json` to produce `applications/<job_id>/interview_prep.md` in the job's language (`EN` or `DE_B1`).
3. Review the generated `applications/<job_id>/interview_prep.md` and highlight any job-specific technical or case-study topics from `job_description.txt` for the candidate in chat.
