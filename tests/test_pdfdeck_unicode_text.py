"""Text outside Latin-1 is drawn as itself on a PDF's captions and credits.

`pdfdeck` drew every caption and credit with PyMuPDF's built-in `helv`, which
`insert_textbox` writes as a simple font in a Latin-1 encoding: any other
character became "?". That is not an edge case: CrossRef page ranges carry an
en dash ("1–9"), titles carry Greek ("TGF-β"), quotes come curly, and
`pdfdeck`'s own credit for an unconfirmed figure and `Record.display()` for a
retracted one put an em dash in every such line. An author's name in Cyrillic
or Chinese came out as a row of question marks, which is a wrong citation.

The PDFs are real; text is read back from them with PyMuPDF's extractor.
"""

from __future__ import annotations

import pymupdf as fitz
import pytest

from figcite import pdfdeck
from figcite.provenance import Record

CASES = [
    "Alpha, A. (2019). TGF-β at dawn. Plant J 1: 1–9.",
    "“Quoted” title — with an em dash…",
    "Кузнецов, А. (2018). Ψ and ω.",
    "王小明 (2020). 植物 β 2020.",
]


def _drawn(text: str, *, fontname: str = "helv") -> str:
    doc = fitz.open()
    page = doc.new_page()
    pdfdeck._fit_textbox(page, fitz.Rect(48, 48, 560, 200), text, 9, fontname)
    return " ".join(page.get_text().split())


@pytest.mark.parametrize("text", CASES)
def test_a_credit_outside_latin_1_reads_back_as_written(text):
    assert _drawn(text) == text
    assert _drawn(text, fontname="hebo") == text


def test_latin_1_text_is_drawn_with_the_built_in_font_as_before():
    """Positive control: text Helvetica's simple encoding can carry is drawn as
    before, with the built-in font and nothing embedded."""
    doc = fitz.open()
    page = doc.new_page()
    text = "Ångström, Ü. (2001). Façade · naïve. 10.1/x"
    pdfdeck._fit_textbox(page, fitz.Rect(48, 48, 560, 200), text, 9)
    assert " ".join(page.get_text().split()) == text
    assert [(f[3], f[4]) for f in page.get_fonts()] == [("Helvetica", "helv")]


def test_the_unconfirmed_credit_and_a_caption_keep_their_dashes_on_the_page():
    """What `apply` itself writes: its own em dash, and an en dash in a cite."""
    rec = Record(doi="10.1/x", citation="Smith, J. (2020). Pages 1–9.", short_cite="Smith 2020–21")
    line = pdfdeck._credit_line(1, rec, allow_unconfirmed=False)
    doc = fitz.open()
    doc.new_page()
    pdfdeck._credits_pages(doc, [line], "")
    assert " ".join(doc[1].get_text().split()) == (
        "Image credits [1] SOURCE UNCONFIRMED — resolve with `figcite pending`"
    )

    page = doc.new_page()
    pdfdeck._caption(page, fitz.Rect(72, 72, 400, 300), pdfdeck._caption_text(1, rec, True))
    assert " ".join(page.get_text().split()) == "[1] Smith 2020–21 · doi:10.1/x"


def test_an_embedded_font_is_added_to_the_document_once():
    """The CJK fallback is about 3.5 MB: every page that needs it shares one copy."""
    doc = fitz.open()
    for _ in range(3):
        page = doc.new_page()
        pdfdeck._fit_textbox(page, fitz.Rect(48, 48, 560, 200), CASES[3], 9)
        pdfdeck._fit_textbox(page, fitz.Rect(48, 200, 560, 400), CASES[0], 9)
    fonts = {(f[0], f[3], f[4]) for p in doc for f in p.get_fonts()}
    assert {(name, ref) for _, name, ref in fonts} == {
        ("Droid Sans Fallback Regular", "figcite-cjk"),
        ("Nimbus Sans Regular", "figcite-helv"),
    }
    assert len(fonts) == 2, fonts  # one xref each, whatever the page count


def test_a_character_the_cjk_fallback_lacks_is_drawn_as_its_compatibility_form():
    """MuPDF's CJK fallback has no micro sign (U+00B5), so text that needs the
    fallback drew one as a NUL. It has the Greek mu that NFKC maps it to."""
    assert _drawn("5 µm 植物") == "5 μm 植物"  # U+03BC: what NFKC makes of U+00B5
    # Positive controls: without CJK the face has the micro sign itself, and
    # within Latin-1 nothing is substituted.
    assert _drawn("5 µm β") == "5 µm β"
    assert _drawn("5 µm") == "5 µm"


def _body_sizes(entry: str, size=(720, 405)) -> set[float]:
    doc = fitz.open()
    doc.new_page(width=size[0], height=size[1])
    pdfdeck._credits_pages(doc, [entry], "")
    return {
        round(span["size"], 1)
        for page in doc.pages(1)
        for block in page.get_text("dict")["blocks"]
        for line in block.get("lines", [])
        for span in line["spans"]
        if not span["text"].startswith("Image credits")
    }


def test_a_credit_drawn_in_the_cjk_fallback_is_measured_in_it():
    """`_measure` read Helvetica's widths while `_fit_textbox` drew the whole
    credit in the CJK fallback, whose Latin letters are wider ("Author," is
    30.2pt there and 29.0pt in Helvetica). The box was sized for fewer lines
    than the credit takes, so it was drawn stepped down to 8.5pt."""
    authors = " ".join(["Author,"] * 19)
    assert _body_sizes(f"[1] 王 {authors}") == {9.0}
    # Positive control: the same credit in Helvetica alone is drawn at 9pt.
    assert _body_sizes(f"[1] Wang {authors}") == {9.0}
