"""Concurrency and re-entrancy: parallel calls, interrupted runs, retries.

An audit of the paths where two callers, or one caller and a killed run, meet
on shared state:

- the manifest (`store.put`, an append that `figcite watch`, `figcite ui` and
  every CLI verb all make, from separate processes),
- the library (one file per capture, named by `_actions.library_dest`),
- the read-check-write sequences in `service` (`confirm`, `dismiss`), which
  the web server runs on one thread per request, and
- the CrossRef throttle and disk cache, which those threads share.

Every test drives the real code; only the network (`requests.get`,
`crossref.fetch_work`) and the clock are replaced. A test that reproduces a
defect is a strict xfail whose reason names it: it turns into a failure the
day the defect is fixed, so the mark is removed with the fix.

Each thread hand-off below waits on a `threading.Event` or `Barrier` -- the
state the interleaving needs -- not on a sleep. The timeouts on those waits
are deadlock guards for a FIXED implementation (which may hold a lock the
other thread needs), never the thing asserted.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import textwrap
import threading
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from figcite import _actions, crossref, service, store
from figcite.provenance import Record, sha256_bytes

REPO = Path(__file__).resolve().parents[1]

# `now_stamps` as `record_for` and `record_from_doi` call it. Two confirms in
# the same wall-clock second see exactly this: the stamp has one-second
# resolution, so pinning it is the same-second case, not an approximation.
UTC = "2026-12-15T15:04:05+00:00"
LOCAL = "2026-12-15T10:04:05-05:00"
STAMP = "20261215T100405"

DOI = "10.5555/capsicum.2025.07"
WORK = {
    "DOI": DOI,
    "type": "journal-article",
    "title": ["Leaf venation in Capsicum"],
    "container-title": ["Journal of Improbable Botany"],
    "author": [{"given": "Ada", "family": "Okafor", "sequence": "first"}],
    "issued": {"date-parts": [[2025, 3, 14]]},
    "license": [{"URL": "http://creativecommons.org/licenses/by/4.0/"}],
}
CITE_A = "Band et al. 2014, Fig. 3"
CITE_B = "Okafor 2025, Fig. 2"

# A deadlock guard, not a budget: see the module docstring.
GUARD = 5.0


def _record(sha: str, **fields) -> Record:
    """A clipboard capture filed unconfirmed, as `auto_finalize` files one."""
    base = dict(
        sha256=sha,
        dhash="f0e1d2c3b4a59687",
        source_kind="clipboard",
        source_detail={"clipboard_capture": {"process": "firefox", "title": "A paper"}},
        captured_utc=UTC,
        captured_local=LOCAL,
        confirmed=False,
    )
    base.update(fields)
    return Record(**base)


def _run_in_thread(fn, *args, **kwargs):
    """Start `fn` on a thread; return (thread, outcome) with outcome filled on exit."""
    outcome: dict = {}

    def body():
        try:
            outcome["result"] = fn(*args, **kwargs)
        except BaseException as e:  # noqa: BLE001 - the test inspects it
            outcome["error"] = e

    t = threading.Thread(target=body, daemon=True)
    t.start()
    return t, outcome


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A private staging folder, a pinned clock and a CrossRef that answers WORK."""
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(staging))
    for module in (_actions, crossref):
        monkeypatch.setattr(module, "now_stamps", lambda: (UTC, LOCAL))
    asked: list[str] = []

    def fetch_work(doi, *, use_cache=True):
        asked.append(doi)
        return copy.deepcopy(WORK) if doi == DOI else None

    monkeypatch.setattr(crossref, "fetch_work", fetch_work)
    return SimpleNamespace(staging=staging, asked=asked)


