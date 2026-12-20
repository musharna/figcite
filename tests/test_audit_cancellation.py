"""Cancellation audit: what figcite leaves behind when it is stopped mid-operation.

A process is stopped in the middle of things more often than a test suite
suggests: Ctrl-C, a timeout, the OOM killer, a WSL session shut down under the
watcher, a disk that fills during a write, a client that hangs up, a file that
vanishes between `exists()` and the copy. Each test here stops one real code
path at one specific point and then reads the state that is left on disk, in
the manifest or on the wire.

Where the interruption can be made real it is. `_child` runs figcite in a
separate interpreter under `RLIMIT_FSIZE` with SIGXFSZ restored to its default
action, so the kernel kills the process at an exact byte offset in the middle
of a write -- the same state a SIGKILL or an OOM kill leaves, but at a point
the test chooses rather than one it has to race for. Where it cannot (a Ctrl-C
between two statements), the interruption is raised at the named point.

Tests marked `xfail(strict=True)` reproduce a defect that is still in the code;
each `reason` is the one-line description. They are strict so that the fix
turns them red until the marker is removed. Every test, xfail or not, carries a
positive control: the same path, uninterrupted, still does its job.

No test here opens PowerShell, PowerPoint or any GUI application, and none
reaches the network: the watcher is a POSIX shell script standing in for
powershell.exe, and CrossRef is a stub.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest
import requests
from PIL import Image

from figcite import browser, cli, store, web, zotero
from figcite import clipboard as C
from figcite import crossref as CR
from figcite import service
from figcite.provenance import Record, read_embedded

REPO = str(Path(__file__).resolve().parents[1])

# Mirrors the bound on `_child`: a child that runs longer has hung, and the
# assertion on its return code then names that instead of the suite stalling.
CHILD_TIMEOUT = 120

# What `subprocess` reports for a child the kernel killed for writing past
# RLIMIT_FSIZE, once SIGXFSZ is back at its default action.
KILLED_MID_WRITE = -signal.SIGXFSZ


def _child(code: str, **env: str) -> subprocess.CompletedProcess:
    """Run `code` in a fresh, isolated interpreter that imports this checkout.

    `-I` keeps the child from reading PYTHON* variables or the user's site
    directory; `-B` keeps it from writing .pyc files, which would otherwise be
    the first write to cross a small RLIMIT_FSIZE and kill it in the wrong
    place.
    """
    prelude = f"import sys\nsys.path.insert(0, {REPO!r})\n"
    return subprocess.run(
        [sys.executable, "-I", "-B", "-c", prelude + code],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=CHILD_TIMEOUT,
    )


def _noise_png(path: Path, size: int = 256) -> bytes:
    """A PNG that does not compress below a few hundred kB, so a write of it
    can be cut at 4 kB with most of it still to come."""
    Image.frombytes("RGB", (size, size), os.urandom(size * size * 3)).save(path)
    return path.read_bytes()


# ------------------------------------------------------------------ the manifest


# Was a strict xfail until the fix landed: store.put appends after a line a killed writer left
# without its newline, so the next record filed is glued onto the torn line and lost
def test_a_record_filed_after_a_writer_was_killed_mid_append_is_kept():
    """`store.put` is `open(MANIFEST, "a").write(rec.to_json() + "\\n")`.

    A record larger than one buffer goes out in several write(2) calls, so a
    writer killed between them leaves a line with no newline at the end of
    the file. `iter_records` skips that line, which is right. But the next
    `put` -- the next capture the restarted watcher files -- appends straight
    onto it, so its JSON becomes the tail of the torn line and it is skipped
    too. The figure is in the library; its record is unreadable; `figcite
    apply` reports it as unsourced.
    """
    first = Record(sha256="a" * 64, title="filed before the kill")
    code = f"""
