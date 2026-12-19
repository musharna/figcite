"""`pdfdeck._credits_pages`, the page a talk's audience reads its sources from.

The nightly mutation run left 42 of its 162 mutants alive (issue #19). Its
tests counted the pages it returned and looked for a word or two in what it
drew, so nothing compared the size of the pages it adds, the words of either
title, the font, size or colour anything is drawn in, the box each line is
handed, or what each line is measured as.

Each test here runs the function on a real PyMuPDF document, saves it, reopens
the file and compares what is on every credits page whole. It also compares,
call by call, what the function hands `_fit_textbox` and `_measure`, through
recorders bound to their real signatures that call the real functions. The
layout is a rule, not a set of numbers: a title box 40pt tall at the 48pt
margin, then each line 10pt below the title or 6pt below the line before it,
in a box 4pt taller than it measures, and a new page when that box would cross
40pt above the bottom margin. Each test builds the calls it expects from that
rule and from what the real `_fit_textbox` says each line used, so a change to
PyMuPDF's metrics moves the numbers without breaking the tests.
"""

from __future__ import annotations

import inspect

import fitz

from figcite import pdfdeck

MARGIN = 48
TITLE_BAND = 40
TITLE_GAP = 10
LINE_GAP = 6
SLACK = 4
FOOT = 40

BLACK = 0x000000
# RED = (0.69, 0.25, 0.25): 0.69 * 255 = 175.95 -> 0xB0, 0.25 * 255 = 63.75 -> 0x40
RED_RGB = 0xB04040

TITLE_FONT = ("Helvetica-Bold", "hebo")
BODY_FONT = ("Helvetica", "helv")


class _Recorder:
    """Calls the real function and keeps each call's arguments, defaults
    filled in, so a mutant that leaves out an argument whose default is the
    same value cannot be told apart, and one whose default differs can."""

    def __init__(self, real):
        self.real = real
        self.sig = inspect.signature(real)
        self.calls: list[dict] = []

    def __call__(self, *args, **kwargs):
        bound = self.sig.bind(*args, **kwargs)
        bound.apply_defaults()
        result = self.real(*args, **kwargs)
        call = dict(bound.arguments)
        if "page" in call:
            call["page"] = call["page"].number
            call["rect"] = tuple(call["rect"])
        call["returned"] = result
        self.calls.append(call)
        return result


def _real(fn):
    return fn.real if isinstance(fn, _Recorder) else fn


def _record(monkeypatch):
    fit = _Recorder(_real(pdfdeck._fit_textbox))
    measure = _Recorder(_real(pdfdeck._measure))
    monkeypatch.setattr(pdfdeck, "_fit_textbox", fit)
    monkeypatch.setattr(pdfdeck, "_measure", measure)
    return fit, measure


def _expected_calls(fit_calls, plan, width, bottom, color_of_note=(0.69, 0.25, 0.25)):
    """The `_fit_textbox` calls the layout rule predicts.

    `plan` is the sequence the function should draw: ("title", text) or
    ("line", text) or ("note", text). Each line's box is the height `_measure`
    gives it plus SLACK; the y it starts at follows from what the real
    `_fit_textbox` returned for the call before, which the recorder kept.
    """
    expected = []
    page = -1
    y = 0.0
    right = MARGIN + width
    for i, (kind, text) in enumerate(plan):
        used_before = fit_calls[i - 1]["returned"] if i else None
        if kind == "title":
            page = (fit_calls[i]["page"]) if i == 0 else page + 1
            expected.append(
                {
                    "page": page,
                    "rect": (MARGIN, MARGIN, right, MARGIN + TITLE_BAND),
                    "text": text,
                    "fontsize": pdfdeck.CREDITS_TITLE_PT,
                    "fontname": "hebo",
                    "color": None,
                    "min_fontsize": 5.0,
                    "rotate": 0,
                }
            )
            continue
        prev_kind = plan[i - 1][0]
        y = (
            (MARGIN + used_before + TITLE_GAP)
            if prev_kind == "title"
            else (y + used_before + LINE_GAP)
        )
        needed = _real(pdfdeck._measure)(text, width, pdfdeck.CREDITS_BODY_PT)
        assert y + needed <= bottom, f"the plan puts {text[:30]!r} past the bottom margin"
        expected.append(
            {
                "page": page,
                "rect": (MARGIN, y, right, y + needed + SLACK),
                "text": text,
                "fontsize": pdfdeck.CREDITS_BODY_PT,
                "fontname": "helv",
                "color": color_of_note if kind == "note" else None,
                "min_fontsize": 5.0,
                "rotate": 0,
            }
        )
    return expected


def _without_returns(calls):
    return [{k: v for k, v in c.items() if k != "returned"} for c in calls]


def _approx(calls, ndigits=6):
    """Rects rounded so float addition order cannot fail a comparison."""
    out = []
    for c in calls:
        c = dict(c)
        c["rect"] = tuple(round(v, ndigits) for v in c["rect"])
        out.append(c)
    return out


