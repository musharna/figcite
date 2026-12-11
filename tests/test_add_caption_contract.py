"""`deck._add_caption`: the whole caption, compared, in memory and from the file.

Issue #19: 16 of its mutants survived the nightly run. Its tests asked
whether a caption EXISTED, what it said, and whether it was above or below
the picture's bottom edge, so nothing observed:

  * the gap below the picture (0.04 in) or the caption's height (0.26 in);
  * the boundary of "no room below": a caption that ends exactly on the
    slide's bottom edge still fits;
  * where a caption that does NOT fit goes (sitting on the picture's bottom
    edge, not above the picture);
  * word wrap, the four zero margins, the 8 pt size, the grey, the italic.

Each case builds a real deck, captions its picture, and compares every
property of the caption shape as python-pptx reads it, before and after a
save and reload: the file is what PowerPoint opens.
"""

from __future__ import annotations

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Emu, Inches, Pt

from figcite import deck

GAP = 36576  # 0.04 in
CAP_H = 237744  # 0.26 in
GREY = RGBColor(0x66, 0x66, 0x66)


def _picture(tmp_path, top, height, left=Inches(0.5), width=Inches(3)):
    img = tmp_path / "fig.png"
    Image.new("RGB", (60, 40), (30, 90, 160)).save(img)
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    pic = slide.shapes.add_picture(str(img), left, Emu(top), width=width, height=Emu(height))
    return prs, slide, pic


def _caption(slide):
    (cap,) = [sh for sh in slide.shapes if sh.name.startswith(deck.CAPTION_PREFIX)]
    return cap


def _described(cap) -> dict:
    tf = cap.text_frame
    return {
        "name": cap.name,
        "box": (cap.left, cap.top, cap.width, cap.height),
        "word_wrap": tf.word_wrap,
        "margins": (tf.margin_left, tf.margin_right, tf.margin_top, tf.margin_bottom),
        "paragraphs": [
            [
                {
                    "text": r.text,
                    "size": r.font.size,
                    "rgb": r.font.color.rgb,
                    "italic": r.font.italic,
                    "bold": r.font.bold,
                }
                for r in p.runs
            ]
            for p in tf.paragraphs
        ],
    }


def _expected(box, text="[3] Shiragaki et al. 2020 · doi:10.1/x", index=3) -> dict:
    return {
        "name": f"figcite-caption-{index}",
        "box": box,
        "word_wrap": True,
        "margins": (0, 0, 0, 0),
        "paragraphs": [
            [{"text": text, "size": Pt(8), "rgb": GREY, "italic": True, "bold": None}],
        ],
    }


def _caption_twice(tmp_path, prs, slide, pic, text="[3] Shiragaki et al. 2020 · doi:10.1/x"):
    """What the caption is in memory, and what it is once saved and reopened."""
    deck._add_caption(slide, pic, text, 3, prs)
    live = _described(_caption(slide))
    path = tmp_path / "captioned.pptx"
    prs.save(str(path))
    reread = _described(_caption(Presentation(str(path)).slides[0]))
    return live, reread


def test_a_caption_with_room_sits_one_gap_below_the_picture(tmp_path):
    """Kills the gap's arithmetic (4, 5), the height (11), and every style
    mutant (34, 35, 37, 42, 51-55)."""
    top, height = int(Inches(0.5)), int(Inches(2))
    prs, slide, pic = _picture(tmp_path, top, height)

    live, reread = _caption_twice(tmp_path, prs, slide, pic)

    want = _expected((Inches(0.5), top + height + GAP, Inches(3), CAP_H))
    assert live == want
    assert reread == want


def test_a_caption_that_ends_exactly_on_the_slide_edge_still_goes_below(tmp_path):
    """`top + cap_h > prs.slide_height` survived `>=` (19). The positive
    control for the next test: no slack at all is still room."""
    prs = Presentation()
    height = int(Inches(2))
    top = prs.slide_height - CAP_H - GAP - height
    prs, slide, pic = _picture(tmp_path, top, height)

    live, reread = _caption_twice(tmp_path, prs, slide, pic)

    want = _expected((Inches(0.5), prs.slide_height - CAP_H, Inches(3), CAP_H))
    assert live == want
    assert reread == want


def test_a_caption_one_emu_short_of_room_sits_on_the_picture(tmp_path):
    """`pic.top + pic.height - cap_h` survived `pic.top - pic.height - cap_h`
    (22): its test asked only that the caption start above the picture's
    bottom, which a caption hung above the picture also does. It ends on the
    picture's bottom edge."""
    prs = Presentation()
    height = int(Inches(2))
    top = prs.slide_height - CAP_H - GAP - height + 1
    prs, slide, pic = _picture(tmp_path, top, height)

    live, reread = _caption_twice(tmp_path, prs, slide, pic)

    want = _expected((Inches(0.5), top + height - CAP_H, Inches(3), CAP_H))
    assert live == want
    assert reread == want


def test_the_caption_takes_the_pictures_left_and_width(tmp_path):
    """The box follows the picture, not a fixed column."""
    top, height = int(Inches(1)), int(Inches(1.5))
    prs, slide, pic = _picture(tmp_path, top, height, left=Inches(4.25), width=Inches(5.5))

    live, reread = _caption_twice(tmp_path, prs, slide, pic, text="[1] source unconfirmed")

    want = _expected(
        (Inches(4.25), top + height + GAP, Inches(5.5), CAP_H), text="[1] source unconfirmed"
    )
    assert live == want
    assert reread == want