def _stage(staging: Path, name: str, shade: int) -> Path:
    """A capture the watcher staged and `enrich` resolved to candidates."""
    png = staging / f"{name}.png"
    Image.new("RGB", (64, 48), (shade, 90, 140)).save(png)
    capture = {"process": "firefox", "title": "Leaf venation - Mozilla Firefox"}
    (staging / f"{name}.capture.json").write_text(json.dumps(capture), encoding="utf-8")
    inference = {
        "kind": "clipboard-from-web",
        "doi": None,
        "doi_evidence": "two candidates from the page title",
        "candidates": [{"doi": DOI, "title": "Leaf venation in Capsicum"}],
        "grounded": False,
        "error": None,
    }
    (staging / f"{name}.pending.json").write_text(
        json.dumps({"png": str(png), "capture": capture, "inference": inference}),
        encoding="utf-8",
    )
    return png


# ------------------------------------------------------- the manifest, on disk


@pytest.mark.xfail(
    strict=True,
    reason=(
        "store.put appends after a torn last line without a separating newline, "
        "so the next complete record is glued to it and silently dropped"
    ),
)
def test_a_record_filed_after_an_interrupted_append_is_kept():
    """A run killed inside `store.put` leaves a record cut off mid-line.

    `iter_records` already treats such a line as costing only itself. But the
    next `put` opens the file in append mode and writes straight after the
    torn bytes, so its record lands on the SAME line, the line does not parse,
    and a record that was written whole is lost -- with every caller told it
    was filed. Here: the watcher dies mid-append, then `figcite confirm`
    files a citation; the citation vanishes from the manifest.
    """
    first = _record("a" * 64, note="filed before the crash")
    store.put(first)
    # Positive control: a complete append reads back whole.
    assert store.all_records() == {first.sha256: first}

    torn = _record("b" * 64, note="the run was killed while writing this").to_json()
    with open(store.MANIFEST, "ab") as fh:
        fh.write(torn.encode("utf-8")[: len(torn) // 2])

    after = _record("c" * 64, citation=CITE_A, short_cite=CITE_A, confirmed=True)
    store.put(after)

    assert store.all_records() == {first.sha256: first, after.sha256: after}


def test_a_torn_last_line_is_invisible_until_its_writer_finishes_it():
    """A reader that runs while a writer is mid-line sees only whole records.

    `figcite pending` can read the manifest while the watcher is appending to
    it. The half-written line must neither raise nor surface as a record, and
    once the writer finishes the line, the record must appear in full.
    """
    first = _record("a" * 64, note="already on disk")
    store.put(first)
    line = (_record("d" * 64, note="being written").to_json() + "\n").encode("utf-8")
    cut = len(line) // 2

    with open(store.MANIFEST, "ab") as fh:
        fh.write(line[:cut])
    assert store.all_records() == {first.sha256: first}

    with open(store.MANIFEST, "ab") as fh:
        fh.write(line[cut:])
    assert store.all_records() == {
        first.sha256: first,
        "d" * 64: _record("d" * 64, note="being written"),
    }


_WRITER = textwrap.dedent(
    """
    import os, sys, time
    sys.path.insert(0, sys.argv[1])
    from figcite import store
    from figcite.provenance import Record

    worker, count, go = int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
    while not os.path.exists(go):  # start every writer at once
        time.sleep(0.001)
    for i in range(count):
        store.put(Record(
            sha256=f"{worker:02d}{i:062d}",
            source_kind="clipboard",
            # Over io.DEFAULT_BUFFER_SIZE, so `put` takes the path that writes
            # past the buffer rather than the one that fills it.
            note=f"writer {worker} record {i} " + "x" * 9000,
        ))
    """
)


def test_writers_in_separate_processes_never_interleave_their_lines(tmp_path):
    """`figcite watch` and `figcite ui` are separate processes on one manifest.

    No in-process lock covers that (service.py says so), so what keeps their
    records apart is that each `put` is one `write(2)` on an O_APPEND file.
    Four real processes append 200 records each, all at once, every record
    larger than Python's write buffer; every one must read back exactly.
    """
    home = tmp_path / "shared-home"
    go = tmp_path / "go"
    env = {**os.environ, "FIGCITE_HOME": str(home)}
    workers, count = 4, 200
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", _WRITER, str(REPO), str(w), str(count), str(go)],
            env=env,
        )
        for w in range(workers)
    ]
    go.touch()
    assert [p.wait(timeout=120) for p in procs] == [0] * workers

    manifest = home / "manifest.jsonl"
    raw = manifest.read_bytes()
    # Every record is one whole line. Blank lines may sit between them: `put`
    # starts a new line when the manifest's last byte is not "\n" (a torn
    # write must not swallow the next record), and a writer can read that
    # byte while another process's append is still landing. A blank line
    # costs nothing (`iter_records` skips it); a glued or split record would
    # show here as a line that is not one whole JSON object.
    lines = raw.split(b"\n")
    assert lines[-1] == b""
    records = [line for line in lines if line]
    assert len(records) == workers * count
    assert all(json.loads(line)["sha256"] for line in records)
    expected = {
        f"{w:02d}{i:062d}": Record(
            sha256=f"{w:02d}{i:062d}",
            source_kind="clipboard",
            note=f"writer {w} record {i} " + "x" * 9000,
        )
        for w in range(workers)
        for i in range(count)
    }
    store_manifest = store.MANIFEST
    try:
        store.MANIFEST = manifest
        got = store.all_records()
    finally:
        store.MANIFEST = store_manifest
    assert got == expected
    # Control: the reader is not simply skipping what it cannot parse -- a
    # garbage line among the good ones costs that line and nothing else.
    with open(manifest, "ab") as fh:
        fh.write(b'{"sha256": "not json\n')
    try:
        store.MANIFEST = manifest
        assert store.all_records() == expected
    finally:
        store.MANIFEST = store_manifest


