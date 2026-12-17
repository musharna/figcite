"""Property tests for `figcite.pdfgrab`'s main invariants, on real PDFs.

1. An image crop is the image: on any page rotation, with or without a
   CropBox, for an image anywhere on, overhanging or off the page,
   `crop(image_index=i)` either writes exactly the visible part of image i
   (every pixel its colour) or refuses with a ValueError naming it.
2. `--frac` is `--rect` in fractions: the same region, rotated page or not.
3. Pixel size follows dpi: a crop of w x h points at d dpi is w*d/72 x h*d/72
   pixels, give or take MuPDF rounding each edge outward to a whole pixel
   (so never less, and less than two more).
4. `list_images` and `crop` agree on what "image i" is: the indexes are
   0..n-1, every one crops or is refused by name, and n is refused.
5. `discover_doi` finds a DOI placed in any ONE of its sources and names that
   source exactly; with DOIs in two sources the earlier source in its search
   order wins; and a DOI only past `scan_pages` is not found.

Every PDF is built with PyMuPDF and read back from disk: no fixture stands in
for the library. Examples are bounded so the suite stays fast.
"""

import io
import tempfile
from pathlib import Path

import pymupdf
import pytest
from hypothesis import HealthCheck, assume, example, given, settings
from hypothesis import strategies as st
from PIL import Image

from figcite.crossref import find_dois
from figcite.pdfgrab import crop, discover_doi, list_images

RED = (255, 0, 0)
PAGE_W, PAGE_H = 300, 200


def _bounded(n):
    return settings(
        max_examples=n,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow],
    )


def _png(colour, size=(8, 4)):
    b = io.BytesIO()
    Image.new("RGB", size, colour).save(b, "PNG")
    return b.getvalue()


def _colours(path):
    with Image.open(path) as im:
        rgb = im.convert("RGB")
        return rgb.size, {c for _, c in rgb.getcolors(rgb.width * rgb.height)}


# Integer point coordinates keep every image edge on a pixel boundary at the
# dpi used, so "every pixel is the image's colour" is exact, not approximate.
coord_x = st.integers(-120, PAGE_W + 120)
coord_y = st.integers(-120, PAGE_H + 120)
image_rect = st.tuples(coord_x, coord_y, st.integers(4, 80), st.integers(4, 80)).map(
    lambda t: (t[0], t[1], t[0] + t[2], t[1] + t[3])
)
rotation = st.sampled_from([0, 90, 180, 270])
cropbox = st.none() | st.just((40, 30, 260, 180))


def _page_pdf(path, rot, cbox, rects):
    doc = pymupdf.open()
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    for r in rects:
        page.insert_image(pymupdf.Rect(*r), stream=_png(RED), keep_proportion=False)
    if cbox:
        page.set_cropbox(pymupdf.Rect(*cbox))
    page.set_rotation(rot)
    doc.save(path)
    doc.close()
    return path


def _expected_visible(rect, rot, cbox):
    """The part of `rect` (unrotated MediaBox points) the reader sees, in the
    rotated, CropBox-relative space `page.rect` uses -- worked out by hand
    rather than through the library under test."""
    x0, y0, x1, y1 = rect
    cx0, cy0, cx1, cy1 = cbox or (0, 0, PAGE_W, PAGE_H)
    # Clip to the visible box, then shift its origin to (0, 0).
    x0, y0, x1, y1 = max(x0, cx0), max(y0, cy0), min(x1, cx1), min(y1, cy1)
    if x0 >= x1 or y0 >= y1:
        return None
    w, h = cx1 - cx0, cy1 - cy0
    x0, x1, y0, y1 = x0 - cx0, x1 - cx0, y0 - cy0, y1 - cy0
    # A PDF's /Rotate turns the page clockwise.
    if rot == 0:
        return (x0, y0, x1, y1)
    if rot == 90:
        return (h - y1, x0, h - y0, x1)
    if rot == 180:
        return (w - x1, h - y1, w - x0, h - y0)
    return (y0, w - x1, y1, w - x0)  # 270


