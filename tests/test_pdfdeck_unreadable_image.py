"""A PDF image PyMuPDF cannot extract is reported, not dropped.

`pdfdeck.iter_pdf_images` skipped any image whose `extract_image` raised, so
`figcite audit deck.pdf` counted one picture fewer than the deck shows, and
`figcite apply`'s credits page named only the other pages as having images
with no recorded source: a page with an uncredited figure read as complete.
The .pptx path already reports the same case as "unreadable image (...)".

The documents are real PyMuPDF documents. The unreadable image is one whose
colour space MuPDF does not know, which `extract_image` refuses.
"""

from __future__ import annotations

import io

import pymupdf as fitz
import pytest
from PIL import Image

from figcite import pdfdeck, store

REFUSAL = "unreadable image (FzErrorSyntax: code=8: unknown colorspace: NoSuchSpace)"


@pytest.fixture(autouse=True)
def empty_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "MANIFEST", tmp_path / "manifest.jsonl")


def _png(colour) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), colour).save(buf, "PNG")
    return buf.getvalue()


def _two_page_pdf(path, *, break_page_2: bool):
    """One 4:3 figure in a 3x2 inch box on each of two pages; page 2's unreadable if asked."""
    doc = fitz.open()
    for colour in ((200, 30, 30), (30, 30, 200)):
        doc.new_page().insert_image(fitz.Rect(72, 72, 288, 216), stream=_png(colour))
    if break_page_2:
        xref = doc[1].get_images(full=True)[0][0]
        doc.xref_set_key(xref, "ColorSpace", "/NoSuchSpace")
    doc.save(str(path))
    doc.close()
    return path


def test_the_audit_counts_and_names_an_image_it_cannot_read(tmp_path):
    pdf = _two_page_pdf(tmp_path / "deck.pdf", break_page_2=True)

    report = pdfdeck.audit(pdf)

    assert (report["pictures"], report["tagged"], report["untagged_substantive"]) == (2, 0, 2)
    assert [
        (r["page"], r["size_in"], r["decorative"], r["matched_by"]) for r in report["rows"]
    ] == [
        (1, [2.67, 2.0], False, "no match"),
        # MuPDF cannot place it either, so it has no size; it is not
        # small, so it is not decorative, and it counts as unsourced.
        (2, [0.0, 0.0], False, REFUSAL),
    ]

    # Positive control: the same deck with both images readable reads both.
    ok = pdfdeck.audit(_two_page_pdf(tmp_path / "ok.pdf", break_page_2=False))
    assert [(r["page"], r["matched_by"]) for r in ok["rows"]] == [(1, "no match"), (2, "no match")]


def test_the_credits_page_names_the_page_of_an_image_it_cannot_read(tmp_path):
    pdf = _two_page_pdf(tmp_path / "deck.pdf", break_page_2=True)
    out = tmp_path / "deck.cited.pdf"

    pdfdeck.apply(pdf, out)

    with fitz.open(str(out)) as cited:
        assert cited.page_count == 3
        credits = " ".join(cited[2].get_text().split())
    assert "2 image(s) on page(s) 1, 2 have no recorded source." in credits, credits

    # Positive control: a deck whose images all read the same way names the
    # same pages, so the unreadable one is counted exactly like a readable one.
    ok_out = tmp_path / "ok.cited.pdf"
    pdfdeck.apply(_two_page_pdf(tmp_path / "ok.pdf", break_page_2=False), ok_out)
    with fitz.open(str(ok_out)) as cited:
        assert " ".join(cited[2].get_text().split()) == credits
