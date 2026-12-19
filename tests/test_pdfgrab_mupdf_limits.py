"""The edges of the two MuPDF domains `pdfgrab.crop` now checks (issue #19).

tests/test_audit_issues.py pins values far past each edge; these pin the edges
themselves, so a check that is off by one row, one sample or one ulp fails
here. Each edge has its legitimate side (renders) beside its refused side
(ValueError), and the refused side is also put to MuPDF directly, so the test
fails if figcite's arithmetic and MuPDF's ever part ways.
"""

from __future__ import annotations

import math

import pymupdf
import pytest

from figcite import pdfgrab

PAGE_W, PAGE_H = 200, 300


@pytest.fixture
def pdf(tmp_path):
    path = tmp_path / "paper.pdf"
    doc = pymupdf.open()
    doc.new_page(width=PAGE_W, height=PAGE_H)
    doc.save(str(path))
    doc.close()
    return path


def test_rect_at_flt_max_renders_and_one_ulp_past_is_a_valueerror(pdf, tmp_path):
    flt_max = 3.4028234663852886e38  # C's FLT_MAX, exactly

    # The legitimate side: every coordinate at the edge of a C float reaches
    # MuPDF, which crops it to the page.
    out = tmp_path / "edge.png"
    detail = pdfgrab.crop(pdf, 1, out, rect=(-flt_max, -flt_max, flt_max, flt_max), dpi=72)
    assert detail["pixels"] == [PAGE_W, PAGE_H]
    assert out.exists()

    past = math.nextafter(flt_max, math.inf)
    for rect in [(0.0, 0.0, 1.0, past), (-past, 0.0, 1.0, 10.0)]:
        bad = tmp_path / "past.png"
        with pytest.raises(ValueError) as exc:
            pdfgrab.crop(pdf, 1, bad, rect=rect, dpi=72)
        assert str(exc.value) == (
            f"rect {rect} lies past MuPDF's coordinate range (+/-3.402823e+38 points)"
        )
        assert not bad.exists()
        # MuPDF itself refuses the same coordinate.
        with pytest.raises(OverflowError):
            pymupdf.Rect(*rect) & pymupdf.Rect(0, 0, PAGE_W, PAGE_H)

    # With frac the page size scales the fractions first: 1e38 of a 300 point
    # page is past the range, and the message says why a rect under FLT_MAX is.
    rect = (0.0, 0.0, 1.0, 1e38)
    with pytest.raises(ValueError) as exc:
        pdfgrab.crop(pdf, 1, tmp_path / "frac.png", rect=rect, frac=True, dpi=72)
    assert str(exc.value) == (
        f"rect {rect} lies past MuPDF's coordinate range"
        " (+/-3.402823e+38 points once scaled to the page)"
    )


def test_sample_limit_is_mupdfs_and_one_row_past_it_is_a_valueerror(pdf, tmp_path):
    limit = pymupdf.mupdf.FZ_MAX_SAMPLES  # 1 << 30 (fitz/color.h)

    # A clip 64 pixels wide and one row taller than MuPDF allows (MuPDF also
    # clamps each side to 2**24 pixels, so a one-pixel column cannot get
    # there). The zoom is a power of two, so every coordinate below is exact
    # in a C float and the pixel count is not at the mercy of rounding.
    zoom = 2**15
    dpi = 72 * zoom
    width = 64
    rows = limit // (3 * width) + 1
    assert width * (rows - 1) * 3 <= limit < width * rows * 3
    clip = (0.0, 0.0, (width - 0.5) / zoom, (rows - 0.5) / zoom)
    box = (pymupdf.Rect(clip) * pymupdf.Matrix(zoom, zoom)).round()
    assert (box.width, box.height) == (width, rows)

    out = tmp_path / "tall.png"
    with pytest.raises(ValueError) as exc:
        pdfgrab.crop(pdf, 1, out, rect=clip, dpi=dpi)
    assert str(exc.value) == (
        f"dpi {dpi} is too large to render: {width} x {rows} pixels passes MuPDF's"
        f" limit of {limit} samples; lower the dpi or crop a smaller rect"
    )
    assert not out.exists()

    doc = pymupdf.open(str(pdf))
    try:
        with pytest.raises(pymupdf.mupdf.FzErrorLimit):
            doc[0].get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip, alpha=False)
    finally:
        doc.close()


def test_a_render_of_exactly_the_sample_limit_is_allowed(pdf, tmp_path, monkeypatch):
    # The real limit is a 1 GiB pixmap, too large to render in a test; the
    # comparison is pinned on a small limit instead (10 x 10 RGB = 300).
    # raising=False: on code without the check the name is absent, and the
    # test then fails on the render it should have refused, not on setattr.
    monkeypatch.setattr(pdfgrab, "_MAX_SAMPLES", 10 * 10 * 3, raising=False)

    out = tmp_path / "at.png"
    detail = pdfgrab.crop(pdf, 1, out, rect=(0.0, 0.0, 10.0, 10.0), dpi=72)
    assert detail["pixels"] == [10, 10]
    assert out.exists()

    over = tmp_path / "over.png"
    with pytest.raises(ValueError) as exc:
        pdfgrab.crop(pdf, 1, over, rect=(0.0, 0.0, 10.0, 11.0), dpi=72)
    assert str(exc.value).startswith("dpi 72 is too large to render: 10 x 11 pixels")
    assert not over.exists()


def test_zoom_at_flt_max_renders_and_one_ulp_past_is_a_valueerror(pdf, tmp_path):
    # The zoom, dpi / 72, is a C float in MuPDF's matrix. At exactly FLT_MAX a
    # clip near C's smallest normal float is a 4 x 4 pixel render.
    flt_max = 3.4028234663852886e38
    tiny = (0.0, 0.0, 1e-38, 1e-38)
    out = tmp_path / "zoom.png"
    detail = pdfgrab.crop(pdf, 1, out, rect=tiny, dpi=72 * flt_max)
    assert detail["pixels"] == [4, 4]
    assert out.exists()

    dpi = math.nextafter(72 * flt_max, math.inf)
    assert dpi / 72 > flt_max
    bad = tmp_path / "past.png"
    with pytest.raises(ValueError) as exc:
        pdfgrab.crop(pdf, 1, bad, rect=tiny, dpi=dpi)
    assert str(exc.value) == f"dpi {dpi} is too large to render: the zoom passes MuPDF's range"
    assert not bad.exists()
    # MuPDF itself cannot take that zoom (its binding answers TypeError).
    doc = pymupdf.open(str(pdf))
    try:
        with pytest.raises(TypeError):
            doc[0].get_pixmap(matrix=pymupdf.Matrix(dpi / 72, dpi / 72), clip=tiny)
    finally:
        doc.close()
