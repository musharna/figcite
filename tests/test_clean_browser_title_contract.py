"""`clipboard.clean_browser_title`, compared exactly, one rule at a time.

The cleaned title is the query `infer_source` sends to Zotero and then to
CrossRef for a browser capture, so a browser name or a publisher's tail left
on it turns an exact library hit into a miss, and a rule that eats too much
turns the paper's own title into someone else's.

Issue #19: the nightly mutation run left 15 of its mutants alive. No test
asked what the function returns for a given title, so each of its four
patterns, the case-insensitivity three of them rely on, and the final trim
could change unseen. Each row below is one title and the exact string it must
become; rows that must come back unchanged are the negative controls beside
the rows each rule exists for.
"""

from __future__ import annotations

import pytest

from figcite.clipboard import clean_browser_title

PAPER = "A conserved ARF-DNA interface"


@pytest.mark.parametrize(
    "title, cleaned",
    [
        # 1. The browser's own name, after a separator with space around it,
        #    in any case and with or without the space inside "Microsoft Edge".
        (f"{PAPER} - Google Chrome", PAPER),
        (f"{PAPER} — Mozilla Firefox", PAPER),
        (f"{PAPER} | Microsoft Edge", PAPER),
        (f"{PAPER} - MicrosoftEdge", PAPER),
        (f"{PAPER} - microsoft  edge", PAPER),
        (f"{PAPER} - BRAVE", PAPER),
        (f"{PAPER} - Opera  ", PAPER),
        (f"{PAPER} - vivaldi", PAPER),
        #    ...but only at the very end, and only after a spaced separator.
        (f"{PAPER}-Google Chrome", f"{PAPER}-Google Chrome"),
        (f"{PAPER} - Brave new world", f"{PAPER} - Brave new world"),
        ("Brave", "Brave"),
        # 2. Edge's tab-group tail, "and N more page(s)", to the end.
        (f"{PAPER} and 3 more pages - Microsoft Edge", PAPER),
        (f"{PAPER} and 1 more page", PAPER),
        (f"{PAPER} AND 12 MORE PAGES - personal", PAPER),
        (f"{PAPER} and more pages", f"{PAPER} and more pages"),
        # 3. An unread-count prefix, only at the start.
        (f"(3) {PAPER}", PAPER),
        (f"(128){PAPER}", PAPER),
        (f"{PAPER} (3) ", f"{PAPER} (3)"),
        ("(n) Notes", "(n) Notes"),
        # 4. A publisher's name, after a separator with or without space, in
        #    any case.
        (f"{PAPER} - ScienceDirect", PAPER),
        (f"{PAPER} | pubmed", PAPER),
        (f"{PAPER}|Nature", PAPER),
        (f"{PAPER} — bioRxiv", PAPER),
        (f"{PAPER} - PMC", PAPER),
        (f"{PAPER} - Wiley Online Library", PAPER),
        (f"{PAPER} | SpringerLink ", PAPER),
        ("Signature of the Nature", "Signature of the Nature"),
        (f"{PAPER} - Nature Reviews", f"{PAPER} - Nature Reviews"),
        # All four at once, in the order a real tab title stacks them.
        (f"(12) {PAPER} | Nature and 2 more pages - Google Chrome", PAPER),
        # The rest is trimmed; nothing at all is an empty query.
        (f"  {PAPER}\t ", PAPER),
        ("", ""),
        (None, ""),
    ],
)
def test_a_tab_title_is_cleaned_to_exactly_this(title, cleaned):
    assert clean_browser_title(title) == cleaned
