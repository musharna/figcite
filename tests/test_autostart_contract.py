"""`figcite.autostart`, function by function, with every answer compared whole.

Issue #19's nightly run left mutants alive in most of this module. The
existing tests (test_autostart.py, test_autostart_logic.py and
test_autostart_status_contract.py) pin its branching -- which way a probe
that failed is read, whether a second supervisor is started -- but read the
PowerShell it sends, the messages it raises and the dicts it returns by a key
or a substring, so a script, a message or a key could change unseen.

Each section here takes one function and compares what it hands PowerShell
and what it returns, exactly.

Real here: the filesystem (launcher, log, Startup folder, all under the
test's own tmp_path), the environment, and in `_ps`'s section a real child
process started by the real `subprocess.run`, standing where powershell.exe
stands. Stood in: PowerShell itself, which the unit suite must not launch
(conftest blocks it) and which does not exist off Windows.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from figcite import autostart, store


def _cp(stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess(
        args=["ps"], returncode=returncode, stdout=stdout, stderr=stderr
    )


def _ps_answers(monkeypatch, *answers):
    """Stand in for `_ps`: each call gets the next answer, in order, and the
    script and timeout it was handed are kept. Running out of answers fails
    the test: an unexpected extra call to PowerShell is a finding."""
    seen = []
    queue = list(answers)

    def fake(script, timeout=120):
        seen.append((script, timeout))
        assert queue, f"an unexpected PowerShell call: {script!r}"
        return queue.pop(0)

    monkeypatch.setattr(autostart, "_ps", fake)
    return seen


def _probe(match: str) -> str:
    """The script `_enumerate` sends for a match, written out here rather than
    rebuilt from the module, so a change to its tail fails by name."""
    return (
        match
        + " |\n"
        + '  ForEach-Object { Write-Output ("PROC " + $_.ProcessId + " " + $_.CreationDate) }\n'
        + 'Write-Output "PROBE_OK"\n'
    )


STARTUP = "C:\\Users\\REX\\Startup"
VBS_WIN = "C:\\Users\\REX\\Startup\\figcite-watch.vbs"
# What `install` and `start` ask PowerShell to run: the launcher, hidden.
START_SCRIPT = (
    "Start-Process wscript.exe -ArgumentList "
    "'\"C:\\Users\\REX\\Startup\\figcite-watch.vbs\"' -WindowStyle Hidden; Write-Output STARTED"
)
ASK_STARTUP = ("[Environment]::GetFolderPath('Startup')", 120)


# ------------------------------------------------------------------ _log_path


def test_the_log_is_watch_log_in_the_data_dir(tmp_path):
    """conftest points `store.DATA_DIR` at this test's own home, so the path
    is checked against a literal built from tmp_path as well as the module
    constant: a name changed in `_log_path` fails both."""
    got = autostart._log_path()

    assert got == store.DATA_DIR / "watch.log"
    assert got == tmp_path / "figcite-home" / "watch.log"


# ------------------------------------------------------------------- _distro


def test_the_distro_is_the_one_wsl_names(monkeypatch):
    monkeypatch.setenv("WSL_DISTRO_NAME", "Debian-12")

    assert autostart._distro() == "Debian-12"


def test_with_no_distro_named_it_is_ubuntu(monkeypatch):
    """WSL sets WSL_DISTRO_NAME in every shell it starts; its absence (a
    shell started some other way) falls back to WSL's default distro."""
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)

    assert autostart._distro() == "Ubuntu"


# ----------------------------------------------------------------- _launcher