def _pages_as_drawn(path, first):
    """Every page from `first` on, read back from the saved file: its size,
    the fonts it references, and each drawn line's text, font, size and
    colour."""
    doc = fitz.open(str(path))
    try:
        pages = []
        for i in range(first, doc.page_count):
            page = doc[i]
            lines = []
            for block in page.get_text("dict")["blocks"]:
                for line in block.get("lines", []):
                    spans = line["spans"]
                    assert len({(s["font"], s["size"], s["color"]) for s in spans}) == 1, spans
                    s = spans[0]
                    lines.append(
                        ("".join(x["text"] for x in spans), s["font"], s["size"], s["color"])
                    )
            pages.append(
                {
                    "size": (page.rect.x0, page.rect.y0, page.rect.width, page.rect.height),
                    "fonts": sorted((f[3], f[4]) for f in page.get_fonts()),
                    "lines": lines,
                }
            )
        return pages
    finally:
        doc.close()


def _save(doc, tmp_path, name="out.pdf"):
    path = tmp_path / name
    doc.save(str(path))
    doc.close()
    return path


LONG = (
    "[2] Okonkwo, Adaeze; Lindqvist, Per; Tanaka, Hiroshi et al. (2021). A rather "
    "long title about measured leaf area under three irrigation regimes, with "
    "a subtitle. Journal of Plant Physiology 258: 153-170. "
    "https://doi.org/10.1016/j.jplph.2021.153370  License: "
    "https://creativecommons.org/licenses/by/4.0/ (reuse-ok-attribution-required)"
)
NOTE = "2 image(s) on page(s) 1, 3 have no recorded source."


def test_one_page_of_credits_is_laid_out_and_drawn_as_the_rule_says(tmp_path, monkeypatch):
    """Three credits, one of them three lines long, and the red note, on a
    Letter deck: one page, titled "Image credits", every line in its box."""
    entries = ["[1] Shiragaki et al. (2020). Horticulturae 6: 87.", LONG, "[3] This work"]
    # premise: the long credit wraps, so measuring the wrong text shows
    assert pdfdeck._measure(LONG, 612 - 2 * MARGIN, pdfdeck.CREDITS_BODY_PT) > 30

    doc = fitz.open()
    doc.new_page(width=612, height=792)
    fit, measure = _record(monkeypatch)

    assert pdfdeck._credits_pages(doc, entries, NOTE) == 1
    assert doc.page_count == 2

    width, bottom = 612 - 2 * MARGIN, 792 - MARGIN - FOOT
    plan = [("title", "Image credits")] + [("line", e) for e in entries] + [("note", "! " + NOTE)]
    assert _approx(_without_returns(fit.calls)) == _approx(
        _expected_calls(fit.calls, plan, width, bottom)
    )
    assert fit.calls[0]["page"] == 1
    assert [(c["text"], c["width"], c["fontsize"], c["fontname"]) for c in measure.calls] == [
        (e, width, pdfdeck.CREDITS_BODY_PT, "helv") for e in entries
    ] + [("! " + NOTE, width, pdfdeck.CREDITS_BODY_PT, "helv")]

    drawn = _pages_as_drawn(_save(doc, tmp_path), first=1)
    assert len(drawn) == 1
    page = drawn[0]
    assert page["size"] == (0, 0, 612, 792)
    assert page["fonts"] == sorted([TITLE_FONT, BODY_FONT])
    # The long credit wraps where PyMuPDF wraps it; its words, in order, are
    # the credit's, and every line of it is body text.
    title, *body = page["lines"]
    assert title == ("Image credits", "Helvetica-Bold", 16.0, BLACK)
    assert body[0] == (entries[0], "Helvetica", 9.0, BLACK)
    long_lines = body[1:-2]
    assert len(long_lines) == 3, long_lines
    assert " ".join(t for t, *_ in long_lines).split() == LONG.split()
    assert [tuple(rest) for _, *rest in long_lines] == [("Helvetica", 9.0, BLACK)] * 3
    assert body[-2] == ("[3] This work", "Helvetica", 9.0, BLACK)
    assert body[-1] == ("! " + NOTE, "Helvetica", 9.0, RED_RGB)


def test_credits_pages_take_the_last_pages_size_not_the_first(tmp_path, monkeypatch):
    """A Letter page then a landscape A4 one: the credits page is the
    landscape A4's size, and its lines are as wide as its margins allow."""
    doc = fitz.open()
    doc.new_page(width=612, height=792)
    doc.new_page(width=842, height=595)
    fit, measure = _record(monkeypatch)

    assert pdfdeck._credits_pages(doc, ["[1] This work"], "") == 1

    width, bottom = 842 - 2 * MARGIN, 595 - MARGIN - FOOT
    plan = [("title", "Image credits"), ("line", "[1] This work")]
    assert _approx(_without_returns(fit.calls)) == _approx(
        _expected_calls(fit.calls, plan, width, bottom)
    )
    assert fit.calls[0]["page"] == 2
    assert [(c["text"], c["width"]) for c in measure.calls] == [("[1] This work", 746)]

    drawn = _pages_as_drawn(_save(doc, tmp_path), first=2)
    assert drawn == [
        {
            "size": (0, 0, 842, 595),
            "fonts": sorted([TITLE_FONT, BODY_FONT]),
            "lines": [
                ("Image credits", "Helvetica-Bold", 16.0, BLACK),
                ("[1] This work", "Helvetica", 9.0, BLACK),
            ],
        }
    ]


