"""The credits slide of a very small deck is still a valid file.

The credits slide's text boxes are laid out with fixed margins: the title is
`slide_width - 1.2in` wide and the body `slide_height - 2.1in` tall. On a
slide narrower than 1.2in or shorter than 2.1in (PowerPoint allows 1in to
56in, and a banner or label deck is a few inches high) those came out
NEGATIVE and were written as `<a:ext cx="-182880" .../>`. `a:ext`'s `cx`
and `cy` are `ST_PositiveCoordinate` (ECMA-376 Part 1, 20.1.10.41: a long,
minInclusive 0), so the file violated the schema the reader validates it
against. A box is now never given a negative size.

Read from the saved file's XML, since python-pptx itself reads a negative
extent back without complaint.
"""

from __future__ import annotations

import re
import zipfile

import pytest
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from figcite import deck

EXT = re.compile(r'<a:(?:ext|chExt) cx="(-?\d+)" cy="(-?\d+)"')


def _extents(path) -> list[tuple[str, int, int]]:
    out = []
    with zipfile.ZipFile(path) as z:
        for name in sorted(z.namelist()):
            if re.fullmatch(r"ppt/slides/slide\d+\.xml", name):
                xml = z.read(name).decode("utf-8")
                out += [(name, int(cx), int(cy)) for cx, cy in EXT.findall(xml)]
    return out


def _deck(tmp_path, w, h):
    img = tmp_path / "fig.png"
    Image.new("RGB", (60, 40), (30, 90, 160)).save(img)
    prs = Presentation()
    prs.slide_width, prs.slide_height = w, h
    prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_picture(str(img), 0, 0, width=Inches(0.9))
    src = tmp_path / "small.pptx"
    prs.save(str(src))
    return src


@pytest.mark.parametrize(
    "w,h",
    [(Inches(1), Inches(1.5)), (Inches(1.2), Inches(2.1)), (Inches(1), Inches(8))],
    ids=["below-both", "exactly-at-both", "narrow-only"],
)
def test_no_shape_on_a_small_deck_s_credits_slide_has_a_negative_size(tmp_path, w, h):
    out = tmp_path / "out.pptx"

    report = deck.apply(_deck(tmp_path, w, h), out, min_inches=0.5)

    assert report["unsourced"] == 1
    credits = [e for e in _extents(out) if e[0] == "ppt/slides/slide2.xml"]
    assert len(credits) == 2  # the title and the body
    assert [e for e in credits if e[1] < 0 or e[2] < 0] == []
    # The warning is still written on it.
    body = Presentation(str(out)).slides[1].shapes[1]
    assert body.text_frame.text.startswith("⚠ 1 image(s) on slide(s) 1")


def test_a_standard_deck_s_credits_slide_is_laid_out_as_before(tmp_path):
    """Positive control: on a 10in x 7.5in slide nothing is clamped."""
    out = tmp_path / "out.pptx"

    deck.apply(_deck(tmp_path, Inches(10), Inches(7.5)), out, min_inches=0.5)

    title, body = Presentation(str(out)).slides[1].shapes
    assert (title.left, title.top, title.width, title.height) == (
        Inches(0.6),
        Inches(0.6),
        Inches(8.8),
        Inches(0.7),
    )
    assert (body.left, body.top, body.width, body.height) == (
        Inches(0.6),
        Inches(1.5),
        Inches(8.8),
        Inches(5.4),
    )
