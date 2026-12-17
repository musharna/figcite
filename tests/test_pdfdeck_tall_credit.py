"""A credit too tall for one credits page continues on the next, on the page.

`_credits_pages` measured each entry and started a new page when it did not
fit, then drew it there whatever its height. An entry taller than a whole
page's room (a long author list typed in by hand, or an ordinary credit on a
small page) was drawn from below the heading straight past the page's bottom
edge, where no viewer shows it and no text extractor reads it: its docstring
says "nothing is silently lost", and the tail of the credit was.

The PDFs are real; what is "on the page" is what PyMuPDF extracts, which is
clipped to the page.
"""

from __future__ import annotations

import pymupdf as fitz
import pytest

from figcite import pdfdeck

SLIDE = (720, 405)  # a 16:9 slide export, in points
AUTHORS = " ".join(f"Author{i:03d}, A." for i in range(300))


def _credits(entries, note="", size=SLIDE):
    doc = fitz.open()
    doc.new_page(width=size[0], height=size[1])
    pages = pdfdeck._credits_pages(doc, entries, note)
    assert doc.page_count == 1 + pages
    return doc


def _on_pages(doc) -> list[list[str]]:
    """The words on each credits page, read only from inside the page."""
    return [doc[i].get_text().split() for i in range(1, doc.page_count)]


def _within(doc) -> bool:
    return all(
        w[3] <= doc[i].rect.y1 + 0.5
        for i in range(1, doc.page_count)
        for w in doc[i].get_text("words", clip=fitz.INFINITE_RECT())
    )


@pytest.mark.parametrize("note", ["", "1 image(s) on page(s) 3 have no recorded source."])
def test_a_credit_taller_than_a_page_is_drawn_whole_and_on_the_page(note):
    entry = "[2] " + AUTHORS + " (2020). A consortium paper."
    doc = _credits(["[1] Short, S. (2019). One line.", entry, "[3] After, A. (2021)."], note)

    words = [w for page in _on_pages(doc) for w in page if w not in {"Image", "credits"}]
    # Every word of every entry is on a page, in order, and nothing is drawn
    # below a page's bottom edge.
    body = [w for w in words if not w.startswith("(cont.") and not w[:-1].isdigit()]
    expected = ("[1] Short, S. (2019). One line. " + entry + " [3] After, A. (2021).").split()
    if note:
        expected += ("! " + note).split()
    assert body == expected
    assert _within(doc)


def test_credits_that_fit_are_laid_out_as_before():
    """Positive control: entries each shorter than a page's room still start
    a page only when the next one does not fit, and nothing is split."""
    entries = [
        f"[{i}] Author{i}, A. (2020). " + "A title of ordinary length. " * 3 for i in range(40)
    ]
    doc = _credits(entries)
    pages = _on_pages(doc)
    assert len(pages) > 1  # the control does reach a second page
    for e in entries:  # each entry is whole on the page it starts on
        first = e.split()[0]
        holder = next(p for p in pages if first in p)
        assert holder[holder.index(first) : holder.index(first) + len(e.split())] == e.split()
    assert _within(doc)


def test_a_page_with_no_room_for_a_line_is_laid_out_as_before():
    """A credits page copies the last page's size, and a page under about
    170pt tall has no room for one line under its heading: there is nowhere
    to split a credit onto. Such a credit is drawn on a page of its own, as
    it always was (listed in the PR under "Needs owner decision"), and the
    layout ends rather than starting pages it cannot fill."""
    doc = _credits(["[1] Short, S. (2019).", "[2] " + AUTHORS], size=(252, 180))

    # The layout the module has always given such a page (checked against
    # the code before this fix): even a one-line credit does not fit under
    # the first heading, and each credit gets a page of its own.
    assert doc.page_count == 4
    assert [p[:6] for p in _on_pages(doc)] == [
        ["Image", "credits"],
        ["Image", "credits", "(cont.", "2)", "[1]", "Short,"],
        ["Image", "credits", "(cont.", "3)", "[2]", "Author000,"],
    ]
