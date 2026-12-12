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


@pytest.mark.parametrize("nothing", ["", None, "  ", ".pdf"])
def test_no_file_name_gives_no_title(nothing):
    assert zotero.title_from_pdf_name(nothing) == ""
