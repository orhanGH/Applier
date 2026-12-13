#!/usr/bin/env python3
"""
scripts/verify_cv_facts.py — Anti-Hallucination & Strict 1-Page ATS Verification Gate

Configurable invariants verified before submission (driven by profile.md + candidate_config.json):
1. Employer Whitelist: Experience section employers must match verified employers from profile.md.
2. German Language Ceiling: When enforce_german_max_b1 is true, blocks C1/C2/Fluent/Native claims for German.
3. Graduation Timeline: Rejects configured forbidden_graduation_years on graduation lines.
4. Contact Info: Rejects any email listed in candidate.obsolete_emails.
5. No Forbidden Docs: When enforce_no_extra_doc_claims is true, blocks claims of attached transcripts/enrollment certificates.
6. Strict 1-Page Layout: Cross-platform page count check via pypdf (with mdls + PDF trailer fallback).
"""

import re
import subprocess
import sys
from pathlib import Path
from typing import List, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from scripts import static_cv
from scripts.config_loader import get_pdf_filenames, load_candidate_config

PROFILE_FILE = BASE_DIR / "profile.md"


def load_allowed_employers(profile_path: Path = PROFILE_FILE) -> List[str]:
    """Parse verified work experience employers from profile.md (fallback to candidate_config.json)."""
    employers: List[str] = []
    if profile_path.exists():
        text = profile_path.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"##\s*Work Experience(.*?)(?:\n##\s+|\Z)", text, re.DOTALL | re.IGNORECASE)
        if m:
            section = m.group(1)
            for cm in re.finditer(r"\*\*Company\*\*\s*:\s*([^\n]+)", section):
                raw = cm.group(1).strip()
                comp = raw.split(",")[0].strip().lower()
                core = re.sub(
                    r"\b(se|gmbh|ag|llc|ltd|inc|kg|ohg|and partners|& partners)\b",
                    "",
                    comp,
                )
                core = re.sub(r"\s+", " ", core).strip()
                if core:
                    employers.append(core)
                if comp and comp != core:
                    employers.append(comp)
    if employers:
        return sorted(set(employers))
    cfg = load_candidate_config()
    return list(cfg.get("verification", {}).get("default_allowed_employers") or [])


def get_pdf_page_count(path: Path) -> int:
    """Return exact PDF page count using pypdf (primary), macOS mdls, or PDF /Count regex."""
    if not path.exists():
        return 0

    try:
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        return len(reader.pages)
    except Exception:
        pass

    try:
        res = subprocess.run(
            ["mdls", "-name", "kMDItemNumberOfPages", str(path)],
            capture_output=True, text=True, timeout=5,
        )
        m = re.search(r"=\s*(\d+)", res.stdout)
        if m:
            return int(m.group(1))
    except Exception:
        pass

    try:
        data = path.read_bytes()
        m = re.search(rb"/Type\s*/Pages.*?/Count\s+(\d+)", data, re.DOTALL)
        if m:
            return int(m.group(1))
    except Exception:
        pass

    return -1


def _extract_braced_group(text: str, start_idx: int) -> Tuple[str, int]:
    """Extract content inside balanced {...} starting at start_idx."""
    n = len(text)
    i = start_idx
    while i < n and text[i].isspace():
        i += 1
    if i >= n or text[i] != "{":
        return "", i
    buf = []
    i += 1
    depth = 1
    while i < n and depth > 0:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            buf.append(ch)
            buf.append(text[i + 1])
            i += 2
            continue
        if ch == "{":
            depth += 1
            buf.append(ch)
        elif ch == "}":
            depth -= 1
            if depth > 0:
                buf.append(ch)
        else:
            buf.append(ch)
        i += 1
    return "".join(buf), i


