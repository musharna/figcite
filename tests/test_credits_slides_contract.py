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

# python-pptx's default template: 10 in x 7.5 in.
W_43, H_43 = 9144000, 6858000
# 0.6 in margin and the box offsets in the function, in EMU.
M = 548640  # 0.6 in
TITLE_H = 640080  # 0.7 in
BODY_TOP = M + 822960  # m + 0.9 in = 1.5 in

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


def _title(ci: int, text: str, width: int) -> dict:
    return {
        "name": f"figcite-credits-marker-{ci}",
        "box": (M, M, width - 2 * M, TITLE_H),
        "wrap": False,  # python-pptx's new textbox: wrap="none", left alone
        "paragraphs": [[(text, TITLE_PT, True, None, None)]],
    }


def _body(ci: int, paragraphs: list[list[tuple]], width: int, height: int) -> dict:
    return {
        "name": f"figcite-credits-marker-body-{ci}",
        "box": (M, BODY_TOP, width - 2 * M, height - M - 1371600),  # 1.5 in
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
