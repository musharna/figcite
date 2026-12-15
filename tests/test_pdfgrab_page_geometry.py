"""`pdfgrab.crop(image_index=...)` on pages whose geometry is not the plain
upright MediaBox: a rotated page and a CropBox.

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

from figcite.pdfgrab import crop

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
