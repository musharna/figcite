r"""`clipboard.watch`, asserted whole: what it starts, prints, sends back and returns.

Issue #19: the nightly mutation run left 136 of the 264 mutants of `watch`
alive. The tests that drove it each checked a fragment -- a substring of
stdout, which capture reached `enrich`, the one handback line -- through a fake
`Popen` that ignored its arguments. None read the exit status after a failure,
called `watch()` with its defaults, put a space in a path, or asked whether a
line had been flushed, so the command line, the pipes, the defaults, most of
the wording and the return code could all change unseen.

Every test here compares the whole of what `watch` produces:

- each line it prints, in order, and that each one was flushed on its own.
  `figcite autostart` runs the watcher as `figcite watch --hours N >>
  watch.log 2>&1`, so stdout is a file, which Python buffers in blocks: a line
  printed without `flush=True` reaches the log that `figcite autostart status`
  shows only when the buffer fills or the session ends, hours later;
- the argv and keyword arguments handed to `Popen`;
- everything done to the watcher process: each write to its stdin, and how it
  was stopped;
- the arguments `enrich` and `auto_finalize` were handed;
- the return code, which is `figcite watch`'s exit status.

Windows is stood in: `staging_dirs`, the two path converters and PowerShell
itself. The profile path has a space in it (C:\Users\Jane Doe), as many do,
because a space is where a parse that splits on the wrong one goes wrong. One
test starts a real child process on real pipes, so that `stdin`, `stdout`,
`stderr` and `text` are checked by what they do, not only by the arguments
that ask for them. The real watcher script is driven by the opt-in
`desktop_destructive` tests in `test_live.py`.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import shlex
import subprocess
import sys

import pytest
from PIL import Image

from figcite import clipboard as C
from figcite import store
from figcite.provenance import Record

WIN_STAGING = r"C:\Users\Jane Doe\.figcite\staging"
CLIP = "clip-20261209-101112-AB12CD34.png"
CLIP2 = "clip-20261209-101530-5E6F7A8B.png"
FILED = "10.1016-j.celrep.2026.117555--20261209T101112.png"
CAPTION = "Ghafouri et al. 2026 · https://doi.org/10.1016/j.celrep.2026.117555"

# What `enrich` answers for a capture. `watch` hands it to `auto_finalize`
# untouched, so a test compares it there.
PENDING = {
    "png": "the staged capture",
    "capture": {"process": "firefox", "title": "A conserved ARF-DNA interface"},
    "inference": {"kind": "clipboard-from-web", "doi": "10.1016/j.celrep.2026.117555"},
}

# How PowerShell must be started: a pipe each way, its error stream merged
# into its output, and that output read as UTF-8 text (the script sets
# PowerShell's output encoding to UTF-8; the locale's is not what it writes).
PIPES = {
    "stdin": subprocess.PIPE,
    "stdout": subprocess.PIPE,
    "stderr": subprocess.STDOUT,
    "encoding": "utf-8",
}

IGNORED = "    IGNORED a malformed capture announcement (the watcher's stdout was corrupted): "


def win(path) -> str:
    """What `wsl_to_win` answers for a Linux path: its view through \\wsl.localhost."""
    return "\\\\wsl.localhost\\Ubuntu" + str(path).replace("/", "\\")


def b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def md5_of(path) -> str:
    return hashlib.md5(path.read_bytes(), usedforsecurity=False).hexdigest()


class Unexpected(BaseException):
    """Raised by a stand-in called more often than its test said it would be.

    A BaseException, so the `except Exception` around inference in `watch`
    cannot turn it into an "(inference failed: ...)" line and carry on.
    """


class StandIn:
    """Replaces one collaborator: records each call, then gives the next answer.

    An answer that is an exception is raised. Arguments are copied at the call,
    so what a test compares is what the collaborator was handed.
    """

    def __init__(self, name: str):
        self.name = name
        self.answers: list = []
        self.calls: list = []

    def __call__(self, *args, **kwargs):
        self.calls.append((copy.deepcopy(args), copy.deepcopy(kwargs)))
        if not self.answers:
            raise Unexpected(f"{self.name} was called more often than this test expects")
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


class Log(io.StringIO):
    """Stands in for stdout as `watch.log` receives it: in flushes."""

    def __init__(self):
        super().__init__()
        self.flushes: list[str] = []
        self._flushed_to = 0

    def flush(self):
        text = self.getvalue()
        self.flushes.append(text[self._flushed_to :])
        self._flushed_to = len(text)

    def lines(self) -> list[str]:
        """One entry per flush, its newline dropped.

        A line printed without a flush shows up glued to the next flushed one
        or, at the end, as an entry that says it was never flushed.
        """
        out = [chunk.removesuffix("\n") for chunk in self.flushes]
        tail = self.getvalue()[self._flushed_to :]
        if tail:
            out.append(f"NEVER FLUSHED: {tail!r}")
        return out


class _Stdin:
    def __init__(self, events: list[str]):
        self._events = events

    def write(self, text: str):
        self._events.append(f"write {text}")

    def flush(self):
        self._events.append("flush")

    def close(self):
        self._events.append("close")


class Watcher:
    """Stands in for `subprocess.Popen` and the PowerShell process it starts.

    The process writes `lines`, each with the newline text mode hands over, or
    whatever an iterator passed instead yields. Everything done to it is kept,
    in order, in `events`.
    """

    def __init__(self, lines):
        self._lines = lines
        self.started: list = []
        self.events: list[str] = []
        self.stdin = _Stdin(self.events)
        self.stdout = None

    def __call__(self, *args, **kwargs):
        self.started.append((args, kwargs))
        if isinstance(self._lines, list):
            self.stdout = iter([f"{line}\n" for line in self._lines])
        else:
            self.stdout = self._lines
        return self

    def wait(self, timeout=None):
        self.events.append("wait")
        return 0

    def terminate(self):
        self.events.append("terminate")


class Session:
    """One call of `watch` and what came of it."""

    def __init__(self, lines):
        self.rc = None
        self.log = Log()
        self.process = Watcher(lines)

    @property
    def printed(self) -> list[str]:
        return self.log.lines()

    @property
    def started(self) -> list:
        return self.process.started

    @property
    def to_watcher(self) -> list[str]:
        return self.process.events


class Rig:
    """Windows, stood in, around the real `watch`."""

    def __init__(self, tmp_path, monkeypatch):
        self.mp = monkeypatch
        self.home = tmp_path / "Jane Doe"
        self.staging = self.home / ".figcite" / "staging"
        self.library = self.home / "library"
        self.powershell = tmp_path / "powershell.exe"
        self.powershell.write_bytes(b"")
        self.enrich = StandIn("enrich")
        self.auto_finalize = StandIn("auto_finalize")
        self.last: Session | None = None
        monkeypatch.setattr(C, "PS_EXE", str(self.powershell))
        monkeypatch.setattr(C, "staging_dirs", lambda: (WIN_STAGING, self.staging))
        monkeypatch.setattr(C, "win_to_wsl", self._win_to_wsl)
        monkeypatch.setattr(C, "wsl_to_win", win)
        monkeypatch.setattr(C, "enrich", self.enrich)
        monkeypatch.setattr(C, "auto_finalize", self.auto_finalize)
        monkeypatch.setattr(store, "LIBRARY", self.library)

    def _win_to_wsl(self, path: str) -> str:
        """`wslpath -u` for the staging directory. Anything else comes back as
        given, which is what the real one does with a path it cannot convert."""
        prefix = WIN_STAGING + "\\"
        if path.startswith(prefix):
            return str(self.staging.joinpath(*path[len(prefix) :].split("\\")))
        return path

    def banner(self, hours: str) -> str:
        return f"watching clipboard -> {self.staging}  (deadline {hours}h; Ctrl-C to stop)"

    def argv(self, hours: str) -> list[str]:
        return [
            str(self.powershell),
            "-sta",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            win(C.PS1),
            "-StagingDir",
            WIN_STAGING,
            "-MaxHours",
            hours,
        ]

    def stage(self, name: str, colour=(200, 10, 10)):
        """A capture as the watcher leaves it in staging before announcing it."""
        self.staging.mkdir(parents=True, exist_ok=True)
        png = self.staging / name
        Image.new("RGB", (40, 30), colour).save(png)
        return png

    def filed(self, name: str, *, staged_as: str, size=(40, 30)):
        """A figure as filing leaves it in the library: the image, the sidecar
        that `_filed_copy_of` searches, and a confirmed record in the manifest."""
        self.library.mkdir(parents=True, exist_ok=True)
        img = self.library / name
        Image.new("RGB", size, (9, 9, 9)).save(img)
        capture = {"png": f"{WIN_STAGING}\\{staged_as}", "width": size[0], "height": size[1]}
        (self.library / f"{name}.figcite.json").write_text(
            json.dumps({"source_detail": {"clipboard_capture": capture}}), encoding="utf-8"
        )
        store.register_existing(
            img,
            Record(
                doi="10.1016/j.celrep.2026.117555",
                short_cite="Ghafouri et al. 2026",
                confirmed=True,
            ),
        )
        return img

    def run(self, lines, **kwargs) -> Session:
        session = self.last = Session(lines)
        with self.mp.context() as mp:
            mp.setattr(subprocess, "Popen", session.process)
            mp.setattr(sys, "stdout", session.log)
            session.rc = C.watch(**kwargs)
        return session


@pytest.fixture
def rig(tmp_path, monkeypatch):
    return Rig(tmp_path, monkeypatch)


# ------------------------------------------------------------- starting


def test_a_missing_powershell_is_refused_by_path_before_anything_starts(rig, monkeypatch):
    """The refusal's message survived becoming `None` (#7): no test ran
    `watch` without PowerShell. The message is all that says which path was
    looked for, and nothing may be started or made before the refusal."""
    missing = rig.home / "WindowsPowerShell" / "powershell.exe"
    monkeypatch.setattr(C, "PS_EXE", str(missing))
    with pytest.raises(RuntimeError) as refused:
        rig.run([f"WATCH_START {WIN_STAGING}"])
    refusal, made_anything = rig.last, rig.home.exists()

    monkeypatch.setattr(C, "PS_EXE", str(rig.powershell))
    ran = rig.run([f"WATCH_START {WIN_STAGING}"])

    assert str(refused.value) == f"powershell.exe not found at {missing}"
    assert (refusal.started, refusal.printed, made_anything) == ([], [], False)
    assert ran.rc == 0
    assert ran.started == [((rig.argv("8.0"),), PIPES)]
    assert ran.printed == [
        rig.banner("8.0"),
        r"  WATCH_START C:\Users\Jane Doe\.figcite\staging",
    ]


def test_a_bare_watch_runs_for_eight_hours_and_files_and_hands_back_each_capture(rig):
    """The defaults survived being changed (#1-3).

    `figcite watch` passes `--hours`, `--no-auto-confirm` and `--no-handback`
    through, but never `resolve`, so the command itself runs on that default:
    flipped, every capture is staged and none is looked up or filed. The
    default check in test_defaults_and_key_lists.py reads the signature, which
    mutmut's trampoline keeps as written, so only a call that leaves the
    arguments out can see what a default does.
    """
    png = rig.stage(CLIP)
    dest = rig.library / FILED  # not on disk, so nothing to caption: "-"
    rig.enrich.answers = [PENDING]
    rig.auto_finalize.answers = [dest]

    s = rig.run([f"WATCH_START {WIN_STAGING}", f"CAPTURED {WIN_STAGING}\\{CLIP}"])

    assert s.rc == 0
    assert s.started == [((rig.argv("8.0"),), PIPES)]
    assert s.printed == [
        rig.banner("8.0"),
        r"  WATCH_START C:\Users\Jane Doe\.figcite\staging",
        f"  captured {CLIP}",
    ]
    assert rig.enrich.calls == [((str(png),), {})]
    assert rig.auto_finalize.calls == [((str(png), PENDING), {})]
    assert s.to_watcher == [
        f"write HANDBACK {md5_of(png)} - {win(dest)}\n",
        "flush",
        "close",
        "wait",
    ]


def test_the_staging_directory_is_made_with_its_parents_and_reused_once_it_exists(rig):
    """`mkdir(parents=True, ...)` survived losing `parents` (#9, #11, #13):
    every test staged into a directory that already existed. On a first run
    nothing under the profile's .figcite exists yet, and without `parents`
    `watch` dies with FileNotFoundError before PowerShell is started."""
    assert not rig.home.exists()

    first = rig.run([])
    made = rig.staging.is_dir()
    again = rig.run([])

    assert made
    assert (first.rc, again.rc) == (0, 0)
    assert first.started == again.started == [((rig.argv("8.0"),), PIPES)]
    assert first.printed == again.printed == [rig.banner("8.0")]


# The child the real-pipes test starts in place of powershell.exe. It writes
# its lines to stdout or stderr, closes both, then keeps its argv and all that
# `watch` wrote to its stdin, read until `watch` closes it.
FAKE_POWERSHELL = """\
import json, os, sys

here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "lines.json"), encoding="utf-8") as f:
    lines = json.load(f)
