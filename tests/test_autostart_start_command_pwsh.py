"""The Start-Process line `autostart` builds, run by a real PowerShell.

`test_the_start_command_quotes_the_startup_path_for_powershell` checks the
line against PowerShell's quoting rule as a regex reads it. This drives the
real parser: `pwsh` runs the exact script `install` and `start` hand to
`_ps`, with `Start-Process` replaced by a function (functions resolve before
cmdlets) that prints the argument it was given instead of starting wscript.
An apostrophe in the user name used to end the literal early, so the line
failed to parse and STARTED never printed.

The Windows host runs Windows PowerShell 5.1, not pwsh 7; both read
single-quoted literals the same way, apostrophe and typographic quotes alike.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from figcite import autostart

PWSH = shutil.which("pwsh")

# Prints the argument Start-Process received, one line, instead of starting it.
_STUB = (
    "function Start-Process { param($FilePath, $ArgumentList, $WindowStyle) "
    "[Console]::Out.WriteLine('ARG=' + $ArgumentList) }; "
)


def _real_ps(script, timeout=120):
    return subprocess.run(
        [PWSH, "-NoProfile", "-NonInteractive", "-Command", _STUB + script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )


@pytest.mark.skipif(PWSH is None, reason="pwsh is not installed")
@pytest.mark.parametrize(
    "user",
    [
        "REX",  # positive control: nothing to quote
        "O'Brien",
        "O\u2019Brien",  # typographic apostrophe, also a PowerShell quote
        "\u2018Rex\u201b \u201aJr\u2019",
    ],
)
def test_powershell_receives_the_startup_path_whole(user, monkeypatch, tmp_path):
    monkeypatch.setattr(autostart, "_log_path", lambda: tmp_path / "watch.log")
    monkeypatch.setattr(autostart, "_launcher", lambda: "/home/jane/.local/bin/figcite")
    monkeypatch.setattr(autostart, "wsl_to_win", lambda p: str(p))
    vbs = tmp_path / "Startup" / autostart.VBS_NAME
    monkeypatch.setattr(autostart, "win_to_wsl", lambda p: str(vbs))
    monkeypatch.setattr(autostart, "supervisor_processes", lambda: [])
    monkeypatch.setattr(autostart, "watcher_processes", lambda: [])
    startup = rf"C:\Users\{user}\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup"
    monkeypatch.setattr(autostart, "_startup_dir_win", lambda: startup)
    runs: list[subprocess.CompletedProcess] = []

    def ps(script, timeout=120):
        runs.append(_real_ps(script, timeout))
        return runs[-1]

    monkeypatch.setattr(autostart, "_ps", ps)
    want = ["ARG=" + autostart.vbs_quote(startup + "\\" + autostart.VBS_NAME), "STARTED"]

    assert autostart.install(hours=2)["started"] is True, runs[-1].stderr
    assert (runs[-1].returncode, runs[-1].stdout.splitlines()) == (0, want)

    got = autostart.start()
    assert (got["ok"], got["already_running"]) == (True, False), got
    assert (runs[-1].returncode, runs[-1].stdout.splitlines()) == (0, want)
    assert len(runs) == 2
