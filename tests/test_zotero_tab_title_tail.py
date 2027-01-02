"""`title_variants` trims the LAST separator of a tab title, not the first.

A tab title is "<page title> <sep> <site name>", and the page title itself may
hold a spaced dash ("Deep learning – a primer"). `_TAB_TAIL` used a lazy head,
so it cut at the FIRST separator whose remainder held no `|`: for
"Deep learning – a primer - Nature Methods" the "site name" it removed was
"a primer - Nature Methods", the subtitle and the site together. The real
title was never offered, and the bare "Deep learning" was -- which grounds,
exactly and uniquely, on a different paper of that name if the library holds
one. Grounding a different paper's DOI is the one outcome this module exists
to prevent.

The library here is in memory (`zotero.library` replaced); what the snapshot
holds and how it is fetched is tested elsewhere.
"""

from __future__ import annotations

import pytest

from figcite import zotero

PRIMER = {
    "key": "PRIMER01",
    "title": "Deep learning – a primer",
    "doi": "10.1000/primer",
    "date": "2019",
    "itemType": "journalArticle",
    "creators": ["Author"],
}
REVIEW = {
    "key": "REVIEW01",
    "title": "Deep learning",
    "doi": "10.1000/review",
    "date": "2015",
    "itemType": "journalArticle",
    "creators": ["LeCun", "Bengio", "Hinton"],
}


@pytest.fixture
def lib(monkeypatch):
    items = [PRIMER, REVIEW]
    monkeypatch.setattr(zotero, "library", lambda max_age_hours=None: items)
    journals = {"10.1000/primer": "Nature Methods", "10.1000/review": "Nature"}
    work = {doi: {"container-title": [name]} for doi, name in journals.items()}
    monkeypatch.setattr(zotero, "fetch_work", work.__getitem__)
    return items


@pytest.mark.parametrize("dash", ["-", "–", "—", "·"])
def test_a_dashed_subtitle_is_kept_when_the_site_name_is_trimmed(dash):
    title = f"Deep learning {dash} a primer - Nature Methods"
    assert zotero.title_variants(title) == [
        title,
        f"Deep learning {dash} a primer",
        "Deep learning",
    ]


def test_a_dashed_title_grounds_on_itself_not_on_its_first_half(lib):
    r = zotero.resolve_page_title("Deep learning – a primer - Nature Methods")

    assert r["grounded"] is True
    assert r["doi"] == "10.1000/primer"
    assert r["evidence"] == (
        "exact unique title match in Zotero (PRIMER01): Author 2019"
        " (matched on 'Deep learning – a primer')"
    )


def test_the_shorter_title_still_grounds_from_its_own_tab(lib):
    """Positive control: the paper whose title IS the first half still
    resolves from its own tab."""
    r = zotero.resolve_page_title("Deep learning - Nature")

    assert r["grounded"] is True
    assert r["doi"] == "10.1000/review"


def test_pipe_separated_tabs_trim_as_before():
    """Only a `|` ever closed the old lazy match, so tabs whose separators are
    all pipes are trimmed exactly as they were."""
    assert zotero.title_variants("Some Paper Title | Journal Name | Publisher") == [
        "Some Paper Title | Journal Name | Publisher",
        "Some Paper Title | Journal Name",
        "Some Paper Title",
    ]
    assert zotero.title_variants("Gene X - a regulator | Plant Cell") == [
        "Gene X - a regulator | Plant Cell",
        "Gene X - a regulator",
        "Gene X",
    ]


def test_a_long_last_segment_is_still_title_text():
    t = "A study of X - and its far wider implications for the whole of the field"
    assert zotero.title_variants(t) == [t]
