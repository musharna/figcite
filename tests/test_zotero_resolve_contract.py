"""Resolving a title against the Zotero library, compared whole.

Issue #19: the nightly mutation run left 81 mutants alive across `_short_cite`,
`_candidate`, `resolve_title` and `resolve` (the issue's top-two Zotero
entries). Their tests read `grounded`, `doi` and a word of the evidence, and
counted candidates on libraries of two or three records, so nothing compared
a candidate's title, type, container, score, key, short cite or source, a
record with no date, any evidence sentence of the duplicate-records rule, the
cut at five candidates, the 60-character cut of a missed title, the result
for an empty library, the age limit a caller passes, or the whole result of
an unconfigured or unreachable library.

So each test here compares the whole result over a library stand-in bound to
the real `library`'s signature, which keeps the age limit of every call.
"""

from __future__ import annotations

import inspect

import pytest

from figcite import zotero

TITLE = "Root hair growth needs a conserved auxin response factor"


def item(key, title=TITLE, doi="", date="2021-03-04", itype="journalArticle", creators=("Brock",)):
    """A library record as `fetch_library` writes it."""
    return {
        "key": key,
        "title": title,
        "doi": doi,
        "doi_source": "doi-field" if doi else "",
        "url": "",
        "date": date,
        "itemType": itype,
        "creators": list(creators),
    }


def cand(key, doi, score, title=TITLE, year=2021, itype="journalArticle", cite="Brock 2021"):
    """A candidate, written out field by field."""
    return {
        "doi": doi,
        "title": title,
        "year": year,
        "container": itype,
        "type": itype,
        "score": score,
        "zotero_key": key,
        "short_cite": cite,
        "source": "zotero",
    }


def result(doi=None, grounded=False, evidence="", candidates=()):
    return {"doi": doi, "grounded": grounded, "evidence": evidence, "candidates": list(candidates)}


@pytest.fixture
def library(monkeypatch):
    """`library` replaced by a stand-in bound to its real signature: set
    `.items` to the library, read `.asked` for the age limit of every call."""
    sig = inspect.signature(zotero.library)

    class Stub:
        items: list[dict] = []
        asked: list[float | None] = []

        def __call__(self, *a, **kw):
            bound = sig.bind(*a, **kw)
            bound.apply_defaults()
            self.asked.append(bound.arguments["max_age_hours"])
            return self.items

    stub = Stub()
    stub.asked = []
    monkeypatch.setattr(zotero, "library", stub)
    return stub


# ------------------------------------------------------------------ _short_cite


@pytest.mark.parametrize(
    "creators, date, cite",
    [
        (("Brock",), "2021-03-04", "Brock 2021"),
        (("Brock",), "", "Brock"),
        (("Brock", "Dachs"), "no date", "Brock & Dachs"),
        (("Brock", "", "Dachs", "Meles"), "c. 1998-2001", "Brock et al. 1998"),
        ((), "2021", "2021"),
        ((), "", ""),
    ],
)
def test_a_short_cite_has_no_year_when_the_record_has_none(creators, date, cite):
    """A record with no year in its date is cited by its authors alone, not
    "Brock None"."""
    assert zotero._short_cite(item("K", date=date, creators=creators)) == cite


# ------------------------------------------------------------------- _candidate


def test_a_candidate_carries_every_field_of_its_record():
    rec = item("K1", doi="10.5555/a", date="c. 1998", itype="book", creators=("Brock", "Dachs"))

    assert zotero._candidate(rec, "exact-title") == cand(
        "K1", "10.5555/a", 100.0, year=1998, itype="book", cite="Brock & Dachs 1998"
    )
    assert zotero._candidate(rec, "contains-title") == cand(
        "K1", "10.5555/a", 60.0, year=1998, itype="book", cite="Brock & Dachs 1998"
    )
    assert zotero._candidate(rec, "anything else") == cand(
        "K1", "10.5555/a", 40.0, year=1998, itype="book", cite="Brock & Dachs 1998"
    )


def test_a_candidate_of_a_bare_record_is_empty_not_a_placeholder():
    """A snapshot written by an older figcite, or edited by hand, can lack any
    of these fields. A missing one is empty, never text that could be shown
    as a title or matched as a DOI."""
    assert zotero._candidate({}, "exact-title") == {
        "doi": "",
        "title": "",
        "year": None,
        "container": "",
        "type": "",
        "score": 100.0,
        "zotero_key": "",
        "short_cite": "",
        "source": "zotero",
    }
    nulls = {"key": None, "title": None, "doi": None, "date": None, "itemType": None}
    assert zotero._candidate(nulls, "contains-title") == {
        "doi": "",
        "title": "",
        "year": None,
        "container": "",
        "type": "",
        "score": 60.0,
        "zotero_key": "",
        "short_cite": "",
        "source": "zotero",
    }