for stream, text in lines:
    print(text, file=getattr(sys, stream), flush=True)

# The reader sees the end of the output only once every handle on the pipe is
# closed, and stderr is the same pipe as stdout.
null = os.open(os.devnull, os.O_WRONLY)
os.dup2(null, 1)
os.dup2(null, 2)

# A terminal here means stdin was never given a pipe; reading it would wait on
# whoever is at the keyboard.
sent = None if os.isatty(0) else sys.stdin.read()
with open(os.path.join(here, "seen.json"), "w", encoding="utf-8") as f:
    json.dump({"argv": sys.argv[1:], "stdin": sent}, f)
"""


def test_powershell_is_a_real_process_read_and_written_on_real_pipes(rig, tmp_path, monkeypatch):
    """Every mutation of the `Popen` call survived (#15-54), because each
    test's fake `Popen` ignored its arguments. Here a real child process stands
    in for powershell.exe, so each argument is checked by what it does:
    `stdin=PIPE` is how a handback reaches the watcher, `stdout=PIPE` and
    `encoding="utf-8"` are how its lines are read, and `stderr=STDOUT` is how
    PowerShell's own error text reaches the log instead of nowhere."""
    fake = tmp_path / "fake-powershell"
    fake.mkdir()
    (fake / "powershell.py").write_text(FAKE_POWERSHELL, encoding="utf-8")
    error = r"New-Item : Access to the path 'C:\Users\Jane Doe\.figcite' is denied."
    lines = [
        ["stdout", f"WATCH_START {WIN_STAGING}"],
        ["stderr", error],
        ["stdout", f"CAPTURED {WIN_STAGING}\\{CLIP}"],
    ]
    (fake / "lines.json").write_text(json.dumps(lines), encoding="utf-8")
    exe = fake / "powershell.exe"
    child = f"{shlex.quote(sys.executable)} -I {shlex.quote(str(fake / 'powershell.py'))}"
    exe.write_text(f'#!/bin/sh\nexec {child} "$@"\n', encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setattr(C, "PS_EXE", str(exe))
    png = rig.stage(CLIP)
    dest = rig.library / FILED
    rig.enrich.answers = [PENDING]
    rig.auto_finalize.answers = [dest]
    log = Log()

    with monkeypatch.context() as mp:
        mp.setattr(sys, "stdout", log)
        rc = C.watch(max_hours=0.5)

    assert rc == 0
    assert log.lines() == [
        rig.banner("0.5"),
        r"  WATCH_START C:\Users\Jane Doe\.figcite\staging",
        f"  {error}",
        f"  captured {CLIP}",
    ]
    assert rig.auto_finalize.calls == [((str(png), PENDING), {})]
    assert json.loads((fake / "seen.json").read_text(encoding="utf-8")) == {
        "argv": rig.argv("0.5")[1:],
        "stdin": f"HANDBACK {md5_of(png)} - {win(dest)}\n",
    }


# ------------------------------------------------------------- reading


def test_other_lines_are_relayed_indented_and_a_blank_one_is_not_taken_for_the_end(rig):
    """The relay of a line `watch` has no rule for survived losing its text and
    its flush (#248-252), and skipping a blank line survived `continue` ->
    `break` (#60), which drops everything after the first blank line. A line of
    only whitespace is blank once stripped."""
    s = rig.run(
        [
            "WATCH_SKIPPED_PREEXISTING_CLIPBOARD_IMAGE",
            "",
            f"WATCH_START {WIN_STAGING}",
            "   ",
            "WATCH_END",
        ]
    )

    assert s.rc == 0
    assert s.printed == [
        rig.banner("8.0"),
        "  WATCH_SKIPPED_PREEXISTING_CLIPBOARD_IMAGE",
        r"  WATCH_START C:\Users\Jane Doe\.figcite\staging",
        "  WATCH_END",
    ]
    assert s.to_watcher == ["close", "wait"]


def test_a_watcher_that_cannot_subscribe_fails_the_run_and_logs_its_reason_whole(rig):
    """WATCH_FAILED survived a mangled sentinel, `failed = False`, `failed =
    None`, a return of 2 or of 0, and the loss of its print (#62-71, #261,
    #263): no test read the exit status after it.

    The reason is an exception message, and on .NET Framework an
    ArgumentException puts its parameter name on a line of its own, so the
    reason can arrive as two lines. Reading on after WATCH_FAILED is what gets
    the second into the log (#71 is `continue` -> `break`). A run without
    WATCH_FAILED exits 0.
    """
    reason = "ArgumentException: Value does not fall within the expected range."
    failed = rig.run(
        [
            f"WATCH_FAILED could not subscribe to clipboard changes :: {reason}",
            "Parameter name: hWndNewOwner",
        ]
    )
    clean = rig.run([f"WATCH_START {WIN_STAGING}", "WATCH_END"])

    assert failed.rc == 1
    assert failed.printed == [
        rig.banner("8.0"),
        f"  WATCH_FAILED could not subscribe to clipboard changes :: {reason}",
        "  Parameter name: hWndNewOwner",
    ]
    assert clean.rc == 0
    assert clean.printed == [
        rig.banner("8.0"),
        r"  WATCH_START C:\Users\Jane Doe\.figcite\staging",
        "  WATCH_END",
    ]


def test_a_second_watcher_is_named_by_its_whole_staging_directory(rig):
    r"""The directory in WATCH_ALREADY_RUNNING survived being cut at the wrong
    space (#82, #83, #85), and the line its flush (#76, #78, #88): the only
    test used C:\st, which has no space to cut at. The first watcher on the
    directory starts and runs; only a second one is turned away."""
    first = rig.run([f"WATCH_START {WIN_STAGING}", "WATCH_END"])
    second = rig.run([f"WATCH_ALREADY_RUNNING {WIN_STAGING}"])

    assert first.rc == 0
    assert first.printed == [
        rig.banner("8.0"),
        r"  WATCH_START C:\Users\Jane Doe\.figcite\staging",
        "  WATCH_END",
    ]
    assert second.rc == 0
    assert second.printed == [
        rig.banner("8.0"),
        "  another watcher already owns this staging directory; not starting a second one "
        r"(C:\Users\Jane Doe\.figcite\staging)",
    ]
    assert second.to_watcher == ["close", "wait"]


# ------------------------------------------------------------- captures


def test_a_malformed_capture_announcement_is_quoted_and_skipped(rig):
    """The guard survived `or` -> `and` (#198), the quote's length (#210) and
    the flush of its message (#207, #209, #211).

    PowerShell's error text shares this stream and was measured splicing itself
    into a CAPTURED line, so the quote is the line as received, cut at 120
    characters. An announced .png that is not on disk -- a second watcher on
    the directory took it -- is skipped too, not read and reported as a failed
    inference. The last line is a sound capture, and it is filed.
    """
    ok = rig.stage(CLIP)
    spliced = (
        f"CAPTURED {WIN_STAGING}\\{CLIP}Set-Content : Stream was not readable. At line:1 char:1"
    )
    gone = f"CAPTURED {WIN_STAGING}\\{CLIP2}"
    rig.enrich.answers = [PENDING]
    rig.auto_finalize.answers = [None]  # not filed, so nothing to hand back

    s = rig.run([spliced, gone, f"CAPTURED {WIN_STAGING}\\{CLIP}"])

    assert len(spliced) > 121  # long enough that a cut at 121 would differ
    assert s.printed == [
        rig.banner("8.0"),
        IGNORED + repr(spliced[:120]),
        IGNORED + repr(gone),
        f"  captured {CLIP}",
    ]
    assert rig.enrich.calls == [((str(ok),), {})]
    assert rig.auto_finalize.calls == [((str(ok), PENDING), {})]
    assert s.to_watcher == ["close", "wait"]


def test_a_failed_inference_is_reported_and_the_next_capture_is_still_filed(rig):
    """The "(inference failed: ...)" line survived losing its text and its
    flush (#243-247): no test made inference fail. A failure is reported and
    does not end the watch: the next capture is filed and handed back."""
    first = rig.stage(CLIP)
    second = rig.stage(CLIP2, colour=(10, 200, 10))
    dest = rig.library / FILED
    rig.enrich.answers = [RuntimeError("Zotero lookup errored: 503 Server Error"), PENDING]
    rig.auto_finalize.answers = [dest]

    s = rig.run([f"CAPTURED {WIN_STAGING}\\{CLIP}", f"CAPTURED {WIN_STAGING}\\{CLIP2}"])

    assert s.printed == [
        rig.banner("8.0"),
        f"  captured {CLIP}",
        "    (inference failed: RuntimeError: Zotero lookup errored: 503 Server Error)",
        f"  captured {CLIP2}",
    ]
    assert rig.enrich.calls == [((str(first),), {}), ((str(second),), {})]
    assert rig.auto_finalize.calls == [((str(second), PENDING), {})]
    assert s.to_watcher == [
        f"write HANDBACK {md5_of(second)} - {win(dest)}\n",
        "flush",
        "close",
        "wait",
    ]


def test_a_capture_is_fingerprinted_where_md5_is_refused_for_security_use(rig, monkeypatch):
    """`usedforsecurity=False` survived being dropped (#223) or set to True
    (#225). The digest is the same either way, except where OpenSSL runs in
    FIPS mode: there `hashlib.md5()` raises unless `usedforsecurity` is false,
    and every capture would fail inference and never be filed. The stand-in
    below refuses as such a hashlib does."""
    png = rig.stage(CLIP)
    expected = md5_of(png)
    real_md5 = hashlib.md5

    def fips_md5(*args, usedforsecurity=True, **kwargs):
        if usedforsecurity:
            raise ValueError("[digital envelope routines] unsupported")
        return real_md5(*args, usedforsecurity=False, **kwargs)

    monkeypatch.setattr(hashlib, "md5", fips_md5)
    with pytest.raises(ValueError):  # the stand-in does refuse a security use
        hashlib.md5(b"")
    dest = rig.library / FILED
    rig.enrich.answers = [PENDING]
    rig.auto_finalize.answers = [dest]

    s = rig.run([f"CAPTURED {WIN_STAGING}\\{CLIP}"])

    assert s.printed == [rig.banner("8.0"), f"  captured {CLIP}"]
    assert s.to_watcher == [
        f"write HANDBACK {expected} - {win(dest)}\n",
        "flush",
        "close",
        "wait",
    ]


# ------------------------------------------------------------- handing back


def test_handback_outcomes_name_the_file_and_give_the_reason_whole(rig):
    """HANDBACK_OK survived its path being cut at the wrong space (#97, #98,
    #100), its caption being looked up under the wrong key or never recorded
    (#108, #238, #242) and the loss of its prints' text or flush (#103-113).
    HANDBACK_SKIPPED and HANDBACK_FAILED survived their reason being cut at the
    wrong " :: " (#128, #129, #131) and the loss of their flush (#146, #148,
    #149).

    The path before the first " :: " cannot hold one: a Windows path has no
    colon after its drive. The reason after it is an exception message, free
    text that can. The caption comes from the real manifest, where the filed
    figure has a confirmed record.
    """
    png = rig.stage(CLIP)
    dest = rig.filed(FILED, staged_as=CLIP)
    rig.enrich.answers = [PENDING]
    rig.auto_finalize.answers = [dest]
    reason = 'Exception calling "Publish" with "2" argument(s): "OpenClipboard :: access is denied"'

    s = rig.run(
        [
            f"CAPTURED {WIN_STAGING}\\{CLIP}",
            f"HANDBACK_OK {win(dest)}",
            f"HANDBACK_SKIPPED {win(dest)} :: a different image was copied since the capture",
            f"HANDBACK_FAILED {win(dest)} :: {reason}",
        ]
    )

    assert s.printed == [
        rig.banner("8.0"),
        f"  captured {CLIP}",
        f"    clipboard now carries the tagged file: {FILED}",
        f"      pasting into PowerPoint adds: {CAPTION}",
        "    clipboard left alone: a different image was copied since the capture",
        f"    clipboard NOT updated: {reason}",
    ]
    assert s.to_watcher == [
        f"write HANDBACK {md5_of(png)} {b64(CAPTION)} {win(dest)}\n",
        "flush",
        "close",
        "wait",
    ]


def test_copying_a_filed_figure_again_hands_its_file_back_only_when_handback_is_on(rig):
    """RECOPIED survived `handback and` -> `handback or` (#155), the loss of its
    print's text or flush (#169-173), the caption going unrecorded for the
    HANDBACK_OK that follows (#177, #181), and `continue` -> `break` (#183).
    The filed copy is found by the real `_filed_copy_of`, from the sidecar that
    filing wrote."""
    md5 = "3142010B5699303E1DF75FDF4E27CCCB"  # as the watcher sends it: upper case
    filed = rig.filed(FILED, staged_as=f"clip-20261209-101112-{md5[:8]}.png")

    on = rig.run([f"RECOPIED {md5} 40 30", f"HANDBACK_OK {win(filed)}"])
    off = rig.run([f"RECOPIED {md5} 40 30", "WATCH_END"], handback=False)

    assert on.printed == [
        rig.banner("8.0"),
        f"  copied again: {FILED}",
        f"    clipboard now carries the tagged file: {FILED}",
        f"      pasting into PowerPoint adds: {CAPTION}",
    ]
    assert on.to_watcher == [
        f"write HANDBACK {md5} {b64(CAPTION)} {win(filed)}\n",
        "flush",
        "close",
        "wait",
    ]
    assert off.printed == [rig.banner("8.0"), "  WATCH_END"]
    assert off.to_watcher == ["close", "wait"]


# ------------------------------------------------------------- stopping


def test_ctrl_c_says_the_watcher_is_stopping_and_asks_it_to_exit(rig):
    """The "stopping watcher" line survived losing its text or its flush
    (#253-259): no test pressed Ctrl-C. The watcher is then asked to exit, by
    closing its stdin, before it is waited for; and Ctrl-C is not a failure."""

    def until_ctrl_c():
        yield f"WATCH_START {WIN_STAGING}\n"
        raise KeyboardInterrupt

    s = rig.run(until_ctrl_c())

    assert s.rc == 0
    assert s.printed == [
        rig.banner("8.0"),
        r"  WATCH_START C:\Users\Jane Doe\.figcite\staging",
        "stopping watcher",
    ]
    assert s.to_watcher == ["close", "wait"]


# ------------------------------------------------------------- the protocol's edges


def test_a_line_without_its_payload_is_relayed_and_the_run_reads_on(rig):
    """A bare WATCH_ALREADY_RUNNING (the watcher was handed an empty staging
    directory) survived its payload being read as `[+1]` (#86), an IndexError
    that ends `figcite watch`, and `continue` -> `break` (#89), which stops
    reading the watcher's output there. A HANDBACK_FAILED with no " :: " reason
    survived the same `[+1]` (#132). Each is relayed whole and the run reads
    the line after it; the run's last line is an ordinary one, as the positive
    control that reading went on."""
    s = rig.run(
        [
            "WATCH_ALREADY_RUNNING",
            r"HANDBACK_FAILED \\wsl.localhost\Ubuntu\lib\fig.png",
            "WATCH_END",
        ]
    )

    assert s.rc == 0
    assert s.printed == [
        rig.banner("8.0"),
        "  another watcher already owns this staging directory; not starting a second one "
        "(WATCH_ALREADY_RUNNING)",
        r"    clipboard NOT updated: \\wsl.localhost\Ubuntu\lib\fig.png",
        "  WATCH_END",
    ]
    assert s.to_watcher == ["close", "wait"]


def test_a_payload_is_everything_after_the_first_space_verbatim(rig):
    """Splitting on any run of whitespace instead of the one space the watcher
    writes survived at WATCH_ALREADY_RUNNING (#79), HANDBACK_OK (#94) and
    CAPTURED (#188): every test sent one space. The watcher writes exactly one
    space, then the path; a second space is part of what it announced, so it is
    echoed as is, it is not the path a caption was recorded under, and a
    capture announced that way is not repaired into the staged file's path but
    ignored like any other announcement that names no file on disk."""
    png = rig.stage(CLIP)
    rig.stage(CLIP2)
    dest = rig.filed(FILED, staged_as=CLIP)
    rig.enrich.answers = [PENDING]
    rig.auto_finalize.answers = [dest]
    spaced = f"CAPTURED  {WIN_STAGING}\\{CLIP2}"

    s = rig.run(
        [
            r"WATCH_ALREADY_RUNNING  D:\queue",
            f"CAPTURED {WIN_STAGING}\\{CLIP}",
            f"HANDBACK_OK {win(dest)}",
            f"HANDBACK_OK  {win(dest)}",
            spaced,
        ]
    )

    assert s.printed == [
        rig.banner("8.0"),
        "  another watcher already owns this staging directory; not starting a second one "
        r"( D:\queue)",
        f"  captured {CLIP}",
        f"    clipboard now carries the tagged file: {FILED}",
        f"      pasting into PowerPoint adds: {CAPTION}",
        f"    clipboard now carries the tagged file: {FILED}",
        IGNORED + repr(spaced),
    ]
    assert rig.enrich.calls == [((str(png),), {})]
    assert s.to_watcher == [
        f"write HANDBACK {md5_of(png)} {b64(CAPTION)} {win(dest)}\n",
        "flush",
        "close",
        "wait",
    ]
