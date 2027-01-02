"""Zotero's title handling, compared whole: the comparison key, the tab-title
variants, the title in a Zotero attachment's file name, and the page-title
resolver over them.

Issue #19: the nightly mutation run left 20 mutants alive across
`normalize_title`, `title_variants`, `title_from_pdf_name` and
`resolve_page_title`. Their tests compared two normalized titles with each
other rather than with a value, never fed a title an em dash or a curly
apostrophe, an empty or missing name, an upper-case `.PDF`, or a tab title of
four segments, and replaced `resolve` with stand-ins that took any arguments,
so the age limit a caller passes and the result for an empty title went
unread.

So each test here compares the exact value returned, and the page-title
resolver is driven over a real `resolve` with only `library` replaced, by a
stand-in that keeps what it was asked.
"""

from __future__ import annotations

import inspect

import pytest

from figcite import zotero

# ------------------------------------------------------------- normalize_title


def test_a_title_is_folded_to_one_lower_case_key():
    """Accents, ligatures, an em dash, an en dash, curly quotes and a curly
    apostrophe all fold to the key an ASCII title from the API has."""
    assert zotero.normalize_title("Café—Roots’ “ﬁnal” Growth – Part II") == (
        "cafe roots final growth part ii"
    )
    assert zotero.normalize_title('Cafe-Roots\' "final" Growth - Part II') == (
        "cafe roots final growth part ii"
    )


@pytest.mark.parametrize("dash", ["—", "–", "-"])
def test_every_dash_separates_two_words(dash):
    assert zotero.normalize_title(f"ARF{dash}DNA interface") == "arf dna interface"


@pytest.mark.parametrize("apostrophe", ["’", "'"])
def test_both_apostrophes_separate_two_words(apostrophe):
    assert zotero.normalize_title(f"Darwin{apostrophe}s finches") == "darwin s finches"


@pytest.mark.parametrize("nothing", ["", None, "   ", "—’!"])
def test_a_title_with_nothing_in_it_folds_to_the_empty_key(nothing):
    """`resolve_title` refuses a key shorter than 8 characters; an empty title
    must give an empty key, not a placeholder that could be searched for."""
    assert zotero.normalize_title(nothing) == ""


# -------------------------------------------------------------- title_variants


def test_a_tab_title_offers_at_most_three_forms():
    """The trimming stops after three forms, most literal first: the bare
    title of a four-segment tab is not offered."""
    assert zotero.title_variants("Root hair growth | Plant Cell | Oxford Academic | Archive") == [
        "Root hair growth | Plant Cell | Oxford Academic | Archive",
        "Root hair growth | Plant Cell | Oxford Academic",
        "Root hair growth | Plant Cell",
    ]
    assert zotero.title_variants("Root hair growth | Plant Cell | Oxford Academic") == [
        "Root hair growth | Plant Cell | Oxford Academic",
        "Root hair growth | Plant Cell",
        "Root hair growth",
    ]


@pytest.mark.parametrize("nothing", ["", None, "   "])
def test_an_empty_tab_title_offers_nothing(nothing):
    assert zotero.title_variants(nothing) == []


# --------------------------------------------------------- title_from_pdf_name


@pytest.mark.parametrize(
    "name",
    [
        "Harris et al. - 2020 - Array programming with NumPy.pdf",
        "Harris et al. - 2020 - Array programming with NumPy.PDF",
        "  Harris et al. - 2020 - Array programming with NumPy.Pdf ",
    ],
)
def test_the_title_is_cut_from_a_zotero_file_name_in_any_case(name):
    """Windows shows `.PDF` as readily as `.pdf`; left on, it is searched as
    the last word of the title and the exact match is lost."""
    assert zotero.title_from_pdf_name(name) == "Array programming with NumPy"


@pytest.mark.parametrize("gap", ["", "\n", "\n\n", " \n \n", "\r\n"])
def test_whitespace_before_the_extension_does_not_stop_the_title_being_cut(gap):
    """The window title the name comes from is whatever a page or a file says,
    so whitespace can sit between the title and ".pdf". The file-name pattern
    used to end in `$`, which skips exactly ONE trailing newline: one newline
    there was cut, two were not, and the whole name was searched instead. With
    `\\Z` neither would be cut unless the stem is stripped first.
    `gap=""` is the plain name, the positive control."""
    name = f"Harris et al. - 2020 - Array programming with NumPy{gap}.pdf"
    assert zotero.title_from_pdf_name(name) == "Array programming with NumPy"