def test_the_launcher_is_the_installed_entry_point_or_a_named_error(monkeypatch, tmp_path):
    """The VBScript runs this path from Windows, so it must be one that
    exists; a missing one is an error naming where it was looked for.

    Both halves in one test: "always raise" and "never check" each fail one.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    expected = home / ".local" / "bin" / "figcite"

    with pytest.raises(RuntimeError) as err:
        autostart._launcher()
    assert str(err.value) == (
        f"figcite launcher not found at {expected}; autostart needs a stable entry point"
    )

    expected.parent.mkdir(parents=True)
    expected.write_text("#!/bin/sh\n")

    assert autostart._launcher() == str(expected)


# ----------------------------------------------------------------------- _ps


def _stub_shell(tmp_path: Path) -> Path:
    """An executable standing where powershell.exe stands: it prints its own
    argv as JSON on stdout, writes to stderr, and exits 3, so what `_ps`
    passed and what it captured can both be read back.

    Its name and folder must not say "powershell": conftest refuses to run
    anything that does, which is the guard this stand-in exists to respect.
    """
    stub = tmp_path / "stub-shell"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "print(json.dumps(sys.argv[1:]))\n"
        "sys.stderr.write('stub stderr\\n')\n"
        "sys.exit(3)\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    assert "powershell" not in str(stub).lower()
    return stub


def test_ps_runs_the_shell_with_its_flags_and_returns_text(monkeypatch, tmp_path):
    """A real child process, through the real `subprocess.run`: the argv it
    received, the text `_ps` captured from both streams and the exit status,
    compared whole, and the timeout `_ps` asked for, default and given.

    `text=True` and `capture_output=True` are what every caller relies on:
    they test `"PROBE_OK" in r.stdout`, which on bytes raises TypeError and
    on None (nothing captured) raises too.
    """
    stub = _stub_shell(tmp_path)
    monkeypatch.setattr(autostart, "PS_EXE", str(stub))
    timeouts = []
    real_run = subprocess.run

    def spy(*args, **kwargs):
        timeouts.append(kwargs.get("timeout"))
        return real_run(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)

    r = autostart._ps("Write-Output 'a b'")

    sent = ["-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", "Write-Output 'a b'"]
    assert r.args == [str(stub), *sent]
    assert json.loads(r.stdout) == sent
    assert r.stdout == json.dumps(json.loads(r.stdout)) + "\n"
    assert r.stderr == "stub stderr\n"
    assert r.returncode == 3

    autostart._ps("Get-Date", timeout=7)

    assert timeouts == [120, 7]


# ---------------------------------------------------------- _startup_dir_win


def test_the_startup_folder_is_asked_of_windows_by_name(monkeypatch):
    """The exact question, and the folder it answers with, trimmed. A refusal
    is an error that carries PowerShell's own stderr, trimmed, in the same
    test as the answer that succeeds."""
    seen = _ps_answers(
        monkeypatch,
        _cp(stdout="  C:\\Users\\Jane Doe\\Startup\r\n"),
        _cp(stdout="", stderr="  Access is denied.\r\n", returncode=1),
    )

    assert autostart._startup_dir_win() == "C:\\Users\\Jane Doe\\Startup"
    with pytest.raises(RuntimeError) as err:
        autostart._startup_dir_win()

    assert str(err.value) == "could not locate the Startup folder: Access is denied."
    assert seen == [("[Environment]::GetFolderPath('Startup')", 120)] * 2


# ---------------------------------------------------------- _win_figcite_dir


def test_the_windows_figcite_dir_sits_in_the_profile_or_is_a_named_error(monkeypatch):
    """A profile ending in X: stripping the trailing backslash must strip
    only backslashes, not a letter of the user's name. The unreadable profile
    is an error with its exact message, beside the readable one."""
    monkeypatch.setattr(autostart, "_win_userprofile", lambda: "C:\\Users\\REX\\")
    assert autostart._win_figcite_dir() == "C:\\Users\\REX\\.figcite"

    monkeypatch.setattr(autostart, "_win_userprofile", lambda: "")
    with pytest.raises(RuntimeError) as err:
        autostart._win_figcite_dir()
    assert str(err.value) == "could not read %USERPROFILE% via powershell.exe"


# ---------------------------------------------------------------- vbs_source


def _vbs_machine(monkeypatch):
    """vbs_source's three lookups, answered as a WSL machine would, with the
    path the log was converted from kept."""
    converted = []

    def to_win(p):
        converted.append(p)
        return "\\\\wsl.localhost\\Debian\\home\\jane\\.local\\share\\figcite\\watch.log"

    monkeypatch.setattr(autostart, "_launcher", lambda: "/home/jane/.local/bin/figcite")
    monkeypatch.setenv("WSL_DISTRO_NAME", "Debian")
    monkeypatch.setattr(autostart, "wsl_to_win", to_win)
    return converted


def _expected_vbs(log: Path, hours: str) -> str:
    return (
        "' figcite clipboard watcher -- generated by `figcite autostart install`\n"
        "' Runs the WSL-side watcher with no visible console window, and restarts it\n"
        f"' whenever it exits (it has its own {hours}h deadline, and WSL can be shut down).\n"
        "' log: \\\\wsl.localhost\\Debian\\home\\jane\\.local\\share\\figcite\\watch.log\n"
        "' remove with: figcite autostart uninstall\n"
        'Set sh = CreateObject("WScript.Shell")\n'
        "Do\n"
        "  started = Timer\n"
        '  sh.Run """C:\\Windows\\System32\\wsl.exe"" -d Debian -e /bin/bash -lc '
        f'""echo === figcite watch session $(date -Is) === >> {log}; '
        f'exec /home/jane/.local/bin/figcite watch --hours {hours} >> {log} 2>&1""", 0, True\n'
        "  elapsed = Timer - started\n"
        "  If elapsed < 30 And elapsed >= 0 Then\n"
        "    ' Died immediately -- probably misconfigured. Retry slowly rather than spin.\n"
        "    WScript.Sleep 60000\n"
        "  Else\n"
        "    WScript.Sleep 15000\n"
        "  End If\n"
        "Loop\n"
    )


