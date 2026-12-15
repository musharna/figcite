"""`browser.resolve_from_capture`, compared whole, on every route it can take.

Issue #19: the nightly mutation run left 57 of this function's 153 mutants
alive. Its tests looked for fragments of the evidence ("guess", "no history
entry", "msedge"), so the rest of the sentence could be anything. None
compared what an early return returns, so a renamed key, or a capture with
no title reported as grounded, passed. Two routes were never taken: a
matched page that gives no DOI, and a history that cannot be copied. And the
stand-ins for `snapshot_history`, `lookup_by_time` and `url_to_doi` ignored
what they were handed, so handing them None passed too.

So every test here compares the whole dict `resolve_from_capture` returns,
and what `url_to_doi` was handed.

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
# ...and what it answers for a page that gives no DOI.
NO_DOI_WHY = (
    "no DOI in the URL, no publisher pattern matched, no PubMed/PMC id, no citation_doi meta tag"
)

# 91 characters, so the 60 that a miss quotes are a real cut.
LONG_TITLE = (
    "Auxin response factors bind DNA as dimers through an interface conserved across land plants"
)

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
    """The answer when no page was matched: every key at its empty value
    except the reason."""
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

# A page Firefox recorded under a title other than the window's, visited 30 s
# after the capture, and the answer the capture time finds for it.
NEAR_TITLE = "Figure 3: ARF dimers on DNA"
NEAR_US = CAPTURED_US + 30_000_000
NEAREST = {
    "url": URL,
    "doi": DOI,
    "grounded": False,
    "evidence": (
        f"nearest-visit in Firefox history -> {URL_IN_EVIDENCE} -> DOI from {WHY}"
        "  [which tab was showing is a guess -- confirm before citing]"
    ),
    "history_match": {
        "url": URL,
        "title": NEAR_TITLE,
        "visited": "2026-08-19T03:12:42",
        "match": "nearest-visit",
        "ambiguous": True,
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

    def visit(self, profile: Path, url: str, title: str, visited_us: int) -> None:
        """Firefox records one more page. Its places.sqlite is touched now,
        so the profile becomes the newest."""
        con = sqlite3.connect(profile / "places.sqlite")
        place_id = con.execute(
            "insert into moz_places (url, title, last_visit_date) values (?, ?, ?)",
            (url, title, visited_us),
        ).lastrowid
        con.execute(
            "insert into moz_historyvisits (place_id, visit_date) values (?, ?)",
            (place_id, visited_us),
        )
        con.commit()
        con.close()

    def forget(self, profile: Path, url: str) -> None:
        """Firefox forgets a page and its visits, as "Forget About This
        Site" does."""
        con = sqlite3.connect(profile / "places.sqlite")
        con.execute(
            "delete from moz_historyvisits where place_id in "
            "(select id from moz_places where url = ?)",
            (url,),
        )
        con.execute("delete from moz_places where url = ?", (url,))
        con.commit()
        con.close()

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
    # snapshot_history copies into a fresh `tempfile.mkdtemp`, which
    # resolve_from_capture removes once read; make them inside the test.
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
    snapshot history", which blames the copy and not the browser the capture
    came from.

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


# ------------------------------------------------------- no window title


def test_a_capture_with_no_window_title_is_refused_before_history_is_opened(
    firefox, url_to_doi, monkeypatch
):
    """With no title there is nothing to look up: every key keeps its empty
    value, `grounded` above all, and Firefox's profiles are not even listed.
    A title that is only a browser's name is no title."""
    firefox.profile("abcd1234.default-release", [(URL, TITLE, CAPTURED_US)], modified=NEWER)
    listed = []
    real_firefox_profiles = B.firefox_profiles

    def firefox_profiles():
        listed.append(())
        return real_firefox_profiles()

    monkeypatch.setattr(B, "firefox_profiles", firefox_profiles)

    for capture in (
        {},
        {"process": "firefox"},
        {"process": "firefox", "title": None},
        {"process": "firefox", "title": ""},
        {"process": "firefox", "title": "   "},
        {"process": "firefox", "title": " - Mozilla Firefox"},
        {"process": "msedge", "title": " - Microsoft Edge"},
    ):
        assert B.resolve_from_capture(capture) == miss(
            "no window title recorded at capture time"
        ), capture
    assert listed == []
    assert url_to_doi.calls == []

    # Positive control: the same history, and a capture with a title.
    assert B.resolve_from_capture(FIREFOX_CAPTURE) == GROUNDED
    assert listed == [()]


# --------------------------------------- a title Firefox recorded


