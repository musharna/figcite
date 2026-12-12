"""`pdfgrab.crop` compared whole: the dict it returns, the PNG it writes, and
every refusal's exact message, on real PDFs.

Its tests checked that a file appeared, compared the frac rect with
`approx(rel=0.02)`, and matched refusals by a word, so the default dpi, the
dpi and rect boundaries, which rect corner is compared with which, the page
offset on a multi-page file, the last valid image index, the output folder's
parents and the rounding of `rect_points` went unread (issue #19: 17 of its
116 mutants survived).

Pixel sizes are chosen to be whole at the dpi used, so they are exact: a
144 x 216 pt page is 600 x 900 px at 300 dpi and 2 x 3 px at 1 dpi.
"""

import io
import math
import os

import pymupdf
import pytest
from PIL import Image

from figcite.pdfgrab import crop, list_images

FILLS = {1: (1, 0, 0), 2: (0, 1, 0), 3: (0, 0, 1)}  # each page a different colour
SIZES = {1: (144, 216), 2: (288, 360), 3: (216, 144)}  # and a different size


def _png(size, colour):
    b = io.BytesIO()
    Image.new("RGB", size, colour).save(b, "PNG")
    return b.getvalue()


@pytest.fixture
def pdf(tmp_path):
    """Three pages, each filled with its own colour, page 1 holding two images."""
    doc = pymupdf.open()
    for pno in (1, 2, 3):
        w, h = SIZES[pno]
        page = doc.new_page(width=w, height=h)
        page.draw_rect(page.rect, color=None, fill=FILLS[pno])
    first = doc[0]
    first.insert_image(
        pymupdf.Rect(10.14, 20.33, 70.46, 90.27),
        stream=_png((6, 7), "white"),
        keep_proportion=False,
    )
    first.insert_image(
        pymupdf.Rect(80.21, 100.62, 130.77, 200.18),
        stream=_png((5, 9), "black"),
        keep_proportion=False,
    )
    path = tmp_path / "paper.pdf"
    doc.save(path)
    doc.close()
    return path


