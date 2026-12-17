"""Hidden shared state: module globals, process-wide lists, and files one call
leaves behind for the next.

Each test drives a real code path and reads back exact values. Every test
holds a positive control beside the assertion it exists for, so a failure
cannot be the legitimate path breaking instead. A bug this audit found is
kept as a `strict` xfail that reproduces it; the reason names the defect.

Nothing here touches the network (conftest blocks sockets; `requests.get` is
replaced where a request would go out), PowerShell, the clipboard or Office.
"""

from __future__ import annotations

import sqlite3
import threading
import time
import types
from datetime import datetime

import pytest
import requests

from figcite import browser as B
from figcite import clipboard, service, store, zotero
from figcite import crossref as C
from figcite.provenance import Record


# ----------------------------------------------------- service._skipped

SHA_A = "a" * 64
SHA_B = "b" * 64


def _two_filed_captures(tmp_path, monkeypatch) -> None:
    """Two unconfirmed clipboard captures in the manifest, A filed first."""
    for sha in (SHA_A, SHA_B):
        store.put(Record(sha256=sha, dhash="0f" * 8, source_kind="clipboard", confirmed=False))
    # The staging queue conftest points at is one directory for the whole
    # session; this test reads only the manifest.
    monkeypatch.setattr(clipboard, "staging_dirs", lambda: (None, tmp_path / "no-staging"))


def _queue() -> list[str]:
    return [it.ref for it in service.pending_items()]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "service.skip records only membership in the process-global _skipped "
        "list, so re-skipping a card that is already skipped never moves it: "
        "once every card is skipped, Skip on the first card does nothing"
    ),
)
def test_skipping_a_card_again_moves_it_behind_the_card_skipped_since(tmp_path, monkeypatch):
    _two_filed_captures(tmp_path, monkeypatch)
    a, b = f"filed:{SHA_A}", f"filed:{SHA_B}"
    assert _queue() == [a, b]

    # Positive control: the first skip moves A to the back.
    service.skip(a)
    assert _queue() == [b, a]

    # Skipping B, now at the front, cycles it behind A.
    service.skip(b)
    assert _queue() == [a, b]

    # A is at the front again, and the web UI's Skip button on its card sends
    # exactly this. "Later" must put it behind B, which was skipped since.
    service.skip(a)
    assert _queue() == [b, a]


# ----------------------------------------------- crossref._last_call

TRIP = 0.25
START = 100.0
WORK_URL = "https://api.crossref.org/works/10.5555/badger.2021"


def _response(status: int) -> requests.Response:
    r = requests.Response()
    r.status_code = status
    r._content = b"{}"
    r.url = WORK_URL
    return r


class _Clock:
    """`crossref.time`: moves only when the code sleeps or a request is sent."""

    def __init__(self) -> None:
        self.now = START
        self.naps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.naps.append(seconds)
        self.now += seconds


