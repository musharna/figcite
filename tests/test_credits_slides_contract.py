"""The credits slides `deck._add_credits_slides` writes, compared whole.

Every shape on every credits slide is read back -- name, geometry, wrap, and
each paragraph's runs with their text, size, bold, italic and colour -- from
the presentation in memory AND from the .pptx it saves to, and compared with
literal expected values. Reading one word of the text cannot tell a 24 pt
title from an unsized one, a margin of 0.6 in from 1.6 in, or a warning on
the last slide from one on every slide.

No network, no GUI: python-pptx writes and reads the file, nothing else runs.
"""

from __future__ import annotations

import socket

import pytest
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from figcite import deck, store
from figcite.provenance import Record, embed

# Boxes are (left, top, width, height) in EMU, written out as literals so the
# test does not recompute them with the function's own arithmetic. The rule:
# a 0.6 in margin (548640); the title 0.7 in high (640080); the body from
# 1.5 in (1371600) down to 0.6 in above the slide's bottom edge; both as wide
# as the slide less a margin each side.
#
# python-pptx's default template, 10 in x 7.5 in (9144000 x 6858000):
TITLE_43 = (548640, 548640, 8046720, 640080)
BODY_43 = (548640, 1371600, 8046720, 4937760)

TITLE_PT = 304800  # 24 pt
BODY_PT = 139700  # 11 pt
WARN = "B04040"


