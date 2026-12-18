"""Regressions from the correctness review of `figcite/browser.py`.

Each test was run against the module as it stood before its fix and seen to
fail for the reason its docstring gives; each also holds a positive control,
the legitimate path, in the same test.

Firefox's side of the boundary is real here: places.sqlite files with the two
tables figcite reads, copied by `snapshot_history` and read by the lookups.
The network is replaced at `requests`' transport adapter, so the real
`requests` stack builds each request and decodes each reply; nothing leaves.
"""

from __future__ import annotations

import http
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import browser as B
from figcite import clipboard
from figcite.crossref import LookupUnavailable

WINDOWS_HOME = r"C:\Users\reader"
PAPER_URL = (
    "https://www.frontiersin.org/journals/plant-science/articles/10.3389/fpls.2017.00491/full"
)
PAPER_TITLE = "Frontiers | Phenotyping roots in darkness"
PAPER_DOI = "10.3389/fpls.2017.00491"
VISIT_US = 1_787_109_132_123_456
VISIT_UTC = "2026-08-19T03:12:12"


class Unexpected(BaseException):
    """A request no test queued an answer for. A BaseException, so no
    `except Exception` in the code under test can turn it into an answer."""


@pytest.fixture
def utc():
    """`visited` is a local time; pin the zone (tzset after restore, so not
    through monkeypatch, whose undo runs after this teardown)."""
    before = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    yield
    if before is None:
        del os.environ["TZ"]
    else:
        os.environ["TZ"] = before
    time.tzset()


def places(path: Path, rows=(), *, wal: bool = False) -> sqlite3.Connection:
    """A places.sqlite holding moz_places and moz_historyvisits. Each row is
    (url, title, last_visit_date-or-None); a row with a time also gets a
    visit. Returned open, as Firefox keeps it."""
    con = sqlite3.connect(path)
    con.execute(
        "create table moz_places (id integer primary key, url text, title text, "
        "last_visit_date integer)"
    )
    con.execute(
        "create table moz_historyvisits (id integer primary key, place_id integer, "
        "visit_date integer)"
    )
    con.commit()
    if wal:
        assert con.execute("pragma journal_mode=wal").fetchone() == ("wal",)
        con.execute("pragma wal_autocheckpoint=0")
    for url, title, visited in rows:
        pid = con.execute(
            "insert into moz_places (url, title, last_visit_date) values (?, ?, ?)",
            (url, title, visited),
        ).lastrowid
        if visited is not None:
            con.execute(
                "insert into moz_historyvisits (place_id, visit_date) values (?, ?)",
                (pid, visited),
            )
    con.commit()
    return con


class Wire:
    """`requests`' transport adapter: each request recorded, then answered
    with the next queued `(status, body)` or exception."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.replies: list[Any] = []

    def send(self, request: requests.PreparedRequest, **_: Any) -> requests.Response:
        self.sent.append(request.url or "")
        if not self.replies:
            raise Unexpected(f"no reply queued for {request.method} {request.url}")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        status, body, ctype = reply
        response = requests.Response()
        response.status_code = status
        response.reason = http.HTTPStatus(status).phrase
        response.headers["Content-Type"] = ctype
        response._content = body
        response.encoding = "utf-8"
        response.url = request.url or ""
        response.request = request
        return response


@pytest.fixture
def wire(monkeypatch):
    w = Wire()
    monkeypatch.setattr(HTTPAdapter, "send", lambda adapter, request, **kw: w.send(request, **kw))
    return w


def html(*head: str) -> tuple[int, bytes, str]:
    return (
        200,
        ("<!DOCTYPE html><html><head>" + "".join(head) + "</head><body></body></html>").encode(),
        "text/html; charset=utf-8",
    )


def as_json(obj: Any) -> tuple[int, bytes, str]:
    return (200, json.dumps(obj).encode(), "application/json")


# ----------------------------------------------- history copies are removed


@pytest.fixture
def firefox(tmp_path, monkeypatch, utc):
    """A Firefox profile for the user Windows names, holding one visit to the
    paper; snapshots are made under this test's own temp folder."""
    home = tmp_path / "home"
    profiles = home / "AppData" / "Roaming" / "Mozilla" / "Firefox" / "Profiles"
    profile = profiles / "abcd1234.default-release"
    profile.mkdir(parents=True)
    places(profile / "places.sqlite", [(PAPER_URL, PAPER_TITLE, VISIT_US)], wal=True).close()

    def win_to_wsl(path):
        if path != WINDOWS_HOME:
            raise Unexpected(f"win_to_wsl was handed {path!r}")
        return str(home)

    monkeypatch.setattr(B, "_win_userprofile", lambda: WINDOWS_HOME)
    monkeypatch.setattr(clipboard, "win_to_wsl", win_to_wsl)
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(temp))
    return profile, temp


