"""The edges of the MuPDF domains `pdfgrab.crop` now checks (issue #19).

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


def test_crop_edge_at_mupdfs_pixel_limit_renders_and_past_it_is_a_valueerror(pdf, tmp_path):
    # MuPDF clamps pixel coordinates to +/- 2**24 (fz_round_rect). The zoom
    # 2**17 puts the point x = 128 exactly on that edge, and every coordinate
    # below is exact in a C float. A zoom far under FLT_MAX (the check above)
    # and a pixmap far under FZ_MAX_SAMPLES still reach it: it is the product,
    # clip times zoom, that MuPDF clamps. (Review of PR #180.)
    limit = 2**24
    zoom = 2**17
    dpi = 72 * zoom
    row = 2.0**-17  # one pixel tall

    # The legitimate side: a 64 x 1 crop whose right edge is pixel 2**24.
    out = tmp_path / "edge.png"
    detail = pdfgrab.crop(pdf, 1, out, rect=(128 - 2.0**-11, 0.0, 128.0, row), dpi=dpi)
    assert detail["pixels"] == [64, 1]
    assert out.exists()

    doc = pymupdf.open(str(pdf))
    try:
        page = doc[0]
        m = pymupdf.Matrix(zoom, zoom)
        # Two pixels further, MuPDF cuts the crop short at 2**24 and renders
        # 64 columns where 66 were asked for ...
        past = (128 - 2.0**-11, 0.0, 128 + 2.0**-16, row)
        assert (pymupdf.Rect(past) * m).round().x1 == limit
        assert page.get_pixmap(matrix=m, clip=past, alpha=False).width == 64
        # ... and wholly past it, both edges clamp to 2**24: a 0-pixel-wide
        # pixmap that MuPDF's PNG writer refuses.
        beyond = (129.0, 0.0, 130.0, row)
        empty = page.get_pixmap(matrix=m, clip=beyond, alpha=False)
        assert empty.width == 0
        with pytest.raises(pymupdf.mupdf.FzErrorArgument):
            empty.save(str(tmp_path / "empty.png"))
    finally:
        doc.close()

    for rect, edge in [(past, "1.677722e+07"), (beyond, "1.703936e+07")]:
        bad = tmp_path / "past.png"
        with pytest.raises(ValueError) as exc:
            pdfgrab.crop(pdf, 1, bad, rect=rect, dpi=dpi)
        assert str(exc.value) == (
            f"dpi {dpi} is too large to render: the crop reaches pixel {edge},"
            f" past MuPDF's limit of {limit}; lower the dpi or crop a smaller rect"
        )
        assert not bad.exists()


def test_a_crop_of_no_pixels_is_a_valueerror_and_one_of_a_pixel_renders(pdf, tmp_path):
    """The lower limit: a rect with area in points that rounds to no pixels.

    Each refused crop is 0 pixels in one direction only or in both, and MuPDF's
    own pixmap of it is asked too, so the test fails if figcite's rounding and
    MuPDF's part ways. The legitimate side is the same corner, a pixel large.
    """
    for rect, pixels, size in [
        ((10, 10, 10.0005, 10.0005), (0, 0), "0.0005 x 0.0005"),
        ((10, 10, 10.0005, 60), (0, 50), "0.0005 x 50"),
        ((10, 10, 60, 10.0005), (50, 0), "50 x 0.0005"),
    ]:
        doc = pymupdf.open(str(pdf))
        try:
            pix = doc[0].get_pixmap(clip=pymupdf.Rect(*rect), alpha=False)
            assert (pix.width, pix.height) == pixels
        finally:
            doc.close()

        out = tmp_path / "none.png"
        with pytest.raises(ValueError) as exc:
            pdfgrab.crop(pdf, 1, out, rect=rect, dpi=72)
        assert str(exc.value) == (
            f"the crop is {size} pixels at dpi 72, too small to render;"
            " raise the dpi or crop a larger rect"
        )
        assert not out.exists()

    out = tmp_path / "one.png"
    assert pdfgrab.crop(pdf, 1, out, rect=(10, 10, 10.5, 10.5), dpi=72)["pixels"] == [1, 1]
    # ...and the refusal's advice works: the thin strip renders at a higher dpi.
    detail = pdfgrab.crop(pdf, 1, out, rect=(10, 10, 10.0005, 11), dpi=7200)
    assert detail["pixels"] == [1, 100]
