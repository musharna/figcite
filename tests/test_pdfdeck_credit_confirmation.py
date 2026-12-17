"""A confirmed and an unconfirmed figure of one paper do not share a credit.

`pdfdeck.apply` numbers credits by what they will say, keyed on the DOI (or
citation, short cite, hash). But what a credit says also depends on whether
its record is confirmed: an unconfirmed one is withheld as "SOURCE
UNCONFIRMED", and with `allow_unconfirmed` is marked "[UNCONFIRMED]". The key
left that out, so the first figure of a DOI wrote the line for every figure
of it:

- unconfirmed first: the confirmed figure's caption read "[1] Real 2020 ·
  doi:..." over a credits page whose [1] read SOURCE UNCONFIRMED;
- confirmed first: the unconfirmed figure, a machine's guess, was counted
  into the confirmed credit's "(2 figures)", which is auto-citing a guess.

The PDF, the store and the matching are real: PyMuPDF writes and reads the
files under `tmp_path`, and each figure is filed in this test's own store
under the bytes `iter_pdf_images` reads back.
"""

from __future__ import annotations

import io

import pymupdf as fitz
import pytest
from PIL import Image, ImageDraw

from figcite import pdfdeck, store
from figcite.provenance import Record, dhash_bytes, sha256_bytes

DOI = "10.1234/shared.1"


@pytest.fixture(autouse=True)
def empty_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "MANIFEST", tmp_path / "manifest.jsonl")


def _png(seed: int) -> bytes:
    im = Image.new("RGB", (64, 48), (255, 255, 255))
    d = ImageDraw.Draw(im)
    for i in range(6):
        x, y = (seed * 7 + i * 11) % 56, (seed * 5 + i * 13) % 40
        d.rectangle([x, y, x + 8, y + 8], fill=(0, 0, 0))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _filed_pdf(path, records: list[Record]):
    """One figure per page, each filed in the store under the bytes read back."""
    doc = fitz.open()
    for i, _ in enumerate(records):
        doc.new_page().insert_image(fitz.Rect(72, 72, 288, 216), stream=_png(i + 1))
    doc.save(str(path))
    doc.close()
    with fitz.open(str(path)) as doc:
        for im, rec in zip(pdfdeck.iter_pdf_images(doc), records, strict=True):
            rec.sha256, rec.dhash = sha256_bytes(im["blob"]), dhash_bytes(im["blob"])
            store.put(rec)
    return path


def _guess() -> Record:
    return Record(
        doi=DOI,
        citation="Guess, G. (2020). A paper a machine picked.",
        short_cite="Guess 2020",
        confirmed=False,
    )


def _real() -> Record:
    return Record(
        doi=DOI,
        citation="Real, R. (2020). The paper it came from.",
        short_cite="Real 2020",
        confirmed=True,
    )


def _page_texts(path) -> list[str]:
    with fitz.open(str(path)) as doc:
        return [" ".join(p.get_text().split()) for p in doc]


@pytest.mark.parametrize("order", ["guess-first", "real-first"])
def test_a_confirmed_and_an_unconfirmed_figure_of_one_doi_are_credited_apart(tmp_path, order):
    records = [_guess(), _real()] if order == "guess-first" else [_real(), _guess()]
    pdf = _filed_pdf(tmp_path / "deck.pdf", records)
    out = tmp_path / "deck.cited.pdf"

    rep = pdfdeck.apply(pdf, out)

    real_n = 1 if order == "real-first" else 2
    guess_n = 3 - real_n
    real_line = f"[{real_n}] Real, R. (2020). The paper it came from. https://doi.org/{DOI}"
    guess_line = f"[{guess_n}] SOURCE UNCONFIRMED — resolve with `figcite pending`"
    expected = [real_line, guess_line] if real_n == 1 else [guess_line, real_line]
    assert rep["entries"] == expected
    by_page = {r["page"]: r["n"] for r in rep["rows"]}
    real_page = 1 if order == "real-first" else 2
    assert by_page == {real_page: real_n, 3 - real_page: guess_n}

    # Each caption points at a credit that says the same thing it does.
    texts = _page_texts(out)
    assert texts[real_page - 1] == f"[{real_n}] Real 2020 · doi:{DOI}"
    assert texts[2 - real_page] == f"[{guess_n}] source unconfirmed"


def test_two_confirmed_figures_of_one_doi_still_share_a_credit(tmp_path):
    """Positive control: the dedupe the key exists for still happens."""
    second = _real()
    second.citation = "Real, R. (2020). The paper it came from, Fig. 2."
    pdf = _filed_pdf(tmp_path / "deck.pdf", [_real(), second])

    rep = pdfdeck.apply(pdf, tmp_path / "deck.cited.pdf")

    assert rep["entries"] == [
        f"[1] Real, R. (2020). The paper it came from. https://doi.org/{DOI}  (2 figures)"
    ]
    assert [r["n"] for r in rep["rows"]] == [1, 1]


def test_allow_unconfirmed_keeps_the_unconfirmed_mark_off_the_confirmed_figure(tmp_path):
    """With the guess shown, its credit carries [UNCONFIRMED]; the confirmed
    figure of the same DOI must not be counted under that mark."""
    pdf = _filed_pdf(tmp_path / "deck.pdf", [_guess(), _real()])

    rep = pdfdeck.apply(pdf, tmp_path / "deck.cited.pdf", allow_unconfirmed=True)

    assert rep["entries"] == [
        f"[1] Guess, G. (2020). A paper a machine picked. https://doi.org/{DOI}  [UNCONFIRMED]",
        f"[2] Real, R. (2020). The paper it came from. https://doi.org/{DOI}",
    ]
