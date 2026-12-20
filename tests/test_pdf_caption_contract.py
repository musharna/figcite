"""`pdfdeck._caption`: the box a PDF figure's caption goes in, and what is drawn.

`_caption` puts a two-line box under the part of the image that is on the
page. If there is no room below, the box goes just inside the image's lower
edge. The box is at least 120pt wide and is kept on the page. The caption is
drawn in 7pt grey Helvetica, stepping down to 5pt. If it still does not fit,
it is cut to its first 60 characters plus "..." and drawn again, stepping
down to 4pt.

The nightly mutation run counted 28 of its mutants alive (issue #19), and
mutmut on the function alone left 27 of 68. The tests before these checked
only that a caption was above or below a line. So nothing pinned the box's
exact edges, the 120pt minimum, the font, size or colour, and no test ever
reached the shortened caption. The box is now kept on the page (see
`test_pdf_caption_on_page.py`), and those tests left 29 of the 93 mutants
that this version has alive. With this file, mutmut kills all 93.

Each test here runs `_caption` on a real PyMuPDF page. It compares what
`_caption` hands `_fit_textbox`, call by call and whole, through a recorder
bound to the real signature that calls the real function. It then saves the
page, reopens it, and compares what was drawn: the text, the font resource,
the size, the colour, and where it sits.
"""

from __future__ import annotations

import inspect

import fitz
import pytest

from figcite import pdfdeck

H = 20  # 2 * CAPTION_PT + 6: room for two wrapped 7pt lines
MIN_W = 120
GREY_RGB = 0x666666  # GRAY = (0.4, 0.4, 0.4): 0.4 * 255 = 102 = 0x66
# One line at 7pt in the narrowest box here (100pt). A caption that wraps is
# drawn at 6.5pt: two 7pt lines need about 21.3pt, one more than the box has.
CAPTION = "[1] Shiragaki 2020 · doi:10.1/x"


class _Recorder:
    """Calls the real `_fit_textbox` and keeps each call's arguments, defaults
    filled in, with what it returned or the error it raised."""

    def __init__(self, real):
        self.real = real
        self.sig = inspect.signature(real)
        self.calls: list[dict] = []

    def __call__(self, *args, **kwargs):
        bound = self.sig.bind(*args, **kwargs)
        bound.apply_defaults()
        call = dict(bound.arguments)
        call["page"] = call["page"].number
        call["rect"] = tuple(call["rect"])
        self.calls.append(call)
        try:
            call["returned"] = self.real(*args, **kwargs)
        except ValueError as e:
            call["raised"] = str(e)
            raise
        return call["returned"]


@pytest.fixture
def fit(monkeypatch):
    rec = _Recorder(pdfdeck._fit_textbox)
    monkeypatch.setattr(pdfdeck, "_fit_textbox", rec)
    return rec


def _call(rect, text, min_fontsize=5.0):
    return {
        "page": 0,
        "rect": rect,
        "text": text,
        "fontsize": 7,
        "fontname": "helv",
        "color": (0.4, 0.4, 0.4),
        "min_fontsize": min_fontsize,
        "rotate": 0,
    }


def _without_outcome(calls):
    return [{k: v for k, v in c.items() if k not in ("returned", "raised")} for c in calls]


def _drawn(path):
    """What the saved page shows: its fonts, and each span's text, font, size,
    colour and box."""
    with fitz.open(str(path)) as doc:
        page = doc[0]
        fonts = [(f[3], f[4]) for f in page.get_fonts()]
        spans = [
            {
                "text": s["text"],
                "font": s["font"],
                "size": round(s["size"], 2),
                "color": s["color"],
                "bbox": fitz.Rect(s["bbox"]),
            }
            for b in page.get_text("dict")["blocks"]
            if b["type"] == 0
            for line in b["lines"]
            for s in line["spans"]
        ]
    return fonts, spans


def _loose(box):
    """The box, a hundredth of a point bigger: PyMuPDF reports a span's edges
    in single-precision floats, so a span flush with the box's top edge reads
    as starting -0.000001pt above it."""
    return fitz.Rect(box) + (-0.01, -0.01, 0.01, 0.01)


def _caption_on(tmp_path, page_size, rect, text):
    doc = fitz.open()
    page = doc.new_page(width=page_size[0], height=page_size[1])
    pdfdeck._caption(page, fitz.Rect(*rect), text)
    out = tmp_path / "captioned.pdf"
    doc.save(str(out))
    doc.close()
    return out