@_bounded(60)
@example(rect=(110, 110, 150, 130), rot=90, cbox=None)  # issue: blank crop on /Rotate 90
@example(rect=(400, 300, 440, 320), rot=0, cbox=None)  # wholly off the page
@example(rect=(280, 180, 320, 220), rot=270, cbox=(40, 30, 260, 180))  # overhangs
@given(rect=image_rect, rot=rotation, cbox=cropbox)
def test_an_image_crop_is_exactly_the_visible_image_or_refused(rect, rot, cbox):
    with tempfile.TemporaryDirectory() as d:
        pdf = _page_pdf(Path(d) / "p.pdf", rot, cbox, [rect])
        out = Path(d) / "fig.png"
        visible = _expected_visible(rect, rot, cbox)
        if visible is None:
            with pytest.raises(ValueError, match=r"^image 0 at \[.*\] lies outside page 1 \("):
                crop(pdf, 1, out, image_index=0, dpi=72)
            assert not out.exists()
            return
        got = crop(pdf, 1, out, image_index=0, dpi=72)
        size, colours = _colours(out)
        vw, vh = visible[2] - visible[0], visible[3] - visible[1]
        assert size == (vw, vh), (got, visible)
        assert colours == {RED}, (
            f"crop of image at {rect} (rot {rot}, cbox {cbox}) is not the image"
        )
        # The recorded rect, clipped to the page, is the visible image.
        r = pymupdf.Rect(got["rect_points"])
        with pymupdf.open(pdf) as doc:
            assert tuple(r & doc[0].rect) == tuple(float(v) for v in visible)


# Two distinct twentieths of the page, in order: an empty or inverted rect is
# refused before any of this applies (tests/test_crop_contract.py).
span = st.lists(st.integers(0, 20), min_size=2, max_size=2, unique=True).map(
    lambda p: (min(p) / 20, max(p) / 20)
)


@_bounded(40)
@given(xs=span, ys=span, rot=rotation, cbox=cropbox)
def test_frac_is_rect_in_fractions_of_the_page(xs, ys, rot, cbox):
    (x0, x1), (y0, y1) = xs, ys
    with tempfile.TemporaryDirectory() as d:
        pdf = _page_pdf(Path(d) / "p.pdf", rot, cbox, [(110, 110, 150, 130)])
        with pymupdf.open(pdf) as doc:
            pr = doc[0].rect
        by_frac = crop(pdf, 1, Path(d) / "f.png", rect=(x0, y0, x1, y1), frac=True, dpi=72)
        points = (pr.x0 + x0 * pr.width, pr.y0 + y0 * pr.height)
        points += (pr.x0 + x1 * pr.width, pr.y0 + y1 * pr.height)
        by_rect = crop(pdf, 1, Path(d) / "r.png", rect=points, dpi=72)
        assert by_frac["rect_points"] == by_rect["rect_points"]
        assert by_frac["pixels"] == by_rect["pixels"]
        assert (Path(d) / "f.png").read_bytes() == (Path(d) / "r.png").read_bytes()


@_bounded(40)
@example(x0=0, y0=0, w=PAGE_W, h=PAGE_H, dpi=300)
@example(x0=10, y0=10, w=1, h=1, dpi=1)
@given(
    x0=st.integers(0, PAGE_W - 1),
    y0=st.integers(0, PAGE_H - 1),
    w=st.integers(1, PAGE_W),
    h=st.integers(1, PAGE_H),
    dpi=st.integers(1, 400),
)
def test_pixel_size_follows_dpi(x0, y0, w, h, dpi):
    w, h = min(w, PAGE_W - x0), min(h, PAGE_H - y0)
    with tempfile.TemporaryDirectory() as d:
        pdf = _page_pdf(Path(d) / "p.pdf", 0, None, [])
        got = crop(pdf, 1, Path(d) / "c.png", rect=(x0, y0, x0 + w, y0 + h), dpi=dpi)
        pw, ph = got["pixels"]
        # Each edge rounds outward to a whole pixel (with a small tolerance
        # MuPDF allows for float error), so up to one extra pixel per edge.
        assert w * dpi / 72 - 0.01 <= pw < w * dpi / 72 + 2, (got, w, h)
        assert h * dpi / 72 - 0.01 <= ph < h * dpi / 72 + 2, (got, w, h)
        if (w * dpi) % 72 == 0 and (x0 * dpi) % 72 == 0:
            assert pw == w * dpi // 72, got  # edges on whole pixels: exact
        if (h * dpi) % 72 == 0 and (y0 * dpi) % 72 == 0:
            assert ph == h * dpi // 72, got
        assert got["dpi"] == dpi
        assert got["rect_points"] == [float(x0), float(y0), float(x0 + w), float(y0 + h)]
        with Image.open(Path(d) / "c.png") as im:
            assert list(im.size) == got["pixels"]


