"""Reading Firefox's history: `_visit_dt`, `snapshot_history`, `lookup_by_time`.

Issue #19: the nightly mutation run left survivors in each. Their tests read
a match's URL and title, but never a visit time that no clock can show, the
folder a snapshot is copied into, or which visits the capture-time window
lets in at its edges and which of two visits counts as the nearest.

Firefox's side of the boundary runs for real here: places.sqlite files with
the two tables figcite reads, copied by `snapshot_history` and queried
read-only by the lookups. Nothing here touches the network.
"""

from __future__ import annotations

import os
import sqlite3
import time
from datetime import datetime, timezone

import pytest

from figcite import browser as B

# One instant, in the microseconds since the epoch that Firefox stores, and
# as `_visit_dt` reads it in UTC.
VISIT_US = 1_787_109_132_123_456
VISIT_UTC = "2026-08-19T03:12:12"


@pytest.fixture
def utc():
    """`_visit_dt` reads a local time. Pin the zone so it is one known value.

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


# --------------------------------------------------------------- _visit_dt


def test_a_visit_time_no_clock_can_show_reads_as_no_time(utc):
    """Firefox's visit dates are integers in a sqlite file, and a damaged or
    hand-edited profile can hold any integer. One past the year 9999 has no
    date to show, and reads as an empty string rather than raising out of a
    lookup that did find its page."""
    # The largest integer sqlite stores: about 292,000 years of microseconds.
    too_late = 2**63 - 1
    with pytest.raises((ValueError, OverflowError, OSError)):
        datetime.fromtimestamp(too_late / 1e6)  # the premise: no clock shows it

    assert B._visit_dt(too_late) == ""

    # Positive control: a real visit time reads to the second.
    assert B._visit_dt(VISIT_US) == VISIT_UTC
    assert VISIT_UTC == datetime.fromtimestamp(VISIT_US // 10**6, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S"
    )


# --------------------------------------------------------- snapshot_history


def places(path, visits=(), *, wal: bool = False):
    """A places.sqlite holding the two tables figcite reads, each visit (url,
    title, time in microseconds) one row in each. Returns the connection,
    still open, as Firefox keeps it while it runs.

    With `wal`, the database is in write-ahead mode, as Firefox's is, and the
    visits are left in places.sqlite-wal, not yet checkpointed into the
    database file: the state a page visited a moment ago is in."""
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
    for url, title, visited_us in visits:
        place_id = con.execute(
            "insert into moz_places (url, title, last_visit_date) values (?, ?, ?)",
            (url, title, visited_us),
        ).lastrowid
        con.execute(
            "insert into moz_historyvisits (place_id, visit_date) values (?, ?)",
            (place_id, visited_us),
        )
    con.commit()
    return con


PAPER_URL = (
    "https://www.frontiersin.org/journals/plant-science/articles/10.3389/fpls.2017.00491/full"
)
PAPER_TITLE = "Frontiers | Phenotyping roots in darkness"


@pytest.fixture
def temp(tmp_path, monkeypatch):
    """Where `tempfile` makes its folders during this test: inside the
    test's own directory, so each snapshot can be found and none is left in
    the machine's shared temporary directory."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(folder))
    return folder


def test_a_snapshot_is_a_figcite_named_folder_holding_the_history_and_its_journal(
    tmp_path, temp, utc
):
    """Firefox keeps places.sqlite open, and the visits of the last moments
    are in places.sqlite-wal, not yet in the database file. So the copy takes
    the database, its -wal and its -shm, byte for byte, into one new folder
    of its own. The folder is named for figcite (`figcite-hist-...`): the
    copies hold the user's browsing history, so whoever finds one in the
    temporary directory (a process killed before `resolve_from_capture`
    removes it) can tell whose it is, and only a folder so named is removed.

    And it is the -wal that makes a visit from a moment ago findable: read
    without it, the same history does not have that page.
    """
    profile = tmp_path / "abcd1234.default-release"
    profile.mkdir()
    live = places(profile / "places.sqlite", [(PAPER_URL, PAPER_TITLE, VISIT_US)], wal=True)
    try:
        originals = {
            name: (profile / name).read_bytes()
            for name in ("places.sqlite", "places.sqlite-wal", "places.sqlite-shm")
        }
        assert len(originals["places.sqlite-wal"]) > 0  # the visit is in the journal

        snapshot = B.snapshot_history(profile)

        assert snapshot is not None
        folder = snapshot.parent
        assert [p.name for p in temp.iterdir()] == [folder.name]
        assert folder.name.startswith("figcite-hist-")
        assert len(folder.name) > len("figcite-hist-")
        assert snapshot.name == "places.sqlite"
        assert {p.name: p.read_bytes() for p in folder.iterdir()} == originals

        # The visit made a moment ago is found in the snapshot...
        assert B.lookup_by_title(snapshot, PAPER_TITLE) == {
            "url": PAPER_URL,
            "title": PAPER_TITLE,
            "visited": VISIT_UTC,
            "match": "exact-title",
            "ambiguous": False,
        }
        # ...and not in the database file alone, which is why the -wal goes too.
        alone = tmp_path / "alone"
        alone.mkdir()
        (alone / "places.sqlite").write_bytes(originals["places.sqlite"])
        # Read directly, not through lookup_by_title, which also answers None
        # when a database cannot be read: the table is there, the page is not.
        con = sqlite3.connect(f"file:{alone / 'places.sqlite'}?mode=ro", uri=True)
        try:
            assert con.execute("select url, title from moz_places").fetchall() == []
        finally:
            con.close()
    finally:
        live.close()