@pytest.mark.xfail(
    strict=True,
    reason=(
        "crossref.throttled_get advances the module-global _last_call only "
        "when requests.get returns, so a request that raises leaves the "
        "throttle at the call before it and the next request goes out at once"
    ),
)
def test_a_request_that_raises_still_sets_the_next_requests_distance(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(C, "time", clock)
    monkeypatch.setattr(C, "_last_call", 0.0)
    monkeypatch.setattr(C, "_MIN_INTERVAL", 1.05)
    sent: list[float] = []
    outcomes = ["ok", "reset", "ok"]

    def fake_get(url, **kw):
        sent.append(clock.now)
        clock.now += TRIP
        if outcomes.pop(0) == "reset":
            raise requests.ConnectionError("connection reset by peer")
        return _response(200)

    monkeypatch.setattr(C.requests, "get", fake_get)

    assert C.throttled_get(WORK_URL).status_code == 200
    with pytest.raises(requests.ConnectionError, match="connection reset by peer"):
        C.throttled_get(WORK_URL)
    assert C.throttled_get(WORK_URL).status_code == 200

    # Positive control: after a request that came back, the next one waits
    # the full interval from when it came back.
    assert sent[:2] == [START, START + TRIP + 1.05]
    # The failed request was sent and answered (with a reset) too, so the one
    # after it keeps the same distance from it. pmc._get records the time in a
    # `finally` for exactly this reason.
    assert sent == [START, START + TRIP + 1.05, START + 2 * TRIP + 2 * 1.05]
    assert clock.naps == [1.05, 1.05]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "crossref.throttled_get reads and writes the module-global _last_call "
        "with no lock, so two threads (two /api/confirm requests on the "
        "threaded web server) both see the old time and request at once"
    ),
)
def test_two_threads_do_not_both_pass_the_crossref_throttle_at_once(monkeypatch):
    monkeypatch.setattr(C, "_last_call", 0.0)
    monkeypatch.setattr(C, "_MIN_INTERVAL", 1.05)

    events: list[tuple[str, str, float]] = []
    record = threading.Lock()
    first_in_flight = threading.Event()
    release_first = threading.Event()
    second_moved = threading.Event()

    def fake_sleep(seconds: float) -> None:
        # Recorded, not slept: the assertion is on what was asked for.
        with record:
            events.append(("sleep", threading.current_thread().name, seconds))
        if threading.current_thread().name == "second":
            second_moved.set()

    def fake_get(url, **kw):
        name = threading.current_thread().name
        with record:
            events.append(("get", name, 0.0))
        if name == "first":
            first_in_flight.set()
            # Held in flight until the second thread has had its chance.
            assert release_first.wait(10)
        else:
            second_moved.set()
        return _response(200)

    monkeypatch.setattr(
        C, "time", types.SimpleNamespace(monotonic=time.monotonic, sleep=fake_sleep)
    )
    monkeypatch.setattr(C.requests, "get", fake_get)

    codes: dict[str, int] = {}

    def call():
        codes[threading.current_thread().name] = C.throttled_get(WORK_URL).status_code

    first = threading.Thread(target=call, name="first")
    second = threading.Thread(target=call, name="second")
    first.start()
    assert first_in_flight.wait(10)
    second.start()
    # Wakes as soon as the second thread sleeps or sends. A throttle that
    # makes it wait on a lock wakes neither; the bound only stops this
    # waiting forever, and the outcome is read from `events`, not the clock.
    second_moved.wait(2)
    release_first.set()
    first.join(10)
    second.join(10)
    assert not first.is_alive() and not second.is_alive()

    # Positive control: both lookups were answered, and the first, whose
    # predecessor was long ago, went out without a wait.
    assert codes == {"first": 200, "second": 200}
    assert events[0] == ("get", "first", 0.0)
    # The second went out only after waiting (nearly) the whole interval.
    second_events = [e for e in events if e[1] == "second"]
    assert second_events[-1] == ("get", "second", 0.0)
    waited = sum(s for kind, _, s in second_events if kind == "sleep")
    assert waited >= 1.0, events


# ------------------------------------------- browser history snapshots

PAPER_URL = (
    "https://www.frontiersin.org/journals/plant-science/articles/10.3389/fpls.2017.00491/full"
)
PAPER_TITLE = "Frontiers | Phenotyping roots in darkness"
PAPER_DOI = "10.3389/fpls.2017.00491"
VISIT_US = 1_787_109_000 * 10**6


def _places(path) -> None:
    """A closed places.sqlite with the two tables figcite reads, one visit."""
    con = sqlite3.connect(path)
    try:
        con.execute(
            "create table moz_places (id integer primary key, url text, title text, "
            "last_visit_date integer)"
        )
        con.execute(
            "create table moz_historyvisits (id integer primary key, place_id integer, "
            "visit_date integer)"
        )
        pid = con.execute(
            "insert into moz_places (url, title, last_visit_date) values (?, ?, ?)",
            (PAPER_URL, PAPER_TITLE, VISIT_US),
        ).lastrowid
        con.execute(
            "insert into moz_historyvisits (place_id, visit_date) values (?, ?)",
            (pid, VISIT_US),
        )
        con.commit()
    finally:
        con.close()


