"""Audit, category 'retry': the same operation run twice, a resume after a
crash part-way through, and retry/back-off paths that end in exhaustion.

Every network call is replaced at `requests.get` in the module under test, so
the module's own status handling, `raise_for_status`, retry loop and cache
writes run for real; nothing leaves the machine (conftest also blocks
sockets). Nothing here starts PowerShell, PowerPoint or any GUI: autostart's
one shell helper, `_ps`, is supplied.

Tests marked `xfail(strict=True)` reproduce a bug in the current code. Each
also holds a positive control that passes today, so the xfail is caused by
the assertion naming the bug and not by a broken fixture.
"""

from __future__ import annotations

import io
import itertools
import json
import math
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest
import requests
from PIL import Image

from figcite import _actions, autostart, corpus, crossref, pmc, service, store, zotero
from figcite.provenance import Record

# ---------------------------------------------------------------- helpers


def _resp(status: int, body: bytes | str | dict | list = b"", headers=None, url="https://x/"):
    """A real `requests.Response`, so `raise_for_status` and `.json()` are real."""
    r = requests.Response()
    r.status_code = status
    if isinstance(body, (dict, list)):
        body = json.dumps(body)
    if isinstance(body, str):
        body = body.encode("utf-8")
    r._content = body
    r.headers.update(headers or {})
    r.url = url
    r.reason = {200: "OK", 429: "Too Many Requests", 503: "Service Unavailable"}.get(status, "")
    return r