import resource, signal
from figcite import store
from figcite.provenance import Record
store.put(Record(sha256={"a" * 64!r}, title="filed before the kill"))
size = store.MANIFEST.stat().st_size
print(size, flush=True)
signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
resource.setrlimit(resource.RLIMIT_FSIZE, (size + 4096, resource.RLIM_INFINITY))
store.put(Record(sha256={"b" * 64!r}, title="killed mid-write", note="x" * 200_000))
print("the write was not cut short", flush=True)
"""
    p = _child(code, FIGCITE_HOME=str(store.DATA_DIR))

    # The premise, observed: the writer died inside the second record.
    assert p.returncode == KILLED_MID_WRITE, (p.returncode, p.stdout, p.stderr[-400:])
    size_before = int(p.stdout.split()[0])
    torn = store.MANIFEST.read_bytes()
    assert len(torn) == size_before + 4096
    assert not torn.endswith(b"\n")

    # Positive control: what was filed before the kill still reads back, and
    # the torn record is not mistaken for one.
    assert store.all_records() == {first.sha256: first}

    after = Record(sha256="c" * 64, title="filed after the restart")
    store.put(after)

    assert store.get(after.sha256) == after, (
        "a record filed after a killed write was swallowed by the torn line: "
        f"{store.MANIFEST.read_bytes()[size_before + 4090 : size_before + 4130]!r}"
    )


# ------------------------------------------------------------------ tagging in place


# Was a strict xfail until the fix landed (#124): `figcite tag IMG -o IMG` rewrites the image in place with a truncating write, so a kill mid-write destroys the user's only copy of the figure
def test_tagging_a_figure_in_place_and_being_killed_mid_write_keeps_the_original(tmp_path):
    """`_actions.finalize` documents `-o` naming the source as supported ("with
    `-o` naming the source, embed rewrites it"). `provenance.embed` does that
    with `im.save(dst)`, which opens `dst` for writing -- truncating it -- and
    then streams the new PNG in. Killed in between, the file is neither the
    original nor the tagged copy: it is the first few kB of the tagged one.
    """
    fig = tmp_path / "figure 1.png"
    original = _noise_png(fig)
    pixels = Image.open(fig).tobytes()
    assert len(original) > 100_000  # far past the 4 kB cut below

    # Positive control: tagged in place without interruption, the file keeps
    # its pixels and now carries the record.
    control = tmp_path / "control.png"
    control.write_bytes(original)
    assert cli.main(["tag", str(control), "--cite", "Mine 2026", "-o", str(control)]) == 0
    assert Image.open(control).tobytes() == pixels
    embedded = read_embedded(control.read_bytes())
    assert embedded is not None and embedded.citation == "Mine 2026"

    code = f"""
import resource, signal
from figcite import cli
signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
resource.setrlimit(resource.RLIMIT_FSIZE, (4096, resource.RLIM_INFINITY))
sys.exit(cli.main(["tag", {str(fig)!r}, "--cite", "Mine 2026", "-o", {str(fig)!r}]))
"""
    p = _child(
        code,
        FIGCITE_HOME=str(tmp_path / "child-home"),
        FIGCITE_LIBRARY=str(tmp_path / "child-home" / "library"),
    )
    assert p.returncode == KILLED_MID_WRITE, (p.returncode, p.stdout, p.stderr[-400:])

    left = fig.read_bytes()
    assert left == original, (
        f"the figure was {len(original)} bytes before the interrupted tag and is "
        f"{len(left)} bytes after it; the original is gone"
    )


# ------------------------------------------------------------------ the watcher process


def _fake_powershell(tmp_path: Path, body: str) -> Path:
    exe = tmp_path / "powershell.exe"
    exe.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    exe.chmod(0o755)
    return exe


@pytest.fixture
def watcher_rig(tmp_path, monkeypatch):
    """`watch` with Windows stood in: a private staging dir, paths unchanged,
    and every Popen'd child kept so a test can read how it ended."""
    staging = tmp_path / "staging"
    monkeypatch.setattr(C, "staging_dirs", lambda: (str(staging), staging))
    monkeypatch.setattr(C, "win_to_wsl", lambda p: p)
    monkeypatch.setattr(C, "wsl_to_win", lambda p: str(p))
    children: list[subprocess.Popen] = []
    real_popen = subprocess.Popen

    def popen(*args, **kwargs):
        child = real_popen(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(C.subprocess, "Popen", popen)
    return staging, children


# Was a strict xfail until the fix landed: clipboard.watch never read the PowerShell child's
# exit status, so a watcher killed by a signal was reported as a clean run (exit 0)
def test_a_watcher_killed_by_a_signal_is_not_reported_as_a_clean_run(
    tmp_path, monkeypatch, capsys, watcher_rig
):
    """`watch` returns `1 if failed else 0`, and `failed` is set only by a
    WATCH_FAILED line. A PowerShell that dies without saying so -- killed by
    `Stop-Process -Force`, by the OOM killer, by `wsl --shutdown` -- closes its
    stdout, `watch` reads EOF, and `figcite watch` exits 0 having printed
    nothing about it. The log that `figcite autostart status` shows then reads
    exactly like a watcher that reached its deadline. `test_killed_subprocess`
    states the rule this breaks: a process killed by a signal is not a process
    that succeeded.
    """
    _, children = watcher_rig

    # Positive control: a watcher that exits 0 on its own is a clean run.
    monkeypatch.setattr(
        C, "PS_EXE", str(_fake_powershell(tmp_path, 'echo "WATCH_START staging"\nexit 0\n'))
    )
    assert C.watch(max_hours=0.5, resolve=False) == 0
    assert children[-1].returncode == 0
    clean = capsys.readouterr().out.splitlines()
    assert clean[1:] == ["  WATCH_START staging"]

    killed_dir = tmp_path / "killed"
    killed_dir.mkdir()
    monkeypatch.setattr(
        C,
        "PS_EXE",
        str(_fake_powershell(killed_dir, 'echo "WATCH_START staging"\nkill -KILL $$\n')),
    )
    rc = C.watch(max_hours=0.5, resolve=False)

    # The premise, observed: the child really was killed.
    assert children[-1].returncode == -signal.SIGKILL
    assert rc == 1, f"watch reported a SIGKILLed watcher as exit {rc}"


def test_ctrl_c_that_also_reaches_the_watcher_is_still_a_clean_stop(
    tmp_path, monkeypatch, capsys, watcher_rig
):
    """Ctrl-C in a terminal signals the whole foreground process group, so the
    watcher dies of SIGINT alongside `watch`. That is the user stopping it, as
    it was before `watch` read the child's exit status: exit 0, not "killed".

    Positive control: the same SIGINT death with no Ctrl-C in `watch` is a
    watcher that failed, and is reported as one.
    """
    staging, children = watcher_rig
    staging.mkdir()
    png = staging / "clip-20261215-101112-AB12CD34.png"
    Image.new("RGB", (40, 30), (200, 10, 10)).save(png)
    monkeypatch.setenv("FIGCITE_TEST_CAPTURE", str(png))
    monkeypatch.setattr(
        C,
        "PS_EXE",
        str(_fake_powershell(tmp_path, 'echo "CAPTURED $FIGCITE_TEST_CAPTURE"\nkill -INT $$\n')),
    )

    # Positive control: not interrupted, a watcher dead of SIGINT is a failure.
    assert C.watch(max_hours=0.5, resolve=False, handback=False) == 1
    assert children[-1].returncode == -signal.SIGINT
    assert capsys.readouterr().out.splitlines()[1:] == [
        f"  captured {png.name}",
        "  the watcher was killed by SIGINT",
    ]

    def ctrl_c(path):
        raise KeyboardInterrupt

    monkeypatch.setattr(C, "enrich", ctrl_c)
    assert C.watch(max_hours=0.5, handback=False) == 0
    assert children[-1].returncode == -signal.SIGINT
    assert capsys.readouterr().out.splitlines()[1:] == [
        f"  captured {png.name}",
        "stopping watcher",
    ]


def test_a_watcher_killed_by_a_signal_with_no_name_is_reported_by_its_number(
    tmp_path, monkeypatch, capsys, watcher_rig
):
    """A real-time signal has a number but no name in `signal.Signals`; the
    log still says what ended the watcher rather than raising ValueError out
    of `watch`. Positive control: a named signal is reported by its name."""
    unnamed = 35
    if not hasattr(signal, "SIGRTMIN") or unnamed in {s.value for s in signal.Signals}:
        pytest.skip("needs Linux real-time signals, with 35 left unnamed")
    _, children = watcher_rig

    monkeypatch.setattr(C, "PS_EXE", str(_fake_powershell(tmp_path, "kill -TERM $$\n")))
    assert C.watch(max_hours=0.5, resolve=False) == 1
    assert children[-1].returncode == -signal.SIGTERM
    assert capsys.readouterr().out.splitlines()[1:] == ["  the watcher was killed by SIGTERM"]

    rt = tmp_path / "rt"
    rt.mkdir()
    monkeypatch.setattr(C, "PS_EXE", str(_fake_powershell(rt, f"kill -{unnamed} $$\n")))
    assert C.watch(max_hours=0.5, resolve=False) == 1
    assert children[-1].returncode == -unnamed
    assert capsys.readouterr().out.splitlines()[1:] == [
        f"  the watcher was killed by signal {unnamed}"
    ]


def test_ctrl_c_while_a_capture_is_inferred_leaves_it_staged_for_pending(
    tmp_path, monkeypatch, capsys, watcher_rig
):
    """Ctrl-C lands while `enrich` is working on a capture (it can sit on a
    CrossRef or Zotero request for most of a minute). The capture must stay in
    staging, where `figcite pending` lists it as unenriched, and the watcher
    must be asked to exit rather than killed: killed, it would leave a
    clipboard that pastes nothing (see `clipboard._stop`).

    Positive control: the same capture, not interrupted, is filed and leaves
    staging empty.
    """
    staging, children = watcher_rig
    staging.mkdir()
    png = staging / "clip-20261215-101112-AB12CD34.png"
    Image.new("RGB", (40, 30), (200, 10, 10)).save(png)
    monkeypatch.setenv("FIGCITE_TEST_CAPTURE", str(png))
    # Announces the capture, then waits for a handback; exits 0 when its stdin
    # closes, as the real watcher does.
    monkeypatch.setattr(
        C,
        "PS_EXE",
        str(
            _fake_powershell(
                tmp_path, 'echo "CAPTURED $FIGCITE_TEST_CAPTURE"\nread reply\nexit 0\n'
            )
        ),
    )

    def ctrl_c(path):
        raise KeyboardInterrupt

    monkeypatch.setattr(C, "enrich", ctrl_c)
    assert C.watch(max_hours=0.5, handback=False) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1:] == [f"  captured {png.name}", "stopping watcher"]
    assert children[-1].returncode == 0  # it exited when asked; not terminated
    assert png.exists()
    assert C.list_pending() == [
        {"png": str(png), "capture": {}, "inference": {"kind": "unenriched"}}
    ]
    assert store.all_records() == {}

    # Positive control: uninterrupted, the same capture is filed out of staging.
    # This watcher announces it and exits: with handback off nothing is ever
    # written to its stdin, so one that waited for a reply would never end.
    again = tmp_path / "again"
    again.mkdir()
    monkeypatch.setattr(
        C,
        "PS_EXE",
        str(_fake_powershell(again, 'echo "CAPTURED $FIGCITE_TEST_CAPTURE"\nexit 0\n')),
    )
    monkeypatch.setattr(
        C,
        "enrich",
        lambda path: {"png": str(path), "capture": {}, "inference": {"kind": "unknown"}},
    )
    assert C.watch(max_hours=0.5, handback=False) == 0
    assert children[-1].returncode == 0
    assert C.list_pending() == []
    assert [r.source_kind for r in store.all_records().values()] == ["clipboard"]


# ------------------------------------------------------------------ confirming a capture


@pytest.fixture
def staged_capture(tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(staging))
    png = staging / "clip-20261215-101112-AB12CD34.png"
    Image.new("RGB", (40, 30), (10, 120, 10)).save(png)
    (staging / "clip-20261215-101112-AB12CD34.pending.json").write_text(
        json.dumps(
            {
                "png": str(png),
                "capture": {"process": "acrord32", "title": "paper.pdf"},
                "inference": {"kind": "clipboard-from-pdf", "doi": None, "candidates": []},
            }
        ),
        encoding="utf-8",
    )
    return png


def test_a_confirm_interrupted_after_filing_does_not_leave_the_capture_pending(
    staged_capture, monkeypatch
):
    """`service.confirm` files the capture (`finalize`: library file + manifest
    record), then deletes its staging files (`_clear_staged`). Nothing ties
    the two together, so a Ctrl-C or a kill between them leaves a capture that
    is both filed and still offered by `figcite pending`. The obvious next
    step -- confirm it again -- writes a second library file and a second
    record for the same capture.
    """
    ref = f"staged:{staged_capture.name}"
    assert [i.ref for i in service.pending_items()] == [ref]

    def interrupted(png, dest):
        raise KeyboardInterrupt

    with monkeypatch.context() as mp:
        mp.setattr(service, "_clear_staged", interrupted)
        with pytest.raises(KeyboardInterrupt):
            service.confirm(ref, cite="Mine 2026")

    # Positive control: the filing itself completed.
    filed = [r for r in store.all_records().values() if r.source_kind == "clipboard"]
    assert [(r.citation, r.confirmed) for r in filed] == [("Mine 2026", True)]
    assert len(list(store.LIBRARY.glob("*.png"))) == 1

    still_pending = [i.ref for i in service.pending_items()]
    assert still_pending == [], (
        f"the capture is filed and still pending as {still_pending}; confirming "
        "it again files it twice"
    )


def test_an_uninterrupted_confirm_files_the_capture_once_and_clears_staging(staged_capture):
    """The control for the test above, on its own so it stays green whatever
    the xfail does: confirm files one record and leaves nothing pending."""
    ref = f"staged:{staged_capture.name}"
    res = service.confirm(ref, cite="Mine 2026")

    assert res.record.citation == "Mine 2026"
    assert res.path is not None and res.path.exists()
    assert not staged_capture.exists()
    assert list(staged_capture.parent.iterdir()) == []
    assert service.pending_items() == []
    # A second confirm of the same ref is refused, not filed twice.
    with pytest.raises(KeyError) as refused:
        service.confirm(ref, cite="Mine 2026")
    assert str(refused.value) == f"\"no pending item '{ref}'\""


def test_a_confirm_interrupted_while_filing_leaves_the_capture_pending_and_staging_as_it_was(
    staged_capture, monkeypatch
):
    """`confirm` marks a capture as being filed before `finalize` runs. A
    filing that never reached the manifest must not leave that mark behind:
    the capture stays pending, staging holds exactly what it held, and the
    next confirm files it once."""
    ref = f"staged:{staged_capture.name}"
    before = sorted(p.name for p in staged_capture.parent.iterdir())

    def interrupted(png, rec, out):
        raise KeyboardInterrupt

    with monkeypatch.context() as mp:
        mp.setattr(service, "finalize", interrupted)
        with pytest.raises(KeyboardInterrupt):
            service.confirm(ref, cite="Mine 2026")

    assert sorted(p.name for p in staged_capture.parent.iterdir()) == before
    assert store.all_records() == {}
    assert [i.ref for i in service.pending_items()] == [ref]

    # Positive control: confirmed again, it is filed, once, and staging empties.
    res = service.confirm(ref, cite="Mine 2026")
    assert [r.citation for r in store.all_records().values()] == ["Mine 2026"]
    assert list(store.LIBRARY.glob("*.png")) == [res.path]
    assert list(staged_capture.parent.iterdir()) == []


def test_a_confirm_that_started_before_another_was_interrupted_does_not_file_again(
    staged_capture, monkeypatch
):
    """Two confirms of one capture: the second has found it pending and is at
    CrossRef when the first files it and is stopped before clearing staging.
    The capture's files are all still there, so finding them again is not
    enough: the second must be refused, not file a second copy."""
    ref = f"staged:{staged_capture.name}"
    real_record_for = service.record_for
    first: dict = {}

    def record_for(*a, **kw):
        if not first:
            first["started"] = True
            with monkeypatch.context() as mp:
                mp.setattr(service, "_clear_staged", lambda png, dest: _raise(KeyboardInterrupt))
                with pytest.raises(KeyboardInterrupt):
                    service.confirm(ref, cite="First 2026")
        return real_record_for(*a, **kw)

    monkeypatch.setattr(service, "record_for", record_for)

    with pytest.raises(KeyError) as refused:
        service.confirm(ref, cite="Second 2026")
    assert refused.value.args == (f"no pending item {ref!r}",)
    # Positive control: the first confirm filed the capture, and only it did.
    assert [r.citation for r in store.all_records().values()] == ["First 2026"]
    assert len(list(store.LIBRARY.glob("*.png"))) == 1


def _stage_like(capture: Path, name: str) -> str:
    """Another capture beside `staged_capture`, with its own pixels and pending file."""
    png = capture.with_name(f"{name}.png")
    Image.new("RGB", (40, 30), (len(name) * 7 % 256, 60, 200)).save(png)
    png.with_name(f"{name}.pending.json").write_text(
        json.dumps(
            {
                "png": str(png),
                "capture": {"process": "acrord32", "title": name},
                "inference": {"kind": "clipboard-from-pdf", "doi": None, "candidates": []},
            }
        ),
        encoding="utf-8",
    )
    return f"staged:{png.name}"


def test_the_filing_note_holds_any_text_the_manifest_can(staged_capture, monkeypatch):
    """`confirm` writes a note naming the record before it files it. The note
    is written as the manifest writes a record: a lone surrogate in the text
    (a browser's JS string can carry one) is escaped, where a `json.dumps` of
    its own raised UnicodeEncodeError before anything was filed, and a split
    pair is refused with the ValueError `store.put` gives, leaving no note.

    The surrogate is in `note=`, which the image carries only inside the
    record's own JSON; `embed`'s PNG text chunks for the citation and title
    are a separate writer, not exercised here.
    """

    def confirm_interrupted(ref: str, note: str) -> tuple[Path, Record]:
        """Confirm with the clean-up stopped, so the filing note stays to be read."""
        with monkeypatch.context() as mp:
            mp.setattr(service, "_clear_staged", lambda png, dest: _raise(KeyboardInterrupt))
            with pytest.raises(KeyboardInterrupt):
                service.confirm(ref, cite="Okafor 2020", note=note)
        (rec,) = [r for r in store.all_records().values() if r.note == note]
        return staged_capture.with_name(ref.split(":", 1)[1][:-4] + ".filing.json"), rec

    # Positive control: ordinary (non-ASCII) text. The note names the record as
    # filed, field for field, its text raw; only the two hashes `finalize`
    # fills in are left out of it (blank, or absent), and it keeps the filed
    # capture out of the queue.
    plain = _stage_like(staged_capture, "clip-20261215-101113-AB12CD35")
    note, rec = confirm_interrupted(plain, "Müller's figure 2")
    assert "Müller's figure 2" in note.read_text(encoding="utf-8")
    hashes = ("sha256", "dhash")
    written = json.loads(note.read_text(encoding="utf-8"))
    assert all(written.get(k, "") == "" for k in hashes), written
    assert {k: v for k, v in written.items() if k not in hashes} == {
        k: v for k, v in json.loads(rec.to_json()).items() if k not in hashes
    }
    assert plain not in [i.ref for i in service.pending_items()]

    # A lone surrogate: filed, escaped in the note, and out of the queue too,
    # so a retry is refused rather than filed a second time.
    lone = _stage_like(staged_capture, "clip-20261215-101114-AB12CD36")
    note, rec = confirm_interrupted(lone, "figure \ud835 2")
    assert "figure \\ud835 2" in note.read_text(encoding="utf-8")
    assert lone not in [i.ref for i in service.pending_items()]
    with pytest.raises(KeyError, match="no pending item"):
        service.confirm(lone, cite="Okafor 2020", note="figure \ud835 2")
    assert len([r for r in store.all_records().values() if r.confirmed]) == 2

    # A split pair has no JSON form that reads back as itself: refused before
    # filing, no note left behind for it, and the capture still pending.
    split = _stage_like(staged_capture, "clip-20261215-101115-AB12CD37")
    with pytest.raises(ValueError, match="as two characters"):
        service.confirm(split, cite="Okafor 2020", note="figure \ud83d\ude00 2")
    assert not staged_capture.with_name("clip-20261215-101115-AB12CD37.filing.json").exists()
    assert split in [i.ref for i in service.pending_items()]
    assert len([r for r in store.all_records().values() if r.confirmed]) == 2


def _raise(exc):
    raise exc


# ------------------------------------------------------------------ the browser history snapshot


def test_a_history_snapshot_cut_short_leaves_no_copy_of_the_history_behind(tmp_path, monkeypatch):
    """`snapshot_history` copies places.sqlite, then its -wal and -shm, into a
    fresh `mkdtemp`. Firefox checkpoints and deletes the WAL whenever it
    likes, so the WAL can vanish between `exists()` and `copy2`. The function
    then answers None -- "could not snapshot" -- but the directory it made,
    with a full copy of the user's browsing history in it, stays in the
    system temp dir. The watcher does this on every snip from a browser.
    """
    made: list[Path] = []
    real_mkdtemp = tempfile.mkdtemp
    scratch = tmp_path / "system-tmp"
    scratch.mkdir()

    def mkdtemp(*args, **kwargs):
        kwargs["dir"] = str(scratch)
        made.append(Path(real_mkdtemp(*args, **kwargs)))
        return str(made[-1])

    monkeypatch.setattr(browser.tempfile, "mkdtemp", mkdtemp)

    history = b"SQLite format 3\x00" + b"https://example.org/visited-page " * 64
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "places.sqlite").write_bytes(history)
    (profile / "places.sqlite-wal").write_bytes(b"recent visits")

    # Positive control: a snapshot that completes holds both files.
    db = browser.snapshot_history(profile)
    assert db == made[0] / "places.sqlite"
    assert db.read_bytes() == history
    assert (made[0] / "places.sqlite-wal").read_bytes() == b"recent visits"

    real_copy2 = shutil.copy2

    def wal_checkpointed_away(src, dst, *args, **kwargs):
        if str(src).endswith("-wal"):
            Path(src).unlink()
        return real_copy2(src, dst, *args, **kwargs)

    monkeypatch.setattr(browser.shutil, "copy2", wal_checkpointed_away)
    assert browser.snapshot_history(profile) is None

    left = sorted(p.name for p in made[1].iterdir()) if made[1].exists() else []
    assert not made[1].exists(), f"the failed snapshot left {made[1]} holding {left}"


