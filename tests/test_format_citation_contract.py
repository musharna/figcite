"""`crossref.format_citation`, compared whole: the full citation and the short cite.

Issue #19: the nightly mutation run left 8 of this function's 86 mutants
alive. Its tests (`test_citation_formatting.py`) varied the author count over
works that always had a year, a title and a journal, and read the short cite.
So a work CrossRef describes only in part was never formatted, and nothing
read:

- the credit for a work with no authors and no publisher ("Anon."; `XXAnon.XX`,
  `anon.` and `ANON.` all survived);
- a work with no year (both "if yr" tests forced true survived, printing
  "Smith (None)." and "Smith None" on a slide);
- a work with no title or no journal (a default of `XXXX` for either survived,
  so the citation would carry a word CrossRef never sent).

Each case below is a CrossRef work as `fetch_work` returns it, and each
expectation is the whole `(full, short)` pair.
"""

from __future__ import annotations

import pytest

from figcite import crossref as C

SMITH = {"family": "Smith", "given": "Ann"}
JONES = {"family": "Jones", "given": "Bo"}
OKAFOR = {"family": "Okafor", "given": "Chi"}


@pytest.mark.parametrize(
    "work,full,short",
    [
        pytest.param({}, "Anon.", "Anon.", id="nothing-at-all"),
        pytest.param(
            {"author": [], "title": [], "container-title": [], "publisher": ""},
            "Anon.",
            "Anon.",
            id="empty-lists-and-publisher",
        ),
        pytest.param(
            {"publisher": "Badger Society"},
            "Badger Society.",
            "Badger Society",
            id="publisher-only",
        ),
        pytest.param(
            {"publisher": "Badger Society", "issued": {"date-parts": [[2021]]}},
            "Badger Society (2021).",
            "Badger Society 2021",
            id="publisher-and-year",
        ),
        pytest.param(
            {"author": [SMITH], "title": ["Setts"]},
            "Smith, Ann. Setts.",
            "Smith",
            id="no-year-no-journal",
        ),
        pytest.param(
            {"author": [SMITH, JONES], "container-title": ["Mammal Review"]},
            "Smith, Ann & Jones, Bo. Mammal Review.",
            "Smith & Jones",
            id="no-year-no-title",
        ),
        pytest.param(
            {"author": [SMITH], "issued": {"date-parts": [[2020]]}, "volume": "12", "page": "1-9"},
            "Smith, Ann (2020). 12: 1-9.",
            "Smith 2020",
            id="volume-and-pages-no-journal",
        ),
        pytest.param(
            {
                "author": [SMITH, JONES, OKAFOR],
                "issued": {"date-parts": [[2020, 5]]},
                "title": ["Setts of Europe", "ignored second title"],
                "container-title": ["Mammal Review", "Mamm. Rev."],
                "volume": "50",
                "page": "101-120",
                "publisher": "Wiley",
            },
            "Smith, Ann et al. (2020). Setts of Europe. Mammal Review 50: 101-120.",
            "Smith et al. 2020",
            id="everything",
        ),
        pytest.param(
            {
                "author": [SMITH],
                "issued": {"date-parts": [[2019]]},
                "title": ["Setts"],
                "container-title": ["Mammal Review"],
                "page": "7",
            },
            "Smith, Ann (2019). Setts. Mammal Review: 7.",
            "Smith 2019",
            id="pages-no-volume",
        ),
    ],
)
def test_a_work_is_cited_from_what_crossref_says_and_nothing_else(work, full, short):
    assert C.format_citation(work) == (full, short)
