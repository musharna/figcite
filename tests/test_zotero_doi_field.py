"""Only a DOI in Zotero's DOI field is taken as the item's DOI.

Zotero's DOI field is free text. `_doi_of` stripped a `doi:` or `https://doi.org/`
prefix and took whatever was left, so "n/a", "PMID: 123", "doi.org/10.1038/x"
(no scheme) and "DOI 10.1038/x" (no colon) each became the item's DOI -- and
`resolve_title` then GROUNDED an exact title match on it, the project's
highest bar, with a string that is not a DOI.

The field is now taken as-is only when it already is one DOI; otherwise the
one DOI inside it is used, and a field with none (or with two, which would be
a guess) contributes nothing, so the item's url is tried as before.

The network is replaced at `requests`' transport adapter, so the items pass
through the real `requests` stack, `fetch_library` and the snapshot.
"""

from __future__ import annotations

import json

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import zotero

TITLE = "Root hair growth in badger burrows"


class Wire:
    def __init__(self) -> None:
        self.pages: list[list] = []

    def send(self, request: requests.PreparedRequest, **_kw) -> requests.Response:
        r = requests.Response()
        r.status_code = 200
        r.headers["Content-Type"] = "application/json"
        r._content = json.dumps(self.pages.pop(0)).encode("utf-8")
        r.encoding = "utf-8"
        r.url = request.url or ""
        r.request = request
        return r


@pytest.fixture
def wire(monkeypatch, tmp_path):
    for var in ("ZOTERO_API_KEY", "ZOTERO_LIBRARY_ID", "ZOTERO_LIBRARY_TYPE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "not-a-real-key")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", "1")
    monkeypatch.setattr(zotero, "CACHE_DIR", tmp_path / "zotero")
    w = Wire()
    monkeypatch.setattr(HTTPAdapter, "send", lambda adapter, request, **kw: w.send(request, **kw))
    return w


def item(doi_field: str, url: str = "") -> dict:
    return {
        "key": "ITEM0001",
        "data": {
            "key": "ITEM0001",
            "itemType": "journalArticle",
            "title": TITLE,
            "DOI": doi_field,
            "url": url,
            "date": "2021",
            "creators": [{"lastName": "Brock"}],
        },
    }


@pytest.mark.parametrize("junk", ["n/a", "PMID: 123", "—", "none", "see notes"])
def test_a_doi_field_holding_no_doi_grounds_nothing(wire, junk):
    wire.pages = [[item(junk)]]

    r = zotero.resolve(TITLE)

    assert (r["available"], r["grounded"], r["doi"]) == (True, False, None)
    assert r["evidence"] == (
        "exact title match in Zotero (ITEM0001) but that item has no DOI recorded"
    )


def test_a_doi_field_holding_no_doi_falls_back_to_the_url(wire):
    wire.pages = [[item("n/a", url="https://doi.org/10.1038/nphys1170")]]

    r = zotero.resolve(TITLE)

    assert (r["grounded"], r["doi"]) == (True, "10.1038/nphys1170")
    assert zotero.library()[0]["doi_source"] == "url"


@pytest.mark.parametrize(
    "field, doi",
    [
        # Positive controls: a DOI, with or without the prefixes already handled.
        ("10.1038/nphys1170", "10.1038/nphys1170"),
        ("https://doi.org/10.1038/nphys1170", "10.1038/nphys1170"),
        ("doi: 10.1038/nphys1170.", "10.1038/nphys1170"),
        ("10.1002/(SICI)1097-4636(199905)45:2<73::AID-JBM1>3.0.CO;2-#", None),
        ("10.1000.10/sub-prefix", None),
        ("10.1/short", None),
        # One DOI behind a prefix `normalize_doi` does not know.
        ("doi.org/10.1038/nphys1170", "10.1038/nphys1170"),
        ("DOI 10.1038/nphys1170", "10.1038/nphys1170"),
        ("https://www.doi.org/10.1038/nphys1170", "10.1038/nphys1170"),
    ],
)
def test_one_doi_in_the_field_is_the_items_doi(wire, field, doi):
    doi = doi or field  # a DOI with characters DOI_RE does not list is kept whole
    wire.pages = [[item(field)]]

    r = zotero.resolve(TITLE)

    assert (r["grounded"], r["doi"]) == (True, doi)
    assert zotero.library()[0]["doi_source"] == "doi-field"


def test_two_dois_in_the_field_are_a_guess_not_an_answer(wire):
    wire.pages = [[item("10.1038/nphys1170 10.1000/other", url="https://example.org/")]]

    r = zotero.resolve(TITLE)

    assert (r["grounded"], r["doi"]) == (False, None)
    assert zotero.library()[0]["doi"] == ""


@pytest.mark.parametrize(
    "field, url, want",
    [
        ("", "", ("", "")),
        (None, None, ("", "")),
        ("n/a", "", ("", "")),
        ("n/a", "https://dx.doi.org/10.1/abcd", ("", "")),  # registrant too short
        ("n/a", "https://dx.doi.org/10.1234/abcd", ("10.1234/abcd", "url")),
        ("10.1234/a", "https://doi.org/10.9999/b", ("10.1234/a", "doi-field")),
        ("DOI 10.1234/a", "", ("10.1234/a", "doi-field")),
        ("10.1234/a; 10.1234/a", "", ("10.1234/a", "doi-field")),  # one DOI, twice
    ],
)
def test_doi_of_table(field, url, want):
    assert zotero._doi_of({"DOI": field, "url": url}) == want
