"""`figcite images`, asserted whole, over a real PDF.

Issue #19 (the nightly mutation run) found no test that reached
`cmd_images`: all 14 of its mutants were "no tests", and mutmut 3.8.1 run on
`figcite.cli`, before this file, agreed. Here PyMuPDF writes a PDF with two
images on its second page and none on its first, and the real
`pdfgrab.list_images` reads it back, so each line below is what the command
prints for that file.
"""

from __future__ import annotations

import io

import pymupdf
import pytest
from PIL import Image

from figcite import cli


def _png(w: int, h: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def pdf(tmp_path):
    doc = pymupdf.open()
    doc.new_page(width=612, height=792)
    page = doc.new_page(width=612, height=792)
    page.insert_image(pymupdf.Rect(72, 72.25, 288, 234.25), stream=_png(64, 48))
    page.insert_image(pymupdf.Rect(300, 400, 540, 580), stream=_png(32, 24))
    path = tmp_path / "talk.pdf"
    doc.save(path)
    doc.close()
    return path


def _run(capsys, *argv):
    rc = cli.main(["images", *argv])
    got = capsys.readouterr()
    return rc, got.out, got.err


def test_images_lists_each_image_on_the_page_with_its_box_and_size(pdf, capsys):
    assert _run(capsys, str(pdf), "--page", "2") == (
        0,
        "  [0] bbox=[72.0, 72.2, 288.0, 234.2]  64x48px\n"
        "  [1] bbox=[300.0, 400.0, 540.0, 580.0]  32x24px\n",
        "",
    )


def test_a_page_with_no_images_prints_nothing(pdf, capsys):
    assert _run(capsys, str(pdf), "--page", "1") == (0, "", "")


def test_a_page_past_the_end_is_refused(pdf, capsys):
    assert _run(capsys, str(pdf), "--page", "3") == (
        1,
        "",
        "error: page 3 out of range (pdf has 2)\n  (FIGCITE_TRACEBACK=1 for the full traceback)\n",
    )
    # Positive control: the last page that exists is read.
    rc, out, err = _run(capsys, str(pdf), "--page", "2")
    assert (rc, err) == (0, "")
    assert out.count("\n") == 2
