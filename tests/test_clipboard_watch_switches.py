"""`clipboard.watch`'s two switches, and `_stop` on a pipe that is already gone.

`figcite watch --no-resolve` stages captures without inferring a source, and
`--no-auto-confirm` infers one without filing; neither was run by any test, so
nothing showed that a capture is still announced and that the steps after the
switched-off one never run. And `_stop` closing a stdin whose reader has exited
(`BrokenPipeError` while flushing a buffered handback) must still wait for the
watcher rather than leave it running.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from PIL import Image

from figcite import clipboard


class _In:
    def __init__(self, log, close_error=None):
        self.log, self.close_error = log, close_error

    def write(self, text):
        self.log.append(("write", text))

    def flush(self):
        pass

    def close(self):
        self.log.append("close")
        if self.close_error is not None:
            raise self.close_error


@pytest.fixture
def rig(tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir()
    png = staging / "clip-1-ABCDEF01.png"
    Image.new("RGB", (4, 3), (1, 2, 3)).save(png)
    exe = tmp_path / "powershell.exe"
    exe.write_bytes(b"")
    calls: list = []

    class _Proc:
        def __init__(self, *args, **kwargs):
            self.stdin = _In(calls)
            self.stdout = iter([f"CAPTURED W:\\{png.name}\n"])

        def wait(self, timeout=None):
            calls.append(("wait", timeout))
            return 0

    monkeypatch.setattr(clipboard, "PS_EXE", str(exe))
    monkeypatch.setattr(clipboard, "staging_dirs", lambda: ("W:", staging))
    monkeypatch.setattr(clipboard, "win_to_wsl", lambda p: str(staging / p.split("\\")[-1]))
    monkeypatch.setattr(clipboard, "wsl_to_win", lambda p: f"W:\\{Path(p).name}")
    monkeypatch.setattr(clipboard.subprocess, "Popen", _Proc)
    monkeypatch.setattr(
        clipboard, "enrich", lambda p: calls.append(("enrich", str(p))) or {"inference": {}}
    )
    monkeypatch.setattr(
        clipboard,
        "auto_finalize",
        lambda p, pending: calls.append(("auto_finalize", str(p))) or staging / "filed.png",
    )
    monkeypatch.setattr(clipboard, "_paste_caption", lambda dest: None)
    return png, calls


def test_no_resolve_announces_the_capture_and_infers_nothing(rig, capsys):
    png, calls = rig
    assert clipboard.watch(resolve=False) == 0
    assert f"  captured {png.name}" in capsys.readouterr().out.splitlines()
    assert calls == ["close", ("wait", 15)]


def test_no_auto_confirm_infers_but_neither_files_nor_hands_back(rig, capsys):
    png, calls = rig
    assert clipboard.watch(auto_confirm=False) == 0
    assert f"  captured {png.name}" in capsys.readouterr().out.splitlines()
    assert calls == [("enrich", str(png)), "close", ("wait", 15)]


def test_both_on_files_and_hands_back(rig):
    """Positive control: the same capture with both switches on is filed and
    handed back, so the two tests above see the switch and not a dead rig."""
    png, calls = rig
    assert clipboard.watch() == 0
    assert [c[0] if isinstance(c, tuple) else c for c in calls] == [
        "enrich",
        "auto_finalize",
        "write",
        "close",
        "wait",
    ]
    assert calls[2][1].startswith("HANDBACK ")
    assert calls[2][1].rstrip("\n").endswith(" - W:\\filed.png")


@pytest.mark.parametrize("error", [BrokenPipeError(32, "Broken pipe"), OSError(9, "Bad fd")])
def test_a_stdin_that_cannot_be_closed_still_waits_for_the_watcher(error):
    log: list = []

    class _Proc:
        stdin = _In(log, close_error=error)

        def wait(self, timeout=None):
            log.append(("wait", timeout))
            return 0

        def terminate(self):
            log.append("terminate")

    clipboard._stop(_Proc())
    assert log == ["close", ("wait", 15)]

    # Positive control: a watcher that will not exit is still terminated.
    log.clear()

    class _Stays(_Proc):
        def wait(self, timeout=None):
            log.append(("wait", timeout))
            if "terminate" in log:
                return -15
            raise subprocess.TimeoutExpired("powershell.exe", timeout)

    clipboard._stop(_Stays())
    assert log == ["close", ("wait", 15), "terminate", ("wait", 5)]