def test_the_launcher_source_is_compared_whole(monkeypatch):
    """Every line of the VBScript, for a given deadline and for the default
    one, and the log path the Windows form of the comment was made from."""
    converted = _vbs_machine(monkeypatch)
    log = autostart._log_path()

    assert autostart.vbs_source(2.5) == _expected_vbs(log, "2.5")
    assert autostart.vbs_source() == _expected_vbs(log, "24")
    assert converted == [log, log]


# ------------------------------------------------------------ installed_path


def test_the_installed_launcher_is_found_in_startup_only_when_it_is_there(monkeypatch, tmp_path):
    """The Windows path asked about, exactly; the WSL path it maps to, when
    the file exists; None when it does not, and None when the Startup folder
    itself cannot be found (a status probe must not raise for that)."""
    vbs = tmp_path / "Startup" / autostart.VBS_NAME
    asked = []

    def to_wsl(p):
        asked.append(p)
        return str(vbs)

    monkeypatch.setattr(autostart, "win_to_wsl", to_wsl)
    monkeypatch.setattr(autostart, "_startup_dir_win", lambda: "C:\\Users\\REX\\Startup")

    assert autostart.installed_path() is None
    vbs.parent.mkdir()
    vbs.write_text("' launcher\n", encoding="ascii")
    assert autostart.installed_path() == vbs
    assert asked == ["C:\\Users\\REX\\Startup\\figcite-watch.vbs"] * 2

    def no_startup():
        raise RuntimeError("could not locate the Startup folder: Access is denied.")

    monkeypatch.setattr(autostart, "_startup_dir_win", no_startup)
    assert autostart.installed_path() is None
    assert len(asked) == 2


# ------------------------------------------------------------------- install


def _install_machine(monkeypatch, tmp_path):
    """A machine with no Startup folder on the WSL side yet and a data dir two
    levels below anything that exists, so every `mkdir` must make parents.
    Returns the launcher's WSL path, the log, and the Windows paths that were
    turned into WSL ones."""
    _vbs_machine(monkeypatch)
    home = tmp_path / "two" / "levels" / "home"
    monkeypatch.setattr(store, "DATA_DIR", home)
    vbs = tmp_path / "mnt" / "c" / "Users" / "REX" / "Startup" / autostart.VBS_NAME
    asked = []

    def to_wsl(p):
        asked.append(p)
        return str(vbs)

    monkeypatch.setattr(autostart, "win_to_wsl", to_wsl)
    assert not (tmp_path / "two").exists() and not (tmp_path / "mnt").exists()
    return vbs, home / "watch.log", asked


