"""`browser.resolve_from_capture`, compared whole, on every route it can take.

Every test here compares the whole dict `resolve_from_capture` returns, and
what `url_to_doi` was handed.

Firefox's side of the boundary runs for real: a Windows user's profile
directories, ordered by `firefox_profiles`, copied by `snapshot_history`, and
a places.sqlite holding the two tables figcite reads, queried by
`lookup_by_title` and `lookup_by_time`. Two things are replaced: Windows,
which only names the user's home directory here, and the network.
`url_to_doi`, which asks CrossRef, answers from the test and records the
arguments it was handed, bound to its real signature, and `requests` cannot
send anything at all.

A real Firefox history database is read by the live tests in
`test_browser.py`.
"""

from __future__ import annotations

import inspect
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from requests.adapters import HTTPAdapter

from figcite import browser as B
from figcite import clipboard

# What `_win_userprofile` reports on the user's machine. Only `win_to_wsl`
# reads it, to find the WSL view of that directory.
WINDOWS_HOME = r"C:\Users\someone"

TITLE = "A conserved ARF-DNA interface underlies auxin response"
# 96 characters, so the 80 that the evidence keeps is a real cut.
URL = "https://academic.oup.com/plcell/article/38/2/koag014/8400123?searchresult=1&login=false#figure-3"
URL_IN_EVIDENCE = "https://academic.oup.com/plcell/article/38/2/koag014/8400123?searchresult=1&logi"
OTHER_URL = "https://www.example.org/news/greenhouse-open-day"

# What `url_to_doi` answers for URL, unless a test says otherwise.
DOI = "10.5555/figcite.arf.2026"
WHY = "the page's own citation_doi meta tag (verified in CrossRef)"

# The watcher writes captured_local with .NET's round-trip format ("o"):
# seven fractional digits and the UTC offset. The same instant, in the
# microseconds since the epoch that Firefox stores, and as `visited` reads it
# in UTC.
CAPTURED = "2026-08-18T23:12:12.1234567-04:00"
CAPTURED_US = 1_787_109_132_123_456
CAPTURED_VISITED = "2026-08-19T03:12:12"

# A Firefox profile's places.sqlite is touched on every visit, and figcite
# searches the profile touched last. These are the modification times the
# tests give their profiles; any profile written during a test is newer.
OLDER, NEWER = 1_700_000_000, 1_700_100_000

FIREFOX_CAPTURE = {"process": "firefox", "title": f"{TITLE} - Mozilla Firefox"}
EDGE_CAPTURE = {"process": "msedge", "title": f"{TITLE} - Microsoft Edge"}
EDGE_CANNOT_BE_READ = (
    "the capture came from 'msedge', whose history figcite cannot read "
    "(only firefox is supported); "
)


def miss(evidence: str) -> dict[str, Any]:
    """The answer when nothing was found in history: every key at its empty
    value except the reason."""
    return {
        "url": None,
        "doi": None,
        "grounded": False,
        "evidence": evidence,
        "history_match": None,
    }


# The answer for FIREFOX_CAPTURE when Firefox recorded TITLE once, for URL,
# at the moment of the capture, and URL gives DOI.
GROUNDED = {
    "url": URL,
    "doi": DOI,
    "grounded": True,
    "evidence": f"exact-title in Firefox history -> {URL_IN_EVIDENCE} -> DOI from {WHY}",
    "history_match": {
        "url": URL,
        "title": TITLE,
        "visited": CAPTURED_VISITED,
        "match": "exact-title",
        "ambiguous": False,
    },
}


class Unexpected(BaseException):
    """Raised where the route under test must not reach.

    A BaseException, like conftest's `_InteropBlocked`, so no `except
    Exception` on the way can turn it into an answer that passes.
    """


class Recorder:
    """Stands in for one function and answers `answer`.

    Each call is bound to the real function's signature first, so a call the
    real one would reject fails here too, and it is recorded as the
    arguments it binds to with every default filled in: leaving out an
    argument and passing its default are recorded alike.
    """

    def __init__(self, real, answer) -> None:
        self._signature = inspect.signature(real)
        self.answer = answer
        self.calls: list[dict[str, Any]] = []

    def __call__(self, *args, **kwargs):
        bound = self._signature.bind(*args, **kwargs)
        bound.apply_defaults()
        self.calls.append(dict(bound.arguments))
        return self.answer


class Firefox:
    """A Windows user's Firefox profiles, laid out as Firefox lays them out:
    AppData/Roaming/Mozilla/Firefox/Profiles/<profile>/places.sqlite."""

    def __init__(self, home: Path) -> None:
        self.profiles = home / "AppData" / "Roaming" / "Mozilla" / "Firefox" / "Profiles"

    def profile(self, name: str, visits=(), *, modified: int) -> Path:
        """A profile whose history holds `visits`, each (url, title, visit
        time in microseconds since the epoch), in the two tables figcite
        reads: one row in `moz_places` per page, one in `moz_historyvisits`
        per visit."""
        profile = self.profiles / name
        profile.mkdir(parents=True)
        db = profile / "places.sqlite"
        con = sqlite3.connect(db)
        con.execute(
            "create table moz_places (id integer primary key, url text, "
            "title text, last_visit_date integer)"
        )
        con.execute(
            "create table moz_historyvisits (id integer primary key, "
            "place_id integer, visit_date integer)"
        )
        for place_id, (url, title, visited_us) in enumerate(visits, start=1):
            con.execute(
                "insert into moz_places values (?, ?, ?, ?)",
                (place_id, url, title, visited_us),
            )
            con.execute(
                "insert into moz_historyvisits values (?, ?, ?)",
                (place_id, place_id, visited_us),
            )
        con.commit()
        con.close()
        os.utime(db, (modified, modified))
        return profile

    def profile_that_cannot_be_copied(self, name: str, *, modified: int) -> Path:
        """A profile whose places.sqlite exists but cannot be read as a file
        (here it is a directory), so copying it fails."""
        profile = self.profiles / name
        (profile / "places.sqlite").mkdir(parents=True)
        os.utime(profile / "places.sqlite", (modified, modified))
        return profile


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """`requests` sends nothing from this file: every route is answered by
    the test. This does not lean on conftest's socket guard, which lets a
    loopback HTTPS proxy through."""

    def send(adapter, request, **kwargs):
        raise Unexpected(f"a request left the test: {request.method} {request.url}")

    monkeypatch.setattr(HTTPAdapter, "send", send)


