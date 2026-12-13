"""Back up and migrate the working CVs of prepared, unsubmitted applications."""

import argparse
import shutil
import tempfile
from pathlib import Path

import claim_job as queue
from scripts import static_cv
from scripts.config_loader import get_pdf_filenames


def migrate():
    lock = queue.get_lock()
    try:
        data = queue.load_queue()
        updates = []
        errors = []
        for job in data["jobs"]:
            if (job["status"] not in {"NEW", "TAILORED", "AWAITING_APPROVAL", "APPROVED"}
                    or queue.has_submission(job) or job.get("submission_attempt")):
                continue
            language = job.get("language", "EN")
            directory = queue.APPS_DIR / job["id"]
            try:
                root = static_cv.local_path(static_cv.local_path(directory) / "upload")
                if not root.is_dir():
                    continue
                cv, _ = get_pdf_filenames(language)
                target = static_cv.local_path(root / cv)
                if not target.is_file() or job.get("document_language", language) != language:
                    errors.append(f"{job['id']}: Prepare documents in the selected language.")
                    continue
                source = static_cv.source_bytes(language)
                if static_cv.digest(target.read_bytes()) != static_cv.digest(source):
                    updates.append((job, target, source))
            except (OSError, ValueError) as exc:
                errors.append(f"{job['id']}: {exc}")

        if not updates:
            return None, [], errors
        backups = queue.APPS_DIR.parent / "backups"
        static_cv.local_path(backups).mkdir(exist_ok=True)
        backup = Path(tempfile.mkdtemp(prefix="static-cv-", dir=backups))
        shutil.copyfile(queue.QUEUE_FILE, backup / "queue.json")
        for job, target, _ in updates:
            destination = backup / "applications" / job["id"] / "upload" / target.name
            destination.parent.mkdir(parents=True)
            shutil.copyfile(target, destination)

        migrated = []
        for job, target, source in updates:
            try:
                static_cv.write_copy(target, source)
                static_cv.verify_copy(job.get("language", "EN"), target)
            except (OSError, ValueError) as exc:
                original = backup / "applications" / job["id"] / "upload" / target.name
                static_cv.write_copy(target, original.read_bytes())
                errors.append(f"{job['id']}: {exc}")
                continue
            migrated.append(job["id"])
            if job["status"] in queue.APPROVAL_STATUSES:
                queue._clear_approval(job)
                queue._approval_transition(data, job, "TAILORED", "static_cv_approval_invalidated")
        if migrated:
            queue.save_queue(data)
        return backup, migrated, errors
    finally:
        queue.release_lock(lock)


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    path, jobs, problems = migrate()
    if path:
        print(f"Backup: {path}")
    print(f"Migrated {len(jobs)} working CVs: {', '.join(jobs)}")
    for problem in problems:
        print(problem)
    raise SystemExit(bool(problems))