def test_install_writes_the_launcher_and_the_log_then_starts_it(monkeypatch, tmp_path):
    """The first install on a machine: every PowerShell call in order, the
    launcher's bytes, an empty log, and the whole result. Then the same
    install again with the supervisor it started running: the launcher is
    rewritten, the log is kept, and nothing is started twice."""
    vbs, log, asked = _install_machine(monkeypatch, tmp_path)
    sup = _probe(autostart._MATCH_SUPERVISOR)
    wat = _probe(autostart._MATCH_WATCHERS)
    seen = _ps_answers(
        monkeypatch,
        _cp(stdout=STARTUP + "\r\n"),
        _cp(stdout="PROBE_OK\r\n"),
        _cp(stdout="PROBE_OK\r\n"),
        _cp(stdout="STARTED\r\n"),
        _cp(stdout=STARTUP + "\r\n"),
        _cp(stdout="PROC 4240 12/10/2026 09:14:58\r\nPROBE_OK\r\n"),
    )

    got = autostart.install(hours=1.5, start_now=True)

    assert got == {"ok": True, "vbs": VBS_WIN, "log": str(log), "hours": 1.5, "started": True}
    assert vbs.read_bytes() == _expected_vbs(log, "1.5").encode("ascii")
    assert log.read_bytes() == b""
    assert asked == [VBS_WIN]
    assert seen == [ASK_STARTUP, (sup, 120), (wat, 120), (START_SCRIPT, 120)]

    log.write_text("=== figcite watch session 2026-12-10T09:14:58+00:00 ===\n", encoding="utf-8")
    again = autostart.install(hours=1.5, start_now=True)

    assert again == {**got, "started": False}
    assert vbs.read_bytes() == _expected_vbs(log, "1.5").encode("ascii")
    assert log.read_text(encoding="utf-8").startswith("=== figcite watch session")
    assert seen[4:] == [ASK_STARTUP, (sup, 120)]


def test_install_defaults_to_a_24h_deadline_and_starting_now(monkeypatch, tmp_path):
    """`install()` as the CLI's defaults reach it: a 24h deadline in the
    launcher and the result, and a supervisor started. A Start-Process that
    does not confirm is reported as not started, in the same test as the one
    that does."""
    vbs, log, _ = _install_machine(monkeypatch, tmp_path)
    sup = _probe(autostart._MATCH_SUPERVISOR)
    wat = _probe(autostart._MATCH_WATCHERS)
    seen = _ps_answers(
        monkeypatch,
        _cp(stdout=STARTUP),
        _cp(stdout="PROBE_OK"),
        _cp(stdout="PROBE_OK"),
        _cp(stdout="STARTED"),
        _cp(stdout=STARTUP),
        _cp(stdout="PROBE_OK"),
        _cp(stdout="PROBE_OK"),
        _cp(stdout="", stderr="The system cannot find the file specified.", returncode=1),
    )

    got = autostart.install()

    assert got == {"ok": True, "vbs": VBS_WIN, "log": str(log), "hours": 24.0, "started": True}
    assert vbs.read_bytes() == _expected_vbs(log, "24").encode("ascii")

    assert autostart.install()["started"] is False
    assert seen == [ASK_STARTUP, (sup, 120), (wat, 120), (START_SCRIPT, 120)] * 2


def test_install_with_no_start_leaves_powershell_one_question(monkeypatch, tmp_path):
    """`--no-start`: the launcher is written and nothing is probed or
    started; the only PowerShell call is the Startup lookup."""
    vbs, log, _ = _install_machine(monkeypatch, tmp_path)
    seen = _ps_answers(monkeypatch, _cp(stdout=STARTUP))

    got = autostart.install(hours=3, start_now=False)

    assert got == {"ok": True, "vbs": VBS_WIN, "log": str(log), "hours": 3, "started": False}
    assert vbs.read_bytes() == _expected_vbs(log, "3").encode("ascii")
    assert seen == [ASK_STARTUP]