# ------------------------------------------------------------------ the CrossRef throttle


class _Clock:
    def __init__(self, now: float) -> None:
        self.now = now
        self.naps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.naps.append(seconds)
        self.now += seconds


def test_a_crossref_request_cut_off_mid_flight_still_counts_toward_the_throttle(monkeypatch):
    """CrossRef asks for at most one request a second, and `_last_call` is set
    only after `requests.get` RETURNS. A request that raised -- a connection
    reset by the far end, which is one way a rate limiter sheds load -- was
    still sent, but leaves `_last_call` where it was, so the very next request
    goes out immediately. `pmc._get` makes the opposite, documented choice
    (`finally: _last_call = ...`, "Either way the attempt counts towards the
    throttle"), and `tests/test_pmc_contract.py` pins it there.
    """
    clock = _Clock(1000.0)
    monkeypatch.setattr(CR, "time", clock)
    monkeypatch.setattr(CR, "_last_call", 0.0)
    monkeypatch.setattr(CR, "_MIN_INTERVAL", 1.05)
    sent: list[float] = []
    replies: list = [
        200,
        requests.exceptions.ConnectionError("('Connection aborted.', ConnectionResetError(104))"),
        200,
    ]

    def get(url, **kwargs):
        sent.append(clock.now)
        clock.now += 0.05
        reply = replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        r = requests.Response()
        r.status_code = reply
        return r

    monkeypatch.setattr(CR.requests, "get", get)
    url = "https://api.crossref.org/works/10.1234/x"

    assert CR.throttled_get(url).status_code == 200
    with pytest.raises(requests.exceptions.ConnectionError):
        CR.throttled_get(url)
    assert CR.throttled_get(url).status_code == 200

    # Positive control: a request that returned spaces out the next one by
    # the full interval (each request takes the stub 0.05 s).
    assert sent[:2] == pytest.approx([1000.0, 1001.10])
    assert clock.naps[:1] == pytest.approx([1.05])
    assert clock.naps == pytest.approx([1.05, 1.05]), (
        f"the request after a reset went out with no wait; sleeps were {clock.naps}"
    )


