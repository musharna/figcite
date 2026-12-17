"""A transparent figure's preview is drawn on white, not on black.

`thumbnail` made its preview with `convert("RGB")`, which drops alpha and
keeps whatever colour sits under it. For a figure saved with a transparent
background -- matplotlib's `savefig(transparent=True)`, a snip of a web page
with a transparent PNG -- that colour is usually black, so a black-on-clear
plot previewed as a black square in the queue and on the deck screen.

The preview stays an RGB PNG (tests/test_service_refs_contract.py pins that);
transparent pixels are now composited onto white first, and opaque pixels are
untouched, which the positive control checks exactly.
"""

from __future__ import annotations

import io
import json

import pytest
from PIL import Image

from figcite import service


def _stage(tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir(exist_ok=True)
    png = staging / "clip-1.png"
    (staging / "clip-1.pending.json").write_text(
        json.dumps({"png": str(png), "capture": {}, "inference": {}}), encoding="utf-8"
    )
    monkeypatch.setattr(service.clipboard, "staging_dirs", lambda: (None, staging))
    return png


def _black_line_on_clear(mode):
    """40x40, fully transparent, with an opaque black line across row 20."""
    if mode == "P":
        im = Image.new("P", (40, 40), 0)
        im.putpalette([0, 0, 0, 0, 0, 0])  # both black; index 0 is the clear one
        for x in range(10, 30):
            im.putpixel((x, 20), 1)
        return im, {"transparency": 0}
    im = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
    for x in range(10, 30):
        im.putpixel((x, 20), (0, 0, 0, 255))
    return (im.convert("LA") if mode == "LA" else im), {}


@pytest.mark.parametrize("mode", ["RGBA", "LA", "P"])
def test_a_transparent_figure_previews_on_white_not_black(tmp_path, monkeypatch, mode):
    png = _stage(tmp_path, monkeypatch)
    im, save_args = _black_line_on_clear(mode)
    im.save(png, **save_args)

    blob, mime = service.thumbnail("staged:clip-1.png")
    out = Image.open(io.BytesIO(blob))

    assert (mime, out.mode, out.size) == ("image/png", "RGB", (40, 40))
    assert out.getpixel((0, 0)) == (255, 255, 255)
    assert out.getpixel((20, 20)) == (0, 0, 0)


def test_an_opaque_figure_keeps_its_colours(tmp_path, monkeypatch):
    png = _stage(tmp_path, monkeypatch)
    Image.new("RGBA", (8, 8), (10, 20, 30, 255)).save(png)
    blob, _ = service.thumbnail("staged:clip-1.png")
    assert Image.open(io.BytesIO(blob)).getpixel((0, 0)) == (10, 20, 30)

    Image.new("RGB", (8, 8), (0, 0, 0)).save(png)
    blob, _ = service.thumbnail("staged:clip-1.png")
    assert Image.open(io.BytesIO(blob)).getpixel((0, 0)) == (0, 0, 0)
