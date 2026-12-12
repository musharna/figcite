"""A PDF caption is drawn on the page, however far its image overhangs it.

`pdfdeck._caption` took its box from the image's own edges: the image's left
edge, at least 120pt wide, under the image or else just inside its lower edge.
An image can overhang the page. Slides exported to PDF often carry a
full-bleed photo placed past the slide's edge, and `get_image_rects` reports
the whole placement, not the part on the page. PyMuPDF draws text outside the
page without complaint and `_fit_textbox` reports success, so:

- an image past the page's bottom edge got its caption below the page, where
  nothing shows it;
- one past the left edge lost the caption's first characters;
- a narrow one at the right edge lost its last ones (often the DOI).

None of these raised, so the credit the caption points to was lost with no
error.

Every test here reads back only what is on the page (PyMuPDF's `get_text`
clips to the page) and compares the caption whole. Each test also captions an
image that sits wholly on the page, which must still go under its image at
the image's left edge, as before.
"""

from __future__ import annotations

import fitz
import pytest
from PIL import Image

from figcite import pdfdeck, store
from figcite.provenance import Record, embed

CAPTION = "[1] Shiragaki et al. 2020 · doi:10.1234/abc.5"
H = 2 * pdfdeck.CAPTION_PT + 6


def _words_on_page(page):
    """The caption as it reads on the page, and the box its words fill."""
    words = page.get_text("words")  # clipped to the page by default
    text = " ".join(w[4] for w in words)
    if not words:
        return text, None
    return text, fitz.Rect(
        min(w[0] for w in words),
        min(w[1] for w in words),
        max(w[2] for w in words),
        max(w[3] for w in words),
    )


@pytest.mark.parametrize(
    "name, rect",
    [
        ("past the bottom edge", (0, 600, 612, 792 + 40)),
        ("past the left edge", (-30, 300, 200, 400)),
        ("narrow, flush with the right edge", (612 - 60, 100, 612, 190)),
        ("past the right edge", (500, 100, 700, 190)),
    ],
)
def test_a_caption_on_an_overhanging_image_is_drawn_whole_on_the_page(name, rect):
    doc = fitz.open()
    try:
        page = doc.new_page(width=612, height=792)
        pdfdeck._caption(page, fitz.Rect(*rect), CAPTION)

        text, box = _words_on_page(page)
        assert text == CAPTION, f"image {name}: the page shows {text!r}, not the caption"
        assert box in page.rect, f"image {name}: the caption's words reach {box}"
    finally:
        doc.close()


def test_a_caption_on_an_image_wholly_on_the_page_goes_under_it_unchanged():
    """Positive control: the confined box must not move an ordinary caption."""
    doc = fitz.open()
    try:
        page = doc.new_page(width=612, height=792)
        img = fitz.Rect(60, 100, 400, 300)
        pdfdeck._caption(page, img, CAPTION)

        text, box = _words_on_page(page)
        assert text == CAPTION
        assert box.y0 > img.y1 and box.y1 <= img.y1 + 1 + H, box
        assert abs(box.x0 - img.x0) < 1.5, f"the caption moved off the image's left edge: {box}"
    finally:
        doc.close()


def _figure(path):
    im = Image.new("RGB", (120, 90))
    for x in range(120):
        for y in range(90):
            v = (x * 37 + y * 101) % 256
            im.putpixel((x, y), (v, (v + 90) % 256, 140))
    im.save(path)
    return path


def test_a_full_bleed_photo_past_the_page_bottom_keeps_its_caption_through_apply(tmp_path):
    """The user-facing route: a real PDF whose second page has a photo placed
    40pt past its bottom edge, as a slide export writes one. Page 1's photo
    sits on the page, which is the positive control."""
    raw = _figure(tmp_path / "raw.png")
    img = tmp_path / "fig.png"
    rec = embed(
        raw,
        img,
        Record(
            citation="Shiragaki, K. et al. (2020).",
            short_cite="Shiragaki et al. 2020",
            confirmed=True,
            doi="10.1234/abc.5",
        ),
    )
    store.put(rec)

    src = tmp_path / "talk.pdf"
    doc = fitz.open()
    on_page = doc.new_page(width=612, height=792)
    on_page.insert_image(fitz.Rect(60, 100, 400, 300), filename=str(img), keep_proportion=False)
    bleed = doc.new_page(width=612, height=792)
    bleed.insert_image(fitz.Rect(0, 400, 612, 792 + 40), filename=str(img), keep_proportion=False)
    doc.save(str(src))
    doc.close()

    out = tmp_path / "talk.cited.pdf"
    pdfdeck.apply(src, out, captions=True, credits=False)

    with fitz.open(str(out)) as done:
        assert done.page_count == 2
        shown = [_words_on_page(done[i]) for i in range(2)]
    assert shown[0][0] == CAPTION, f"the on-page photo's caption reads {shown[0][0]!r}"
    assert shown[0][1].y0 > 300, shown[0][1]
    assert shown[1][0] == CAPTION, (
        f"the full-bleed photo's caption reads {shown[1][0]!r} on its page"
    )
    assert shown[1][1].y1 <= 792, shown[1][1]