def test_a_crossref_cache_entry_torn_by_a_killed_writer_is_refetched_and_rewritten(
    tmp_path, monkeypatch
):
    """`fetch_work` writes its cache with a plain `write_text`, so a process
    killed mid-write leaves a cut-off JSON file. Reading it must not trust
    it: the work is fetched again and the cache entry rewritten whole.
    Positive control: an intact cache entry is served without a request."""
    monkeypatch.setattr(CR, "CACHE", tmp_path / "crossref")
    doi = "10.1234/torn.cache"
    work = {"DOI": doi, "title": ["A paper whose cache entry was cut off"], "type": "journal"}
    calls: list[str] = []

    class Reply:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"message": work}

    def throttled_get(url, **kwargs):
        calls.append(url)
        return Reply()

    monkeypatch.setattr(CR, "throttled_get", throttled_get)

    cf = CR._cache_file(doi)
    cf.parent.mkdir(parents=True)
    cf.write_text(json.dumps(work)[:31], encoding="utf-8")

    assert CR.fetch_work(doi) == work
    assert calls == [f"https://api.crossref.org/works/{doi}"]
    assert json.loads(cf.read_text(encoding="utf-8")) == work

    assert CR.fetch_work(doi) == work
    assert len(calls) == 1  # served from the rewritten cache