@pytest.mark.parametrize("nothing", ["", None, "  ", ".pdf"])
def test_no_file_name_gives_no_title(nothing):
    assert zotero.title_from_pdf_name(nothing) == ""


# ---------------------------------------------------------- resolve_page_title


PAPER = {
    "key": "AAA",
    "title": "A conserved ARF-DNA interface underlies auxin response",
    "doi": "10.1073/pnas.2501915122",
    "doi_source": "doi-field",
    "url": "",
    "date": "2025-06-01",
    "itemType": "journalArticle",
    "creators": ["Rienstra", "Smith", "Jones"],
}
GROUNDED_EVIDENCE = "exact unique title match in Zotero (AAA): Rienstra et al. 2025"
CANDIDATE = {
    "doi": "10.1073/pnas.2501915122",
    "title": "A conserved ARF-DNA interface underlies auxin response",
    "year": 2025,
    "container": "journalArticle",
    "type": "journalArticle",
    "score": 100.0,
    "zotero_key": "AAA",
    "short_cite": "Rienstra et al. 2025",
    "source": "zotero",
}


@pytest.fixture
def asked(monkeypatch):
    """`library` replaced by a stand-in bound to its real signature, which
    answers with the one paper and keeps the age limit of every call."""
    calls: list[float | None] = []
    sig = inspect.signature(zotero.library)

    def library(*a, **kw):
        bound = sig.bind(*a, **kw)
        bound.apply_defaults()
        calls.append(bound.arguments["max_age_hours"])
        return [PAPER]

    monkeypatch.setattr(zotero, "library", library)
    return calls


def test_the_age_limit_reaches_every_lookup(asked):
    """A caller that asks for a snapshot no older than an hour gets one for
    the literal title and for each trimmed form, not the week-long default."""
    r = zotero.resolve_page_title("Quantum badger husbandry | Journal | Publisher", 1.5)

    assert asked == [1.5, 1.5, 1.5]
    assert r == {
        "doi": None,
        "grounded": False,
        "evidence": "no Zotero item titled like "
        "'Quantum badger husbandry | Journal | Publisher' (1 searched)",
        "candidates": [],
        "available": True,
    }


def test_a_literal_title_that_grounds_names_no_variant(asked):
    r = zotero.resolve_page_title(PAPER["title"], max_age_hours=0.25)

    assert asked == [0.25]
    assert r == {
        "doi": "10.1073/pnas.2501915122",
        "grounded": True,
        "evidence": GROUNDED_EVIDENCE,
        "candidates": [CANDIDATE],
        "available": True,
    }


def test_a_trimmed_title_that_grounds_names_the_form_it_matched_on(asked, monkeypatch):
    work = {"container-title": ["Proceedings of the National Academy of Sciences"]}
    monkeypatch.setattr(zotero, "fetch_work", lambda doi: work)
    r = zotero.resolve_page_title(PAPER["title"] + " | PNAS")

    assert asked == [None, None]
    assert r == {
        "doi": "10.1073/pnas.2501915122",
        "grounded": True,
        "evidence": GROUNDED_EVIDENCE + f" (matched on {PAPER['title']!r})",
        "candidates": [CANDIDATE],
        "available": True,
    }


@pytest.mark.parametrize("nothing", ["", "   "])
def test_an_empty_tab_title_is_refused_as_too_short_without_a_lookup(asked, nothing):
    """No variant to try, so the title itself is resolved, and refused by
    name before the library is read. The control: a real title is looked up."""
    assert zotero.resolve_page_title(nothing, max_age_hours=2) == {
        "doi": None,
        "grounded": False,
        "evidence": f"title {nothing!r} too short to search the library with",
        "candidates": [],
        "available": True,
    }
    assert asked == []

    assert zotero.resolve_page_title(PAPER["title"], max_age_hours=2)["grounded"] is True
    assert asked == [2]
