"""The three `figcite autostart` commands, asserted whole through the real
`autostart` module.

Issue #19 (the nightly mutation run) counted 20 of `cmd_autostart_install`'s
mutants alive, 11 of `cmd_autostart_status`'s and 7 of
`cmd_autostart_uninstall`'s, and mutmut 3.8.1 run on `figcite.cli`, before
this file, left the same 38. tests/test_cli_command_output.py stood in for
`autostart.install`, `status` and `uninstall` with lambdas and looked for a
phrase or two, so no line was compared whole: the install's refusal (its
text, stream and exit code), every line it prints on success, the status
report's fixed lines and supervisor pid list, how old it says the log is, and
two of the three lines `uninstall` prints.

Here nothing of `autostart` is replaced but `_ps`, the one function that
starts PowerShell, which the unit suite must never do (conftest refuses it).
The stand-in answers each script the way Windows answers it -- the Startup
folder, the process probes' `PROC <pid> <started>` lines and `PROBE_OK`,
`STARTED`, `STOPPED` -- and records every script it is handed. So the
launcher really is written to (and removed from) a Startup folder, the log
and staging folder are real files, and the commands print what the real
module tells them.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from figcite import autostart, cli, store

LAUNCHER_BIN = "/home/someone/.local/bin/figcite"


class PowerShell:
    """`autostart._ps`, answering as Windows does, and recording each script."""

    def __init__(self, startup: Path) -> None:
        self.startup = startup
        self.scripts: list[str] = []
        self.watchers: list[tuple[str, str]] = []
        self.supervisors: list[tuple[str, str]] = []
        self.stopped = True
        self.stop_stderr = ""

    def __call__(self, script: str, timeout: int = 120) -> subprocess.CompletedProcess:
        self.scripts.append(script)
        if "GetFolderPath('Startup')" in script:
            return self._answer(f"{self.startup}\r\n")
        if "Stop-Process" in script:
            return self._answer("STOPPED\r\n" if self.stopped else "", self.stop_stderr)
        if "Start-Process" in script:
            self.supervisors.append(("5150", "12/10/2026 09:30:00"))
            return self._answer("STARTED\r\n")
        if "Win32_Process" in script:
            procs = self.supervisors if "Name='wscript.exe'" in script else self.watchers
            lines = "".join(f"PROC {pid} {started}\r\n" for pid, started in procs)
            return self._answer(lines + "PROBE_OK\r\n")
        raise AssertionError(f"a script Windows was not expected to be asked: {script!r}")

    @staticmethod
    def _answer(stdout: str, stderr: str = "") -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(["powershell.exe"], 0, stdout=stdout, stderr=stderr)

    def kinds(self) -> list[str]:
        """Each script asked, by what it asks."""
        out = []
        for s in self.scripts:
            if "GetFolderPath" in s:
                out.append("startup")
            elif "Stop-Process" in s:
                out.append("stop")
            elif "Start-Process" in s:
                out.append("start")
            elif "Name='wscript.exe'" in s:
                out.append("supervisors?")
            else:
                out.append("watchers?")
        return out


@pytest.fixture
def windows(tmp_path, monkeypatch):
    ps = PowerShell(tmp_path / "Startup")
    monkeypatch.setattr(autostart, "_ps", ps)
    monkeypatch.setattr(autostart, "_launcher", lambda: LAUNCHER_BIN)
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(tmp_path / "staging"))
    # Premise: no `wslpath` here, so a Windows path is used as it is given and
    # the launcher lands in this test's own folder, under the name it has on
    # Windows (`Startup\figcite-watch.vbs`, the backslash part of the name).
    assert autostart.win_to_wsl(r"C:\x") == r"C:\x"
    return ps


def _launcher(ps: PowerShell) -> Path:
    return Path(f"{ps.startup}\\{autostart.VBS_NAME}")


def _run(capsys, *argv):
    rc = cli.main(["autostart", *argv])
    got = capsys.readouterr()
    return rc, got.out, got.err


def _installed(ps: PowerShell, started_line: str, hours: str = "24") -> str:
    return (
        "installed — the clipboard watcher will start at every logon\n"
        f"  launcher : {ps.startup}\\{autostart.VBS_NAME}\n"
        f"  log      : {store.DATA_DIR / 'watch.log'}\n"
        f"  restarts automatically if it exits (own deadline {hours}h, retry 15s)\n"
        f"{started_line}"
        "remove with: figcite autostart uninstall\n"
    )


# ---------------------------------------------------------------- install


def test_install_writes_the_launcher_and_starts_it(windows, capsys):
    assert _run(capsys, "install") == (
        0,
        _installed(windows, "  started now; verify with `figcite autostart status`\n"),
        "",
    )
    assert windows.kinds() == ["startup", "supervisors?", "start"]
    assert _launcher(windows).read_text(encoding="ascii") == autostart.vbs_source(24.0)
    assert (store.DATA_DIR / "watch.log").exists()


def test_install_leaves_a_running_supervisor_alone(windows, capsys):
    windows.supervisors = [("4240", "12/10/2026 09:14:58")]

    assert _run(capsys, "install", "--hours", "2.5") == (
        0,
        _installed(windows, "  already running; left it alone\n", hours="2.5"),
        "",
    )
    assert windows.kinds() == ["startup", "supervisors?"]
    assert "--hours 2.5 " in _launcher(windows).read_text(encoding="ascii")


def test_install_no_start_says_nothing_about_starting(windows, capsys):
    assert _run(capsys, "install", "--no-start") == (0, _installed(windows, ""), "")
    assert windows.kinds() == ["startup"]


def test_install_that_cannot_write_the_launcher_says_so_and_fails(windows, capsys, monkeypatch):
    """`install` reports `ok` as whether the launcher exists once written,
    which only a file system that drops the write makes false; that one
    answer is stood in, through the real signature."""
    asked = []

    def install(hours=autostart.DEFAULT_HOURS, start_now=True):
        asked.append((hours, start_now))
        return {"ok": False, "vbs": "v", "log": "l", "hours": hours, "started": False}

    monkeypatch.setattr(autostart, "install", install)

    assert _run(capsys, "install") == (1, "", "error: could not write the startup launcher\n")
    assert asked == [(24.0, True)]

    # Positive control: the real install, on the same machine, succeeds.
    monkeypatch.undo()
    monkeypatch.setattr(autostart, "_ps", windows)
    monkeypatch.setattr(autostart, "_launcher", lambda: LAUNCHER_BIN)
    rc, out, err = _run(capsys, "install", "--no-start")
    assert (rc, err) == (0, ""), err
    assert out == _installed(windows, "")