# ------------------------------------------------------------------ saved credentials


def test_a_credentials_write_cut_short_keeps_the_credentials_already_saved(tmp_path, monkeypatch):
    """`save_credentials` used to open the file `O_TRUNC` and then write. Re-running
    `figcite zotero configure` on a full disk -- or being killed during it --
    left a few bytes of JSON in place of the working key, and every
    background resolve then failed with NotConfigured. The old credentials
    should survive a new save that did not complete.

    The write is cut short for real: the child runs under an RLIMIT_FSIZE
    smaller than the file, with SIGXFSZ left ignored as Python sets it, so the
    write fails with EFBIG exactly as it would with ENOSPC.
    """
    config = tmp_path / "zotero.json"
    monkeypatch.setattr(zotero, "CONFIG_FILE", config)

    # Positive control: a save that completes is read back.
    zotero.save_credentials("OLDKEY-1234567890abcdef", "1234567", "user")
    assert zotero.credentials() == ("OLDKEY-1234567890abcdef", "1234567", "user")
    saved = config.read_bytes()
    assert len(saved) > 16  # premise: the new write cannot fit under the limit

    code = """
import resource
from figcite import zotero
resource.setrlimit(resource.RLIMIT_FSIZE, (16, resource.RLIM_INFINITY))
try:
    zotero.save_credentials("NEWKEY-fedcba0987654321", "7654321", "group")
except OSError as e:
    print("write failed:", e.errno, flush=True)
    sys.exit(3)
"""
    p = _child(code, FIGCITE_ZOTERO_CONFIG=str(config))
    assert (p.returncode, p.stdout) == (3, "write failed: 27\n"), p.stderr[-400:]
    # The write WAS cut short (EFBIG above); it hit a temporary file, not the
    # config, and the temporary is gone.
    assert config.read_bytes() == saved
    assert sorted(f.name for f in tmp_path.iterdir()) == ["zotero.json"]

    assert zotero.credentials() == ("OLDKEY-1234567890abcdef", "1234567", "user")