# (page size, image rect, the box the caption must be handed). Each box is
# worked out by hand from the rule in the module docstring.
PLACEMENTS = {
    "room below": ((612, 792), (60, 100, 400, 300), (60, 301, 400, 321)),
    # bottom 771: y0 772, and 772 + 20 is the page's last point -- still room.
    "exactly room below": ((612, 792), (60, 500, 400, 771), (60, 772, 400, 792)),
    # half a point less room: moved up to 21pt above the image's lower edge.
    "half a point short": ((612, 792), (60, 500, 400, 771.5), (60, 750.5, 400, 770.5)),
    "no room below": ((612, 792), (60, 600, 400, 790), (60, 769, 400, 789)),
    # moved up, but an image shorter than the box on a short page: the box is
    # stopped at the page's top edge.
    "no room, short page": ((300, 30), (10, 5, 200, 15), (10, 0, 200, 20)),
    "narrow image": ((612, 792), (100, 100, 150, 200), (100, 201, 220, 221)),
    # x0 within 120pt of the right edge: moved left to leave 120pt.
    "near the right edge": ((612, 792), (540, 100, 600, 200), (492, 201, 612, 221)),
    "past the left edge": ((612, 792), (-30, 300, 200, 400), (0, 401, 200, 421)),
    "past the right edge": ((612, 792), (500, 100, 700, 190), (492, 191, 612, 211)),
    "past the bottom edge": ((612, 792), (0, 600, 612, 832), (0, 771, 612, 791)),
    "wholly above the page": ((612, 792), (100, -200, 300, -50), (100, 1, 300, 21)),
    "wholly right of the page": ((612, 792), (700, 100, 800, 200), (492, 201, 612, 221)),
    # a page narrower than the minimum: the box is the page's width.
    "page narrower than 120pt": ((100, 200), (10, 10, 60, 40), (0, 41, 100, 61)),
}


@pytest.mark.parametrize("case", list(PLACEMENTS))
def test_the_caption_box_is_placed_by_the_rule(case, fit, tmp_path):
    page_size, rect, box = PLACEMENTS[case]
    text = CAPTION

    out = _caption_on(tmp_path, page_size, rect, text)

    assert _without_outcome(fit.calls) == [_call(box, text)], case
    assert "raised" not in fit.calls[0]

    fonts, spans = _drawn(out)
    assert fonts == [("Helvetica", "helv")], fonts
    assert " ".join(s["text"] for s in spans) == text
    assert {(s["font"], s["size"], s["color"]) for s in spans} == {("Helvetica", 7.0, GREY_RGB)}
    for s in spans:
        assert s["bbox"] in _loose(box), f"{case}: {s['text']!r} at {s['bbox']}, box {box}"


# Helvetica's W is among its widest capitals, so a caption made of them needs
# less than 5pt even when cut to 60 characters: it reaches the shortened
# caption, and the 4pt floor that only the shortened caption is allowed.
# Its 61st character is "Z", so a cut one character longer shows.
LONG = "WWWW " * 12 + "ZZZZ " * 30


def test_a_caption_too_long_for_its_box_is_shortened_not_dropped(fit, tmp_path):
    assert LONG[60] == "Z" and len(LONG) > 63
    # an image 80pt wide, so the box is the 120pt minimum.
    rect = (60, 100, 140, 300)
    box = (60, 301, 180, 321)

    # The same caption on a wider image goes in whole: the cut is for a box
    # it cannot fit, not for a long caption.
    wide = _caption_on(tmp_path, (2000, 792), (60, 100, 1900, 300), LONG)
    assert _without_outcome(fit.calls) == [_call((60, 301, 1900, 321), LONG)]
    assert " ".join(s["text"] for s in _drawn(wide)[1]).split() == LONG.split()
    fit.calls.clear()

    out = _caption_on(tmp_path, (612, 792), rect, LONG)

    shortened = "WWWW " * 12 + "..."
    assert _without_outcome(fit.calls) == [
        _call(box, LONG),
        _call(box, shortened, min_fontsize=4.0),
    ]
    assert fit.calls[0]["raised"] == (f"text does not fit in 20pt even at 5.0pt: {LONG[:60]!r}"), (
        fit.calls[0]
    )
    assert "raised" not in fit.calls[1]

    fonts, spans = _drawn(out)
    assert fonts == [("Helvetica", "helv")], fonts
    assert " ".join(s["text"] for s in spans).split() == shortened.split()
    # 4.5pt: the first step below the 5pt floor the whole caption had.
    assert {(s["font"], s["size"], s["color"]) for s in spans} == {("Helvetica", 4.5, GREY_RGB)}
    for s in spans:
        assert s["bbox"] in _loose(box), (s["text"], s["bbox"])


def test_a_caption_that_fits_nowhere_raises_rather_than_vanishing(fit, tmp_path):
    """The shortened caption still cannot fit on a page 20pt wide: the error
    reaches the caller instead of the page silently losing the caption. The
    same caption on an ordinary page is drawn: the positive control."""
    _caption_on(tmp_path, (612, 792), (60, 100, 140, 300), LONG)
    assert [c.get("raised") is None for c in fit.calls] == [False, True]
    fit.calls.clear()

    doc = fitz.open()
    try:
        page = doc.new_page(width=20, height=200)
        with pytest.raises(ValueError) as err:
            pdfdeck._caption(page, fitz.Rect(2, 10, 18, 40), LONG)
    finally:
        doc.close()

    shortened = "WWWW " * 12 + "..."
    assert str(err.value) == f"text does not fit in 20pt even at 4.0pt: {shortened[:60]!r}"
    assert _without_outcome(fit.calls) == [
        _call((0, 41, 20, 61), LONG),
        _call((0, 41, 20, 61), shortened, min_fontsize=4.0),
    ]
