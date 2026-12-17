"""`pdfgrab.crop(image_index=...)` on pages whose geometry is not the plain
upright MediaBox: a rotated page, a CropBox, and an image drawn off the page.

`get_image_info` reports an image's bbox in the page's UNROTATED space, while
`get_pixmap(clip=...)`, `page.rect`, `--rect` and `--frac` all work in the
rotated space the reader sees. On a /Rotate 90, 180 or 270 page (a landscape
figure or table set sideways in a portrait paper) the crop rendered whatever
lay at the unrotated coordinates instead of the figure, and reported success
with the figure's DOI attached.

Every page here is white with one solid red image on it, so a crop of the
image is red in every pixel and a crop of anything else is not.
"""

import io

import pymupdf
import pytest
from PIL import Image

from figcite.pdfgrab import crop, list_images

RED = (255, 0, 0)

# A 300 x 200 pt page with a 40 x 20 pt image at (110, 110). Where that image
# appears once the page is turned, in the rotated (displayed) space, worked out
# by hand: a quarter turn clockwise maps (x, y) to (200 - y, x).
UPRIGHT = (110.0, 110.0, 150.0, 130.0)
SHOWN_AT = {
    0: [110.0, 110.0, 150.0, 130.0],
    90: [70.0, 110.0, 90.0, 150.0],
    180: [150.0, 70.0, 190.0, 90.0],
    270: [110.0, 150.0, 130.0, 190.0],
}


def _png(size, colour):
    b = io.BytesIO()
    Image.new("RGB", size, colour).save(b, "PNG")
    return b.getvalue()


def _pdf(path, rotation=0, cropbox=None, extra_images=()):
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=200)
    page.insert_image(pymupdf.Rect(*UPRIGHT), stream=_png((8, 4), RED), keep_proportion=False)
    for r in extra_images:
        page.insert_image(pymupdf.Rect(*r), stream=_png((8, 4), RED), keep_proportion=False)
    if cropbox:
        page.set_cropbox(pymupdf.Rect(*cropbox))
    page.set_rotation(rotation)
    doc.save(path)
    doc.close()
    return path


def _colours(png):
    with Image.open(png) as im:
        rgb = im.convert("RGB")
        return rgb.size, {c for _, c in rgb.getcolors(rgb.width * rgb.height)}


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_an_image_crop_on_a_rotated_page_is_the_image(tmp_path, rotation):
    pdf = _pdf(tmp_path / "p.pdf", rotation)
    out = tmp_path / "fig.png"

    got = crop(pdf, 1, out, image_index=0, dpi=72)

    w, h = (40, 20) if rotation in (0, 180) else (20, 40)
    assert got["pixels"] == [w, h], got
    assert _colours(out) == ((w, h), {RED}), f"rotation {rotation}: crop is not the image"
    assert got["rect_points"] == SHOWN_AT[rotation], got

    # Positive control: the rect `grab` reports for the image reproduces the
    # same crop through --rect, the path that was always right.
    again = tmp_path / "again.png"
    by_rect = crop(pdf, 1, again, rect=tuple(got["rect_points"]), dpi=72)
    assert by_rect["pixels"] == [w, h]
    assert _colours(again) == ((w, h), {RED})


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_an_image_crop_on_a_rotated_cropped_page_is_the_image(tmp_path, rotation):
    # A CropBox moves the origin as well; the two must compose.
    pdf = _pdf(tmp_path / "p.pdf", rotation, cropbox=(100, 100, 250, 180))
    out = tmp_path / "fig.png"

    crop(pdf, 1, out, image_index=0, dpi=72)

    size = (40, 20) if rotation in (0, 180) else (20, 40)
    assert _colours(out) == (size, {RED}), f"rotation {rotation}: crop is not the image"


def test_an_image_wholly_off_the_page_is_refused_by_name(tmp_path):
    # Producers do leave images outside the visible page. MuPDF raised a raw
    # FzErrorArgument ("Invalid bandwriter header dimensions/setup") for one,
    # the failure issue #11 removed for an off-page --rect.
    pdf = _pdf(
        tmp_path / "p.pdf",
        extra_images=[(400, 300, 440, 320), (280, 180, 320, 220)],
    )
    assert [im["bbox"] for im in list_images(pdf, 1)] == [
        list(UPRIGHT),
        [400.0, 300.0, 440.0, 320.0],
        [280.0, 180.0, 320.0, 220.0],
    ]
    out = tmp_path / "off.png"

    with pytest.raises(ValueError) as e:
        crop(pdf, 1, out, image_index=1, dpi=72)
    assert str(e.value) == (
        "image 1 at [400.0, 300.0, 440.0, 320.0] lies outside page 1 ((0.0, 0.0, 300.0, 200.0))"
    )
    assert not out.exists(), "a refused crop still wrote an image"

    # Positive controls: the image on the page, and the one overhanging its
    # corner, still crop (the overhang to the part that is on the page).
    on = crop(pdf, 1, tmp_path / "on.png", image_index=0, dpi=72)
    assert _colours(tmp_path / "on.png") == ((40, 20), {RED})
    assert on["rect_points"] == list(UPRIGHT)
    edge = crop(pdf, 1, tmp_path / "edge.png", image_index=2, dpi=72)
    assert _colours(tmp_path / "edge.png") == ((20, 20), {RED})
    assert edge["rect_points"] == [280.0, 180.0, 320.0, 220.0]
