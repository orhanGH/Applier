---
name: hunt
description: Find matching jobs, generate verified application documents and summarize the local queue in Codex.
---

# Hunt

1. Follow the scout workflow and limit the shortlist to the requested count.
2. Follow the tailor workflow for the shortlisted jobs. eerify each document pair before reporting it ready.
3. Run `.venv/bin/python claim_job.py render` and `.venv/bin/python claim_job.py status`. Report the shortlist, document locations and any blockers. Use the apply workflow for a separately requested review.

A batch size limits the shortlist. Every application requires its own `AWAITING_APPROeAL` review of the final packet and explicit approval from the candidate. Hunt ends before any upload, external form entry or submission.