@pytest.fixture
def temp(tmp_path, monkeypatch):
    """`tempfile`'s directory for this test, so whatever is left is visible."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(folder))
    return folder


@pytest.mark.xfail(
    strict=True,
    reason=(
        "browser.resolve_from_capture copies the user's Firefox history into "
        "a new figcite-hist-* temp folder on every call and never removes it, "
        "so a long `figcite watch` run leaves one per browser capture"
    ),
)
def test_resolving_a_browser_capture_leaves_no_history_copy_behind(tmp_path, temp, monkeypatch):
    profile = tmp_path / "abcd1234.default-release"
    profile.mkdir()
    _places(profile / "places.sqlite")
    monkeypatch.setattr(B, "firefox_profiles", lambda: [profile])
    seen: list[str] = []

    def url_to_doi(url: str, *, allow_fetch: bool = True):
        seen.append(url)
        return PAPER_DOI, "the DOI in the URL"

    monkeypatch.setattr(B, "url_to_doi", url_to_doi)

    out = B.resolve_from_capture(
        {"title": f"{PAPER_TITLE} — Mozilla Firefox", "process": "firefox"}
    )

    # Positive control: the history copy was really read, and grounded the DOI.
    visited = datetime.fromtimestamp(VISIT_US / 1e6).isoformat(timespec="seconds")
    assert out == {
        "url": PAPER_URL,
        "doi": PAPER_DOI,
        "grounded": True,
        "evidence": (
            f"exact-title in Firefox history -> {PAPER_URL[:80]} -> DOI from the DOI in the URL"
        ),
        "history_match": {
            "url": PAPER_URL,
            "title": PAPER_TITLE,
            "visited": visited,
            "match": "exact-title",
            "ambiguous": False,
        },
    }
    assert seen == [PAPER_URL]
    # Once answered, the copy of the user's browsing history is gone.
    assert sorted(p.name for p in temp.iterdir()) == []


@pytest.mark.xfail(
    strict=True,
    reason=(
        "browser.snapshot_history returns None when a copy fails part-way but "
        "leaves the figcite-hist-* folder holding the places.sqlite it had "
        "already copied, and no caller is told where it is"
    ),
)
def test_a_history_snapshot_that_fails_part_way_leaves_nothing(tmp_path, temp):
    # Positive control: a whole profile snapshots, and the caller gets the copy.
    good = tmp_path / "good.default-release"
    good.mkdir()
    _places(good / "places.sqlite")
    snapshot = B.snapshot_history(good)
    assert snapshot is not None
    assert snapshot.read_bytes() == (good / "places.sqlite").read_bytes()
    assert snapshot.parent.parent == temp

    # A journal that cannot be copied (here a directory where the -wal file
    # belongs: real `shutil.copy2`, real filesystem) fails the snapshot after
    # the database itself has been copied.
    broken = tmp_path / "broken.default-release"
    broken.mkdir()
    _places(broken / "places.sqlite")
    (broken / "places.sqlite-wal").mkdir()
    assert B.snapshot_history(broken) is None

    # The failure hands nobody a path, so it must leave no copy of the history.
    assert sorted(p.name for p in temp.iterdir()) == [snapshot.parent.name]


# ----------------------------------------------- guards that hold today


def test_finding_a_pdf_never_grows_the_module_search_roots(tmp_path, monkeypatch):
    """`find_pdf_on_disk` extends its roots with the Windows profile's folders
    and the caller's extras. It must extend a copy: extending
    `clipboard.SEARCH_ROOTS` itself would make every capture in a watcher
    search the folders of every capture before it, a list that only grows."""
    roots = [tmp_path / "Downloads"]
    roots[0].mkdir()
    monkeypatch.setattr(clipboard, "SEARCH_ROOTS", roots)
    profile = tmp_path / "winhome"
    (profile / "Documents").mkdir(parents=True)
    paper = profile / "Documents" / "Paper.pdf"
    paper.write_bytes(b"%PDF-1.4\n")
    extra = tmp_path / "extra"
    extra.mkdir()
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: r"C:\Users\someone")
    monkeypatch.setattr(clipboard, "win_to_wsl", lambda p: str(profile))

    # Real `find` over real folders: the profile's Documents is searched.
    assert clipboard.find_pdf_on_disk("paper.pdf", extra=[extra]) == str(paper)
    assert clipboard.find_pdf_on_disk("paper.pdf", extra=[extra]) == str(paper)
    # Negative: a name nowhere on disk is not found.
    assert clipboard.find_pdf_on_disk("absent.pdf", extra=[extra]) is None

    assert clipboard.SEARCH_ROOTS is roots
    assert roots == [tmp_path / "Downloads"]


def test_zotero_credentials_follow_the_environment_from_one_call_to_the_next(tmp_path, monkeypatch):
    """Nothing caches the answer: a shell that sets or clears the key between
    two calls in one process (`figcite ui` stays up for hours) is obeyed."""
    # conftest's config path is one file for the whole session; use our own.
    monkeypatch.setattr(zotero, "CONFIG_FILE", tmp_path / "zotero.json")
    for var in (
        "FIGCITE_ZOTERO_API_KEY",
        "ZOTERO_API_KEY",
        "FIGCITE_ZOTERO_LIBRARY_ID",
        "ZOTERO_LIBRARY_ID",
        "FIGCITE_ZOTERO_LIBRARY_TYPE",
        "ZOTERO_LIBRARY_TYPE",
    ):
        monkeypatch.delenv(var, raising=False)
    assert not zotero.CONFIG_FILE.exists()

    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "key-one")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", "111")
    assert zotero.credentials() == ("key-one", "111", "user")

    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "key-two")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_TYPE", "Group")
    assert zotero.credentials() == ("key-two", "111", "group")

    monkeypatch.delenv("FIGCITE_ZOTERO_API_KEY")
    with pytest.raises(zotero.NotConfigured, match="no Zotero credentials"):
        zotero.credentials()
    assert zotero.configured() is False
