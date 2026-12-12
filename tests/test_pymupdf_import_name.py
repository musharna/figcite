"""figcite reaches PyMuPDF by its own name, `pymupdf`, not the old `fitz` alias.

PyMuPDF 2 deprecates `fitz`: importing it prints

    FutureWarning: The `fitz` API is deprecated and will be removed in future.

on stderr, and `pip install figcite` resolves PyMuPDF 2 (the requirement is
`>=1.23`). So every command that touched a PDF printed two lines of someone
else's deprecation notice above its own output, and a future PyMuPDF that
drops the alias would break every PDF command at import.

The check is whether `fitz` is loaded at all, not whether the warning shows:
PyMuPDF 1.x (the version in uv.lock) has the alias without the warning, so a
warning-only check could not fail there. Each run is a fresh interpreter,
since the test session has long since imported `fitz` itself.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pymupdf
from PIL import Image

REPO = Path(__file__).resolve().parents[1]

RUN_IMAGES = """
import sys
from figcite import cli
code = cli.main(["images", sys.argv[1], "--page", "1"])
print("fitz loaded:", "fitz" in sys.modules)
sys.exit(code)
"""


def _one_image_pdf(tmp_path: Path) -> Path:
    png = tmp_path / "figure.png"
    Image.new("RGB", (120, 80), (200, 40, 40)).save(png)
    pdf = tmp_path / "paper.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_image(pymupdf.Rect(72, 72, 288, 216), filename=str(png))
    doc.save(str(pdf))
    doc.close()
    return pdf


def test_a_pdf_command_never_loads_the_deprecated_fitz_alias(tmp_path):
    pdf = _one_image_pdf(tmp_path)
    run = subprocess.run(
        [sys.executable, "-c", RUN_IMAGES, str(pdf)],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=60,
    )
    # Positive control: the command really read the PDF through PyMuPDF.
    assert run.returncode == 0, run.stderr
    assert "[0] bbox=[72.0, 72.0, 288.0, 216.0]  120x80px" in run.stdout, run.stdout
    # The defect: `fitz` was imported, and on PyMuPDF 2 it said so on stderr.
    assert "fitz loaded: False" in run.stdout, run.stdout
    assert "FutureWarning" not in run.stderr, run.stderr


def test_the_pdf_modules_import_without_fitz(tmp_path):
    """Both modules that read PDFs, not only the one `images` goes through."""
    run = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, figcite.pdfgrab, figcite.pdfdeck; "
            "print(sorted(m for m in ('fitz', 'pymupdf') if m in sys.modules))",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == "['pymupdf']", run.stdout