@pytest.fixture(autouse=True)
def _no_sockets(monkeypatch):
    """Nothing here may reach the network; fail loudly if anything tries."""

    def refuse(*a, **k):
        raise AssertionError(f"a credits-slide test opened a connection: {a!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def _run(r) -> tuple:
    f = r.font
    color = str(f.color.rgb) if f.color.type is not None else None
    return (r.text, f.size, f.bold, f.italic, color)


def _shape(sh) -> dict:
    tf = sh.text_frame
    return {
        "name": sh.name,
        "box": (sh.left, sh.top, sh.width, sh.height),
        "wrap": tf.word_wrap,
        "paragraphs": [[_run(r) for r in p.runs] for p in tf.paragraphs],
    }


def _dump(prs, first: int = 0) -> list[dict]:
    """Every slide from index `first` on: its layout and every shape, whole."""
    return [
        {"layout": s.slide_layout.name, "shapes": [_shape(sh) for sh in s.shapes]}
        for s in list(prs.slides)[first:]
    ]


def _title(ci: int, text: str, box: tuple) -> dict:
    return {
        "name": f"figcite-credits-marker-{ci}",
        "box": box,
        "wrap": False,  # python-pptx's new textbox: wrap="none", left alone
        "paragraphs": [[(text, TITLE_PT, True, None, None)]],
    }


def _body(ci: int, paragraphs: list[list[tuple]], box: tuple) -> dict:
    return {
        "name": f"figcite-credits-marker-body-{ci}",
        "box": box,
        "wrap": True,
        "paragraphs": paragraphs,
    }


def _entry(text: str) -> list[tuple]:
    return [(text, BODY_PT, None, None, None)]


def _note(text: str) -> list[tuple]:
    return [(text, BODY_PT, None, True, WARN)]


def _reread(prs, tmp_path, first: int = 0) -> list[dict]:
    path = tmp_path / "reread.pptx"
    prs.save(str(path))
    return _dump(Presentation(str(path)), first)


# ------------------------------------------------- the empty leading paragraph


def _png(path, rgb):
    Image.new("RGB", (240, 180), rgb).save(path)
    return path


def test_a_warning_with_no_entries_above_it_starts_the_body(tmp_path):
    """A deck whose every picture is unsourced gets a credits slide that is
    only the missing-source warning. The entries loop fills the text frame's
    own first paragraph before adding any; the warning always ADDED one, so
    with no entry above it the body began with an empty `<a:p/>` -- a blank
    line at the template's default size (18 pt in python-pptx's own template,
    not 11) above the warning.

    The positive control is the same call with a sourced picture beside the
    unsourced one: entry, then warning, nothing blank between or before.
    """
    note = "⚠ 1 image(s) on slide(s) 1 have no recorded source."

    # Only an unsourced picture: the warning is the body's first paragraph.
    src = tmp_path / "unsourced.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(str(_png(tmp_path / "a.png", (10, 200, 30))), Inches(1), Inches(1))
    prs.save(str(src))

    out = tmp_path / "unsourced.out.pptx"
    summary = deck.apply(src, out, captions=False)

    assert (summary["cited"], summary["unsourced"]) == (0, 1), summary
    got = Presentation(str(out))
    assert len(got.slides) == 2
    body = _shape(got.slides[1].shapes[1])
    assert body["name"] == "figcite-credits-marker-body-0"
    assert body["paragraphs"] == [_note(note)], body["paragraphs"]

    # Positive control: a sourced picture beside it, the entry comes first.
    raw = _png(tmp_path / "raw-b.png", (200, 30, 10))
    rec = embed(
        raw,
        tmp_path / "b.png",
        Record(citation="Doe J (2020). A study. J Tests 1:1.", confirmed=True),
    )
    store.put(rec)
    src2 = tmp_path / "mixed.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(str(tmp_path / "a.png"), Inches(1), Inches(1))
    slide.shapes.add_picture(str(tmp_path / "b.png"), Inches(5), Inches(1))
    prs.save(str(src2))

    out2 = tmp_path / "mixed.out.pptx"
    summary = deck.apply(src2, out2, captions=False)

    assert summary["entries"] == ["[1] Doe J (2020). A study. J Tests 1:1."], summary["entries"]
    body = _shape(Presentation(str(out2)).slides[1].shapes[1])
    assert body["paragraphs"] == [
        _entry("[1] Doe J (2020). A study. J Tests 1:1."),
        _note(note),
    ], body["paragraphs"]


# ------------------------------------------------------- the slides, whole


def _entries(n: int) -> list[str]:
    return [f"[{i + 1}] Author{i} A (20{i:02d}). Title {i}. J Tests {i}:1." for i in range(n)]


def test_one_slide_of_entries_after_the_deck_s_own_slides(tmp_path):
    """Three entries, no warning: one slide, appended after the deck's own,
    on the blank layout, titled without a "(1/1)", each entry its own 11 pt
    paragraph starting in the frame's first one."""
    prs = Presentation()
    own = prs.slides.add_slide(prs.slide_layouts[1])
    own.shapes.title.text = "Results"

    made = deck._add_credits_slides(prs, _entries(3), "")

    assert made == 1
    want = [
        {
            "layout": "Blank",
            "shapes": [
                _title(0, "Image credits", TITLE_43),
                _body(0, [_entry(e) for e in _entries(3)], BODY_43),
            ],
        }
    ]
    assert len(prs.slides) == 2
    assert prs.slides[0].shapes.title.text == "Results"
    assert _dump(prs, 1) == want
    assert _reread(prs, tmp_path, 1) == want


def test_seventeen_entries_and_a_warning_on_a_widescreen_deck(tmp_path):
    """Eight to a slide: 8, 8, then 1 and the warning, which appears on the
    last slide only. Each title counts "(k/3)". The deck is 13.333 in wide,
    so every width is the slide's own less the margins, not the default's."""
    prs = Presentation()
    prs.slide_width, prs.slide_height = 12192000, 6858000
    note = "⚠ 2 image(s) on slide(s) 3, 5 have no recorded source."
    e = _entries(17)

    made = deck._add_credits_slides(prs, e, note)

    assert made == 3
    title = (548640, 548640, 11094720, 640080)
    body = (548640, 1371600, 11094720, 4937760)
    want = [
        {
            "layout": "Blank",
            "shapes": [
                _title(0, "Image credits (1/3)", title),
                _body(0, [_entry(x) for x in e[0:8]], body),
            ],
        },
        {
            "layout": "Blank",
            "shapes": [
                _title(1, "Image credits (2/3)", title),
                _body(1, [_entry(x) for x in e[8:16]], body),
            ],
        },
        {
            "layout": "Blank",
            "shapes": [
                _title(2, "Image credits (3/3)", title),
                _body(2, [_entry(e[16]), _note(note)], body),
            ],
        },
    ]
    assert _dump(prs) == want
    assert _reread(prs, tmp_path) == want


def test_a_full_slide_and_a_warning_on_a_short_deck(tmp_path):
    """Exactly eight entries are one slide, not two, and carry no "(1/1)";
    the warning follows the eighth. The deck is 16:9 at 10 in x 5.625 in, so
    the body's height is this slide's own, not the default's."""
    prs = Presentation()
    prs.slide_width, prs.slide_height = 9144000, 5143500
    note = "⚠ 1 image(s) on slide(s) 2 have no recorded source."
    e = _entries(8)

    made = deck._add_credits_slides(prs, e, note)

    assert made == 1
    want = [
        {
            "layout": "Blank",
            "shapes": [
                _title(0, "Image credits", (548640, 548640, 8046720, 640080)),
                _body(
                    0,
                    [_entry(x) for x in e] + [_note(note)],
                    (548640, 1371600, 8046720, 3223260),
                ),
            ],
        }
    ]
    assert _dump(prs) == want
    assert _reread(prs, tmp_path) == want


def test_no_entries_still_make_one_slide_with_or_without_a_warning(tmp_path):
    """Nothing to cite is still a credits slide: an empty body when nothing
    is missing either, and only the warning (in the first paragraph) when
    something is."""
    prs = Presentation()
    assert deck._add_credits_slides(prs, [], "") == 1
    want = [
        {
            "layout": "Blank",
            "shapes": [_title(0, "Image credits", TITLE_43), _body(0, [[]], BODY_43)],
        }
    ]
    assert _dump(prs) == want
    assert _reread(prs, tmp_path) == want

    prs = Presentation()
    note = "⚠ 4 image(s) on slide(s) 1, 2 have no recorded source."
    assert deck._add_credits_slides(prs, [], note) == 1
    want = [
        {
            "layout": "Blank",
            "shapes": [_title(0, "Image credits", TITLE_43), _body(0, [_note(note)], BODY_43)],
        }
    ]
    assert _dump(prs) == want
    assert _reread(prs, tmp_path) == want


def test_the_next_apply_finds_and_removes_every_credits_slide_it_wrote(tmp_path):
    """`apply` is idempotent because `_drop_existing_figcite_shapes` strips
    any slide carrying a shape named with the credits marker. Every slide
    written here must carry one, read back from the saved file; the deck's
    own slide must not."""
    prs = Presentation()
    own = prs.slides.add_slide(prs.slide_layouts[1])
    own.shapes.title.text = "Results"
    assert deck._add_credits_slides(prs, _entries(17), "⚠ note") == 3
    path = tmp_path / "with-credits.pptx"
    prs.save(str(path))

    again = Presentation(str(path))
    assert len(again.slides) == 4
    assert deck._drop_existing_figcite_shapes(again) == 3

    assert len(again.slides) == 1
    assert again.slides[0].shapes.title.text == "Results"