def extract_experience_employers(tex_content: str) -> List[str]:
    """Extract employer strings from the Experience section of a LaTeX CV."""
    m = re.search(
        r"\\(?:section\*?|sectiontitle)\{(?:Professional\s+Experience|Relevant\s+Experience|Work\s+Experience|Berufserfahrung|Erfahrung)\}(.*?)(?:\\(?:section\*?|sectiontitle)\{|\\end\{document\}|\Z)",
        tex_content,
        re.DOTALL | re.IGNORECASE,
    )
    if not m:
        return []
    exp_block = m.group(1)
    employers: List[str] = []

    macros = ("\\experienceentry",) if m[0].startswith(r"\sectiontitle") else ("\\entry", "\\simpleentry")
    for macro in macros:
        idx = 0
        while True:
            pos = exp_block.find(macro, idx)
            if pos == -1:
                break
            cur = pos + len(macro)
            _dates, cur = _extract_braced_group(exp_block, cur)
            _role, cur = _extract_braced_group(exp_block, cur)
            company_loc, cur = _extract_braced_group(exp_block, cur)
            if company_loc.strip():
                cleaned = re.sub(r"\\[a-zA-Z]+\{([^}]*)\}", r"\1", company_loc)
                cleaned = cleaned.replace(r"\&", "&").strip()
                employers.append(cleaned)
            idx = cur

    return employers


def verify_tex_content(content: str, filename: str, is_cover_letter: bool = False) -> List[str]:
    """Run all configured zero-tolerance invariant checks against LaTeX source text."""
    cfg = load_candidate_config()
    ver = cfg.get("verification", {})
    cand = cfg.get("candidate", {})

    errors: List[str] = []
    stripped = re.sub(r"(?<!\\)%.*", "", content)
    lower = stripped.lower()

    # Rule 1: Employer Whitelist Check (for CVs with Experience section)
    if not is_cover_letter:
        allowed = load_allowed_employers()
        if allowed:
            found_employers = extract_experience_employers(stripped)
            for emp in found_employers:
                emp_lower = emp.lower()
                if not any(allow in emp_lower for allow in allowed):
                    errors.append(
                        f"VIOLATION in {filename}: Unverified/hallucinated employer '{emp}' in Experience section! "
                        f"Allowed employers from profile.md: {allowed}"
                    )

    # Rule 2: Optional German Language B1 Ceiling
    if ver.get("enforce_german_max_b1", False):
        german_overclaim_patterns = [
            r"\b(?:c1|c2|flie(?:ß|ss)end\w*|verhandlungssicher\w*|muttersprach\w*)\b[^,\.;\n]{0,40}?\bdeutsch\w*",
            r"\bdeutsch\w*[^,\.;\n]{0,40}?\b(?:c1|c2|flie(?:ß|ss)end\w*|verhandlungssicher\w*|muttersprach\w*)\b",
            r"\b(?:c1|c2|fluent|negotiation|native|bilingual)\b[^,\.;\n]{0,40}?\bgerman\b",
            r"\bgerman\b[^,\.;\n]{0,40}?\b(?:c1|c2|fluent|negotiation|native|bilingual)\b",
        ]
        for pat in german_overclaim_patterns:
            if re.search(pat, lower):
                errors.append(
                    f"VIOLATION in {filename}: German language claimed above B1 (matched '{pat}')! "
                    "Update candidate_config.json if your German level is higher than B1."
                )
                break

    # Rule 3: Forbidden graduation years guard
    forbidden_years = [str(y).strip() for y in (ver.get("forbidden_graduation_years") or []) if str(y).strip()]
    if forbidden_years:
        year_pat = r"\b(?:" + "|".join(re.escape(y) for y in forbidden_years) + r")\b"
        hint = ver.get("expected_graduation_hint", "your configured expected graduation date")
        for line in lower.splitlines():
            if any(k in line for k in ("abschluss", "graduation", "vorauss", "expected", "studienende")):
                if "bachelor" in line or "b.sc." in line:
                    continue
                # If the line contains a date range (e.g. "Oct 2025 -- Sep 2027 (expected)"),
                # inspect the end-date segment so a valid start year does not trigger a false positive.
                range_parts = re.split(r"--|–|\s-\s", line, maxsplit=1)
                target_segment = range_parts[1] if len(range_parts) == 2 else line
                if re.search(year_pat, target_segment):
                    errors.append(
                        f"VIOLATION in {filename}: Invalid graduation year ({'/'.join(forbidden_years)}) found in line: '{line.strip()}'. "
                        f"Expected graduation must be {hint}."
                    )

    # Rule 4: Obsolete email guard
    for bad_email in (cand.get("obsolete_emails") or []):
        if bad_email and str(bad_email).lower() in lower:
            errors.append(
                f"VIOLATION in {filename}: Obsolete email {bad_email} found. Must be {cand.get('email', 'configured email')}."
            )

    # Rule 5: Optional No fake/forbidden document claims
    if ver.get("enforce_no_extra_doc_claims", False):
        fake_doc_patterns = [
            r"immatrikulationsbescheinigung",
            r"notenspiegel",
            r"noten[üu]bersicht",
            r"transcript\s*(?:is\s*)?(?:attached|enclosed|included)",
            r"(?:attached|enclosed)\s+(?:my\s+)?(?:grade\s+)?transcript",
            r"certificate\s+of\s+enrollment\s*(?:is\s*)?(?:attached|enclosed|included)",
            r"enrollment\s+certificate\s*(?:is\s*)?(?:attached|enclosed|included)",
        ]
        for pat in fake_doc_patterns:
            if re.search(pat, lower):
                errors.append(
                    f"VIOLATION in {filename}: Forbidden/unavailable document referenced ('{pat}')! "
                    "Candidate ONLY provides CV and Cover Letter."
                )

    return errors


