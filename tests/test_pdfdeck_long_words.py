"""A word wider than a line of the credits page is measured as it is drawn.

`insert_textbox` breaks such a word (a long URL, a title in Chinese, which has
no spaces) between characters, over as many lines as it takes. `_measure`
counted it as one line, so its box was too short: the text was stepped down
from 9pt, and past about 680 characters it fitted at no size and
`pdfdeck.apply` failed the whole deck. tests/test_audit_boundaries.py holds the
end-to-end case; these hold the layout.
"""

from __future__ import annotations

import pymupdf
import pytest

from figcite import pdfdeck

URL = "https://example.org/" + "".join(f"{i:05d}/" for i in range(2000))  # 12,020 characters


def _credits(entries, width=612, height=792):
    """What each credits page SHOWS: (text without line breaks, font sizes)."""
    doc = pymupdf.open()
    try:
        doc.new_page(width=width, height=height)
        n = pdfdeck._credits_pages(doc, entries, "")
        shown = []
        for page in list(doc)[1:]:
            spans = [
                s
                for b in page.get_text("dict", clip=page.rect)["blocks"]
                for ln in b.get("lines", [])
                for s in ln["spans"]
            ]
            assert all(s["bbox"][3] <= page.rect.y1 for s in spans)
            shown.append(("".join(s["text"] for s in spans), {s["size"] for s in spans}))
        assert len(shown) == n
        return shown
    finally:
        doc.close()


@pytest.mark.parametrize(
    "run",
    [URL[:900], "植物性状的遗传分析" * 20],
    ids=["url", "chinese"],
)
def test_a_run_with_no_spaces_is_drawn_whole_at_the_body_size(run):
    (page,) = _credits([f"[1] {run}", "[2] A short credit."])
    assert page == (f"Image credits[1]{run}[2] A short credit.", {16.0, 9.0})


def test_the_lines_counted_are_the_lines_insert_textbox_draws():
    font = pymupdf.Font(fontname="helv")
    ten = font.text_length("m" * 10, fontsize=9) + 0.01  # a line of exactly ten

    def lines(text):
        return round((pdfdeck._measure(text, ten, 9) - 4) / (9 * 1.35))

    # Alone it starts on the first line; after a word, on the next one; and
    # the word after it continues its last line when there is room.
    assert lines("m" * 25) == 3
    assert lines("a " + "m" * 25) == 4
    assert lines("m" * 25 + " a") == 3
    assert lines("m" * 25 + " " + "m" * 5) == 4
    # Positive control: words that fit a line are counted as before.
    assert lines("mmmm mmmm") == 1
    assert lines("mmmm mmmm mmmm") == 2


def test_a_url_longer_than_a_page_continues_on_the_next_one():
    """Measured right, a run taller than the page must also be cut inside the
    word: `_split_to_fit` cut between words only, so the box would run off the
    page and the URL's end be on no page."""
    pages = _credits([f"[1] {URL} License: none", "[2] A short credit."])
    assert len(pages) > 1
    text = "".join(
        t.removeprefix("Image credits").removeprefix(f" (cont. {i + 1})")
        for i, (t, _) in enumerate(pages)
    )
    assert text == f"[1]{URL} License: none[2] A short credit."
    # The page the entry starts on is filled before the next is begun, not left
    # at "[1]". (An entry that overflows a page starts on a new one.)
    assert pages[1][0].startswith("Image credits (cont. 2)[1]https://example.org/")
    assert len(pages[1][0]) > 3000


def test_a_split_loses_nothing_and_cuts_only_a_word_wider_than_a_line():
    width, long = 200, "x" * 300
    line = pdfdeck._measure("a", width, 9)
    words = " ".join(["word"] * 40)
    assert pdfdeck._split_to_fit(words, width, 9, line)[0] == " ".join(["word"] * 9)
    assert pdfdeck._split_to_fit("a " + long, width, 9, line) == ("a", long)
    head, rest = pdfdeck._split_to_fit(f"a {long} b", width, 9, line + 2 * 9 * 1.35)
    assert head.startswith("a xxx") and rest.endswith("x b")
    assert head.removeprefix("a ") + rest == long + " b"
    assert pdfdeck._split_to_fit(long, width, 9, line - 1) == ("", long)