def test_a_history_with_no_journal_is_copied_alone(tmp_path, temp):
    """A Firefox that has closed cleanly has folded its -wal back in and
    removed it. The database alone is copied, and nothing else is made up."""
    profile = tmp_path / "abcd1234.default-release"
    profile.mkdir()
    places(profile / "places.sqlite", [(PAPER_URL, PAPER_TITLE, VISIT_US)]).close()

    snapshot = B.snapshot_history(profile)

    assert snapshot is not None
    assert [p.name for p in snapshot.parent.iterdir()] == ["places.sqlite"]
    assert snapshot.read_bytes() == (profile / "places.sqlite").read_bytes()
    assert snapshot.parent.name.startswith("figcite-hist-")
    assert snapshot.parent.parent == temp

    # Refusal in the same test: a profile with no history has no snapshot,
    # and leaves no folder behind.
    empty = tmp_path / "empty.default"
    empty.mkdir()
    assert B.snapshot_history(empty) is None
    assert [p.name for p in temp.iterdir()] == [snapshot.parent.name]


# ----------------------------------------------------------- lookup_by_time

# A capture time on a whole second, so the window's edges are whole
# microseconds and a visit can sit exactly on one.
CAPTURE_S = 1_787_109_132
CAPTURE_US = CAPTURE_S * 10**6


def at(offset_s: int) -> int:
    """A visit time `offset_s` seconds from the capture, in microseconds."""
    return CAPTURE_US + offset_s * 10**6


def visited_at(offset_s: int) -> str:
    """That visit time as `visited` reads it in UTC."""
    return datetime.fromtimestamp(CAPTURE_S + offset_s, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def nearest(url: str, title: str, offset_s: int) -> dict:
    """What `lookup_by_time` answers for that visit."""
    return {
        "url": url,
        "title": title,
        "visited": visited_at(offset_s),
        "match": "nearest-visit",
        "ambiguous": True,
    }


def history(tmp_path, name: str, visits) -> str:
    """A closed places.sqlite named `name` holding `visits`."""
    path = tmp_path / f"{name}.sqlite"
    places(path, visits).close()
    return path


def test_the_window_reaches_three_minutes_either_side_of_the_capture_and_no_further(tmp_path, utc):
    """By default a visit counts if it is within 180 s of the capture, edges
    included. One second past either edge is a different moment: a page
    opened four minutes before the snip says nothing about which tab was on
    screen, and a guess drawn from it would be filed as the source."""
    for offset in (-181, 181):
        db = history(tmp_path, f"out{offset}", [(PAPER_URL, PAPER_TITLE, at(offset))])
        assert B.lookup_by_time(db, float(CAPTURE_S)) is None, offset

    for offset in (-180, 180):
        db = history(tmp_path, f"in{offset}", [(PAPER_URL, PAPER_TITLE, at(offset))])
        assert B.lookup_by_time(db, float(CAPTURE_S)) == nearest(PAPER_URL, PAPER_TITLE, offset)

    # The caller's window replaces the default: 181 s lets the visit in.
    db = history(tmp_path, "wider", [(PAPER_URL, PAPER_TITLE, at(181))])
    assert B.lookup_by_time(db, float(CAPTURE_S), window_s=181) == nearest(
        PAPER_URL, PAPER_TITLE, 181
    )
    assert B.lookup_by_time(db, float(CAPTURE_S), window_s=180) is None


OTHER_URL = "https://www.example.org/news/greenhouse-open-day"
OTHER_TITLE = "Greenhouse open day"


def test_of_two_visits_in_the_window_the_one_nearest_the_capture_is_taken(tmp_path, utc):
    """Nearest in time, on either side: here the page visited 10 s before
    the capture, not the one 60 s after it, and then the one 10 s after, not
    the one 60 s before. Whichever was entered first, either way round."""
    before_is_nearer = [
        (OTHER_URL, OTHER_TITLE, at(60)),
        (PAPER_URL, PAPER_TITLE, at(-10)),
    ]
    after_is_nearer = [
        (OTHER_URL, OTHER_TITLE, at(-60)),
        (PAPER_URL, PAPER_TITLE, at(10)),
    ]
    for name, visits, offset in (
        ("before", before_is_nearer, -10),
        ("before-reversed", before_is_nearer[::-1], -10),
        ("after", after_is_nearer, 10),
        ("after-reversed", after_is_nearer[::-1], 10),
    ):
        db = history(tmp_path, name, visits)
        assert B.lookup_by_time(db, float(CAPTURE_S)) == nearest(PAPER_URL, PAPER_TITLE, offset), (
            name
        )

    # Refusal in the same test: a history with no visit near the capture
    # answers None, not its nearest visit an hour away.
    db = history(tmp_path, "far", [(PAPER_URL, PAPER_TITLE, at(-3600))])
    assert B.lookup_by_time(db, float(CAPTURE_S)) is None