@_bounded(30)
@given(rects=st.lists(image_rect, min_size=0, max_size=4), rot=rotation)
def test_every_listed_image_crops_or_is_refused_by_name(rects, rot):
    with tempfile.TemporaryDirectory() as d:
        pdf = _page_pdf(Path(d) / "p.pdf", rot, None, rects)
        listed = list_images(pdf, 1)
        assert [im["index"] for im in listed] == list(range(len(rects)))
        for i, _ in enumerate(listed):
            out = Path(d) / f"{i}.png"
            try:
                got = crop(pdf, 1, out, image_index=i, dpi=72)
            except ValueError as e:
                assert str(e).startswith(f"image {i} at ["), e
                assert not out.exists()
                continue
            assert got["image_index"] == i
            assert _colours(out)[1] <= {RED} | {(255, 255, 255)}
        with pytest.raises(ValueError) as e:
            crop(pdf, 1, Path(d) / "n.png", image_index=len(rects), dpi=72)
        assert str(e.value) == (
            f"image index {len(rects)} out of range ({len(rects)} images on page 1)"
        )


# ------------------------------------------------------------- discover_doi

doi = st.builds(
    lambda reg, suffix: f"10.{reg}/{suffix}",
    st.integers(1000, 99999),
    st.from_regex(r"[a-z][a-z0-9]{0,5}(\.[a-z0-9]{1,6}){0,2}", fullmatch=True),
)

# In discover_doi's search order. Each writes `value` into one source.
SOURCES = [
    "pdf metadata field 'doi'",
    "pdf metadata field 'subject'",
    "pdf metadata field 'keywords'",
    "pdf metadata field 'title'",
    "pdf metadata field 'producer'",
    "pdf XMP packet",
    "text of page 1",
    "text of page 2",
]
PAST_SCAN = "text of page 3"


def _doi_pdf(path, placed):
    """A three-page PDF with each {source: doi} written where it says."""
    doc = pymupdf.open()
    for _ in range(3):
        doc.new_page()
    meta = {}
    for source, value in placed.items():
        if source.startswith("pdf metadata field "):
            key = source.split("'")[1]
            if key != "doi":
                meta[key] = f"see doi:{value}"
        elif source == "pdf XMP packet":
            doc.set_xml_metadata(
                '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
                'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
                '<rdf:Description xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/">'
                f"<prism:doi>{value}</prism:doi></rdf:Description></rdf:RDF></x:xmpmeta>"
            )
        else:
            n = int(source.rsplit(" ", 1)[1])
            doc[n - 1].insert_text((72, 72), f"doi:{value}", fontsize=9)
    doc.set_metadata(meta or {"author": "nobody"})
    if "pdf metadata field 'doi'" in placed:
        kind, ref = doc.xref_get_key(-1, "Info")
        doc.xref_set_key(
            int(ref.split()[0]), "doi", pymupdf.get_pdf_str(placed["pdf metadata field 'doi'"])
        )
    doc.save(path)
    doc.close()
    return path


@_bounded(60)
@given(value=doi, source=st.sampled_from(SOURCES + [PAST_SCAN]))
def test_a_doi_in_any_one_source_is_found_and_named(value, source):
    assume(find_dois(value) == [value])
    with tempfile.TemporaryDirectory() as d:
        pdf = _doi_pdf(Path(d) / "p.pdf", {source: value})
        got = discover_doi(pdf)
    if source == PAST_SCAN:
        assert got == (None, "no DOI in metadata, XMP, or the first 2 pages of text")
    else:
        assert got == (value, source)


@_bounded(40)
@given(
    first=doi,
    second=doi,
    pair=st.lists(st.sampled_from(SOURCES), min_size=2, max_size=2, unique=True),
)
def test_the_earlier_source_wins(first, second, pair):
    assume(find_dois(first) == [first] and find_dois(second) == [second])
    assume(first.lower() != second.lower())
    early, late = sorted(pair, key=SOURCES.index)
    with tempfile.TemporaryDirectory() as d:
        pdf = _doi_pdf(Path(d) / "p.pdf", {early: first, late: second})
        assert discover_doi(pdf) == (first, early)
