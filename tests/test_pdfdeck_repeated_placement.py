"""An image placed twice on a page is sized by its largest placement.

A PDF stores an image once and draws it wherever the page says; PowerPoint,
Keynote and LaTeX all reuse one image object for a picture shown twice (a
figure and its thumbnail in a navigation strip, say). `iter_pdf_images`
yields every placement, but `audit` and `apply` read only the first: when the
thumbnail was drawn first, a full-size figure with no recorded source was
called decorative, so the audit counted no "substantive but unsourced"
figure, `apply` named no page as missing a source, and a matched figure's
caption went under the thumbnail.

The PDFs, the store and the matching are real.
"""

from __future__ import annotations

import io

import pymupdf as fitz
import pytest
from PIL import Image

from figcite import pdfdeck, store
from figcite.provenance import Record, dhash_bytes, sha256_bytes

THUMB = fitz.Rect(20, 20, 50, 42)  # under half an inch each way
FULL = fitz.Rect(72, 100, 500, 420)  # about 6 x 4.4 inches


@pytest.fixture(autouse=True)
def empty_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "MANIFEST", tmp_path / "manifest.jsonl")


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (200, 30, 30)).save(buf, "PNG")
    return buf.getvalue()


def _pdf(path, placements):
    doc = fitz.open()
    page = doc.new_page()
    xref = 0
    for rect in placements:
        if xref:
            page.insert_image(rect, xref=xref)
        else:
            xref = page.insert_image(rect, stream=_png())
    doc.save(str(path))
    doc.close()
    return path


def _file(path):
    with fitz.open(str(path)) as doc:
        (im,) = pdfdeck.iter_pdf_images(doc)
    store.put(
        Record(
            sha256=sha256_bytes(im["blob"]),
            dhash=dhash_bytes(im["blob"]),
            doi="10.1/fig",
            short_cite="Fig 2020",
            citation="Fig, F. (2020). A figure.",
            confirmed=True,
        )
    )


@pytest.mark.parametrize("order", [(THUMB, FULL), (FULL, THUMB)], ids=["thumb-first", "full-first"])
def test_a_figure_also_shown_as_a_thumbnail_is_audited_by_its_full_size(tmp_path, order):
    pdf = _pdf(tmp_path / "deck.pdf", order)

    rep = pdfdeck.audit(pdf)

    assert (rep["pictures"], rep["untagged_substantive"]) == (1, 1)
    assert [(r["size_in"], r["decorative"]) for r in rep["rows"]] == [([5.93, 4.44], False)]

    out = pdfdeck.apply(pdf, tmp_path / "deck.cited.pdf")
    assert out["unsourced"] == 1
    with fitz.open(out["out"]) as cited:
        assert "1 image(s) on page(s) 1 have no recorded source." in " ".join(
            cited[1].get_text().split()
        )


def test_the_caption_goes_under_the_full_size_placement(tmp_path):
    pdf = _pdf(tmp_path / "deck.pdf", (THUMB, FULL))
    _file(pdf)

    rep = pdfdeck.apply(pdf, tmp_path / "deck.cited.pdf")

    assert rep["entries"] == ["[1] Fig, F. (2020). A figure. https://doi.org/10.1/fig"]
    with fitz.open(rep["out"]) as cited:
        words = [w for w in cited[0].get_text("words") if w[4] == "[1]"]
    assert len(words) == 1
    x0, y0 = words[0][:2]
    assert FULL.x0 <= x0 < FULL.x1 and FULL.y1 <= y0 < FULL.y1 + 20, words


def test_an_image_shown_only_small_is_still_decorative(tmp_path):
    """Positive control: two small placements leave the image decorative."""
    pdf = _pdf(tmp_path / "deck.pdf", (THUMB, fitz.Rect(60, 20, 90, 42)))

    rep = pdfdeck.audit(pdf)

    assert (rep["pictures"], rep["untagged_substantive"]) == (1, 0)
    assert [(r["size_in"], r["decorative"]) for r in rep["rows"]] == [([0.41, 0.31], True)]
    assert pdfdeck.apply(pdf, tmp_path / "deck.cited.pdf")["unsourced"] == 0


def test_a_long_thin_placement_is_not_small_though_it_is_the_smaller_by_area():
    """Decorative means every placement is small, not that the largest by
    area is: a 3 x 0.1 inch strip is not small, though a 0.9 inch square
    covers more of the page."""
    strip, square = fitz.Rect(0, 0, 216, 7.2), fitz.Rect(0, 100, 64.8, 164.8)

    r, w_in, h_in, decorative = pdfdeck._placement([strip, square], min_inches=1.0)

    assert (r, round(w_in, 2), round(h_in, 2), decorative) == (square, 0.9, 0.9, False)
    # Positive controls: either alone, and none at all.
    assert pdfdeck._placement([square], 1.0)[3] is True
    assert pdfdeck._placement([strip], 1.0)[3] is False
    assert pdfdeck._placement([], 1.0) == (None, 0.0, 0.0, False)