class _IndexChecked:
    """A real PyMuPDF document that refuses an index outside its pages.

    PyMuPDF's own `doc[-1]` on a document with no pages does not raise: it
    adds the page count (0) to the index until it is not negative, which is
    never. So `if doc.page_count` turned into `or True` (mutant 3) hung the
    test of an empty document until the harness gave up, and was reported as
    a timeout rather than a kill. This makes the same read fail at once.
    """

    def __init__(self, doc):
        self.doc = doc

    @property
    def page_count(self):
        return self.doc.page_count

    def __getitem__(self, i):
        assert 0 <= i < self.doc.page_count, f"page {i} of a {self.doc.page_count}-page document"
        return self.doc[i]

    def new_page(self, **kwargs):
        return self.doc.new_page(**kwargs)


def test_a_document_with_no_pages_gets_a_letter_sized_credits_page(tmp_path, monkeypatch):
    """With no page to copy the size of, the credits page is US Letter, and
    no page the document does not have is read (see `_IndexChecked`)."""
    doc = fitz.open()
    fit, _ = _record(monkeypatch)

    assert pdfdeck._credits_pages(_IndexChecked(doc), ["[1] This work"], NOTE) == 1
    assert doc.page_count == 1

    width, bottom = 612 - 2 * MARGIN, 792 - MARGIN - FOOT
    plan = [("title", "Image credits"), ("line", "[1] This work"), ("note", "! " + NOTE)]
    assert _approx(_without_returns(fit.calls)) == _approx(
        _expected_calls(fit.calls, plan, width, bottom)
    )
    assert fit.calls[0]["page"] == 0

    drawn = _pages_as_drawn(_save(doc, tmp_path), first=0)
    assert drawn == [
        {
            "size": (0, 0, 612, 792),
            "fonts": sorted([TITLE_FONT, BODY_FONT]),
            "lines": [
                ("Image credits", "Helvetica-Bold", 16.0, BLACK),
                ("[1] This work", "Helvetica", 9.0, BLACK),
                ("! " + NOTE, "Helvetica", 9.0, RED_RGB),
            ],
        }
    ]


def _one_liners(n):
    return [f"[{i}] Author {i} ({2000 + i % 25}). Title {i}." for i in range(1, n + 1)]


def _paginated(entries, note, pages_of):
    """The plan for entries split across pages as `pages_of` says: a list of
    how many entries each page holds, with the note on the last page."""
    plan, k = [], 0
    for p, count in enumerate(pages_of):
        plan.append(("title", "Image credits" + (f" (cont. {p + 1})" if p else "")))
        plan += [("line", e) for e in entries[k : k + count]]
        k += count
    assert k == len(entries)
    if note:
        plan.append(("note", "! " + note))
    return plan


def test_a_note_that_does_not_fit_starts_the_next_continuation_page(tmp_path, monkeypatch):
    """Fifty-eight one-line credits fill two pages exactly, so the red note
    goes on a third, titled "Image credits (cont. 3)"; fifty-seven leave room
    for it on the second.

    Twenty-nine one-line credits fit on a Letter page: the first starts at
    48 + title + 10 and each takes the height it used plus 6, and the
    thirtieth would end past 792 - 48 - 40.
    """
    width, bottom = 612 - 2 * MARGIN, 792 - MARGIN - FOOT

    for count, pages_of, note_page_title in (
        (58, [29, 29], "Image credits (cont. 3)"),
        (57, [29, 28], "Image credits (cont. 2)"),
    ):
        doc = fitz.open()
        doc.new_page(width=612, height=792)
        fit, _ = _record(monkeypatch)
        entries = _one_liners(count)

        n_pages = len(pages_of) + (1 if count == 58 else 0)
        assert pdfdeck._credits_pages(doc, entries, NOTE) == n_pages

        plan = _paginated(entries, NOTE, pages_of)
        if count == 58:
            plan.insert(-1, ("title", "Image credits (cont. 3)"))
        assert _approx(_without_returns(fit.calls)) == _approx(
            _expected_calls(fit.calls, plan, width, bottom)
        )

        drawn = _pages_as_drawn(_save(doc, tmp_path, f"out{count}.pdf"), first=1)
        assert [p["size"] for p in drawn] == [(0, 0, 612, 792)] * n_pages
        assert [p["lines"][0] for p in drawn] == [
            (t, "Helvetica-Bold", 16.0, BLACK) for _, t in (x for x in plan if x[0] == "title")
        ]
        assert drawn[-1]["lines"][0][0] == note_page_title
        assert drawn[-1]["lines"][-1] == ("! " + NOTE, "Helvetica", 9.0, RED_RGB)
        assert [line[0] for p in drawn for line in p["lines"][1:]] == entries + ["! " + NOTE]
        assert all(p["fonts"] == sorted([TITLE_FONT, BODY_FONT]) for p in drawn)