# ------------------------------------------------------------ the library


@pytest.mark.xfail(
    strict=True,
    reason=(
        "library_dest names a file by DOI + one-second stamp, so two captures of "
        "one paper filed in the same second share a path and the second "
        "overwrites the first's image and sidecar"
    ),
)
def test_two_figures_from_one_paper_confirmed_together_keep_both_images(world, monkeypatch):
    """Two cards on the web page, both answered with the same paper's DOI.

    The server runs each `/api/confirm` on its own thread and the CrossRef
    lookup is cached after the first, so both land in the same second. Each
    capture is a different figure: each must still exist in the library under
    the record that names it. What happens instead: both are written to
    `<doi>--<stamp>.png`; the second overwrites the first's pixels and
    sidecar, `_clear_staged` has already deleted the first's staged PNG, and
    the manifest keeps a record whose image is gone (`thumbnail` answers
    LibraryFileMissing, the web page 410).
    """
    png_a = _stage(world.staging, "clip-20261215-100403-AAAAAAAA", shade=10)
    png_b = _stage(world.staging, "clip-20261215-100404-BBBBBBBB", shade=220)
    bytes_a, bytes_b = png_a.read_bytes(), png_b.read_bytes()
    assert bytes_a != bytes_b

    # Both requests are past their CrossRef lookup before either files.
    both_looked_up = threading.Barrier(2, timeout=GUARD)
    real_record_for = service.record_for

    def record_for(*a, **kw):
        rec = real_record_for(*a, **kw)
        both_looked_up.wait()
        return rec

    monkeypatch.setattr(service, "record_for", record_for)
    t_a, out_a = _run_in_thread(service.confirm, f"staged:{png_a.name}", doi=DOI)
    t_b, out_b = _run_in_thread(service.confirm, f"staged:{png_b.name}", doi=DOI)
    t_a.join(GUARD * 2)
    t_b.join(GUARD * 2)

    # Positive control: both confirms succeeded and say they filed a citation.
    assert "error" not in out_a and "error" not in out_b, (out_a, out_b)
    res_a, res_b = out_a["result"], out_b["result"]
    assert (res_a.record.doi, res_b.record.doi) == (DOI, DOI)
    assert world.asked == [DOI, DOI]

    # Each record's image is in the library, and is that record's image.
    assert res_a.path != res_b.path
    records = store.all_records()
    assert len(records) == 2
    for sha in records:
        path = service._library_path_for(sha)
        assert sha256_bytes(path.read_bytes()) == sha
    assert len(list(store.LIBRARY.glob("*.png"))) == 2