def test_the_copy_of_the_browsing_history_is_removed_once_it_has_been_read(firefox, monkeypatch):
    """`resolve_from_capture` copies the user's whole places.sqlite (and its
    -wal) into the temporary directory for every capture, and left every
    copy there: a full browsing history per snip, never removed. Now the
    copy lives only as long as the lookup that reads it, on a hit, on a
    miss, and when the lookup itself fails."""
    profile, temp = firefox
    monkeypatch.setattr(B, "url_to_doi", lambda url, allow_fetch=True: (PAPER_DOI, "the URL"))

    # Positive control: the lookup still reads the snapshot and grounds.
    out = B.resolve_from_capture({"title": f"{PAPER_TITLE} — Mozilla Firefox"})
    assert out["grounded"] is True
    assert out["doi"] == PAPER_DOI
    assert out["history_match"]["url"] == PAPER_URL
    assert list(temp.iterdir()) == []

    # A miss leaves nothing behind either.
    out = B.resolve_from_capture({"title": "A page Firefox never saw — Mozilla Firefox"})
    assert out["doi"] is None
    assert list(temp.iterdir()) == []

    # Nor does a lookup that raises out of the function.
    def boom(url, allow_fetch=True):
        raise KeyError("a bug downstream")

    monkeypatch.setattr(B, "url_to_doi", boom)
    with pytest.raises(KeyError, match="a bug downstream"):
        B.resolve_from_capture({"title": f"{PAPER_TITLE} — Mozilla Firefox"})
    assert list(temp.iterdir()) == []

    # The user's own history is untouched.
    assert (profile / "places.sqlite").is_file()


def test_a_snapshot_that_fails_part_way_leaves_no_folder_behind(tmp_path, monkeypatch):
    """When the database is copied but its journal cannot be, the half-made
    folder (holding a copy of the history) was left behind with nothing
    pointing at it. Now it is removed before None is answered."""
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(temp))
    profile = tmp_path / "abcd1234.default-release"
    profile.mkdir()
    places(profile / "places.sqlite", [(PAPER_URL, PAPER_TITLE, VISIT_US)]).close()
    # A -wal that cannot be copied as a file: copy2 refuses a directory.
    (profile / "places.sqlite-wal").mkdir()

    assert B.snapshot_history(profile) is None
    assert list(temp.iterdir()) == []

    # Positive control: with a journal that is a file, the snapshot is made.
    (profile / "places.sqlite-wal").rmdir()
    snap = B.snapshot_history(profile)
    assert snap is not None and snap.is_file()
    assert [p.name for p in temp.iterdir()] == [snap.parent.name]


def test_only_a_folder_snapshot_history_made_is_ever_removed(tmp_path, monkeypatch, utc):
    """The clean-up removes the folder `snapshot_history` made and nothing
    else: a history handed in from anywhere else (here, a stand-in that
    answers a file in a folder of the caller's) is left where it is."""
    db = tmp_path / "keep" / "places.sqlite"
    db.parent.mkdir()
    places(db, [(PAPER_URL, PAPER_TITLE, VISIT_US)]).close()
    profile = tmp_path / "p"
    profile.mkdir()
    monkeypatch.setattr(B, "firefox_profiles", lambda: [profile])
    monkeypatch.setattr(B, "snapshot_history", lambda p: db)
    monkeypatch.setattr(B, "url_to_doi", lambda url, allow_fetch=True: (PAPER_DOI, "the URL"))

    out = B.resolve_from_capture({"title": PAPER_TITLE})

    assert out["doi"] == PAPER_DOI
    assert db.is_file()


# ------------------------------------------- a place Firefox never visited