# ------------------------------------------------------------------ cmd_grab's scratch crop


@pytest.fixture
def one_page_pdf(tmp_path):
    import pymupdf

    path = tmp_path / "paper.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "https://doi.org/10.1234/demo")
    page.draw_rect(pymupdf.Rect(72, 200, 300, 400), color=(0, 0, 1), fill=(0.2, 0.4, 0.9))
    doc.save(path)
    doc.close()
    return path


def test_ctrl_c_after_the_crop_removes_the_scratch_crop_and_still_interrupts(
    tmp_path, monkeypatch, one_page_pdf
):
    """`grab` without `-o` crops into `tmp-crop-<uuid>.png`, a name no later
    run reuses, so nothing would ever delete it if this run did not. Ctrl-C
    while it waits on DOI discovery must delete it AND still interrupt:
    KeyboardInterrupt out of `cli.main`, not an "error:" line and exit 1.
    Positive control: with `-o` the crop is the user's file and stays."""
    from figcite import pdfgrab

    written: list[Path] = []
    real_crop = pdfgrab.crop

    def crop(pdf, page, out, **kwargs):
        detail = real_crop(pdf, page, out, **kwargs)
        written.append(Path(out))
        return detail

    def ctrl_c(pdf):
        raise KeyboardInterrupt

    monkeypatch.setattr(pdfgrab, "crop", crop)
    monkeypatch.setattr(pdfgrab, "discover_doi", ctrl_c)

    argv = ["grab", str(one_page_pdf), "--page", "1", "--rect", "72,200,300,400", "--dpi", "72"]
    with pytest.raises(KeyboardInterrupt):
        cli.main(argv)
    assert len(written) == 1
    assert written[0].parent == store.DATA_DIR
    assert written[0].name.startswith("tmp-crop-")
    assert not written[0].exists()
    assert sorted(store.DATA_DIR.glob("tmp-crop-*")) == []

    mine = tmp_path / "mine.png"
    with pytest.raises(KeyboardInterrupt):
        cli.main(argv + ["-o", str(mine)])
    assert written[1] == mine
    assert Image.open(mine).size == (228, 200)


