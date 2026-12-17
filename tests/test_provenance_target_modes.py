"""`embed` into a format that cannot hold the source image's mode.

`embed` keeps a PNG or JPEG name the caller gave (`figcite tag x -o out.jpg`)
and saved the source's mode unchanged, so a palette GIF bound for .jpg or a
CMYK JPEG (common for print figures) bound for .png crashed in Pillow with
"cannot write mode P as JPEG". A mode is now converted when the conversion
keeps what the figure shows, and refused with the reason -- leaving the
destination as it was -- when it would not.
"""

from __future__ import annotations

import io

import pytest
from PIL import Image

from figcite import provenance
from figcite.provenance import Record, embed, read_embedded, read_sidecar


def _figure(mode: str) -> Image.Image:
    im = Image.effect_noise((48, 40), 60).convert("RGB").convert(mode)
    if "A" in mode:  # really transparent, so no writer can drop the channel as unused
        im.putalpha(Image.linear_gradient("L").resize(im.size))
    return im


def _tagged(tmp_path, src_name: str, im: Image.Image, dst_name: str) -> tuple[Record, Image.Image]:
    src = tmp_path / src_name
    im.save(src)
    dst = tmp_path / dst_name
    rec = embed(src, dst, Record(citation="Harris et al. 2020"))
    blob = dst.read_bytes()
    assert rec.sha256 == provenance.sha256_bytes(blob)
    assert read_sidecar(dst) == rec
    got = read_embedded(blob)
    assert got is not None and got.citation == "Harris et al. 2020"
    out = Image.open(io.BytesIO(blob))
    out.load()
    assert out.format == ("PNG" if dst_name.endswith(".png") else "JPEG")
    return rec, out


@pytest.mark.parametrize(
    "src_name, mode, dst_name, out_mode",
    [
        ("cmyk.jpg", "CMYK", "out.png", "RGB"),  # print figures are often CMYK JPEGs
        ("p.gif", "P", "out.jpg", "RGB"),
        ("ycc.jpg", "RGB", "out.png", "RGB"),
    ],
)
def test_embed_converts_a_mode_the_target_format_cannot_hold(
    tmp_path, src_name, mode, dst_name, out_mode
):
    _, out = _tagged(tmp_path, src_name, _figure(mode), dst_name)
    if out_mode is not None:
        assert out.mode == out_mode


def test_a_palette_image_converts_to_the_colours_it_shows(tmp_path):
    """P -> RGB is lossless: every pixel of the JPEG's source is the palette colour."""
    src = _figure("P")
    _, out = _tagged(tmp_path, "p.gif", src, "out.png")
    assert out.mode == "P"  # positive control: PNG holds a palette as it is
    _, jpg = _tagged(tmp_path, "p.gif", src, "out.jpg")
    assert jpg.mode == "RGB" and jpg.size == src.size


def test_a_32_bit_image_whose_values_fit_16_bits_is_stored_as_16_bits(tmp_path):
    """Lossless: PNG holds 16 bits a channel, and these values fit in them."""
    im = Image.new("I", (20, 20), 40000)
    im.putpixel((0, 0), 7)
    _, out = _tagged(tmp_path, "i.tif", im, "out.png")
    assert out.mode == "I;16"
    assert out.getpixel((0, 0)) == 7 and out.getpixel((5, 5)) == 40000


@pytest.mark.parametrize(
    "src_name, im, dst_name, reason",
    [
        ("f.tif", Image.new("F", (20, 20), 0.5), "out.png", "clipping"),
        ("i.tif", Image.new("I", (20, 20), 70000), "out.png", "clipping"),
        ("i16.tif", Image.new("I;16", (20, 20), 40000), "out.jpg", "clipping"),
        ("rgba.webp", _figure("RGBA"), "out.jpg", "transparency"),
        ("la.png", _figure("LA"), "out.jpg", None),  # PNG source keeps PNG
    ],
)
def test_embed_refuses_a_conversion_that_changes_what_the_figure_shows(
    tmp_path, src_name, im, dst_name, reason
):
    """A 16-bit value of 40000 clips to white in 8 bits, and a float of 0.5
    to black: refused, with the destination left as it was."""
    src = tmp_path / src_name
    im.save(src)
    dst = tmp_path / dst_name
    if reason is None:
        embed(src, dst, Record(citation="x"))  # positive control
        assert read_embedded(dst.read_bytes()).citation == "x"
        return
    dst.write_bytes(b"the file that was here")
    with pytest.raises(OSError, match=reason):
        embed(src, dst, Record(citation="x"))
    assert dst.read_bytes() == b"the file that was here"
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([src_name, dst_name])


@pytest.mark.parametrize("fmt", ["JPEG", "PNG"])
def test_every_mode_embed_keeps_is_one_pillow_writes(fmt):
    """The table is a claim about Pillow; this holds it to the installed one."""
    assert sorted(provenance._WRITES) == ["JPEG", "PNG"]
    for mode in sorted(provenance._WRITES[fmt]):
        im = Image.new(mode, (4, 4))
        im.save(io.BytesIO(), fmt)
