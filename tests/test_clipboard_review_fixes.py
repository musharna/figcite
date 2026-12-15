"""Regressions found by the correctness review of `figcite/clipboard.py`.

Each test here was run against the code before its fix and seen to fail for
the reason its docstring gives, and each pairs the bad input with the
legitimate path still working beside it.
"""

from __future__ import annotations

import math
import re
import shutil
import time

import pytest

from figcite import clipboard

needs_find = pytest.mark.skipif(shutil.which("find") is None, reason="no find binary")


# ------------------------------------------------- find_pdf_on_disk


@needs_find
def test_a_pdf_named_with_square_brackets_is_found_on_disk(tmp_path, monkeypatch):
    """`find -iname` reads its argument as a glob, so "[2019]" in a file name
    was a character class matching ONE of 2, 0, 1 or 9, and never the five
    characters on disk. The exact-name check after it then refused every hit,
    so a PDF whose name holds brackets -- a year, a version, a journal tag --
    was reported as not on disk and its DOI never read."""
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: None)
    root = tmp_path / "Downloads"
    (root / "sub").mkdir(parents=True)
    literal = root / "sub" / "Smith [2019] review.pdf"
    literal.write_bytes(b"%PDF-1.4")
    # What the glob matched instead: one character where the brackets were.
    (root / "Smith 2 review.pdf").write_bytes(b"%PDF-1.4")

    assert clipboard.find_pdf_on_disk("Smith [2019] review.pdf", roots=[root]) == str(literal)
    # A name that is itself a glob never matches some other file.
    assert clipboard.find_pdf_on_disk("Smith [0-9] review.pdf", roots=[root]) is None

    # Positive control: the plain name beside it is found, case-blind.
    assert clipboard.find_pdf_on_disk("smith 2 REVIEW.pdf", roots=[root]) == str(
        root / "Smith 2 review.pdf"
    )


@needs_find
@pytest.mark.parametrize("sep", ["\u2028", "\u2029", "\x85", "\x1c"], ids=repr)
def test_a_pdf_named_with_a_unicode_line_break_is_found_on_disk(tmp_path, monkeypatch, sep):
    """`find` ends each path with "\\n" and nothing else, but its output was
    split with `str.splitlines()`, which also breaks at U+2028, U+2029, U+0085
    and the C0 separators. A file name holding one (a title pasted into a
    "Save as" box keeps them) was cut in two, neither half was the name asked
    for, and the PDF was reported as not on disk."""
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: None)
    root = tmp_path / "Downloads"
    root.mkdir()
    name = f"Line one{sep}line two.pdf"
    (root / name).write_bytes(b"%PDF-1.4")
    (root / "plain.pdf").write_bytes(b"%PDF-1.4")

    assert clipboard.find_pdf_on_disk(name, roots=[root]) == str(root / name)
    # Positive control.
    assert clipboard.find_pdf_on_disk("plain.pdf", roots=[root]) == str(root / "plain.pdf")


# ------------------------------------------------- clean_browser_title


def _best_of(fn, arg, reps=3):
    best = math.inf
    for _ in range(reps):
        t0 = time.perf_counter()
        fn(arg)
        best = min(best, time.perf_counter() - t0)
    return best


@pytest.mark.parametrize("blank", [" ", "\t", "\u00a0", "\u3000"], ids=repr)
def test_a_long_blank_title_costs_one_pass_not_n_squared(blank):
    """Each strip pattern opened with an unanchored `\\s+` or `\\s*`, so on a
    run of blanks with no browser name after it every offset re-scanned the
    rest of the run: 20,000 no-break spaces took ~4 s on every browser snip,
    the cost issue #11 removed from `pdf_name_from_title`. A browser collapses
    ASCII blanks in a page title, but not U+00A0 or U+3000.

    Not a wall-clock budget: the cost is measured against one linear regex pass
    over the same title on the same host (the issue #11 test's method). Four
    patterns, each backing off once over the run, read ~40-75 passes; the
    quadratic code read 46,000-156,000 at this length. 1,000 sits far from
    both."""
    title = "Paper" + blank * 20_000 + "x"
    one_pass = _best_of(lambda t: re.findall(r"\s+", t), title)
    cost = _best_of(clipboard.clean_browser_title, title)
    assert clipboard.clean_browser_title(title) == title
    assert cost < 1_000 * one_pass, (
        f"clean_browser_title took {cost:.4f}s, {cost / one_pass:.0f}x one linear pass"
    )

    # Positive control: the same long run before a real browser suffix is
    # still stripped, with the run.
    assert clipboard.clean_browser_title("Paper" + blank * 20_000 + "- Google Chrome") == "Paper"
    assert clipboard.clean_browser_title("(3) Paper | PubMed - Mozilla Firefox") == "Paper"