class Wire:
    """A queue of replies for `requests.get`, recording every URL asked for."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.asked: list[str] = []

    def __call__(self, url, **kw):
        self.asked.append(url)
        if not self.replies:
            raise AssertionError(f"unexpected request: {url}")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


def _hourly_clock():
    """`time.monotonic` that advances an hour per reading: no throttle waits."""
    ticks = itertools.count(1e9, 3600.0)
    return lambda: next(ticks)


def _png_bytes(color, size=(24, 16)) -> bytes:
    b = io.BytesIO()
    # A gradient, not a flat fill, so the dhash carries signal.
    im = Image.new("RGB", size, color)
    for x in range(size[0]):
        im.putpixel((x, 0), (x * 10 % 256, 0, 0))
    im.save(b, "PNG")
    return b.getvalue()


# ======================================================= store: the manifest


def test_putting_the_same_record_twice_keeps_one_answer_and_the_full_history():
    """Re-running a `put` (a retried confirm, a re-tag) is last-write-wins on
    the sha, never a second record for one image."""
    a = Record(sha256="a" * 64, doi="10.1/a", citation="First")
    a2 = Record(sha256="a" * 64, doi="10.1/a", citation="First, corrected")
    b = Record(sha256="b" * 64, doi="10.1/b", citation="Second")

    store.put(a)
    store.put(b)
    store.put(a2)

    assert store.MANIFEST.read_bytes().count(b"\n") == 3
    got = store.all_records()
    assert sorted(got) == ["a" * 64, "b" * 64]
    assert got["a" * 64].citation == "First, corrected"
    assert got["b" * 64].citation == "Second"


@pytest.mark.xfail(
    strict=True,
    reason="store.put appends after a torn last line (crash mid-put), so the next record "
    "shares that line and is silently dropped by iter_records",
)
def test_a_put_after_a_crash_mid_write_is_still_read_back():
    """A process killed inside `put` leaves the manifest's last line
    unterminated. The next `put` -- the watcher restarting and filing its next
    capture -- appends straight after it, so its JSON lands on the same line
    as the torn fragment, `json.loads` rejects the whole line, and the new
    record is skipped by `iter_records` as if it had never been written.
    """
    before = Record(sha256="c" * 64, doi="10.1/before", citation="Before the crash")
    store.put(before)
    torn = Record(sha256="d" * 64, doi="10.1/torn").to_json()
    with open(store.MANIFEST, "ab") as fh:
        fh.write(torn[: len(torn) // 2].encode("utf-8"))  # killed mid-write: no "\n"

    after = Record(sha256="e" * 64, doi="10.1/after", citation="After the restart")
    store.put(after)

    got = store.all_records()
    # Positive control: the record before the torn line is intact, and the
    # torn fragment itself is (correctly) not a record.
    assert got["c" * 64].citation == "Before the crash"
    assert "d" * 64 not in got
    # The bug: the first record written after the restart is lost.
    assert "e" * 64 in got, f"record written after the crash was dropped; have {sorted(got)}"
    assert got["e" * 64].citation == "After the restart"


# ============================================== crossref: cache and back-off


@pytest.fixture()
def xref(tmp_path, monkeypatch):
    """CrossRef with a private cache, a recorded clock and a supplied wire."""
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "xref-cache")
    monkeypatch.setattr(crossref, "_last_call", 0.0)
    naps: list[float] = []
    monkeypatch.setattr(crossref.time, "sleep", naps.append)
    # A clock that jumps an hour per reading, so the 1/s throttle never
    # sleeps: every nap recorded below is a back-off.
    monkeypatch.setattr(crossref.time, "monotonic", _hourly_clock())

    def install(*replies):
        wire = Wire(replies)
        monkeypatch.setattr(crossref.requests, "get", wire)
        return wire

    return install, naps


WORK = {"DOI": "10.5555/resume", "title": ["Resumed"], "author": [{"family": "Okafor"}]}


def test_a_cache_file_torn_by_a_crash_is_refetched_and_then_served(xref):
    """A crash inside `write_text` leaves half a JSON in the cache. The next
    lookup must ask CrossRef again and repair the entry, not serve garbage or
    raise; the lookup after that is served from the repaired cache."""
    install, naps = xref
    cf = crossref._cache_file("10.5555/resume")
    cf.parent.mkdir(parents=True)
    cf.write_text(json.dumps(WORK)[:17], encoding="utf-8")  # torn

    wire = install(_resp(200, {"message": WORK}))
    assert crossref.fetch_work("10.5555/resume") == WORK
    assert wire.asked == ["https://api.crossref.org/works/10.5555/resume"]
    assert json.loads(cf.read_text(encoding="utf-8")) == WORK

    # Run it again: answered from the repaired cache, nothing sent.
    assert crossref.fetch_work("10.5555/resume") == WORK
    assert wire.asked == ["https://api.crossref.org/works/10.5555/resume"]
    assert naps == []


def test_an_exhausted_429_caches_nothing_and_a_later_run_succeeds(xref):
    """A 429 is retried once after the wait CrossRef names; a second 429 ends
    the attempt as an error (not "no such work"), and leaves no cache entry,
    so the next run asks again rather than replaying a failure."""
    install, naps = xref
    wire = install(
        _resp(429, b"", {"retry-after": "4"}),
        _resp(429, b"", {"retry-after": "4"}),
    )
    with pytest.raises(requests.exceptions.HTTPError) as err:
        crossref.fetch_work("10.5555/resume")
    assert err.value.response.status_code == 429
    assert naps == [4.0]
    assert len(wire.asked) == 2
    assert not crossref._cache_file("10.5555/resume").exists()

    # Positive control: the next run, with CrossRef back, answers and caches.
    wire = install(_resp(200, {"message": WORK}))
    assert crossref.fetch_work("10.5555/resume") == WORK
    assert wire.asked == ["https://api.crossref.org/works/10.5555/resume"]
    assert crossref._cache_file("10.5555/resume").exists()


def test_the_real_sleep_refuses_nan():
    """The boundary the next test depends on, driven for real: `time.sleep`
    rejects NaN outright, so a NaN back-off is a crash, not a zero wait."""
    with pytest.raises(ValueError, match="NaN"):
        time.sleep(float("nan"))
    time.sleep(0)  # positive control: a finite value is accepted


@pytest.mark.xfail(
    strict=True,
    reason="crossref.throttled_get clamps retry-after with min(max(x,1),15), which NaN "
    "escapes, so 'retry-after: nan' reaches time.sleep(nan) and raises instead of backing off",
)
def test_every_retry_after_is_clamped_to_one_to_fifteen_seconds(xref):
    """`min(max(delay, 1.0), 15.0)` is meant to bound whatever the server says.
    `float("nan")` parses, and NaN compares false with everything, so both
    `max` and `min` return it unchanged; the real `time.sleep(nan)` then
    raises ValueError (see the test above), and `fetch_work` reports
    "CrossRef request failed" for a lookup that only needed to wait.
    """
    install, naps = xref
    # Positive controls: out-of-range numbers are clamped.
    for header, want in (("-3", 1.0), ("inf", 15.0), ("40", 15.0), ("2.5", 2.5)):
        naps.clear()
        install(_resp(429, b"", {"retry-after": header}), _resp(200, {"message": WORK}))
        assert crossref.throttled_get("https://api.crossref.org/works/x").status_code == 200
        assert naps == [want], header

    naps.clear()
    install(_resp(429, b"", {"retry-after": "nan"}), _resp(200, {"message": WORK}))
    crossref.throttled_get("https://api.crossref.org/works/x")
    assert len(naps) == 1 and not math.isnan(naps[0]), f"slept {naps}"
    assert 1.0 <= naps[0] <= 15.0


# ===================================================== pmc: retry exhaustion


def test_a_batch_that_exhausts_its_retries_is_named_and_a_rerun_recovers_it(monkeypatch):
    """Three 503s on one batch: back-off of exactly 2 s then 4 s, the batch's
    DOIs reported unreachable with the final status, the next batch still
    answered. A second run, once the service is back, finds the first batch."""
    monkeypatch.setattr(pmc, "_last_call", 0.0)
    monkeypatch.setattr(pmc.time, "monotonic", _hourly_clock())
    naps: list[float] = []
    monkeypatch.setattr(pmc.time, "sleep", naps.append)

    def hit(doi, pmcid):
        return {
            "doi": doi.upper(),
            "pmcid": pmcid,
            "title": doi,
            "pubYear": 2020,
            "isOpenAccess": "Y",
        }

    ok2 = _resp(200, {"resultList": {"result": [hit("10.1/c", "PMC3")]}})
    wire = Wire([_resp(503, url="https://epmc/1")] * 3 + [ok2])
    monkeypatch.setattr(pmc.requests, "get", wire)

    got = pmc.lookup_dois(["10.1/A", "10.1/b", "10.1/c"], batch=2)

    assert naps == [2.0, 4.0]
    assert len(wire.asked) == 4
    assert wire.asked[0] == wire.asked[1] == wire.asked[2] != wire.asked[3]
    why = "lookup did not complete: 503 Server Error: Service Unavailable for url: https://epmc/1"
    assert got.unreachable == {"10.1/a": why, "10.1/b": why}
    assert [(r.doi, r.pmcid) for r in got.records] == [("10.1/c", "PMC3")]

    # Re-run: the service is back.
    naps.clear()
    ok1 = _resp(200, {"resultList": {"result": [hit("10.1/a", "PMC1"), hit("10.1/b", "PMC2")]}})
    monkeypatch.setattr(pmc.requests, "get", Wire([ok1, ok2]))
    again = pmc.lookup_dois(["10.1/A", "10.1/b", "10.1/c"], batch=2)
    assert naps == []
    assert again.unreachable == {}
    assert [(r.doi, r.pmcid) for r in again.records] == [
        ("10.1/a", "PMC1"),
        ("10.1/b", "PMC2"),
        ("10.1/c", "PMC3"),
    ]


# ======================================================= corpus: resumability


@pytest.fixture()
def one_paper(monkeypatch):
    """One open-access paper; the test sets its figures and downloads."""
    monkeypatch.setattr(
        pmc,
        "lookup_dois",
        lambda dois, batch=8: pmc.Lookup(
            records=[pmc.PmcRecord("10.1/oa", "PMC1", "Open paper", "2020", True)],
            unreachable={},
        ),
    )
    monkeypatch.setattr(pmc, "licence_of", lambda p: "CC BY")
    monkeypatch.setattr(corpus, "write_descriptors", lambda rel, blob: False)

    def set_figures(figs, blobs):
        monkeypatch.setattr(pmc, "figures_of", lambda p: figs)
        monkeypatch.setattr(
            pmc, "image_urls", lambda p: {f.filename: f"https://s3/{f.filename}" for f in figs}
        )

        def download(url):
            blob = blobs[url.rsplit("/", 1)[-1]]
            if isinstance(blob, BaseException):
                raise blob
            return blob

        monkeypatch.setattr(corpus, "_download", download)

    return set_figures


def _rows():
    conn = sqlite3.connect(corpus.DB_PATH)
    try:
        return sorted(conn.execute("SELECT pmcid, label, image_path FROM figures").fetchall())
    finally:
        conn.close()


def test_a_build_interrupted_mid_article_is_completed_by_a_rerun(one_paper):
    """Figure 2's download fails: the article is `failed`, figure 1 is kept.
    Re-running with the download working completes it with no duplicates, and
    a third run changes nothing."""
    figs = [pmc.FigureRef("Figure 1", "f1.png", "c1"), pmc.FigureRef("Figure 2", "f2.png", "c2")]
    red, blue = _png_bytes((200, 0, 0)), _png_bytes((0, 0, 200))
    one_paper(figs, {"f1.png": red, "f2.png": requests.exceptions.ConnectionError("reset")})

    first = corpus.build(["10.1/oa"])
    assert [(o.doi, o.pmcid, o.status, o.detail) for o in first] == [
        ("10.1/oa", "PMC1", "failed", "reset")
    ]
    assert _rows() == [("PMC1", "Figure 1", "PMC1/f1.png")]

    one_paper(figs, {"f1.png": red, "f2.png": blue})
    second = corpus.build(["10.1/oa"])
    assert [(o.status, o.detail) for o in second] == [("indexed", "")]
    want = [("PMC1", "Figure 1", "PMC1/f1.png"), ("PMC1", "Figure 2", "PMC1/f2.png")]
    assert _rows() == want
    assert (corpus.IMAGE_DIR / "PMC1" / "f2.png").read_bytes() == blue

    corpus.build(["10.1/oa"])
    assert _rows() == want


@pytest.mark.xfail(
    strict=True,
    reason="corpus keys rows on (pmcid, label) and figures_of gives an unlabeled figure "
    "label '', so every unlabeled figure of an article overwrites the previous one",
)
def test_every_unlabeled_figure_of_an_article_gets_its_own_row(one_paper):
    """The natural key exists so a re-run overwrites instead of duplicating.
    But `figures_of` returns `label=""` for a `<fig>` with no `<label>`, so
    two such figures of one article share the key (PMC1, ""): the second
    `INSERT OR REPLACE` deletes the first, in a single run, and the corpus
    reports one figure where the article has two.
    """
    red, blue = _png_bytes((200, 0, 0)), _png_bytes((0, 0, 200))

    # Positive control: labelled figures are two rows, and stay two on a re-run.
    one_paper(
        [pmc.FigureRef("Figure 1", "a.png", "x"), pmc.FigureRef("Figure 2", "b.png", "y")],
        {"a.png": red, "b.png": blue},
    )
    corpus.build(["10.1/oa"])
    corpus.build(["10.1/oa"])
    assert len(_rows()) == 2

    # Same article, re-published without labels (or a journal that omits them).
    one_paper(
        [pmc.FigureRef("", "u1.png", "first"), pmc.FigureRef("", "u2.png", "second")],
        {"u1.png": red, "u2.png": blue},
    )
    out = corpus.build(["10.1/oa"])
    assert [o.status for o in out] == ["indexed"]
    paths = {p for _, _, p in _rows()}
    assert {"PMC1/u1.png", "PMC1/u2.png"} <= paths, f"rows hold only {sorted(paths)}"


# ============================================== service.confirm: run it twice


def _stage(staging: Path, name: str, color) -> Path:
    staging.mkdir(exist_ok=True)
    png = staging / f"{name}.png"
    png.write_bytes(_png_bytes(color))
    (staging / f"{name}.pending.json").write_text(
        json.dumps(
            {
                "png": str(png),
                "capture": {"process": "firefox", "title": "A paper"},
                "inference": {"doi": None, "grounded": False, "candidates": []},
            }
        ),
        encoding="utf-8",
    )
    return png


@pytest.fixture()
def staging(tmp_path, monkeypatch):
    d = tmp_path / "staging"
    d.mkdir()
    monkeypatch.setattr(service.clipboard, "staging_dirs", lambda: (None, d))
    return d


def _clock(monkeypatch, stamps):
    """`now_stamps` for record_for: one (utc, local) pair per call."""
    seq = iter(stamps)
    monkeypatch.setattr(_actions, "now_stamps", lambda: next(seq))


def _library_images() -> list[str]:
    return sorted(p.name for p in store.LIBRARY.iterdir() if not p.name.endswith(".figcite.json"))


def test_confirming_a_capture_twice_files_it_once_and_refuses_the_second(staging, monkeypatch):
    """The clean run of the operation the next test breaks: one library file,
    one confirmed record, the staging entry gone, and a repeat confirm of the
    same ref is "no such pending item", not a second filing."""
    _clock(monkeypatch, [("2026-12-15T10:00:00+00:00", "2026-12-15T10:00:00+00:00")])
    _stage(staging, "clip-1", (10, 120, 30))

    res = service.confirm("staged:clip-1.png", cite="Okafor 2020")

    assert _library_images() == ["Okafor-2020--20261215T100000.png"]
    assert res.path == store.LIBRARY / "Okafor-2020--20261215T100000.png"
    assert sorted(p.name for p in staging.iterdir()) == []
    assert [r.citation for r in store.all_records().values()] == ["Okafor 2020"]
    with pytest.raises(KeyError, match="no pending item 'staged:clip-1.png'"):
        service.confirm("staged:clip-1.png", cite="Okafor 2020")
    assert _library_images() == ["Okafor-2020--20261215T100000.png"]


@pytest.mark.xfail(
    strict=True,
    reason="service.confirm files into the library before clearing staging; if clearing "
    "fails the capture stays pending and retrying the confirm files the same image again",
)
def test_retrying_a_confirm_whose_cleanup_failed_does_not_file_the_image_twice(
    staging, monkeypatch
):
    """`finalize` (library file + manifest record) runs before `_clear_staged`.
    If removing the staging files fails -- on Windows the watcher or a virus
    scanner holding `clip-1.pending.json` open is enough -- confirm raises,
    the capture is still listed as pending, and the user's retry files it a
    second time: two library files and two confirmed records for one capture.
    """
    _clock(
        monkeypatch,
        [
            ("2026-12-15T10:00:00+00:00", "2026-12-15T10:00:00+00:00"),
            ("2026-12-15T10:00:05+00:00", "2026-12-15T10:00:05+00:00"),
        ],
    )
    _stage(staging, "clip-1", (10, 120, 30))

    real_unlink = Path.unlink
    held = {"n": 1}

    def unlink(self, *a, **kw):
        if self.name == "clip-1.pending.json" and held["n"]:
            held["n"] -= 1
            raise PermissionError(13, "The process cannot access the file", str(self))
        return real_unlink(self, *a, **kw)

    monkeypatch.setattr(Path, "unlink", unlink)

    with pytest.raises(PermissionError):
        service.confirm("staged:clip-1.png", cite="Okafor 2020")
    # The first attempt DID file the image before failing.
    assert _library_images() == ["Okafor-2020--20261215T100000.png"]
    # And the capture is still offered for confirmation.
    assert [i.ref for i in service.pending_items()] == ["staged:clip-1.png"]

    # The user retries. Positive control: the retry itself succeeds.
    service.confirm("staged:clip-1.png", cite="Okafor 2020")
    assert sorted(p.name for p in staging.iterdir()) == []

    # The bug: one capture, filed twice.
    assert _library_images() == ["Okafor-2020--20261215T100000.png"], _library_images()
    assert len([r for r in store.all_records().values() if r.confirmed]) == 1


@pytest.mark.xfail(
    strict=True,
    reason="_actions.library_dest names a file <citation-slug>--<captured second>, so two "
    "images filed under one citation in the same second overwrite each other",
)
def test_two_images_filed_under_one_citation_in_one_second_both_survive(staging, monkeypatch):
    """`library_dest` is `slug(doi or short_cite) + "--" + captured_local to
    the second`. Two different captures confirmed with the same citation
    inside one second -- two figures of one paper, confirmed back to back, or
    `figcite tag` in a shell loop -- get the same path, `embed` overwrites
    the first image with the second, and the first manifest record now names
    bytes that no longer exist anywhere in the library.
    """
    same = ("2026-12-15T10:00:00+00:00", "2026-12-15T10:00:00+00:00")
    later = ("2026-12-15T10:00:01+00:00", "2026-12-15T10:00:01+00:00")

    # Positive control: one second apart, both survive.
    _clock(monkeypatch, [same, later])
    _stage(staging, "clip-1", (10, 120, 30))
    _stage(staging, "clip-2", (200, 30, 90))
    service.confirm("staged:clip-1.png", cite="Okafor 2020")
    service.confirm("staged:clip-2.png", cite="Okafor 2020")
    assert _library_images() == [
        "Okafor-2020--20261215T100000.png",
        "Okafor-2020--20261215T100001.png",
    ]

    # Same second, same citation.
    for p in store.LIBRARY.iterdir():
        p.unlink()
    store.MANIFEST.unlink()
    _clock(monkeypatch, [same, same])
    _stage(staging, "clip-3", (10, 120, 30))
    _stage(staging, "clip-4", (200, 30, 90))
    service.confirm("staged:clip-3.png", cite="Okafor 2020")
    service.confirm("staged:clip-4.png", cite="Okafor 2020")

    from figcite.provenance import sha256_bytes

    on_disk = {sha256_bytes(p.read_bytes()) for p in store.LIBRARY.glob("*.png")}
    recorded = set(store.all_records())
    assert len(recorded) == 2
    assert recorded <= on_disk, f"{len(recorded - on_disk)} manifest record(s) name no library file"


# ====================================================== autostart: re-install


def _cp(stdout=""):
    return subprocess.CompletedProcess(args=["powershell"], returncode=0, stdout=stdout, stderr="")


@pytest.fixture()
def launcher(monkeypatch, tmp_path):
    """autostart with every Windows boundary supplied; records Start-Process."""
    started: list[str] = []

    def fake_ps(script, timeout=120):
        if "Start-Process" in script:
            started.append(script)
            return _cp("STARTED\n")
        return _cp("PROBE_OK\n")

    monkeypatch.setattr(autostart, "_ps", fake_ps)
    monkeypatch.setattr(autostart, "_win_figcite_dir", lambda: str(tmp_path))
    monkeypatch.setattr(autostart, "_startup_dir_win", lambda: str(tmp_path))
    monkeypatch.setattr(autostart, "win_to_wsl", lambda p: str(tmp_path / "figcite.vbs"))
    monkeypatch.setattr(autostart, "_log_path", lambda: tmp_path / "watch.log")
    monkeypatch.setattr(autostart, "_launcher", lambda: str(tmp_path / "figcite"))
    return started, tmp_path / "figcite.vbs"


def test_installing_twice_writes_the_same_launcher_and_starts_one_supervisor(launcher, monkeypatch):
    started, vbs = launcher
    running: list[dict] = []
    monkeypatch.setattr(autostart, "supervisor_processes", lambda: list(running))
    monkeypatch.setattr(autostart, "watcher_processes", lambda: list(running))

    first = autostart.install(hours=2.0, start_now=True)
    body = vbs.read_bytes()
    assert first["started"] is True and len(started) == 1

    running.append({"pid": "4240", "started": ""})  # what the first install launched
    second = autostart.install(hours=2.0, start_now=True)
    assert second["started"] is False
    assert len(started) == 1
    assert vbs.read_bytes() == body
    assert {k: v for k, v in second.items() if k != "started"} == {
        k: v for k, v in first.items() if k != "started"
    }


@pytest.mark.xfail(
    strict=True,
    reason="autostart.install guards only on supervisor_processes(), so re-installing while "
    "an orphaned watcher runs starts a second supervisor; start() refuses the same state",
)
def test_reinstalling_while_an_orphaned_watcher_runs_does_not_start_another(launcher, monkeypatch):
    """`start()` checks `supervisor_processes() or watcher_processes()`,
    because a watcher can outlive its supervisor and "guarding on supervisors
    alone let three accumulate". `install(start_now=True)` -- what a user runs
    to repair autostart -- still guards on supervisors alone.
    """
    started, _ = launcher
    monkeypatch.setattr(autostart, "supervisor_processes", lambda: [])
    monkeypatch.setattr(autostart, "watcher_processes", lambda: [{"pid": "77", "started": ""}])
    monkeypatch.setattr(autostart, "installed_path", lambda: Path("/unused"))

    # Positive control: start() in this exact state refuses.
    assert autostart.start() == {"ok": True, "already_running": True}
    assert started == []

    res = autostart.install(hours=1.0, start_now=True)
    assert started == [], "install started a supervisor beside a live watcher"
    assert res["started"] is False


# ===================================================== zotero: paged sync


def test_a_sync_that_fails_on_page_two_keeps_the_old_snapshot_and_a_rerun_completes(
    tmp_path, monkeypatch
):
    """Paging stops at the first failed page with LookupUnavailable, and the
    snapshot on disk is left exactly as it was -- a half-fetched library must
    never replace a whole one. The re-run writes every item."""
    monkeypatch.setattr(zotero, "credentials", lambda: ("k", "123", "user"))
    monkeypatch.setattr(zotero, "CACHE_DIR", tmp_path / "zcache")
    monkeypatch.setattr(zotero, "PAGE", 2)
    naps: list[float] = []
    monkeypatch.setattr(zotero.time, "sleep", naps.append)

    def item(n):
        return {"data": {"key": f"K{n}", "title": f"Paper {n}", "DOI": f"10.1/{n}"}}

    cf = zotero._cache_file("123", "user")
    cf.parent.mkdir(parents=True)
    old = json.dumps({"fetched_utc": "old", "library": "users/123", "items": [{"title": "old"}]})
    cf.write_text(old, encoding="utf-8")

    wire = Wire([_resp(200, [item(1), item(2)]), _resp(503)])
    monkeypatch.setattr(zotero.requests, "get", wire)
    with pytest.raises(zotero.LookupUnavailable, match=r"^Zotero returned 503; try again later$"):
        zotero.sync()
    assert len(wire.asked) == 2
    assert naps == [0.2]
    assert cf.read_text(encoding="utf-8") == old

    naps.clear()
    monkeypatch.setattr(
        zotero.requests,
        "get",
        Wire([_resp(200, [item(1), item(2)]), _resp(200, [item(3)])]),
    )
    summary = zotero.sync()
    assert summary == {"items": 3, "with_doi": 3, "cache": str(cf)}
    assert naps == [0.2]
    assert [i["key"] for i in json.loads(cf.read_text(encoding="utf-8"))["items"]] == [
        "K1",
        "K2",
        "K3",
    ]