def test_a_title_firefox_recorded_once_is_grounded_and_the_clock_is_not_asked(firefox, url_to_doi):
    """The route a citation is filed by without a click. The page's URL goes
    to `url_to_doi` as it is, the history row comes back as
    `history_match`, and the evidence keeps 80 characters of the URL and
    `url_to_doi`'s reason whole.

    The capture has a time, and another page was visited nearer to it than
    the titled one. An exact title is evidence of which page was on screen
    and the clock is a guess, so the title's page is the answer.
    """
    firefox.profile(
        "abcd1234.default-release",
        [
            (URL, TITLE, CAPTURED_US - 120_000_000),
            (OTHER_URL, "Greenhouse open day", CAPTURED_US),
        ],
        modified=NEWER,
    )

    assert B.resolve_from_capture({**FIREFOX_CAPTURE, "captured_local": CAPTURED}) == {
        **GROUNDED,
        "history_match": {**GROUNDED["history_match"], "visited": "2026-08-19T03:10:12"},
    }
    assert url_to_doi.calls == [{"url": URL, "allow_fetch": True}]


def test_a_title_two_pages_share_is_matched_but_left_for_a_person_to_confirm(firefox, url_to_doi):
    """Two URLs carry the window's title. The one visited last is matched and
    its DOI found, but which of the two was on screen is not known, so the
    answer is not grounded, and the evidence says to confirm it: the whole
    sentence, two spaces after the reason."""
    older_url = "https://www.biorxiv.org/content/10.1101/2026.03.14.643210v2"
    profile = firefox.profile(
        "abcd1234.default-release",
        [(URL, TITLE, CAPTURED_US), (older_url, TITLE, CAPTURED_US - 86_400_000_000)],
        modified=NEWER,
    )

    assert B.resolve_from_capture(FIREFOX_CAPTURE) == {
        "url": URL,
        "doi": DOI,
        "grounded": False,
        "evidence": (
            f"exact-title in Firefox history -> {URL_IN_EVIDENCE} -> DOI from {WHY}"
            "  [which tab was showing is a guess -- confirm before citing]"
        ),
        "history_match": {**GROUNDED["history_match"], "ambiguous": True},
    }

    # Positive control: once only one page has the title, it is grounded.
    firefox.forget(profile, older_url)
    assert B.resolve_from_capture(FIREFOX_CAPTURE) == GROUNDED
    assert url_to_doi.calls == [{"url": URL, "allow_fetch": True}] * 2


# --------------------------------------------- the clock, as a guess


def test_a_title_firefox_never_recorded_falls_back_to_the_visit_nearest_the_capture(
    firefox, url_to_doi
):
    """Firefox recorded the page under another title, so the window's title
    is not found and the capture time picks the visit nearest to it: 30 s
    after, where another page was visited 2 min before. The time is read in
    the watcher's own format, offset and all. A guess about which tab was
    showing is never grounded, and says so."""
    firefox.profile(
        "abcd1234.default-release",
        [
            (OTHER_URL, "Greenhouse open day", CAPTURED_US - 120_000_000),
            (URL, NEAR_TITLE, NEAR_US),
        ],
        modified=NEWER,
    )

    assert B.resolve_from_capture({**FIREFOX_CAPTURE, "captured_local": CAPTURED}) == NEAREST

    # Positive control: a capture whose window title Firefox did record is
    # grounded by that title, time or no time.
    assert B.resolve_from_capture(
        {
            "process": "firefox",
            "title": f"{NEAR_TITLE} - Mozilla Firefox",
            "captured_local": CAPTURED,
        }
    ) == {
        **GROUNDED,
        "history_match": {
            **NEAREST["history_match"],
            "match": "exact-title",
            "ambiguous": False,
        },
    }
    assert url_to_doi.calls == [{"url": URL, "allow_fetch": True}] * 2


def test_a_capture_time_that_cannot_be_read_is_a_miss_not_a_crash(firefox, url_to_doi):
    """A capture time that is not an ISO 8601 timestamp cannot anchor the
    clock, so the title's miss stands, as if there were no time at all."""
    firefox.profile("abcd1234.default-release", [(URL, NEAR_TITLE, NEAR_US)], modified=NEWER)

    for when in ("yesterday afternoon", "2026-08-18T25:61:00", 1787109132):
        assert B.resolve_from_capture({**FIREFOX_CAPTURE, "captured_local": when}) == miss(
            "no history entry titled 'A conserved ARF-DNA interface underlies auxin response' "
            "(private-browsing windows leave no history)"
        ), when
    assert url_to_doi.calls == []

    # Positive control: the watcher's own timestamp finds the visit.
    assert B.resolve_from_capture({**FIREFOX_CAPTURE, "captured_local": CAPTURED}) == NEAREST
    assert url_to_doi.calls == [{"url": URL, "allow_fetch": True}]


# ------------------------------------------------- nothing matched


