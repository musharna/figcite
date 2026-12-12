"""`pdfgrab.list_images` compared whole, on a real three-page PDF.

`figcite images` prints this list, and `figcite grab --image N` takes its
`index`. Its tests asked only whether page 1 was in range and that a page with
no images gives `[]`, so no key, value, rounding, page offset or the xrefs
flag was read (issue #19: 34 of its 45 mutants survived).

Expected values come from what the fixture put on each page (the rect the
image was placed in, its pixel size, and the xref `insert_image` returned),
not from PyMuPDF's own image listing, which is what the function reads.
"""

import io

import pymupdf
import pytest
from PIL import Image

from figcite import pdfgrab
from figcite.pdfgrab import list_images

# Placed with keep_proportion=False so the bbox IS the rect. Coordinates are
# chosen so rounding to 1 place, 2 places and 0 places all differ.
PLACED = {
    1: [((20.27, 30.44, 220.66, 170.13), (30, 20))],
    2: [
        ((40.33, 50.61, 140.82, 120.27), (17, 11)),
        ((100.04, 300.36, 350.71, 550.88), (9, 7)),
    ],
    3: [],
}
ROUNDED = {
    (20.27, 30.44, 220.66, 170.13): [20.3, 30.4, 220.7, 170.1],
    (40.33, 50.61, 140.82, 120.27): [40.3, 50.6, 140.8, 120.3],
    (100.04, 300.36, 350.71, 550.88): [100.0, 300.4, 350.7, 550.9],
}


def _png(size, colour):
    b = io.BytesIO()
    Image.new("RGB", size, colour).save(b, "PNG")
    return b.getvalue()


@pytest.fixture
def pdf(tmp_path):
    """(path, {page: expected list})"""
    doc = pymupdf.open()
    expected = {}
    colours = iter(["red", "green", "blue"])
    for pno in (1, 2, 3):
        page = doc.new_page(width=400, height=600)
        rows = []
        for i, (rect, size) in enumerate(PLACED[pno]):
            xref = page.insert_image(
                pymupdf.Rect(*rect), stream=_png(size, next(colours)), keep_proportion=False
            )
            rows.append(
                {
                    "index": i,
                    "xref": xref,
                    "bbox": ROUNDED[rect],
                    "width": size[0],
                    "height": size[1],
                }
            )
        expected[pno] = rows
    path = tmp_path / "three.pdf"
    doc.save(path)
    doc.close()
    return path, expected


def test_every_page_is_listed_whole(pdf):
    path, expected = pdf
    assert expected[2][0]["xref"] != expected[2][1]["xref"]  # the fixture can tell them apart

    for page in (1, 2, 3):
        assert list_images(path, page) == expected[page], page


def test_the_last_page_is_in_range_and_the_next_is_not(pdf):
    """Positive control and refusal in one: page 3 of 3 lists, 0 and 4 do not."""
    path, expected = pdf

    assert list_images(str(path), 3) == []
    assert list_images(str(path), 1) == expected[1]
    for page in (0, 4):
        with pytest.raises(ValueError) as e:
            list_images(path, page)
        assert str(e.value) == f"page {page} out of range (pdf has 3)"


def test_an_image_with_no_bbox_is_listed_with_none(pdf, monkeypatch):
    """PyMuPDF always reports a bbox today; the function promises None when
    it does not, so a stand-in for the page's listing is the only way there.
    It also records the flag the listing was asked with: without `xrefs=True`
    PyMuPDF leaves `xref` out."""
    path, _ = pdf
    calls = []

    def listing(self, *a, **k):
        calls.append((self.number, a, k))
        return [
            {"bbox": None, "xref": 11, "width": 3, "height": 4},
            {"xref": 12, "width": 5, "height": 6},
            {"bbox": (1.26, 2.0, 3.0, 4.0), "xref": 13, "width": 7, "height": 8},
        ]

    monkeypatch.setattr(pymupdf.Page, "get_image_info", listing)

    assert pdfgrab.list_images(path, 2) == [
        {"index": 0, "xref": 11, "bbox": None, "width": 3, "height": 4},
        {"index": 1, "xref": 12, "bbox": None, "width": 5, "height": 6},
        {"index": 2, "xref": 13, "bbox": [1.3, 2.0, 3.0, 4.0], "width": 7, "height": 8},
    ]
    assert calls == [(1, (), {"xrefs": True})]