# ------------------------------------------------------------------ the local web server


def test_a_client_that_goes_silent_mid_body_gets_a_timeout_answer_and_changes_nothing(
    monkeypatch,
):
    """A client promises a Content-Length and stops sending. The handler's
    socket timeout ends the read; the client is still connected, so it is
    owed an answer naming the timeout, and the half-sent request must not
    have been acted on. Positive control: the same request sent whole, on
    the same server, is acted on."""
    # Short so the test is quick. The stalled client never sends the rest, so
    # what it is answered does not depend on this value, only how soon.
    monkeypatch.setattr(web._Handler, "timeout", 1.0)
    srv = web.make_server(0)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    body = json.dumps({"ref": "staged:clip-1.png"}).encode()
    head = (
        f"POST /api/skip HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode()

    def exchange(payload: bytes) -> bytes:
        with socket.create_connection(("127.0.0.1", port), timeout=20) as s:
            s.sendall(payload)
            chunks = []
            while chunk := s.recv(4096):
                chunks.append(chunk)
        return b"".join(chunks)

    try:
        stalled = exchange(head + body[:5])
        assert stalled.split(b"\r\n", 1)[0] == b"HTTP/1.0 500 Internal Server Error"
        assert json.loads(stalled.split(b"\r\n\r\n", 1)[1]) == {"error": "TimeoutError: timed out"}
        assert service._skipped == []

        whole = exchange(head + body)
        assert whole.split(b"\r\n", 1)[0] == b"HTTP/1.0 200 OK"
        assert json.loads(whole.split(b"\r\n\r\n", 1)[1]) == {"ok": True}
        assert service._skipped == ["staged:clip-1.png"]
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=10)
