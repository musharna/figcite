"""A transparent figure stays transparent when figcite tags it.

`embed` converts a format that cannot carry figcite's record (WebP, TIFF,
GIF, BMP) to PNG through `embed_image`, which converted every image to RGB
first. PNG holds an alpha channel, but RGB has none, so a WebP or TIFF
figure with a transparent background came out with that background opaque
black: on a white slide, a black box around the plot (found from
`embed_image`'s surviving mutant `convert(None)`, issue #19, which kept the
alpha and was not caught because no test tagged an image that had one).
"""

from __future__ import annotations

import pytest
from PIL import Image

from figcite.provenance import Record, embed, read_embedded

RED = (200, 30, 30, 255)
CLEAR = (0, 0, 0, 0)


def _figure() -> Image.Image:
    """A red square on a fully transparent background."""
    im = Image.new("RGBA", (20, 20), CLEAR)
    for x in range(5, 15):
        for y in range(5, 15):
            im.putpixel((x, y), RED)
    return im


def _pixels(path):
    with Image.open(path) as im:
        rgba = im.convert("RGBA")
        return rgba.getpixel((0, 0)), rgba.getpixel((10, 10))


@pytest.mark.parametrize(
    "fmt,ext,opts",
    [("WEBP", "webp", {"lossless": True}), ("TIFF", "tif", {}), ("GIF", "gif", {})],
)
def test_a_transparent_background_is_still_transparent_after_tagging(tmp_path, fmt, ext, opts):
    src = tmp_path / f"fig.{ext}"
    _figure().save(src, fmt, **opts)
    assert _pixels(src) == (CLEAR, RED), "the fixture itself must be transparent"

    rec = embed(src, tmp_path / f"out.{ext}", Record(citation="Ng (2020).", confirmed=True))

    out = tmp_path / "out.png"
    corner, middle = _pixels(out)
    assert corner[3] == 0, f"the transparent background came out as {corner}"
    assert middle == RED
    # ...and it is still a tagged file: the record reads back from it.
    back = read_embedded(out.read_bytes())
    assert back is not None and back.citation == "Ng (2020)." and back.sha256 == rec.sha256


def test_an_opaque_figure_is_written_as_plain_rgb(tmp_path):
    """Positive control: a figure with no transparency gains no alpha
    channel, so its PNG is what it was before this change."""
    src = tmp_path / "fig.bmp"
    Image.new("RGB", (20, 20), (10, 120, 200)).save(src, "BMP")

    embed(src, tmp_path / "out.bmp", Record(citation="Ng (2020)."))

    with Image.open(tmp_path / "out.png") as im:
        assert im.mode == "RGB"
        assert im.getpixel((0, 0)) == (10, 120, 200)