# ---------------------------------------------------------------------- stop


STOP_SCRIPT = (
    "\n"
    + autostart._MATCH_SUPERVISOR
    + " |\n"
    + "  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }\n"
    + "Start-Sleep -Milliseconds 500\n"
    + autostart._MATCH_WATCHERS
    + " |\n"
    + "  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }\n"
    + 'Write-Output "STOPPED"\n'
)


def test_stop_sends_the_supervisor_kill_then_the_watcher_kill_and_reads_the_sentinel(
    monkeypatch,
):
    """The whole script (the supervisor first, or its loop revives the
    watcher), and the whole result: confirmed, then a run that never reached
    its last line, with PowerShell's stderr trimmed."""
    seen = _ps_answers(
        monkeypatch,
        _cp(stdout="STOPPED\r\n", stderr="  \r\n"),
        _cp(stdout="", stderr="  Get-CimInstance : Access denied\r\n", returncode=1),
    )

    assert autostart.stop() == {"ok": True, "stderr": ""}
    assert autostart.stop() == {"ok": False, "stderr": "Get-CimInstance : Access denied"}
    assert seen == [(STOP_SCRIPT, 120)] * 2


# ----------------------------------------------------------------- uninstall


def test_uninstall_removes_the_launcher_stops_everything_and_reports_both(monkeypatch, tmp_path):
    """The whole result, with stop's answer handed through: an installed
    launcher removed and a confirmed stop, then nothing left to remove and a
    stop PowerShell refused."""
    vbs = tmp_path / autostart.VBS_NAME
    vbs.write_text("' launcher\n", encoding="ascii")
    monkeypatch.setattr(autostart, "installed_path", lambda: vbs if vbs.exists() else None)
    seen = _ps_answers(
        monkeypatch,
        _cp(stdout="STOPPED\n"),
        _cp(stdout="", stderr=" Access denied \n", returncode=1),
    )

    assert autostart.uninstall() == {"ok": True, "removed_launcher": True, "stderr": ""}
    assert not vbs.exists()
    assert autostart.uninstall() == {
        "ok": False,
        "removed_launcher": False,
        "stderr": "Access denied",
    }
    assert seen == [(STOP_SCRIPT, 120)] * 2


# ---------------------------------------------------------------- _enumerate


def test_enumerate_reads_each_process_line_and_names_what_it_could_not_count(monkeypatch):
    """The probe as sent; each PROC line split into the pid and the WHOLE
    creation date (PowerShell prints it with a space in it); a line with no
    date; other lines ignored. Then a probe that did not finish: the exact
    error, naming what was asked about, with stderr trimmed and cut at 300
    characters."""
    long_err = "  " + "x" * 299 + "YZ" + "\r\n"
    seen = _ps_answers(
        monkeypatch,
        _cp(
            stdout=(
                "PROC 4242 12/10/2026 09:15:02\r\n"
                "PROC 4243\r\n"
                "WARNING: PROC 1 is not a line of ours\r\n"
                "PROBE_OK\r\n"
            )
        ),
        _cp(stdout="PROC 4242 12/10/2026 09:15:02\r\n", stderr=long_err, returncode=1),
    )

    assert autostart._enumerate("MATCH", "test things") == [
        {"pid": "4242", "started": "12/10/2026 09:15:02"},
        {"pid": "4243", "started": ""},
    ]
    with pytest.raises(RuntimeError) as err:
        autostart._enumerate("MATCH", "test things")

    assert str(err.value) == (
        "could not enumerate test things; treat this as UNKNOWN, not as "
        "'nothing running'. stderr=" + "x" * 299 + "Y"
    )
    assert seen == [(_probe("MATCH"), 120)] * 2


# --------------------------------------------------------- watcher_processes