@pytest.fixture
def utc():
    """`visited` is a local time. Pin the zone so it is one known value.

    Not through `monkeypatch`: its undo runs after this fixture's teardown,
    and `tzset` has to run after the zone is restored, not before.
    """
    before = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    yield
    if before is None:
        del os.environ["TZ"]
    else:
        os.environ["TZ"] = before
    time.tzset()


@pytest.fixture
def firefox(tmp_path, monkeypatch, utc):
    """An empty Firefox profile directory for the user Windows names, and
    snapshots of its history taken inside this test's own directory."""

    def win_to_wsl(path):
        if path != WINDOWS_HOME:
            raise Unexpected(f"win_to_wsl was handed {path!r}, not the user's home")
        return str(tmp_path / "home")

    monkeypatch.setattr(B, "_win_userprofile", lambda: WINDOWS_HOME)
    monkeypatch.setattr(clipboard, "win_to_wsl", win_to_wsl)
    # snapshot_history copies into a fresh `tempfile.mkdtemp`, and never
    # removes the copy; keep the copies with the test.
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(snapshots))
    return Firefox(tmp_path / "home")


@pytest.fixture
def url_to_doi(monkeypatch):
    """`url_to_doi`, answering (DOI, WHY) and recording what it was handed."""
    recorder = Recorder(B.url_to_doi, (DOI, WHY))
    monkeypatch.setattr(B, "url_to_doi", recorder)
    return recorder


# -------------------------------------- a browser figcite cannot read


def test_a_capture_from_a_browser_figcite_cannot_read_says_so_when_firefox_history_cannot_be_copied(
    firefox, url_to_doi
):
    """Every route that ends without a match tells a capture from a browser
    whose history figcite cannot read that this is why. The failed copy of
    Firefox's history did not: an Edge capture was told only "could not
    snapshot history", which points at Firefox, and would have missed with a
    good copy too.

    Only the newest profile is searched, so the profile named is the newest,
    with an older one beside it.
    """
    firefox.profile(
        "older.default", [(OTHER_URL, "Greenhouse open day", CAPTURED_US)], modified=OLDER
    )
    firefox.profile_that_cannot_be_copied("newest.default-release", modified=NEWER)

    assert B.resolve_from_capture(EDGE_CAPTURE) == miss(
        EDGE_CANNOT_BE_READ + "could not snapshot history from newest.default-release"
    )
    assert B.resolve_from_capture(FIREFOX_CAPTURE) == miss(
        "could not snapshot history from newest.default-release"
    )
    assert url_to_doi.calls == []

    # Positive control: once the newest profile's history can be copied, a
    # title Firefox recorded grounds.
    (firefox.profiles / "newest.default-release" / "places.sqlite").rmdir()
    firefox.profiles.joinpath("newest.default-release").rmdir()
    firefox.profile("newest.default-release", [(URL, TITLE, CAPTURED_US)], modified=NEWER)

    assert B.resolve_from_capture(FIREFOX_CAPTURE) == GROUNDED
    assert url_to_doi.calls == [{"url": URL, "allow_fetch": True}]


def test_a_capture_from_a_browser_figcite_cannot_read_is_not_offered_private_browsing_as_the_reason(
    firefox, url_to_doi
):
    """A capture from Edge, Chrome, Brave, Opera or Vivaldi is looked up in
    Firefox's history, and its page is usually not there. browser.py says
    "blaming private browsing there is a wrong diagnosis of a real miss", and
    the evidence still ended "(private-browsing windows leave no history)"
    after naming the browser. For a Firefox capture private browsing IS a
    likely reason, and it is still given.
    """
    firefox.profile(
        "abcd1234.default-release",
        [(OTHER_URL, "Greenhouse open day", CAPTURED_US)],
        modified=NEWER,
    )

    assert B.resolve_from_capture(EDGE_CAPTURE) == miss(
        EDGE_CANNOT_BE_READ
        + "no history entry titled 'A conserved ARF-DNA interface underlies auxin response'"
    )
    assert B.resolve_from_capture(FIREFOX_CAPTURE) == miss(
        "no history entry titled 'A conserved ARF-DNA interface underlies auxin response' "
        "(private-browsing windows leave no history)"
    )
    # Without a Firefox profile at all, the browser was already named.
    firefox.profiles.joinpath("abcd1234.default-release", "places.sqlite").unlink()
    assert B.resolve_from_capture(EDGE_CAPTURE) == miss(
        EDGE_CANNOT_BE_READ + "no Firefox profile with a places.sqlite was found"
    )
    assert url_to_doi.calls == []

    # Positive control: a title Firefox recorded grounds.
    firefox.profiles.joinpath("abcd1234.default-release").rmdir()
    firefox.profile("abcd1234.default-release", [(URL, TITLE, CAPTURED_US)], modified=NEWER)

    assert B.resolve_from_capture(FIREFOX_CAPTURE) == GROUNDED
    assert url_to_doi.calls == [{"url": URL, "allow_fetch": True}]
