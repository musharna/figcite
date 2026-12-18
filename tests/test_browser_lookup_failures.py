"""A browser lookup that FAILED is reported as failed, never as a miss.

Two places in `figcite.browser` answered a failure with the same value as an
absence, so the evidence a pending card shows named the wrong cause:

- `url_to_doi` swallowed CrossRef failing to answer while it verified a DOI
  read from the address, a publisher URL pattern, or the page's own
  citation_doi tag, and reported "candidate DOIs found but none resolved in
  CrossRef" -- a settled miss -- for what was a lookup to retry. The two
  identifier routes already reported the same failure as LOOKUP FAILED.
- `lookup_by_title` and `lookup_by_time` answered None for a history copy
  sqlite could not query, so `resolve_from_capture` said "no history entry
  titled ... (private-browsing windows leave no history)".

CrossRef is driven through `requests`' transport adapter, so `fetch_work`,
its throttle and its cache are the real ones; history is a real sqlite file.
"""

from __future__ import annotations

import http
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import browser as B
from figcite import crossref as C

FAILED = "LOOKUP FAILED (not an absence of provenance -- retry): "
UNRESOLVED = "candidate DOIs found but none resolved in CrossRef: "

WILEY = "https://nph.onlinelibrary.wiley.com/doi/10.1111/nph.71477"
WILEY_DOI = "10.1111/nph.71477"
WILEY_WORK = f"https://api.crossref.org/works/{WILEY_DOI}"
NATURE = "https://www.nature.com/articles/s41598-019-42976-3"
NATURE_DOI = "10.1038/s41598-019-42976-3"
NATURE_WORK = f"https://api.crossref.org/works/{NATURE_DOI}"
OUP = "https://academic.oup.com/plphys/article/194/1/258/7273633"
OUP_DOI = "10.1093/plphys/kiad510"
OUP_WORK = f"https://api.crossref.org/works/{OUP_DOI}"


class Wire:
    """The network at `requests`' transport adapter, answered by URL. A URL
    with no route is a connection that was refused."""

    def __init__(self, routes: dict[str, int]) -> None:
        self.routes = routes
        self.sent: list[str] = []

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        url = request.url or ""
        self.sent.append(url)
        if url not in self.routes:
            raise requests.ConnectionError(f"connection refused: {url}")
        status = self.routes[url]
        response = requests.Response()
        response.status_code = status
        response.reason = http.HTTPStatus(status).phrase
        response._content = json.dumps({"message": {"DOI": url.rsplit("works/", 1)[1]}}).encode()
        response.encoding = "utf-8"
        response.url = url
        response.request = request
        return response


