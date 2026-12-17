"""`normalize_title` folds case fully, not just to lower case.

The key is meant to be blind to case: `lower()` was how. But `lower()` is not
a case fold: "ß".upper() is "SS", whose lower case is "ss", while "ß".lower()
stays "ß", so a title shown in capitals ("GRÖSSE DER DACHSE ...", as journal
title pages and some tab titles print them) never matched the same title in
the library ("Größe der Dachse ..."). Found by the property test
`test_normalize_title_is_a_canonical_key` in `test_zotero_properties.py`.

The key now follows Unicode's compatibility caseless match (D146):
NFKD(casefold(NFKD(casefold(NFD(s))))), then strips combining marks as before.
"""

from __future__ import annotations

import pytest

from figcite import zotero

GERMAN = {
    "key": "GERMAN01",
    "title": "Größe der Dachse im Wurzelraum",
    "doi": "10.5555/dachs",
    "date": "2021",
    "itemType": "journalArticle",
    "creators": ["Brock"],
}


@pytest.fixture
def lib(monkeypatch):
    monkeypatch.setattr(zotero, "library", lambda max_age_hours=None: [GERMAN])


@pytest.mark.parametrize(
    "shown",
    [
        "GRÖSSE DER DACHSE IM WURZELRAUM",
        "GRÖẞE DER DACHSE IM WURZELRAUM",  # the capital sharp s, U+1E9E
        "Größe der Dachse im Wurzelraum",  # positive control: as stored
        "größe der dachse im wurzelraum",
    ],
)
def test_a_title_in_capitals_grounds_on_the_same_title(lib, shown):
    r = zotero.resolve(shown)

    assert (r["available"], r["grounded"], r["doi"]) == (True, True, "10.5555/dachs")


def test_a_different_title_still_misses(lib):
    r = zotero.resolve("GROSSE DER BÄREN IM WURZELRAUM")

    assert (r["grounded"], r["doi"]) == (False, None)


@pytest.mark.parametrize(
    "a, b",
    [
        ("Straße", "STRASSE"),
        ("İstanbul", "istanbul"),
        ("Kırmızı", "KIRMIZI"),
        ("ﬁne ﬂow", "FINE FLOW"),
        ("Ｆｕｌｌｗｉｄｔｈ", "fullwidth"),
        ("ᴬᴮ", "ab"),
    ],
)
def test_case_and_compatibility_forms_fold_to_one_key(a, b):
    assert zotero.normalize_title(a) == zotero.normalize_title(b)
    key = zotero.normalize_title(a)
    assert zotero.normalize_title(key) == key
