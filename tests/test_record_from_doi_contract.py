"""`crossref.record_from_doi`, compared whole: the Record a DOI becomes.

Issue #19: the nightly mutation run left 7 of this function's 76 mutants
alive. Every work its tests handed it had a title, a journal and licences
that each named a URL, so a default of `XXXX` for a missing title, a missing
journal or a licence entry with no URL survived. The last of those matters:
CrossRef lists licence entries by content version, and an entry with no URL
read as `XXXX` would make an unlicensed work "publisher-terms-check-required"
with a licence link to nowhere, instead of "unknown-ask-publisher".

The network is replaced at `requests`' transport adapter, so the real
`fetch_work` and `throttled_get` build the request and read the reply, and
the clock that stamps the record is fixed. Each expectation is the whole
Record. The works are written by hand in the shape of CrossRef's; 10.5555 is
CrossRef's example prefix.
"""

from __future__ import annotations

import http
import json
from typing import Any

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import crossref as C
from figcite.provenance import Record

STAMPS = ("2026-12-12T15:00:00+00:00", "2026-12-12T10:00:00-05:00")


class Unexpected(BaseException):
    """A request no test queued a reply for."""


class Wire:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.replies: list[tuple[int, Any]] = []

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        self.sent.append(request.url or "")
        if not self.replies:
            raise Unexpected(f"no reply queued for {request.url}")
        status, work = self.replies.pop(0)
        response = requests.Response()
        response.status_code = status
        response.reason = http.HTTPStatus(status).phrase
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps({"status": "ok", "message": work}).encode("utf-8")
        response.encoding = "utf-8"
        response.url = request.url or ""
        response.request = request
        return response


@pytest.fixture
def wire(monkeypatch, tmp_path):
    w = Wire()

    def send(adapter, request, **kwargs):
        return w.send(request, **kwargs)

    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setattr(C, "_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(C, "_last_call", 0.0)
    monkeypatch.setattr(C, "CACHE", tmp_path / "crossref")
    monkeypatch.setattr(C, "now_stamps", lambda: STAMPS)
    return w


def test_a_work_crossref_describes_only_in_part_is_a_record_with_nothing_invented(wire):
    """No title, no journal, no authors, no year, and a licence entry that
    names no URL: the record says so, rather than carrying `XXXX` as the
    title, the journal or a licence link."""
    wire.replies = [
        (200, {"DOI": "10.5555/sparse", "license": [{"content-version": "vor"}], "type": "other"})
    ]

    got = C.record_from_doi(" doi:10.5555/Sparse ", confirmed=False)

    assert got == Record(
        doi="10.5555/Sparse",
        url="https://doi.org/10.5555/Sparse",
        citation="Anon.",
        short_cite="Anon.",
        authors=[],
        year=None,
        title="",
        container="",
        license_url=None,
        reuse="unknown-ask-publisher",
        retracted=False,
        source_kind="manual",
        source_detail={},
        captured_utc=STAMPS[0],
        captured_local=STAMPS[1],
        confirmed=False,
    )
    assert wire.sent == ["https://api.crossref.org/works/10.5555/Sparse"]


def test_a_work_crossref_describes_whole_is_a_record_of_exactly_that(wire):
    """Every field from the work, and the arguments passed through as given.
    A licence entry with no URL beside one with a URL leaves the one with
    the URL as the licence."""
    wire.replies = [
        (
            200,
            {
                "DOI": "10.5555/badger.2021",
                "author": [
                    {"family": "Brock", "given": "Meles"},
                    {"family": "Taxus", "given": "Ann"},
                ],
                "issued": {"date-parts": [[2021, 3, 4]]},
                "title": ["Setts of Europe", "Les terriers"],
                "container-title": ["Mammal Review"],
                "volume": "51",
                "page": "1-20",
                "license": [
                    {"content-version": "tdm"},
                    {"URL": "https://creativecommons.org/licenses/by/4.0/"},
                ],
                "update-to": [{"type": "retraction", "DOI": "10.5555/badger.2020"}],
            },
        )
    ]

    got = C.record_from_doi(
        "https://doi.org/10.5555/Badger.2021",
        confirmed=True,
        source_kind="pdf-crop",
        source_detail={"pdf": "setts.pdf", "page": 3},
    )

    assert got == Record(
        doi="10.5555/Badger.2021",
        url="https://doi.org/10.5555/Badger.2021",
        citation="Brock, Meles & Taxus, Ann (2021). Setts of Europe. Mammal Review 51: 1-20.",
        short_cite="Brock & Taxus 2021",
        authors=["Brock, Meles", "Taxus, Ann"],
        year=2021,
        title="Setts of Europe",
        container="Mammal Review",
        license_url="https://creativecommons.org/licenses/by/4.0/",
        reuse="reuse-ok-attribution-required",
        retracted=True,
        source_kind="pdf-crop",
        source_detail={"pdf": "setts.pdf", "page": 3},
        captured_utc=STAMPS[0],
        captured_local=STAMPS[1],
        confirmed=True,
    )


def test_a_doi_crossref_has_no_work_for_is_a_lookup_error_naming_it(wire):
    """A 404 is "no such DOI", raised as LookupError with the DOI in it; the
    next DOI, which CrossRef has, still becomes a record."""
    wire.replies = [(404, {}), (200, {"DOI": "10.5555/there", "title": ["Here"]})]

    with pytest.raises(LookupError) as e:
        C.record_from_doi("10.5555/Missing", confirmed=True)
    assert str(e.value) == "DOI not found in CrossRef: 10.5555/Missing"

    assert C.record_from_doi("10.5555/there", confirmed=True).title == "Here"
    assert wire.sent == [
        "https://api.crossref.org/works/10.5555/Missing",
        "https://api.crossref.org/works/10.5555/there",
    ]