def test_a_title_firefox_never_recorded_is_a_miss_that_quotes_it(firefox, url_to_doi):
    """With no capture time there is no clock to fall back on. The evidence
    quotes the first 60 characters of the title looked for, and gives the
    one reason a page open in Firefox leaves no history."""
    profile = firefox.profile(
        "abcd1234.default-release",
        [(OTHER_URL, "Greenhouse open day", CAPTURED_US)],
        modified=NEWER,
    )
    capture = {"process": "firefox", "title": f"{LONG_TITLE} - Mozilla Firefox"}

    assert B.resolve_from_capture(capture) == miss(
        "no history entry titled 'Auxin response factors bind DNA as dimers through an interfa' "
        "(private-browsing windows leave no history)"
    )
    assert url_to_doi.calls == []

    # Positive control: once Firefox has recorded the page, it is found.
    firefox.visit(profile, URL, LONG_TITLE, CAPTURED_US)
    assert B.resolve_from_capture(capture) == {
        **GROUNDED,
        "history_match": {**GROUNDED["history_match"], "title": LONG_TITLE},
    }
    assert url_to_doi.calls == [{"url": URL, "allow_fetch": True}]


def test_a_matched_page_that_gives_no_doi_reports_the_page_and_why(firefox, url_to_doi):
    """The page was found, so its URL and the history row are reported, but
    `url_to_doi` found no DOI in it. Nothing is grounded, and the evidence
    names the match, 80 characters of the URL and `url_to_doi`'s reason."""
    firefox.profile("abcd1234.default-release", [(URL, TITLE, CAPTURED_US)], modified=NEWER)
    url_to_doi.answer = (None, NO_DOI_WHY)

    assert B.resolve_from_capture(FIREFOX_CAPTURE) == {
        "url": URL,
        "doi": None,
        "grounded": False,
        "evidence": f"matched exact-title -> {URL_IN_EVIDENCE} but {NO_DOI_WHY}",
        "history_match": GROUNDED["history_match"],
    }

    # Positive control: once a DOI is found for the same page, it is grounded.
    url_to_doi.answer = (DOI, WHY)
    assert B.resolve_from_capture(FIREFOX_CAPTURE) == GROUNDED
    assert url_to_doi.calls == [{"url": URL, "allow_fetch": True}] * 2


# ---------------------------------------------- what the caller says


def test_whether_the_page_may_be_downloaded_is_the_callers_to_say(firefox, url_to_doi):
    """`allow_fetch` goes to `url_to_doi` as given, and is True when the
    caller does not say. `clipboard.infer_source` does not say, so the
    watcher may read a page's own citation_doi meta tag."""
    firefox.profile("abcd1234.default-release", [(URL, TITLE, CAPTURED_US)], modified=NEWER)

    assert B.resolve_from_capture(FIREFOX_CAPTURE) == GROUNDED
    assert B.resolve_from_capture(FIREFOX_CAPTURE, allow_fetch=False) == GROUNDED
    assert B.resolve_from_capture(FIREFOX_CAPTURE, allow_fetch=True) == GROUNDED
    assert url_to_doi.calls == [
        {"url": URL, "allow_fetch": True},
        {"url": URL, "allow_fetch": False},
        {"url": URL, "allow_fetch": True},
    ]


def test_the_browser_is_read_from_the_process_name_as_windows_gives_it(firefox, url_to_doi):
    """`process` is the foreground window's process name, as Windows gives
    it: its case varies, it may keep ".exe", and the watcher does not tidy
    it. Each spelling of a browser figcite cannot read is named in lower
    case without ".exe". Firefox, no process, and a program that is not one
    of those browsers are not named."""
    no_profile = "no Firefox profile with a places.sqlite was found"

    for process, named in (
        ("msedge", "msedge"),
        ("MSEdge.exe", "msedge"),
        (" chrome.EXE ", "chrome"),
        ("Brave", "brave"),
        ("opera", "opera"),
        ("vivaldi.exe", "vivaldi"),
    ):
        assert B.resolve_from_capture({"process": process, "title": TITLE}) == miss(
            f"the capture came from '{named}', whose history figcite cannot read "
            f"(only firefox is supported); {no_profile}"
        ), process
    for capture in (
        {"process": "firefox", "title": TITLE},
        {"process": "Firefox.exe", "title": TITLE},
        {"process": "", "title": TITLE},
        {"process": None, "title": TITLE},
        {"title": TITLE},
        {"process": "notepad.exe", "title": TITLE},
        {"process": "msedge.exe.bak", "title": TITLE},
    ):
        assert B.resolve_from_capture(capture) == miss(no_profile), capture
    assert url_to_doi.calls == []

    # Positive control: with a profile, a Firefox capture is grounded.
    firefox.profile("abcd1234.default-release", [(URL, TITLE, CAPTURED_US)], modified=NEWER)
    assert B.resolve_from_capture({"process": "Firefox.exe", "title": TITLE}) == GROUNDED
    assert url_to_doi.calls == [{"url": URL, "allow_fetch": True}]
