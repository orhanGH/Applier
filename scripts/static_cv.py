"""Private source PDFs for the two supported application languages."""

import hashlib
import io
import tempfile
from pathlib import Path

from pypdf import PdfReader

CV_DIR = Path(__file__).resolve().parents[1] / "cv"
SOURCES = {"DE_B1": "lebenslauf.pdf", "EN": "cv.pdf"}


def local_path(path: Path) -> Path:
    if path.is_symlink() or path.is_junction():
        raise ValueError(f"Linked document path is unavailable: {path.name}.")
    return path


def read_pdf(path: Path):
    data = local_path(path).read_bytes()
    if not data.startswith(b"%PDF-"):
        raise ValueError("Missing PDF header.")
    reader = PdfReader(io.BytesIO(data), strict=True)
    if reader.is_encrypted or not len(reader.pages):
        raise ValueError("PDF is encrypted or contains no pages.")
    return data, reader


def source_bytes(language: str) -> bytes:
    if language not in SOURCES:
        raise ValueError("Choose a supported application language (DE or EN).")
    name = SOURCES[language]
    try:
        return read_pdf(local_path(CV_DIR) / name)[0]
    except FileNotFoundError as exc:
        raise ValueError(f"Standard CV missing: place the original at cv/{name}.") from exc
    except Exception as exc:
        raise ValueError(f"Standard CV cv/{name} is invalid or unreadable.") from exc


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_copy(language: str, target: Path) -> str:
    expected = digest(source_bytes(language))
    try:
        actual = digest(local_path(local_path(target.parent) / target.name).read_bytes())
    except FileNotFoundError as exc:
        raise ValueError("The standard CV has not been prepared for this application.") from exc
    if expected != actual:
        raise ValueError("The upload CV differs from the current standard CV. Prepare the documents again.")
    return expected


def write_copy(target: Path, data: bytes) -> None:
    local_path(local_path(target.parent) / target.name)
    if target.is_file() and digest(target.read_bytes()) == digest(data):
        return
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as pending:
        staging = Path(pending.name)
        pending.write(data)
    try:
        if digest(staging.read_bytes()) != digest(data):
            raise ValueError("Copied standard CV failed SHA-256 verification.")
        staging.replace(target)
    finally:
        staging.unlink(missing_ok=True)