def verify_cover_letter(tex, pdf):
    try:
        source = static_cv.local_path(tex).read_text(encoding="utf-8")
        _, reader = static_cv.read_pdf(pdf)
        if len(reader.pages) != 1:
            return ["Cover letter exceeds one page. Shorten the text and regenerate the PDF."]
        page = reader.pages[0]
        if abs(float(page.mediabox.width) - 595.28) > 2 or abs(float(page.mediabox.height) - 841.89) > 2:
            return ["Cover letter must be one A4 page."]
    except Exception:
        return ["Cover letter PDF or LaTeX source is missing, invalid or unreadable."]
    return verify_tex_content(source, tex.name, is_cover_letter=True)


def verify_application_assets(app_dir_path: Path, expected_language: str = None,
                              *, include_cover_letter: bool = True) -> Tuple[bool, List[str]]:
    """Verify the exact upload manifest and the optional compiled one-page cover letter."""
    app_dir = Path(app_dir_path)
    try:
        upload = static_cv.local_path(static_cv.local_path(app_dir) / "upload")
        files = {path.name for path in upload.iterdir() if static_cv.local_path(path).is_file()}
        if len(files) != len(list(upload.iterdir())):
            return False, ["Unexpected directory in upload/."]
        if expected_language is None:
            languages = [lang for lang in static_cv.SOURCES if get_pdf_filenames(lang)[0] in files]
            if len(languages) != 1:
                return False, ["Cannot identify a single application language in upload/."]
            expected_language = languages[0]
        cv, letter = get_pdf_filenames(expected_language)
        static_cv.verify_copy(expected_language, upload / cv)
        if files != ({cv, letter} if include_cover_letter else {cv}):
            return False, ["The upload directory must contain exactly the final CV and the selected cover letter."]
        if include_cover_letter:
            source, pdf = app_dir / "cover_letter.tex", upload / letter
            problems = verify_cover_letter(source, pdf)
            if problems:
                return False, problems
        return True, ["Standard CV SHA-256 verified." + (" One-page A4 cover letter verified." if include_cover_letter else "")]
    except (OSError, ValueError) as exc:
        return False, [str(exc)]


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python3 scripts/verify_cv_facts.py <app_dir_or_tex_file>")
        sys.exit(1)

    target = Path(sys.argv[1])
    if target.is_file() and target.suffix == ".tex":
        is_cl = "cover" in target.name.lower() or "anschreiben" in target.name.lower()
        errs = verify_tex_content(target.read_text(encoding="utf-8", errors="ignore"), target.name, is_cover_letter=is_cl)
        if errs:
            for e in errs:
                print(e)
            sys.exit(1)
        print(f"OK: {target} passed all invariant checks.")
        sys.exit(0)
    else:
        ok, msgs = verify_application_assets(target, include_cover_letter="--cv-only" not in sys.argv[2:])
        for m in msgs:
            print(m)
        sys.exit(0 if ok else 1)