def test_one_capture_confirmed_from_two_tabs_is_filed_once(world, monkeypatch):
    """Two requests confirm the SAME staged capture at once.

    `confirm` re-resolves the capture under `_WRITE_LOCK` after the slow
    CrossRef lookup, so the loser must get the KeyError an unknown ref gets
    (the web route's 400 "no such pending item") and nothing is filed twice.
    """
    png = _stage(world.staging, "clip-20261215-100403-AAAAAAAA", shade=10)
    ref = f"staged:{png.name}"
    both_looked_up = threading.Barrier(2, timeout=GUARD)
    real_record_for = service.record_for

    def record_for(*a, **kw):
        rec = real_record_for(*a, **kw)
        both_looked_up.wait()
        return rec

    monkeypatch.setattr(service, "record_for", record_for)
    t1, o1 = _run_in_thread(service.confirm, ref, doi=DOI)
    t2, o2 = _run_in_thread(service.confirm, ref, doi=DOI)
    t1.join(GUARD * 2)
    t2.join(GUARD * 2)

    outcomes = [o1, o2]
    won = [o["result"] for o in outcomes if "result" in o]
    lost = [o["error"] for o in outcomes if "error" in o]
    assert len(won) == 1 and len(lost) == 1, outcomes
    assert type(lost[0]) is KeyError
    assert lost[0].args == (f"no staged capture {ref!r}",)
    # The winner filed it, once.
    dest = store.LIBRARY / f"10.5555-capsicum.2025.07--{STAMP}.png"
    assert won[0].path == dest
    assert sorted(p.name for p in store.LIBRARY.iterdir()) == [
        dest.name,
        dest.name + ".figcite.json",
    ]
    assert list(store.all_records()) == [sha256_bytes(dest.read_bytes())]
    assert sorted(p.name for p in world.staging.iterdir()) == []


# ------------------------------------------ read-check-write in the service


@pytest.mark.xfail(
    strict=True,
    reason=(
        "service.dismiss checks `confirmed` before, not under, the write, so a "
        "confirm landing in between is overwritten by the dismissal and the "
        "accepted citation is lost"
    ),
)
def test_a_dismissal_racing_a_confirm_never_discards_the_citation(world, monkeypatch):
    """`dismiss` refuses a confirmed capture: "dismissing it would discard a
    citation someone accepted". It reads the record, checks, then appends a
    copy of what it READ with `dismissed` set. A confirm that lands between
    the read and the append (the web UI confirming while `figcite dismiss`
    runs) is superseded by that copy -- unconfirmed, citation-less -- because
    the manifest's last line wins. The citation the user accepted is gone and
    neither side reported a problem.
    """
    sha = "e" * 64
    ref = f"filed:{sha}"
    store.put(_record(sha))

    # Control 1: the guard that the race slips past refuses a confirmed record.
    other = "f" * 64
    store.put(_record(other, citation=CITE_B, short_cite=CITE_B, confirmed=True))
    with pytest.raises(ValueError) as refused:
        service.dismiss(f"filed:{other}", reason="blank capture")
    assert refused.value.args == (
        f"filed:{other} is already confirmed as {CITE_B!r}; "
        "dismissing it would discard a citation someone accepted",
    )

    # The confirm lands after dismiss has read the record.
    real_filed_record = service._filed_record
    confirm_out: dict = {}

    def filed_record(r):
        target = real_filed_record(r)
        if r == ref and "thread" not in confirm_out:
            t, out = _run_in_thread(service.confirm, ref, cite=CITE_A)
            confirm_out.update(thread=t, out=out)
            t.join(GUARD)  # a fixed dismiss may hold the lock it needs
        return target

    monkeypatch.setattr(service, "_filed_record", filed_record)
    try:
        service.dismiss(ref, reason="looks like a stray copy")
    except ValueError:
        pass  # a dismiss that re-checks and refuses is a correct outcome
    confirm_out["thread"].join(GUARD)

    # Control 2: the confirm itself succeeded and said what it filed.
    assert "error" not in confirm_out["out"], confirm_out["out"]
    assert confirm_out["out"]["result"].record.citation == CITE_A

    final = store.get(sha)
    assert (final.confirmed, final.citation, final.dismissed) == (True, CITE_A, "")


