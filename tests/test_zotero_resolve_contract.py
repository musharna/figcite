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
from figcite.crossref import LookupUnavailable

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


# ---------------------------------------------------------------- resolve_title


def test_an_exact_unique_title_grounds_its_doi(library):
    library.items = [item("K1", doi="10.5555/a"), item("K2", title="Something else entirely")]

    assert zotero.resolve_title(TITLE.upper(), max_age_hours=3) == result(
        "10.5555/a",
        True,
        "exact unique title match in Zotero (K1): Brock 2021",
        [cand("K1", "10.5555/a", 100.0)],
    )
    assert library.asked == [3]


def test_two_records_of_one_doi_ground_it_and_say_so(library):
    """Duplicates naming the same DOI, written in two cases."""
    library.items = [item("K1", doi="10.5555/Ab"), item("K2", doi="https://doi.org/10.5555/aB")]

    assert zotero.resolve_title(TITLE) == result(
        "10.5555/Ab",
        True,
        "2 Zotero records share this title and all name the same DOI "
        "(K1 and 1 duplicate(s)): Brock 2021",
        [cand("K1", "10.5555/Ab", 100.0), cand("K2", "https://doi.org/10.5555/aB", 100.0)],
    )
    assert library.asked == [None]


def test_six_records_of_one_doi_ground_it_with_five_candidates(library):
    library.items = [item(f"K{n}", doi="10.5555/a") for n in range(1, 7)]

    assert zotero.resolve_title(TITLE) == result(
        "10.5555/a",
        True,
        "6 Zotero records share this title and all name the same DOI "
        "(K1 and 5 duplicate(s)): Brock 2021",
        [cand(f"K{n}", "10.5555/a", 100.0) for n in range(1, 6)],
    )


def test_dois_that_differ_beyond_ascii_case_are_not_one_doi(library):
    """DOIs are compared case-insensitively, the way `str.lower` folds them.
    Folded with `upper` instead, "ß" becomes "SS" and two different DOIs
    became one, grounding the first. The control: the same two records
    under one DOI do ground."""
    library.items = [item("K1", doi="10.5555/straße"), item("K2", doi="10.5555/STRASSE")]

    assert zotero.resolve_title(TITLE) == result(
        evidence="2 Zotero items share this title -- ambiguous, so "
        "which one the figure came from is a guess",
        candidates=[cand("K1", "10.5555/straße", 100.0), cand("K2", "10.5555/STRASSE", 100.0)],
    )

    library.items = [item("K1", doi="10.5555/STRASSE"), item("K2", doi="10.5555/strasse")]
    assert zotero.resolve_title(TITLE)["grounded"] is True


def test_six_records_of_six_dois_are_ambiguous_with_five_candidates(library):
    library.items = [item(f"K{n}", doi=f"10.5555/{n}") for n in range(1, 7)]

    assert zotero.resolve_title(TITLE) == result(
        evidence="6 Zotero items share this title -- ambiguous, so "
        "which one the figure came from is a guess",
        candidates=[cand(f"K{n}", f"10.5555/{n}", 100.0) for n in range(1, 6)],
    )

    # The control: the same title, once one record with a DOI holds it, grounds.
    library.items = [item("K1", doi="10.5555/a")]
    assert zotero.resolve_title(TITLE)["grounded"] is True


def test_an_exact_title_with_no_doi_is_one_candidate_with_no_doi(library):
    library.items = [item("K1", date="")]

    assert zotero.resolve_title(TITLE) == result(
        evidence="exact title match in Zotero (K1) but that item has no DOI recorded",
        candidates=[cand("K1", "", 100.0, year=None, cite="Brock")],
    )

    # The control: the same title, once one record with a DOI holds it, grounds.
    library.items = [item("K1", doi="10.5555/a")]
    assert zotero.resolve_title(TITLE)["grounded"] is True


def test_six_partial_matches_are_five_candidates_to_confirm(library):
    """A truncated window title, contained in six longer library titles."""
    library.items = [
        item(f"K{n}", title=f"{TITLE}, part {n}", doi=f"10.5555/{n}") for n in range(1, 7)
    ]

    assert zotero.resolve_title(TITLE + "...") == result(
        evidence="6 partial title match(es) in Zotero -- not exact, so "
        "unconfirmed; pick one with `figcite confirm`",
        candidates=[
            cand(f"K{n}", f"10.5555/{n}", 60.0, title=f"{TITLE}, part {n}") for n in range(1, 6)
        ],
    )

    # The control: the same title, once one record with a DOI holds it, grounds.
    library.items = [item("K1", doi="10.5555/a")]
    assert zotero.resolve_title(TITLE)["grounded"] is True


def test_a_miss_quotes_the_first_sixty_characters_of_the_title(library):
    library.items = [item("K1", doi="10.5555/a")]
    asked = "Quantum badger husbandry in zero gravity, with an appendix on moles"
    assert len(asked) > 61

    assert zotero.resolve_title(asked, max_age_hours=0) == result(
        evidence="no Zotero item titled like "
        "'Quantum badger husbandry in zero gravity, with an appendix o' (1 searched)"
    )
    assert library.asked == [0]

    # The control: the title the same library does hold grounds.
    assert zotero.resolve_title(TITLE)["grounded"] is True


def test_an_empty_library_is_said_to_be_empty(library):
    """The control in the same test: the same title against a library that
    holds it grounds."""
    library.items = []
    assert zotero.resolve_title(TITLE, max_age_hours=5) == result(
        evidence="Zotero library snapshot is empty"
    )

    library.items = [item("K1", doi="10.5555/a")]
    assert zotero.resolve_title(TITLE, max_age_hours=5)["grounded"] is True
    assert library.asked == [5, 5]


# ---------------------------------------------------------------------- resolve


def test_resolve_marks_a_reachable_library_available_and_passes_the_age_on(library):
    library.items = [item("K1", doi="10.5555/a")]

    assert zotero.resolve(TITLE, max_age_hours=12) == {
        **result(
            "10.5555/a",
            True,
            "exact unique title match in Zotero (K1): Brock 2021",
            [cand("K1", "10.5555/a", 100.0)],
        ),
        "available": True,
    }
    assert library.asked == [12]


def test_an_unconfigured_library_is_unavailable_not_a_miss(monkeypatch, library):
    """The control in the same test: configured, the same title resolves."""
    library.items = [item("K1", doi="10.5555/a")]
    assert zotero.resolve(TITLE)["available"] is True

    def unconfigured(*a, **kw):
        raise zotero.NotConfigured("no key here")

    monkeypatch.setattr(zotero, "library", unconfigured)

    assert zotero.resolve(TITLE) == {
        "doi": None,
        "grounded": False,
        "available": False,
        "evidence": "Zotero not configured (no key here)",
        "candidates": [],
    }


def test_an_unreachable_library_is_unavailable_not_a_miss(monkeypatch, library):
    """The control in the same test: reachable, the same title resolves."""
    library.items = [item("K1", doi="10.5555/a")]
    assert zotero.resolve(TITLE)["available"] is True

    def unreachable(*a, **kw):
        raise LookupUnavailable("Zotero returned 503; try again later")

    monkeypatch.setattr(zotero, "library", unreachable)

    assert zotero.resolve(TITLE) == {
        "doi": None,
        "grounded": False,
        "available": False,
        "evidence": "Zotero unreachable (Zotero returned 503; try again later) -- this is NOT a miss",
        "candidates": [],
    }