def _read(png):
    with Image.open(png) as im:
        im.load()
        return im.mode, im.size, im.getpixel((im.width // 2, im.height // 2))


def test_the_whole_first_page_at_the_default_dpi(pdf, tmp_path):
    out = tmp_path / "whole.png"

    got = crop(pdf, 1, out)

    assert got == {
        "pdf": str(pdf),
        "page": 1,
        "rect_points": [0.0, 0.0, 144.0, 216.0],
        "dpi": 300,
        "pixels": [600, 900],
        "image_index": None,
    }
    # No alpha channel, the size reported, and page 1's red at its middle.
    assert _read(out) == ("RGB", (600, 900), (255, 0, 0))


@pytest.mark.parametrize("page", [2, 3])
def test_a_later_page_renders_that_page(pdf, tmp_path, page):
    out = tmp_path / f"p{page}.png"
    w, h = SIZES[page]

    got = crop(pdf, page, out, dpi=144)

    assert (got["page"], got["rect_points"], got["pixels"]) == (
        page,
        [0.0, 0.0, w, h],
        [2 * w, 2 * h],
    )
    assert _read(out) == ("RGB", (2 * w, 2 * h), tuple(255 * c for c in FILLS[page]))


@pytest.mark.parametrize("dpi", [0, -72])
def test_a_dpi_that_is_not_positive_is_refused_and_one_is_not(pdf, tmp_path, dpi):
    out = tmp_path / "bad.png"
    with pytest.raises(ValueError) as e:
        crop(pdf, 1, out, dpi=dpi)
    assert str(e.value) == f"dpi must be positive, not {dpi}"
    assert not out.exists()

    one = crop(pdf, 1, tmp_path / "one.png", dpi=1)
    assert (one["dpi"], one["pixels"]) == (1, [2, 3])
    assert _read(tmp_path / "one.png")[:2] == ("RGB", (2, 3))


@pytest.mark.parametrize(
    "rect",
    [
        (100, 10, 50, 200),  # x1 < x0, though y1 is above both x0 and y1
        (50, 10, 50, 200),  # x1 == x0
        (10, 60, 100, 60),  # y1 == y0
        (10, 100, 200, 50),  # y1 < y0, though x1 is above y0
    ],
)
def test_an_empty_or_inverted_rect_is_refused_by_its_own_rule(pdf, tmp_path, rect):
    """The message must be this rule's, not the off-page one a degenerate
    rect would trip next; a valid rect of the same numbers is accepted."""
    with pytest.raises(ValueError) as e:
        crop(pdf, 1, tmp_path / "x.png", rect=rect)
    assert str(e.value) == f"rect wants x0 < x1 and y0 < y1, got {rect}"

    x0, y0, x1, y1 = rect
    fixed = (min(x0, x1), min(y0, y1), max(x0, x1) + 1, max(y0, y1) + 1)
    assert crop(pdf, 1, tmp_path / "ok.png", rect=fixed)["rect_points"] == [float(v) for v in fixed]


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_a_non_finite_rect_is_refused_unless_an_image_is_chosen(pdf, tmp_path, bad):
    """`--image` takes the image's own box and ignores `--rect`, so a rect
    is checked only when it will be used."""
    rect = (0.0, bad, 50.0, 50.0)
    with pytest.raises(ValueError) as e:
        crop(pdf, 1, tmp_path / "x.png", rect=rect)
    assert str(e.value) == f"rect coordinates must be finite numbers, not {rect}"

    got = crop(pdf, 1, tmp_path / "img.png", rect=rect, image_index=0)
    assert got["rect_points"] == [10.1, 20.3, 70.5, 90.3]


def test_each_image_index_crops_that_image_and_the_next_is_refused(pdf, tmp_path):
    listed = list_images(pdf, 1)
    assert [im["bbox"] for im in listed] == [[10.1, 20.3, 70.5, 90.3], [80.2, 100.6, 130.8, 200.2]]

    for i, im in enumerate(listed):
        got = crop(pdf, 1, tmp_path / f"im{i}.png", image_index=i, dpi=72)
        assert (got["image_index"], got["rect_points"]) == (i, im["bbox"])

    for i in (2, -1):
        with pytest.raises(ValueError) as e:
            crop(pdf, 1, tmp_path / "x.png", image_index=i)
        assert str(e.value) == f"image index {i} out of range (2 images on page 1)"


def test_a_fractional_rect_is_exact_on_a_page_that_is_not_square(pdf, tmp_path):
    got = crop(pdf, 2, tmp_path / "f.png", rect=(0.25, 0.1, 0.75, 0.6), frac=True, dpi=72)

    # Page 2 is 288 x 360: x by the width, y by the height.
    assert got["rect_points"] == [72.0, 36.0, 216.0, 216.0]
    assert got["pixels"] == [144, 180]


def test_rect_points_are_rounded_to_one_place(pdf, tmp_path):
    got = crop(pdf, 1, tmp_path / "r.png", rect=(10.123, 20.456, 100.987, 200.444), dpi=72)

    assert got["rect_points"] == [10.1, 20.5, 101.0, 200.4]


def test_a_rect_off_the_page_is_refused_and_one_overhanging_it_is_not(pdf, tmp_path):
    with pytest.raises(ValueError) as e:
        crop(pdf, 1, tmp_path / "x.png", rect=(150, 0, 200, 50))
    assert str(e.value) == "rect (150, 0, 200, 50) lies outside page 1 ((0.0, 0.0, 144.0, 216.0))"

    over = crop(pdf, 1, tmp_path / "over.png", rect=(100, 0, 200, 50), dpi=72)
    assert over["rect_points"] == [100.0, 0.0, 200.0, 50.0]


def test_the_output_folder_and_its_parents_are_made(pdf, tmp_path):
    out = tmp_path / "a" / "b" / "c" / "fig.png"

    crop(pdf, 1, out, dpi=72)
    crop(pdf, 1, out.with_name("again.png"), dpi=72)  # the folder already exists

    assert sorted(p.name for p in out.parent.iterdir()) == ["again.png", "fig.png"]
    assert _read(out) == ("RGB", (144, 216), (255, 0, 0))


def test_a_relative_pdf_path_is_reported_absolute(pdf, tmp_path, monkeypatch):
    monkeypatch.chdir(pdf.parent)

    got = crop(pdf.name, 1, "rel.png", dpi=72)

    assert got["pdf"] == os.path.join(str(pdf.parent), pdf.name)
    assert (tmp_path / "rel.png").exists()


@pytest.mark.parametrize("page", [0, 4])
def test_a_page_outside_the_file_is_refused_and_the_last_is_not(pdf, tmp_path, page):
    with pytest.raises(ValueError) as e:
        crop(pdf, page, tmp_path / "x.png")
    assert str(e.value) == f"page {page} out of range (pdf has 3)"

    assert crop(pdf, 3, tmp_path / "last.png", dpi=72)["rect_points"] == [0.0, 0.0, 216.0, 144.0]