@pytest.fixture
def wire(monkeypatch, tmp_path):
    w = Wire({})
    monkeypatch.setattr(HTTPAdapter, "send", lambda adapter, request, **kw: w.send(request))
    monkeypatch.setattr(C, "_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(C, "CACHE", tmp_path / "crossref")
    # The routes that are not CrossRef's own: no identifier in these
    # addresses, and the page is read only where a test says so.
    monkeypatch.setattr(B, "doi_from_alternative_id", lambda url: None)
    monkeypatch.setattr(B, "doi_from_ncbi_id", lambda url: None)
    monkeypatch.setattr(B, "doi_from_page_meta", lambda url: None)
    return w


# ------------------------------------------------------------- url_to_doi


@pytest.mark.parametrize(
    "url, doi, work, label",
    [
        pytest.param(WILEY, WILEY_DOI, WILEY_WORK, "the URL itself", id="doi-in-url"),
        pytest.param(
            NATURE, NATURE_DOI, NATURE_WORK, "a known publisher URL pattern", id="pattern"
        ),
    ],
)
def test_crossref_down_while_verifying_an_address_doi_is_a_failed_lookup(
    wire, url, doi, work, label
):
    # CrossRef unreachable: a lookup to retry, naming the DOI and the error.
    assert B.url_to_doi(url, allow_fetch=False) == (
        None,
        FAILED + f"CrossRef verification failed for {doi}: "
        f"CrossRef request failed for {doi}: connection refused: {work}",
    )

    # CrossRef answering 503: the same, with the status it gave.
    wire.routes[work] = 503
    assert B.url_to_doi(url, allow_fetch=False) == (
        None,
        FAILED + f"CrossRef verification failed for {doi}: "
        f"503 Server Error: Service Unavailable for url: {work}",
    )

    # CrossRef answering that it has no such work stays a rejection.
    wire.routes[work] = 404
    assert B.url_to_doi(url, allow_fetch=False) == (None, UNRESOLVED + f"{doi} from {label}")

    # Positive control: CrossRef has the work, and it is the answer.
    wire.routes[work] = 200
    assert B.url_to_doi(url, allow_fetch=False) == (doi, f"{label} (verified in CrossRef)")
    assert wire.sent == [work] * 4


def test_crossref_down_while_verifying_the_pages_own_doi_is_a_failed_lookup(wire, monkeypatch):
    monkeypatch.setattr(B, "doi_from_page_meta", lambda url: OUP_DOI)

    assert B.url_to_doi(OUP) == (
        None,
        FAILED + f"CrossRef verification failed for {OUP_DOI}: "
        f"CrossRef request failed for {OUP_DOI}: connection refused: {OUP_WORK}",
    )

    wire.routes[OUP_WORK] = 404
    assert B.url_to_doi(OUP) == (None, UNRESOLVED + f"{OUP_DOI} from citation_doi")

    # Positive control.
    wire.routes[OUP_WORK] = 200
    assert B.url_to_doi(OUP) == (
        OUP_DOI,
        "the page's own citation_doi meta tag (verified in CrossRef)",
    )


# ---------------------------------------------------------------- history

URL = "https://nph.onlinelibrary.wiley.com/doi/10.1111/nph.71477"
TITLE = "A conserved ARF-DNA interface"
VISIT_US = 1_765_000_000 * 1_000_000


def _places(path: Path) -> Path:
    """A places.sqlite with the two tables figcite reads and one visit."""
    con = sqlite3.connect(path)
    con.executescript(
        "create table moz_places (id integer primary key, url text, title text,"
        " last_visit_date integer);"
        "create table moz_historyvisits (id integer primary key, place_id integer,"
        " visit_date integer);"
    )
    con.execute("insert into moz_places values (1, ?, ?, ?)", (URL, TITLE, VISIT_US))
    con.execute("insert into moz_historyvisits values (1, 1, ?)", (VISIT_US,))
    con.commit()
    con.close()
    return path


def _not_a_database(path: Path) -> Path:
    path.write_bytes(b"SQLite format 3\x00" + b"\xff" * 4096)
    return path


def test_a_history_sqlite_cannot_read_raises_naming_the_file(tmp_path):
    bad = _not_a_database(tmp_path / "bad.sqlite")
    want = (
        f"could not read the Firefox history copied to {bad}: DatabaseError: file is not a database"
    )

    with pytest.raises(B.HistoryUnreadable) as by_title:
        B.lookup_by_title(bad, TITLE)
    assert str(by_title.value) == want
    assert isinstance(by_title.value.__cause__, sqlite3.DatabaseError)

    with pytest.raises(B.HistoryUnreadable) as by_time:
        B.lookup_by_time(bad, VISIT_US / 1e6)
    assert str(by_time.value) == want

    # Positive control: a readable history answers, and a title it does not
    # hold is still a plain None.
    good = _places(tmp_path / "places.sqlite")
    assert B.lookup_by_title(good, TITLE)["url"] == URL
    assert B.lookup_by_title(good, "A title Firefox never saw") is None
    assert B.lookup_by_time(good, VISIT_US / 1e6)["url"] == URL


def test_resolve_from_capture_says_the_history_was_unreadable_not_private(tmp_path, monkeypatch):
    profile = tmp_path / "abcd1234.default-release"
    profile.mkdir()
    _not_a_database(profile / "places.sqlite")
    monkeypatch.setattr(B, "firefox_profiles", lambda: [profile])
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(snapshots))
    monkeypatch.setattr(B, "url_to_doi", lambda url, allow_fetch: (WILEY_DOI, "the URL itself"))
    capture = {
        "process": "firefox.exe",
        "title": f"{TITLE} — Mozilla Firefox",
        "captured_local": "2025-12-06T05:46:40+00:00",
    }

    copies = []
    real_snapshot = B.snapshot_history

    def snapshot_history(p):
        copies.append(real_snapshot(p))
        return copies[-1]

    monkeypatch.setattr(B, "snapshot_history", snapshot_history)

    out = B.resolve_from_capture(capture)

    (copy,) = copies
    assert copy.parent.parent == snapshots
    # The copy of the history is removed once read, even when it was unreadable.
    assert list(snapshots.iterdir()) == []
    assert out["evidence"] == (
        f"could not read the Firefox history copied to {copy}: "
        "DatabaseError: file is not a database (from profile abcd1234.default-release)"
    )
    assert (out["doi"], out["grounded"]) == (None, False)

    # Positive control: the same capture over a readable history grounds.
    (profile / "places.sqlite").unlink()
    _places(profile / "places.sqlite")
    out = B.resolve_from_capture(capture)
    assert (out["doi"], out["grounded"], out["url"]) == (WILEY_DOI, True, URL)