@pytest.mark.xfail(
    strict=True,
    reason=(
        "_confirm_filed does not re-check that a filed capture is still pending "
        "under _WRITE_LOCK, so two concurrent confirms both succeed and the "
        "first caller's citation is silently replaced"
    ),
)
def test_a_filed_capture_confirmed_twice_at_once_is_confirmed_once(world, monkeypatch):
    """Two requests confirm the same FILED capture with different citations.

    Confirmed one after the other, the second is refused: a confirmed record
    is no longer pending, so `_item_for` finds nothing (KeyError, the route's
    400). The staged path keeps that true under concurrency by re-resolving
    under `_WRITE_LOCK`; the filed path does not, so both pass the check
    before either writes, both return 200 with their own citation, and the
    manifest keeps whichever appended last. The other user was told their
    citation was filed.
    """
    # Control: sequentially, the second confirm of a filed capture is refused.
    seq = "1" * 64
    store.put(_record(seq))
    service.confirm(f"filed:{seq}", cite=CITE_A)
    with pytest.raises(KeyError) as refused:
        service.confirm(f"filed:{seq}", cite=CITE_B)
    assert refused.value.args == (f"no pending item {f'filed:{seq}'!r}",)
    assert store.get(seq).citation == CITE_A

    sha = "2" * 64
    ref = f"filed:{sha}"
    store.put(_record(sha))
    both_looked_up = threading.Barrier(2, timeout=GUARD)
    real_record_for = service.record_for

    def record_for(*a, **kw):
        rec = real_record_for(*a, **kw)
        both_looked_up.wait()
        return rec

    monkeypatch.setattr(service, "record_for", record_for)
    t1, o1 = _run_in_thread(service.confirm, ref, cite=CITE_A)
    t2, o2 = _run_in_thread(service.confirm, ref, cite=CITE_B)
    t1.join(GUARD * 2)
    t2.join(GUARD * 2)

    won = [o["result"] for o in (o1, o2) if "result" in o]
    lost = [o["error"] for o in (o1, o2) if "error" in o]
    assert len(won) == 1 and len(lost) == 1, (o1, o2)
    assert type(lost[0]) is KeyError
    assert store.get(sha).citation == won[0].record.citation


# ------------------------------------------------- CrossRef, shared by threads