def test_the_watcher_probe_asks_for_watchers_and_names_them_when_it_fails(monkeypatch):
    seen = _ps_answers(
        monkeypatch,
        _cp(stdout="PROC 4242 12/10/2026 09:15:02\nPROBE_OK\n"),
        _cp(stdout="", stderr="denied", returncode=1),
    )

    assert autostart.watcher_processes() == [{"pid": "4242", "started": "12/10/2026 09:15:02"}]
    with pytest.raises(RuntimeError) as err:
        autostart.watcher_processes()

    assert str(err.value) == (
        "could not enumerate clipboard watcher processes; treat this as UNKNOWN, "
        "not as 'nothing running'. stderr=denied"
    )
    assert seen == [(_probe(autostart._MATCH_WATCHERS), 120)] * 2


# ------------------------------------------------------ supervisor_processes


def test_the_supervisor_probe_asks_for_supervisors_and_names_them_when_it_fails(monkeypatch):
    seen = _ps_answers(
        monkeypatch,
        _cp(stdout="PROC 4240 12/10/2026 09:14:58\nPROBE_OK\n"),
        _cp(stdout="", stderr="denied", returncode=1),
    )

    assert autostart.supervisor_processes() == [{"pid": "4240", "started": "12/10/2026 09:14:58"}]
    with pytest.raises(RuntimeError) as err:
        autostart.supervisor_processes()

    assert str(err.value) == (
        "could not enumerate supervisor processes; treat this as UNKNOWN, "
        "not as 'nothing running'. stderr=denied"
    )
    assert seen == [(_probe(autostart._MATCH_SUPERVISOR), 120)] * 2


# --------------------------------------------------------------------- start


def test_start_refuses_without_a_launcher_and_starts_the_installed_one(monkeypatch, tmp_path):
    """Not installed: the exact error, and PowerShell not asked anything.
    Installed with nothing running: both probes, the Startup lookup and the
    start script, in that order, and the whole result, confirmed and then
    unconfirmed with stderr trimmed."""
    installed = []
    monkeypatch.setattr(autostart, "installed_path", lambda: installed[0] if installed else None)
    seen = _ps_answers(
        monkeypatch,
        _cp(stdout="PROBE_OK\n"),
        _cp(stdout="PROBE_OK\n"),
        _cp(stdout=STARTUP + "\n"),
        _cp(stdout="STARTED\n", stderr=" \n"),
        _cp(stdout="PROBE_OK\n"),
        _cp(stdout="PROBE_OK\n"),
        _cp(stdout=STARTUP + "\n"),
        _cp(stdout="", stderr="  Start-Process : This command cannot be run.\n", returncode=1),
    )

    with pytest.raises(RuntimeError) as err:
        autostart.start()
    assert str(err.value) == "not installed; run `figcite autostart install` first"
    assert seen == []

    installed.append(tmp_path / autostart.VBS_NAME)
    assert autostart.start() == {"ok": True, "already_running": False, "stderr": ""}
    assert autostart.start() == {
        "ok": False,
        "already_running": False,
        "stderr": "Start-Process : This command cannot be run.",
    }
    one = [
        (_probe(autostart._MATCH_SUPERVISOR), 120),
        (_probe(autostart._MATCH_WATCHERS), 120),
        ASK_STARTUP,
        (START_SCRIPT, 120),
    ]
    assert seen == one * 2


def test_start_leaves_a_running_supervisor_or_watcher_alone(monkeypatch, tmp_path):
    """Either one running is "already running", and nothing is started: a
    supervisor answers before the watchers are asked, and a watcher alone
    (outliving its supervisor) answers after."""
    monkeypatch.setattr(autostart, "installed_path", lambda: tmp_path / autostart.VBS_NAME)
    seen = _ps_answers(
        monkeypatch,
        _cp(stdout="PROC 4240 12/10/2026 09:14:58\nPROBE_OK\n"),
        _cp(stdout="PROBE_OK\n"),
        _cp(stdout="PROC 4242 12/10/2026 09:15:02\nPROBE_OK\n"),
    )

    assert autostart.start() == {"ok": True, "already_running": True}
    assert autostart.start() == {"ok": True, "already_running": True}
    assert seen == [
        (_probe(autostart._MATCH_SUPERVISOR), 120),
        (_probe(autostart._MATCH_SUPERVISOR), 120),
        (_probe(autostart._MATCH_WATCHERS), 120),
    ]