def test_a_page_with_no_recorded_visit_has_no_visit_time_not_1970(tmp_path, utc):
    """moz_places.last_visit_date is NULL for a place Firefox knows but has
    no visit for (a bookmark, a visit expired from history). The lookup read
    NULL as 0 and reported the page as visited at the Unix epoch,
    "1970-01-01T00:00:00", a visit that never happened."""
    db = tmp_path / "places.sqlite"
    places(
        db,
        [
            (PAPER_URL, PAPER_TITLE, None),
            ("https://example.org/visited", "Visited page", VISIT_US),
        ],
    ).close()

    assert B.lookup_by_title(db, PAPER_TITLE) == {
        "url": PAPER_URL,
        "title": PAPER_TITLE,
        "visited": "",
        "match": "exact-title",
        "ambiguous": False,
    }
    assert B._visit_dt(None) == ""
    # Positive control: a recorded visit reads to the second.
    assert B.lookup_by_title(db, "Visited page")["visited"] == VISIT_UTC


# ----------------------------------- a profile that goes while it is listed


def test_a_profile_whose_history_goes_while_profiles_are_listed_does_not_break_the_list(
    tmp_path, monkeypatch
):
    """`firefox_profiles` checked each profile's places.sqlite exists, then
    stat'ed it again to sort: a profile removed between the two (Firefox's
    "Refresh", a profile deleted in about:profiles) raised FileNotFoundError
    out of the listing, and took every capture's lookup with it. The race
    is driven for real: the file is deleted once the folder has been
    listed and each entry looked at."""
    home = tmp_path / "home"
    root = home / "AppData" / "Roaming" / "Mozilla" / "Firefox" / "Profiles"
    old, gone = root / "old.default", root / "gone.default-release"
    for p, mtime in ((old, 1_700_000_000), (gone, 1_800_000_000)):
        p.mkdir(parents=True)
        (p / "places.sqlite").write_bytes(b"")
        os.utime(p / "places.sqlite", (mtime, mtime))
    monkeypatch.setattr(B, "_win_userprofile", lambda: WINDOWS_HOME)
    monkeypatch.setattr(clipboard, "win_to_wsl", lambda p: str(home))

    real_iterdir = Path.iterdir

    def iterdir(self):
        entries = list(real_iterdir(self))
        yield from entries
        if self == root:
            (gone / "places.sqlite").unlink()

    # Positive control first, with no race: newest history first.
    assert B.firefox_profiles() == [gone, old]

    os.utime(gone / "places.sqlite", (1_800_000_000, 1_800_000_000))
    monkeypatch.setattr(Path, "iterdir", iterdir)
    listed = B.firefox_profiles()
    assert old in listed
    assert not (gone / "places.sqlite").exists()


# ----------------------------------- scanning a page for its citation_doi


def _scan_seconds(text: str) -> float:
    best = float("inf")
    for _ in range(3):
        t = time.perf_counter()
        B.CITATION_DOI_META.findall(text)
        best = min(best, time.perf_counter() - t)
    return best