@pytest.mark.xfail(
    strict=True,
    reason=(
        "crossref.throttled_get reads and writes _last_call without a lock, so "
        "concurrent callers all see the same last call and fire together, "
        "breaking the one-request-per-interval limit"
    ),
)
def test_concurrent_crossref_requests_are_spaced_by_the_interval(monkeypatch):
    """CrossRef allows one request per second; `throttled_get` spaces them.

    `figcite ui` serves each `/api/confirm` on its own thread, and each reaches
    CrossRef through this function. Its state is a module global read, slept
    on, then written -- so two threads that both read it before either
    writes sleep the same amount and send together, and CrossRef answers the
    second with 429. A fake clock makes the interleaving exact: each sleep
    waits until both callers are asleep before time moves.
    """
    lock = threading.Lock()
    clock = {"now": 100.0}
    gate = {"barrier": None}
    sent: list[tuple[str, float]] = []

    def monotonic():
        with lock:
            return clock["now"]

    def sleep(seconds):
        start = monotonic()
        barrier = gate["barrier"]
        if barrier is not None:
            try:
                barrier.wait()
            except threading.BrokenBarrierError:
                pass  # a fixed throttle keeps the other caller out of here
        with lock:
            clock["now"] = max(clock["now"], start + seconds)

    def get(url, **kw):
        with lock:
            sent.append((url, clock["now"]))
        return SimpleNamespace(status_code=200, headers={})

    monkeypatch.setattr(crossref, "time", SimpleNamespace(monotonic=monotonic, sleep=sleep))
    monkeypatch.setattr(crossref, "requests", SimpleNamespace(get=get))
    monkeypatch.setattr(crossref, "_MIN_INTERVAL", 1.0)
    monkeypatch.setattr(crossref, "_last_call", 100.0)

    # Positive control: one caller after another is spaced exactly.
    crossref.throttled_get("https://api.crossref.org/works/one")
    crossref.throttled_get("https://api.crossref.org/works/two")
    assert sent == [
        ("https://api.crossref.org/works/one", 101.0),
        ("https://api.crossref.org/works/two", 102.0),
    ]

    sent.clear()
    gate["barrier"] = threading.Barrier(2, timeout=GUARD)
    threads = [
        _run_in_thread(crossref.throttled_get, f"https://api.crossref.org/works/{n}")
        for n in ("three", "four")
    ]
    for t, _ in threads:
        t.join(GUARD * 2)
    assert [o for _, o in threads if "error" in o] == []
    times = sorted(at for _, at in sent)
    assert len(times) == 2
    assert times[1] - times[0] >= 1.0, sent


def test_a_cache_file_cut_short_by_a_killed_run_is_refetched_and_rewritten(monkeypatch):
    """`fetch_work` caches each work on disk. A run killed while writing it
    leaves a truncated file; the next lookup must fetch again and leave a
    whole file behind, not return the fragment or keep failing on it.
    """
    doi = "10.5555/torn.cache"
    work = {"DOI": doi, "title": ["A work whose cache was cut short"]}
    requests_made: list[str] = []

    def get(url, **kw):
        requests_made.append(url)
        return SimpleNamespace(
            status_code=200,
            headers={},
            json=lambda: {"message": copy.deepcopy(work)},
            raise_for_status=lambda: None,
        )

    monkeypatch.setattr(crossref, "requests", SimpleNamespace(get=get))
    monkeypatch.setattr(crossref, "_MIN_INTERVAL", 0.0)
    cache = crossref._cache_file(doi)
    cache.parent.mkdir(parents=True, exist_ok=True)
    whole = json.dumps(work, ensure_ascii=False)
    cache.write_text(whole[: len(whole) // 2], encoding="utf-8")

    assert crossref.fetch_work(doi) == work
    assert requests_made == [f"https://api.crossref.org/works/{doi}"]
    assert cache.read_text(encoding="utf-8") == whole

    # Control: a whole cache file is served without asking CrossRef again.
    assert crossref.fetch_work(doi) == work
    assert requests_made == [f"https://api.crossref.org/works/{doi}"]
    cache.unlink()


def test_dismiss_and_undismiss_round_trip_leaves_the_capture_pending(world):
    """Positive control for the dismissal race above, run without a race.

    Dismissing then restoring an unconfirmed capture returns it to the queue
    with every field it had, so the race test's expected end state (the
    confirm wins) is the only thing it measures.
    """
    sha = "3" * 64
    original = _record(sha)
    store.put(original)
    service.dismiss(f"filed:{sha}", reason="blank capture")
    assert store.get(sha).dismissed == "blank capture"
    assert [i.ref for i in service.pending_items()] == []
    service.undismiss(f"filed:{sha}")
    assert asdict(store.get(sha)) == asdict(original)
    assert [i.ref for i in service.pending_items()] == [f"filed:{sha}"]
