"""Which resume file to upload for a job, and making sure it's safe to send.

Uploads a PDF (converted once from the .docx with LibreOffice, cached in
data/resumes_pdf/) since recruiters' ATSes parse it more reliably; falls back
to the .docx if conversion isn't possible. A resume that still contains
template placeholders like "[ADD %]" is never uploaded - the default variant
is used instead.
"""
import logging
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

from app.config import PROFILE, RESUMES_DIR, RESUME_PDF_DIR
from app.resume_utils import read_resume_text

logger = logging.getLogger("resumes")

_PLACEHOLDER = re.compile(r"\[(ADD|TODO|FILL|XX)[^\]]*\]|\bTODO\b|lorem ipsum", re.I)


def _docx(variant: str) -> Path:
    return RESUMES_DIR / Path(PROFILE["resumes"][variant]["file"]).name


@lru_cache(maxsize=None)
def problems(variant: str) -> list:
    """Placeholder strings still present in the resume (empty list = fine)."""
    text = read_resume_text(_docx(variant))
    return sorted({m.group(0) for m in _PLACEHOLDER.finditer(text)})


def usable_variant(variant: str) -> str:
    if variant in PROFILE["resumes"] and not problems(variant):
        return variant
    default = PROFILE["resumes"].get("default", "cloud_devops")
    if variant != default:
        logger.warning("resume '%s' has placeholders %s - using '%s' instead", variant, problems(variant), default)
    if problems(default):
        raise RuntimeError(f"Default resume '{default}' still has placeholders {problems(default)}; fix it first")
    return default


def _convert_pdf(src: Path) -> Path:
    RESUME_PDF_DIR.mkdir(parents=True, exist_ok=True)
    dest = RESUME_PDF_DIR / (src.stem + ".pdf")
    if dest.exists() and dest.stat().st_mtime >= src.stat().st_mtime:
        return dest
    exe = shutil.which("libreoffice") or shutil.which("soffice")
    if not exe:
        raise FileNotFoundError("libreoffice not installed")
    subprocess.run([exe, "--headless", "--convert-to", "pdf", "--outdir", str(RESUME_PDF_DIR), str(src)],
                   check=True, capture_output=True, timeout=180)
    if not dest.exists():
        raise FileNotFoundError(f"conversion produced no {dest}")
    return dest


def path_for(variant: str) -> tuple:
    """-> (variant actually used, absolute path of the file to upload)."""
    variant = usable_variant(variant)
    src = _docx(variant)
    try:
        return variant, str(_convert_pdf(src))
    except Exception as e:
        logger.warning("PDF conversion failed for %s (%s); uploading .docx", src.name, e)
        return variant, str(src)
