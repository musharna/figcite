"""Reproductions for the bugs behind this repo's open GitHub issues.

Only one issue is open: #19, the nightly mutation report. Its title on
2026-12-15 reads "0 surviving mutants (PARTIAL: mutmut aborted, 2431
unchecked)". The run it links (actions run 49456237581) shows why mutmut
aborted: mutmut's clean stats run of the suite failed on
`tests/test_property_fuzz.py::test_a_crop_is_a_nonempty_png_or_a_valueerror`,
whose falsifying example was

    page=1, rect=(0.0, 0.0, 1.0, 3.402823466385289e+38), frac=False, dpi=1

and `pdfgrab.crop` raised OverflowError ("in method 'fz_make_rect', argument 4
of type 'float'") from MuPDF's SWIG layer instead of the ValueError the
property promises. With the suite red, mutmut checked no mutant and the issue
reports 0 survivors over 2431 unchecked mutants: a broken gate that reads as
a clean one.

Root cause (figcite/pdfgrab.py:106-139): the guard refuses NaN and infinity
but not a finite coordinate past the range of a C float (about 3.4028e38).
MuPDF's rectangles are C floats, so `fitz.Rect(...) & pg.rect` overflows in
native code. With `frac=True` the coordinates are scaled by the page size
first, so a rect as small as 1e38 overflows too.

Every test here keeps its positive control (the valid crop still renders
exactly the pixels asked for, and the guard that already exists still
refuses) beside the assertion that reproduces the bug. The library-level
xfails name the exact exception the bug raises (`raises=`), so a test that
fails for any other reason, a broken positive control included, is a plain
failure and not an expected one.
"""

from __future__ import annotations

import io
import math

import pymupdf
import pytest
from PIL import Image

from figcite import cli, pdfgrab

# The page is 200 x 300 points: at 72 dpi one point is one pixel, so every
# expected pixel count below is read straight off the rect.
PAGE_W, PAGE_H = 200, 300

# The exact rect Hypothesis found in the nightly run that aborted mutmut.
# It is the double just above FLT_MAX (3.4028234663852886e+38), finite to
# Python and out of range to MuPDF.
NIGHTLY_RECT = (0.0, 0.0, 1.0, 3.402823466385289e38)


@pytest.fixture
def pdf(tmp_path):
    path = tmp_path / "paper.pdf"
    buf = io.BytesIO()
    Image.effect_noise((40, 20), 60).convert("RGB").save(buf, "PNG")
    doc = pymupdf.open()
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    page.insert_image(pymupdf.Rect(10, 10, 50, 30), stream=buf.getvalue())
    doc.save(str(path))
    doc.close()
    return path


def _png_size(path):
    with Image.open(path) as im:
        return list(im.size)


def _positive_controls(pdf, tmp_path, *, frac):
    """The valid path renders exactly the asked-for pixels, and the existing
    finiteness guard still answers ValueError (the contract the bug breaks)."""
    out = tmp_path / "ok.png"
    if frac:
        detail = pdfgrab.crop(pdf, 1, out, rect=(0.0, 0.0, 0.5, 0.5), frac=True, dpi=72)
        assert detail["pixels"] == [100, 150]
        assert detail["rect_points"] == [0.0, 0.0, 100.0, 150.0]
    else:
        detail = pdfgrab.crop(pdf, 1, out, rect=(0.0, 0.0, 10.0, 10.0), dpi=72)
        assert detail["pixels"] == [10, 10]
        assert detail["rect_points"] == [0.0, 0.0, 10.0, 10.0]
    assert _png_size(out) == detail["pixels"]

    inf_rect = (0.0, 0.0, 1.0, math.inf)
    with pytest.raises(ValueError) as exc:
        pdfgrab.crop(pdf, 1, tmp_path / "inf.png", rect=inf_rect, frac=frac, dpi=72)
    assert str(exc.value) == f"rect coordinates must be finite numbers, not {inf_rect}"


