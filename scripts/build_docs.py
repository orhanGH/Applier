"""Prepare the static CV and the job-specific cover letter."""

import argparse
import datetime
import fcntl
import json
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from claim_job import get_lock, load_queue, release_lock, save_queue
from scripts.config_loader import get_pdf_filenames, load_candidate_config
from scripts import static_cv
from scripts.verify_cv_facts import verify_application_assets, verify_cover_letter

CV_DIR = BASE_DIR / "cv"
APPS_DIR = BASE_DIR / "applications"
APPS_DIR.mkdir(exist_ok=True)

GERMAN_MONTHS = [
    "", "Januar", "Februar", "März", "April", "Mai", "Juni",
    "Juli", "August", "September", "Oktober", "November", "Dezember",
]


LATEX_SPECIAL = {
    "\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$",
    "#": r"\#", "_": r"\_", "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}
GREETING = re.compile(r"^(?:sehr geehrt\w*|guten (?:tag|morgen|abend)|liebes?\s|(?:dear|hello|hi)\s|to whom it may concern)", re.I)
CLOSING = re.compile(r"^(?:mit freundlichen grüßen|freundliche grüße|sincerely|yours sincerely|yours faithfully|best regards|kind regards|regards)[,!]?$", re.I)
PLACEHOLDER = re.compile(r"\[[^\]\n]+\]|\{\{[^}]+\}\}|\$\{[^}]+\}|<[A-Z][A-Z_ -]+>|\b(?:TODO|TBD)\b")


def escape_latex(text):
    return "".join(LATEX_SPECIAL.get(char, char) for char in str(text))


def letter_parts(patch, full_name):
    raw = patch.get("cl_body") or []
    paragraphs = raw if isinstance(raw, list) else raw.split("\n\n")
    greeting = str(patch.get("cl_greeting") or "").strip()
    body = []
    for paragraph in paragraphs:
        lines = []
        for line in str(paragraph).splitlines():
            line = line.strip()
            plain = line.replace("**", "")
            if GREETING.match(plain) and plain.endswith((",", "!", ":")):
                greeting = greeting or plain
            elif not CLOSING.fullmatch(plain) and plain.casefold() != full_name.casefold():
                lines.append(line)
        if lines and (text := " ".join(lines).strip()):
            body.append(text)
    return greeting, body


def _render_cl_body(patch, lang, name, team):
    greeting, paragraphs = letter_parts(patch, name)
    if not greeting:
        greeting = ("Sehr geehrte Damen und Herren," if lang == "DE_B1" else f"Dear {team},")
    if len(greeting.splitlines()) != 1 or CLOSING.fullmatch(greeting) or not paragraphs:
        raise ValueError("Provide a greeting and at least one complete cover letter paragraph.")
    closing = "Mit freundlichen Grüßen" if lang == "DE_B1" else "Sincerely,"
    return "\n\n".join(escape_latex(part.replace("**", "")) for part in [greeting, *paragraphs, closing, name])


def get_localized_date(lang: str, city: str) -> str:
    now = datetime.date.today()
    if lang == "DE_B1":
        return f"{city}, {now.day}. {GERMAN_MONTHS[now.month]} {now.year}"
    return f"{city}, {now.day} {now.strftime('%B')} {now.year}"


def _replace_marker(content: str, marker_base: str, inner: str) -> str:
    pattern = rf"% === {marker_base}_START ===.*?% === {marker_base}_END ==="
    replacement = f"% === {marker_base}_START ===\n{inner}\n% === {marker_base}_END ==="
    new_content, count = re.subn(pattern, lambda _m: replacement, content, flags=re.DOTALL)
    if count == 0:
        raise ValueError(f"Marker {marker_base} not found in template.")
    return new_content


def _compile_tex(tex_path: Path) -> Tuple[bool, str]:
    res = subprocess.run(
        ["pdflatex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", tex_path.name],
        cwd=str(tex_path.parent),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
    )
    if res.returncode != 0:
        tail = "\n".join((res.stdout or "").splitlines()[-25:])
        return False, tail
    return True, ""


def build_job(job_id: str) -> Tuple[bool, str]:
    if load_candidate_config().get("candidate", {}).get("templates_ready") is False:
        return False, "Personalize the candidate's LaTeX templates before building application documents."
    if not re.fullmatch(r"job_[0-9]+", job_id):
        return False, f"[{job_id}] Invalid job ID."
    app_dir = APPS_DIR / job_id
    if not (app_dir / "tailor_patch.json").is_file():
        return False, f"[{job_id}] Missing tailor_patch.json. Run the tailor workflow first."
    with (app_dir / ".build.lock").open("a") as build_lock:
        try:
            fcntl.flock(build_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False, f"[{job_id}] A build is already running."
        return _build_reserved_job(job_id)


def _build_reserved_job(job_id: str) -> Tuple[bool, str]:
    # Reserve the job before touching any PDFs so an approval cannot race a rebuild.
    lock = get_lock()
    try:
        data = load_queue()
        job = next((item for item in data.get("jobs", []) if item.get("id") == job_id), None)
        if not job:
            return False, f"[{job_id}] Job not found in queue.json."
        if job.get("status") not in {"NEW", "TAILORED", "BUILDING"}:
            return False, f"[{job_id}] Cannot build in {job.get('status')}. Return a reviewed job to TAILORED first to revoke its approval."
        prior_status = "TAILORED" if job.get("status") == "TAILORED" else "NEW"
        job["status"] = "BUILDING"
        save_queue(data)
    finally:
        release_lock(lock)

    ok = False
    try:
        ok, message = _build_documents(job)
        return ok, message
    finally:
        lock = get_lock()
        try:
            data = load_queue()
            for item in data.get("jobs", []):
                if item.get("id") == job_id and item.get("status") == "BUILDING":
                    item["status"] = "TAILORED" if ok else prior_status
                    if ok:
                        item["include_cover_letter"] = job["include_cover_letter"]
                        item["document_edits_pending"] = False
                        item["document_language"] = job.get("language", "EN")
                    item["updated_at"] = datetime.datetime.now().isoformat()
                    save_queue(data)
                    break
        finally:
            release_lock(lock)



def _patch_cover_letter(tex, patch, job, candidate, language):
    german = language == "DE_B1"
    name = candidate.get("full_name", "").strip()
    if not name or not candidate.get("email"):
        raise ValueError("Configure the candidate name and email before writing a cover letter.")
    city = candidate.get("city") or ""
    title = re.sub(r"\s*\((?:m/w/d|w/m/d|d/m/w|f/m/d|m/f/d|all genders)\)", "", job["title"], flags=re.I)
    team = str(patch.get("cl_recipient_team") or ("Recruiting-Team" if german else "Hiring Team"))
    subject = patch.get("cl_subject") or (f"Bewerbung als {title}" if german else f"Application for {title}")
    company = patch.get("cl_recipient_company") or job["company"]
    location = patch.get("cl_recipient_location") or job.get("location") or ""
    sender = [city, candidate.get("email"), candidate.get("phone")]
    greeting, paragraphs = letter_parts(patch, name)
    if any(PLACEHOLDER.search(str(part)) for part in [name, *sender, subject, team, company, location, greeting, *paragraphs]):
        raise ValueError("Replace unresolved placeholders before generating the cover letter.")
    if "% === TAILOR_CL_HEADER_START ===" in tex:
        header = (r"\\" + "\n").join(escape_latex(part) for part in sender if part)
        tex = _replace_marker(tex, "TAILOR_CL_HEADER", header)
    if "% === TAILOR_CL_SUBTITLE_START ===" in tex:
        tex = _replace_marker(tex, "TAILOR_CL_SUBTITLE", "")
    recipient = (r"\\" + "\n").join(escape_latex(part) for part in [company, team, location] if part)
    recipient += r"\par\hfill " + escape_latex(get_localized_date(language, city)).lstrip(", ")
    tex = _replace_marker(tex, "TAILOR_CL_RECIPIENT", recipient)
    tex = _replace_marker(tex, "TAILOR_CL_SUBJECT", r"\textbf{" + escape_latex(subject) + "}")
    return _replace_marker(tex, "TAILOR_CL_BODY", _render_cl_body(patch, language, name, team))


def _build_cover_letter(job, patch, staging, cfg):
    included = patch.get("include_cover_letter", True)
    if not isinstance(included, bool):
        raise ValueError("include_cover_letter must be a boolean.")
    if not included:
        return False
    language = job.get("language", "EN")
    if patch.get("language", language) != language:
        raise ValueError("Save the cover letter text in the selected application language first.")
    template = CV_DIR / ("cover_letter_de.tex" if language == "DE_B1" else "cover_letter.tex")
    tex = _patch_cover_letter(template.read_text(encoding="utf-8"), patch, job, cfg["candidate"], language)
    path = staging / "cover_letter.tex"
    path.write_text(tex, encoding="utf-8")
    ok, detail = _compile_tex(path)
    if not ok:
        raise ValueError(f"Cover letter pdflatex compile error:\n{detail}")
    issues = verify_cover_letter(path, staging / "cover_letter.pdf")
    if issues:
        raise ValueError(" ".join(issues))
    return True


def publish_cover_letter(root, staging, name, include):
    upload = static_cv.local_path(root / "upload")
    destinations = [root / "cover_letter.tex", root / "cover_letter.pdf", upload / name]
    for path in destinations:
        static_cv.local_path(path)
    if include:
        for path in destinations:
            source = staging / ("cover_letter.tex" if path.suffix == ".tex" else "cover_letter.pdf")
            static_cv.write_copy(path, source.read_bytes())
    else:
        for path in destinations:
            path.unlink(missing_ok=True)


def _build_documents(job: Dict, app_dir=None) -> Tuple[bool, str]:
    job_id = job["id"]
    try:
        root = static_cv.local_path(app_dir or APPS_DIR / job_id)
        cfg = load_candidate_config()
        lang = job.get("language", "EN")
        cv = static_cv.source_bytes(lang)
        cv_name, letter_name = get_pdf_filenames(lang, cfg)
        patch = json.loads(static_cv.local_path(root / "tailor_patch.json").read_text(encoding="utf-8"))
        if not isinstance(patch, dict):
            raise ValueError("tailor_patch.json must contain an object.")
        if (patch.get("include_cover_letter", True) is not False
                and job.get("document_language", lang) != lang and patch.get("language") != lang):
            raise ValueError("Confirm the cover letter language in the document editor or set the patch language.")
        upload = static_cv.local_path(root / "upload")
        with tempfile.TemporaryDirectory(prefix=".build-", dir=root) as work:
            staging = Path(work)
            include = _build_cover_letter(job, patch, staging, cfg)
            (staging / "upload").mkdir()
            static_cv.write_copy(staging / "upload" / cv_name, cv)
            if include:
                shutil.copyfile(staging / "cover_letter.pdf", staging / "upload" / letter_name)
            ok, report = verify_application_assets(staging, lang, include_cover_letter=include)
            if not ok:
                raise ValueError(" ".join(report))
            upload.mkdir(exist_ok=True)
            permitted = set(get_pdf_filenames("EN", cfg) + get_pdf_filenames("DE_B1", cfg))
            for path in upload.iterdir():
                if path.name not in permitted or not static_cv.local_path(path).is_file():
                    raise ValueError("Unexpected file in upload/. Keep requested supporting files in candidate_source/.")
            static_cv.write_copy(upload / cv_name, cv)
            publish_cover_letter(root, staging, letter_name, include)
            for path in upload.iterdir():
                if path.name not in ({cv_name, letter_name} if include else {cv_name}):
                    path.unlink()
        job["include_cover_letter"] = include
        return True, f"[{job_id}] Ready ({lang}). Standard CV verified by SHA-256."
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return False, f"[{job_id}] {exc}"


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare a standard CV and compile an optional tailored cover letter")
    parser.add_argument("--job-id", help="Compile a single job ID (e.g. job_1)")
    parser.add_argument("--batch", action="store_true", help="Compile all NEW/TAILORED jobs with tailor_patch.json")
    parser.add_argument("--workers", type=int, default=5, help="Parallel worker count for --batch (default: 5)")
    args = parser.parse_args()

    if args.job_id:
        ok, msg = build_job(args.job_id)
        print(msg)
        sys.exit(0 if ok else 1)

    if args.batch:
        data = load_queue()
        targets = [
            j["id"] for j in data.get("jobs", [])
            if j.get("status") in {"NEW", "TAILORED"} and (APPS_DIR / j["id"] / "tailor_patch.json").exists()
        ]
        if not targets:
            print("No NEW/TAILORED jobs with tailor_patch.json found.")
            sys.exit(0)
        print(f"Building {len(targets)} job(s) with {args.workers} worker(s)...")
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            results = list(pool.map(build_job, targets))
        failed = 0
        for ok, msg in results:
            print(msg)
            if not ok:
                failed += 1
        print(f"Batch build finished: {len(targets) - failed}/{len(targets)} succeeded.")
        sys.exit(0 if failed == 0 else 1)

    parser.print_help()
    sys.exit(1)


if __name__ == "__main__":
    main()
