"""A citation with line breaks in it is laid out, not refused.

A reference copied out of a PDF's reference list, or pasted on Windows, keeps
a hard break (`\\r\\n`) at every visual line, and `figcite tag --cite` stores
it as typed. `pdfdeck.apply` then failed the whole document with

    ValueError: text does not fit in 20pt even at 5.0pt: '[1] Smith J. (2020).\\r\\n...'

because the credits box is sized by `_measure`, which reads the text as
`str.split()` words and so sees no line breaks, while PyMuPDF's
`insert_textbox` starts a new line at each one. Three breaks in a short entry
needed four lines in a box measured for one, and stepping the font down to 5pt
cannot remove a line break. Found by the Hypothesis pass in
`tests/test_property_fuzz.py`.
"""

from __future__ import annotations

import random

import fitz
import pytest
from PIL import Image, ImageDraw

from figcite import store
from figcite.pdfdeck import _credits_pages, _measure, apply
from figcite.provenance import Record, embed

PASTED = "Smith J. (2020).\r\nA title.\r\nNature 1: 2.\r\nhttps://doi.org/10.1/x"
PLAIN = "Shiragaki et al. (2020). Horticulturae 6: 87."


@pytest.fixture(autouse=True)
def _own_manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "MANIFEST", tmp_path / "manifest.jsonl")
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)


def _figure(path, seed):
    rng = random.Random(seed)
    im = Image.new("RGB", (520, 360), (250, 250, 248))
    d = ImageDraw.Draw(im)
    for _ in range(28):
        x0, y0 = rng.randrange(460), rng.randrange(300)
        col = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        d.rectangle([x0, y0, x0 + rng.randrange(20, 90), y0 + rng.randrange(15, 70)], fill=col)
    im.save(path)
    return path


def _staged_pdf(tmp_path, citation, short_cite=""):
    raw = _figure(tmp_path / "raw.png", seed=7)
    rec = embed(
        raw,
        tmp_path / "fig.png",
        Record(doi="10.1234/x", citation=citation, short_cite=short_cite, confirmed=True),
    )
    store.put(rec)
    doc = fitz.open()
    doc.new_page(width=612, height=792).insert_image(
        fitz.Rect(60, 60, 400, 290), filename=str(tmp_path / "fig.png")
    )
    pdf = tmp_path / "export.pdf"
    doc.save(str(pdf))
    doc.close()
    return pdf


def _pages(out):
    doc = fitz.open(str(out))
    texts = [" ".join(doc[i].get_text().split()) for i in range(doc.page_count)]
    doc.close()
    return texts


def test_a_pasted_multi_line_citation_reaches_the_credits_page(tmp_path):
    out = tmp_path / "cited.pdf"
    report = apply(_staged_pdf(tmp_path, PASTED), out, captions=False)

    assert report["cited"] == 1
    _, credits_page = _pages(out)
    # Every word of the citation, in order, as one entry.
    assert " ".join(PASTED.split()) in credits_page, credits_page
    assert credits_page.startswith("Image credits [1] Smith J. (2020)."), credits_page


def test_a_caption_with_more_breaks_than_its_box_has_lines_is_still_drawn(tmp_path):
    """The caption box holds two lines. A short cite of four lines failed the
    shortened retry too, since cutting to 60 characters keeps every break."""
    short = "Smith\nJ.\n2020\nNature"
    out = tmp_path / "cited.pdf"
    apply(_staged_pdf(tmp_path, PASTED, short_cite=short), out, credits=False)

    (figure_page,) = _pages(out)
    assert "[1] Smith J. 2020 Nature · doi:10.1234/x" in figure_page, figure_page


def test_a_citation_with_no_breaks_is_laid_out_as_before(tmp_path):
    """Positive control: the ordinary path, which never failed, still credits
    and captions the same text."""
    out = tmp_path / "cited.pdf"
    report = apply(_staged_pdf(tmp_path, PLAIN, short_cite="Shiragaki et al. 2020"), out)

    assert report["cited"] == 1
    figure_page, credits_page = _pages(out)
    assert "[1] Shiragaki et al. 2020 · doi:10.1234/x" in figure_page, figure_page
    assert f"[1] {PLAIN} https://doi.org/10.1234/x" in credits_page, credits_page


def test_every_entry_fits_the_box_measured_for_it():
    """The invariant underneath both: an entry drawn in the box `_measure`
    sized for it fits at the body size, whatever whitespace it carries. Before,
    the box was a third of the height the breaks needed."""
    doc = fitz.open()
    doc.new_page(width=612, height=792)
    entries = [PASTED, "a\n\nb\n\n\nc", "x\x85y z\x0bw\x0cv", "tab\tand    spaces", PLAIN]
    assert _credits_pages(doc, entries, "1 image(s) on page(s) 1 have no recorded source.") == 1
    text = " ".join(doc[1].get_text().split())
    for e in entries:
        assert " ".join(e.split()) in text, (e, text)
    # Measuring is unchanged: the same words, the same height.
    assert _measure(PASTED, 516, 9) == _measure(" ".join(PASTED.split()), 516, 9)