@pytest.mark.xfail(
    strict=True,
    raises=OverflowError,
    reason=(
        "issue #19: pdfgrab.crop lets a finite rect past C-float range reach MuPDF, "
        "which raises OverflowError (fz_make_rect) instead of ValueError; the fuzz "
        "property fails and the nightly mutmut run aborts"
    ),
)
@pytest.mark.parametrize(
    "rect, frac, dpi",
    [
        pytest.param(NIGHTLY_RECT, False, 1, id="nightly-falsifying-example"),
        pytest.param((-1e300, 0.0, 1.0, 10.0), False, 72, id="huge-negative-x0"),
        pytest.param((0.0, 0.0, 1.0, 1e38), True, 72, id="frac-scaled-past-float32"),
    ],
)
def test_crop_rect_past_float_range_is_a_valueerror(pdf, tmp_path, rect, frac, dpi):
    _positive_controls(pdf, tmp_path, frac=frac)

    out = tmp_path / "bad.png"
    with pytest.raises(ValueError) as exc:
        pdfgrab.crop(pdf, 1, out, rect=rect, frac=frac, dpi=dpi)
    assert str(rect) in str(exc.value)
    assert not out.exists()


@pytest.mark.xfail(
    strict=True,
    raises=pymupdf.mupdf.FzErrorLimit,
    reason=(
        "pdfgrab.crop checks only dpi > 0, so a dpi too large to render "
        "(--dpi 1000000) raises MuPDF's FzErrorLimit, not ValueError"
    ),
)
def test_crop_dpi_too_large_to_render_is_a_valueerror(pdf, tmp_path):
    # Found while reading the code path of issue #19: the same contract ("a
    # crop is a PNG or a ValueError"), one argument over. The fuzz property
    # draws dpi from -2..150 only, so it never asks.
    out = tmp_path / "ok.png"
    detail = pdfgrab.crop(pdf, 1, out, dpi=144)
    assert detail["pixels"] == [2 * PAGE_W, 2 * PAGE_H]
    assert _png_size(out) == [2 * PAGE_W, 2 * PAGE_H]
    with pytest.raises(ValueError) as exc:
        pdfgrab.crop(pdf, 1, tmp_path / "zero.png", dpi=0)
    assert str(exc.value) == "dpi must be positive, not 0"

    big = tmp_path / "big.png"
    with pytest.raises(ValueError):
        pdfgrab.crop(pdf, 1, big, dpi=1_000_000)
    assert not big.exists()


def _grab(pdf, out, rect, capsys):
    rc = cli.main(
        [
            "grab",
            str(pdf),
            "--page",
            "1",
            "--rect",
            rect,
            "--dpi",
            "72",
            "--doi",
            "10.1000/audit",
            "-o",
            str(out),
        ]
    )
    return rc, capsys.readouterr()


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason=(
        "issue #19 via the CLI: `figcite grab --rect 0,0,1,1e300` prints "
        "\"error: in method 'fz_make_rect', argument 4 of type 'float'\", "
        "which names nothing the user typed"
    ),
)
def test_grab_with_rect_past_float_range_names_the_rect(pdf, tmp_path, capsys, monkeypatch):
    monkeypatch.delenv(cli.TRACEBACK_ENV, raising=False)
    hint = f"  ({cli.TRACEBACK_ENV}=1 for the full traceback)\n"

    # Positive control, through the same command line: the guard that exists
    # names the rect the user typed. pytest.fail, not assert, so a broken
    # control is a real failure and not the expected AssertionError.
    rc, cap = _grab(pdf, tmp_path / "inf.png", "0,0,inf,10", capsys)
    want = "error: rect coordinates must be finite numbers, not (0.0, 0.0, inf, 10.0)\n" + hint
    if (rc, cap.err) != (1, want):
        pytest.fail(f"positive control broke: rc={rc} stderr={cap.err!r}")

    out = tmp_path / "bad.png"
    rc, cap = _grab(pdf, out, "0,0,1,1e300", capsys)
    if rc != 1 or out.exists():
        pytest.fail(f"crash path changed shape: rc={rc} wrote={out.exists()}")
    first = cap.err.splitlines()[0]
    assert first.startswith("error: rect ") and "(0.0, 0.0, 1.0, 1e+300)" in first, first