def test_scanning_a_page_for_its_doi_tag_takes_time_in_proportion_to_the_page():
    """`doi_from_page_meta` searches up to 400,000 characters of whatever page
    was on screen with CITATION_DOI_META, whose `[^>]+` ran from every
    `<meta` to the next `>` anywhere in the page: on a page of `<meta`
    openings with no `>` that is quadratic, about 2.4 s for 48 KB and
    minutes for the 400 KB it reads, with the capture waiting on it.

    Not a wall-clock budget: the hostile page is timed against a benign page
    of the same length on the same host, in the same process, best of three.
    Linear scans of the two take comparable time (here, a few ms each); the
    quadratic scan took over 1,000x the benign one at this size."""
    n = 64_000
    hostile = ("<meta " * (n // 6 + 1))[:n]
    benign = ('<meta name="x" content="y">' * (n // 27 + 1))[:n]
    ratio = _scan_seconds(hostile) / max(_scan_seconds(benign), 1e-4)
    assert ratio < 50, f"the hostile page took {ratio:.0f}x as long as a benign one"

    # Positive control: the tag is still found in each spelling publishers use.
    for tag in (
        '<meta name="citation_doi" content="10.1/x">',
        "<meta content='10.1/x' name='citation_doi' />",
        '<META PROPERTY="DC.Identifier" CONTENT="10.1/x">',
    ):
        found = B.CITATION_DOI_META.findall(
            f"<head><title>t</title>{tag}<meta charset=utf-8></head>"
        )
        assert found == [tag], tag


def test_a_doi_tag_whose_content_is_entity_encoded_gives_the_doi_itself(wire):
    """An attribute value in HTML is entity-encoded, and a DOI can hold `<`,
    `>` and `&` (Wiley's SICI DOIs hold all three), so the tag declares
    `&lt;` where the DOI has `<`. The encoded text was returned as the DOI,
    which CrossRef does not have, so the page's own DOI was reported as a
    candidate that "none resolved"."""
    sici = "10.1002/(SICI)1097-4636(199601)30:1<1::AID-JBM1>3.0.CO;2-T"
    encoded = sici.replace("<", "&lt;").replace(">", "&gt;")
    wire.replies = [
        html(f'<meta name="citation_doi" content="{encoded}">'),
        html('<meta name="citation_doi" content="10.1000/a&amp;b">'),
        html('<meta name="citation_doi" content="10.1093/plphys/kiad510">'),
    ]

    assert B.doi_from_page_meta("https://onlinelibrary.wiley.com/doi/abs/x") == sici
    assert B.doi_from_page_meta("https://example.org/amp") == "10.1000/a&b"
    # Positive control: a DOI with nothing to decode is returned as written.
    assert B.doi_from_page_meta("https://academic.oup.com/x") == "10.1093/plphys/kiad510"


# ------------------------------------- a DOI whose slash the URL encodes


@pytest.mark.parametrize(
    "url, doi",
    [
        (
            "https://link.springer.com/article/10.1007%2Fs11192-019-03217-6",
            "10.1007/s11192-019-03217-6",
        ),
        (
            "https://link.springer.com/content/pdf/10.1007%2fs00122-020-03562-3.pdf",
            "10.1007/s00122-020-03562-3",
        ),
        ("https://example.org/cite?doi=10.1000%2Fxyz123&format=bib", "10.1000/xyz123"),
    ],
)
def test_a_doi_whose_slash_the_address_percent_encodes_is_read(url, doi):
    """Springer's links (and any DOI passed as a query value) write the DOI's
    slash as `%2F`. The pattern required a literal `/`, so no DOI was read
    from the address at all, though `_clean_doi_from_url` decodes escapes
    precisely so an encoded DOI comes out plain."""
    assert B.doi_from_url_text(url) == doi
    # Positive control: the same DOI with a literal slash.
    assert B.doi_from_url_text(url.replace("%2F", "/").replace("%2f", "/")) == doi


def test_a_percent_sign_that_does_not_encode_a_slash_is_not_a_doi():
    """Only `%2F` stands for the slash; `10.1007%20s...` is not a DOI."""
    assert B.doi_from_url_text("https://example.org/10.1007%20s11192-019") is None
    assert B.doi_from_url_text("https://example.org/10.1007/s11192-019") == "10.1007/s11192-019"


# -------------------------------- an NCBI or CrossRef reply of the wrong shape


@pytest.mark.parametrize(
    "reply",
    [
        pytest.param({"records": None}, id="records-null"),
        pytest.param({"records": ["PMC1234567"]}, id="record-not-an-object"),
        pytest.param({"records": {"doi": "10.1/x"}}, id="records-an-object"),
    ],
)
def test_an_idconv_reply_of_the_wrong_shape_is_a_failed_lookup(wire, reply):
    """A reply whose `records` is not a list of objects did not answer, like a
    reply without `records`. It raised TypeError or AttributeError out of
    `doi_from_ncbi_id`, which `url_to_doi` does not catch, so one malformed
    reply ended every route after it (the page's own citation_doi among
    them) and the capture was reported as a crash."""
    url = "https://pmc.ncbi.nlm.nih.gov/articles/PMC1234567/"
    wire.replies = [as_json(reply)]
    with pytest.raises(LookupUnavailable, match="NCBI id converter failed for PMC1234567"):
        B.doi_from_ncbi_id(url)

    # Positive control: a well-formed reply gives its DOI.
    wire.replies = [as_json({"records": [{"pmcid": "PMC1234567", "doi": "10.1/X"}]})]
    assert B.doi_from_ncbi_id(url) == "10.1/X"


@pytest.mark.parametrize(
    "result",
    [
        pytest.param(["not", "a", "record"], id="record-a-list"),
        pytest.param({"articleids": "10.1/x"}, id="articleids-a-string"),
        pytest.param({"articleids": [None]}, id="articleid-null"),
    ],
)
def test_an_esummary_reply_of_the_wrong_shape_is_a_failed_lookup(wire, result):
    url = "https://pubmed.ncbi.nlm.nih.gov/31234567/"
    wire.replies = [as_json({"result": {"31234567": result}})]
    with pytest.raises(LookupUnavailable, match="NCBI esummary failed for PMID 31234567"):
        B.doi_from_ncbi_id(url)

    wire.replies = [
        as_json({"result": {"31234567": {"articleids": [{"idtype": "doi", "value": "10.1/Y"}]}}})
    ]
    assert B.doi_from_ncbi_id(url) == "10.1/Y"


@pytest.mark.parametrize(
    "items",
    [
        pytest.param({"DOI": "10.1016/x"}, id="items-an-object"),
        pytest.param(["10.1016/x"], id="item-not-an-object"),
    ],
)
def test_an_alternative_id_reply_of_the_wrong_shape_is_a_failed_lookup(wire, monkeypatch, items):
    import figcite.crossref as C

    monkeypatch.setattr(C, "_MIN_INTERVAL", 0.0)
    url = "https://www.sciencedirect.com/science/article/pii/S0092867419301214"
    wire.replies = [as_json({"message": {"items": items}})]
    with pytest.raises(
        LookupUnavailable, match="alternative-id lookup failed for S0092867419301214"
    ):
        B.doi_from_alternative_id(url)

    wire.replies = [as_json({"message": {"items": [{"DOI": "10.1016/j.cell.2019.02.006"}]}})]
    assert B.doi_from_alternative_id(url) == "10.1016/j.cell.2019.02.006"


def test_a_malformed_ncbi_reply_does_not_stop_the_pages_own_doi_being_read(wire, monkeypatch):
    """Scoped to the route: the PubMed route is reported as a failed lookup,
    and the page's own citation_doi is still read and verified."""
    monkeypatch.setattr(B, "fetch_work", lambda doi: {"DOI": doi} if doi == "10.1/page" else None)
    url = "https://pmc.ncbi.nlm.nih.gov/articles/PMC1234567/"
    wire.replies = [
        as_json({"records": None}),
        html('<meta name="citation_doi" content="10.1/page">'),
    ]

    doi, why = B.url_to_doi(url)

    assert (doi, why) == (
        "10.1/page",
        "the page's own citation_doi meta tag (verified in CrossRef)",
    )


@pytest.mark.parametrize(
    "route, url, reply",
    [
        pytest.param(
            "NCBI id converter failed for PMC1234567",
            "https://pmc.ncbi.nlm.nih.gov/articles/PMC1234567/",
            {"records": [{"pmcid": "PMC1234567", "doi": 101}]},
            id="idconv-doi-a-number",
        ),
        pytest.param(
            "NCBI esummary failed for PMID 31234567",
            "https://pubmed.ncbi.nlm.nih.gov/31234567/",
            {"result": {"31234567": {"articleids": [{"idtype": "doi", "value": ["10.1/x"]}]}}},
            id="esummary-doi-a-list",
        ),
        pytest.param(
            "alternative-id lookup failed for S0092867419301214",
            "https://www.sciencedirect.com/science/article/pii/S0092867419301214",
            {"message": {"items": [{"DOI": {"value": "10.1/x"}}]}},
            id="crossref-doi-an-object",
        ),
    ],
)
def test_a_doi_field_that_is_not_text_is_a_failed_lookup(wire, monkeypatch, route, url, reply):
    """A record whose DOI field holds a number, a list or an object did not
    answer with a DOI. It was handed to `normalize_doi`, which raised
    AttributeError past `url_to_doi` like the shapes above."""
    import figcite.crossref as C

    monkeypatch.setattr(C, "_MIN_INTERVAL", 0.0)
    fn = B.doi_from_alternative_id if "pii" in url else B.doi_from_ncbi_id
    wire.replies = [as_json(reply)]
    with pytest.raises(LookupUnavailable, match=route):
        fn(url)

    # Positive control: the same record with its DOI as text.
    good = json.loads(json.dumps(reply).replace("101", '"10.1/ok"'))
    if "records" in reply:
        good["records"][0]["doi"] = "10.1/ok"
    elif "result" in reply:
        good["result"]["31234567"]["articleids"][0]["value"] = "10.1/ok"
    else:
        good["message"]["items"][0]["DOI"] = "10.1/ok"
    wire.replies = [as_json(good)]
    assert fn(url) == "10.1/ok"


# ------------------------------------------- branches no test reached alone


def test_an_empty_title_is_looked_up_as_no_match_without_reading_the_history(tmp_path, utc):
    """An empty title answers None before sqlite is asked: the path given is
    not even a database. Positive control: a real title over a real history."""
    assert B.lookup_by_title(tmp_path / "not-there.sqlite", "") is None
    db = tmp_path / "places.sqlite"
    places(db, [(PAPER_URL, PAPER_TITLE, VISIT_US)]).close()
    assert B.lookup_by_title(db, PAPER_TITLE)["visited"] == VISIT_UTC


def test_without_a_windows_home_or_a_profiles_folder_there_are_no_profiles(tmp_path, monkeypatch):
    """No Windows user profile (off WSL, or PowerShell failing) and a home
    with no Firefox Profiles folder both answer an empty list; the user's
    home is asked of `clipboard._win_userprofile`, whose answer is used."""
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: None)
    assert B._win_userprofile() is None
    assert B.firefox_profiles() == []

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: WINDOWS_HOME)
    monkeypatch.setattr(clipboard, "win_to_wsl", lambda p: str(home) if p == WINDOWS_HOME else p)
    assert B._win_userprofile() == WINDOWS_HOME
    assert B.firefox_profiles() == []

    # Positive control: the same home with a profile holding a history.
    profile = home / "AppData" / "Roaming" / "Mozilla" / "Firefox" / "Profiles" / "a.default"
    profile.mkdir(parents=True)
    (profile / "places.sqlite").write_bytes(b"")
    (profile.parent / "no-history.default").mkdir()
    assert B.firefox_profiles() == [profile]


# ------------------- a malformed record after the DOI does not hide the DOI


PMC_URL = "https://pmc.ncbi.nlm.nih.gov/articles/PMC1234567/"
PMID_URL = "https://pubmed.ncbi.nlm.nih.gov/31234567/"
PII_URL = "https://www.sciencedirect.com/science/article/pii/S0092867419301214"


@pytest.mark.parametrize(
    "url, good_first, bad_first, route",
    [
        pytest.param(
            PMC_URL,
            {"records": [{"doi": "10.1/good"}, {"doi": 12345}]},
            {"records": [{"doi": 12345}, {"doi": "10.1/good"}]},
            "NCBI id converter failed for PMC1234567",
            id="idconv-doi-field-not-text",
        ),
        pytest.param(
            PMC_URL,
            {"records": [{"doi": "10.1/good"}, "junk"]},
            {"records": ["junk", {"doi": "10.1/good"}]},
            "NCBI id converter failed for PMC1234567",
            id="idconv-record-not-an-object",
        ),
        pytest.param(
            PMID_URL,
            {
                "result": {
                    "31234567": {"articleids": [{"idtype": "doi", "value": "10.1/good"}, None]}
                }
            },
            {
                "result": {
                    "31234567": {"articleids": [None, {"idtype": "doi", "value": "10.1/good"}]}
                }
            },
            "NCBI esummary failed for PMID 31234567",
            id="esummary-articleid-not-an-object",
        ),
    ],
)
def test_a_malformed_record_after_the_doi_does_not_turn_the_doi_into_a_failure(
    wire, url, good_first, bad_first, route
):
    """The records are read in order and the first DOI is the answer, as
    before the shape checks: a malformed record AFTER it is never read. The
    checks read every record up front, so a good DOI followed by a bad
    record became a failed lookup (review of PR #118). A malformed record
    BEFORE any DOI is still a lookup that did not answer."""
    wire.replies = [as_json(good_first)]
    assert B.doi_from_ncbi_id(url) == "10.1/good"

    wire.replies = [as_json(bad_first)]
    with pytest.raises(LookupUnavailable, match=route):
        B.doi_from_ncbi_id(url)


def test_two_crossref_hits_are_an_ambiguous_identifier_whatever_the_second_holds(wire, monkeypatch):
    """Two hits for one PII is an identifier that is not evidence: None, as
    before the shape checks, which turned it into a failed lookup when the
    second hit was not an object. One hit that is not an object did not
    answer."""
    import figcite.crossref as C

    monkeypatch.setattr(C, "_MIN_INTERVAL", 0.0)
    wire.replies = [as_json({"message": {"items": [{"DOI": "10.1016/a"}, "junk"]}})]
    assert B.doi_from_alternative_id(PII_URL) is None

    wire.replies = [as_json({"message": {"items": ["junk"]}})]
    with pytest.raises(LookupUnavailable, match="alternative-id lookup failed"):
        B.doi_from_alternative_id(PII_URL)

    # Positive control: one well-formed hit is the answer.
    wire.replies = [as_json({"message": {"items": [{"DOI": "10.1016/a"}]}})]
    assert B.doi_from_alternative_id(PII_URL) == "10.1016/a"
