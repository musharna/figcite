"""`figcite.autostart`, read for what it does on the inputs a real machine hands it.

Each test here was written against the module before its fix and seen to
fail for the reason its docstring gives; each also holds the legitimate path
beside the refused one.

Real here: the filesystem (all under the test's own tmp_path), the
environment, `wslpath`'s absence (this suite runs off WSL, so the real
`win_to_wsl` falls back exactly as it does on WSL when `wslpath` fails), and
`/bin/bash`, which runs the very command the generated launcher hands
wsl.exe. Stood in: PowerShell, which the unit suite must not launch.
"""

from __future__ import annotations

import json
import math
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from figcite import autostart, store


def _cp(stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess(["ps"], returncode, stdout=stdout, stderr=stderr)


def _fast(n: int):
    return settings(
        max_examples=n,
        derandomize=True,
        database=None,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
    )


def _stub_launcher(home: Path) -> Path:
    """`~/.local/bin/figcite` as `_launcher()` finds it: a real executable
    that prints the arguments it was given, as JSON, on stdout."""
    stub = home / ".local" / "bin" / "figcite"
    stub.parent.mkdir(parents=True)
    stub.write_text(
        f"#!{sys.executable}\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return stub


def _bash_command(vbs: str) -> str:
    """The `-lc` argument the launcher's `sh.Run` hands wsl.exe.

    Undoes the VBScript literal (a doubled quote is one quote), then takes the
    text between `-lc "` and the command line's closing quote. A quote INSIDE
    that text would end the argument early on the Windows command line, so
    finding one is a failure here, not something to parse around.
    """
    run = next(line for line in vbs.splitlines() if line.startswith("  sh.Run "))
    literal = run[len("  sh.Run ") : run.rindex(", 0, True")]
    assert literal[0] == literal[-1] == '"', run
    cmdline = literal[1:-1].replace('""', '"')
    marker = ' -e /bin/bash -lc "'
    assert cmdline.startswith(f'"{autostart.WSL_EXE}" -d '), cmdline
    arg = cmdline[cmdline.index(marker) + len(marker) :]
    assert arg.endswith('"'), cmdline
    arg = arg[:-1]
    assert '"' not in arg, f"a quote inside the -lc argument ends it early: {arg!r}"
    return arg


def _no_wslpath():
    """Premise: no `wslpath` here, so the real `win_to_wsl` hands back the
    Windows path it was given -- what it does on WSL whenever `wslpath` fails
    or times out."""
    assert autostart.win_to_wsl(r"C:\x") == r"C:\x"


# ------------------------------------------------ the launcher's bash command


def _run_launcher_command(
    monkeypatch, tmp_path, data_dir: Path, home: Path
) -> tuple[subprocess.CompletedProcess, Path]:
    _stub_launcher(home)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("WSL_DISTRO_NAME", "Debian")
    monkeypatch.setattr(store, "DATA_DIR", data_dir)
    data_dir.mkdir(parents=True)
    work = tmp_path / "cwd"
    work.mkdir()

    command = _bash_command(autostart.vbs_source(24.0))
    # `-c`, not the launcher's `-lc`: the login profile is the only difference,
    # and this machine's profile is not the one under test.
    r = subprocess.run(
        ["/bin/bash", "-c", command], cwd=work, capture_output=True, text=True, timeout=60
    )
    return r, work


def test_the_launcher_command_runs_the_watcher_from_a_data_dir_with_a_space(monkeypatch, tmp_path):
    """FIGCITE_HOME (store.DATA_DIR) is any path the user names, and on WSL
    the obvious one is under a Windows profile: `/mnt/c/Users/Jane Doe/...`.
    The log path went into the bash command unquoted, so `>> .../Jane Doe/
    watch.log` redirected to `.../Jane` and handed `Doe/watch.log` to
    `figcite watch` as an extra argument: argparse refuses it, the watcher
    exits at once, and the supervisor backs off and retries forever without
    ever watching. A `$(...)` in the path was run as a command. The launcher
    path (from $HOME) went in the same way; a home with an apostrophe in it
    is quoted too, without a double quote, which the Windows command line
    would read as the end of the `-lc` argument.

    Driven through real bash: the stub launcher must receive exactly
    `watch --hours 24`, the log at the real path must hold the session banner
    and the watcher's output, and nothing named in the path may run.
    """
    _no_wslpath()
    data_dir = tmp_path / "Jane Doe $(touch PWNED) `touch PWNED2`" / "figcite"
    home = tmp_path / "home's dir"

    r, work = _run_launcher_command(monkeypatch, tmp_path, data_dir, home)

    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in work.iterdir()) == []
    lines = (data_dir / "watch.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2, lines
    assert lines[0].startswith("=== figcite watch session ") and lines[0].endswith(" ===")
    assert json.loads(lines[1]) == ["watch", "--hours", "24"]


def test_the_launcher_command_runs_the_watcher_from_a_plain_data_dir(monkeypatch, tmp_path):
    """Positive control for the test above: the ordinary path, through the
    same real bash, reaches the watcher with the same arguments."""
    data_dir = tmp_path / "plain" / "figcite"

    r, work = _run_launcher_command(monkeypatch, tmp_path, data_dir, tmp_path / "home")

    assert r.returncode == 0, r.stderr
    lines = (data_dir / "watch.log").read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("=== figcite watch session ")
    assert json.loads(lines[1]) == ["watch", "--hours", "24"]


@pytest.mark.parametrize(
    "bad",
    ['quote"d', "new\nline", "carriage\rreturn"],
    ids=["double-quote", "newline", "carriage-return"],
)
def test_a_path_the_launcher_line_cannot_carry_is_refused_before_anything_is_written(
    monkeypatch, tmp_path, bad
):
    """A double quote ends the `-lc` argument on the Windows command line,
    and a control character either ends the VBScript string literal (a
    syntax error at every logon) or, in the `' log:` comment line, turns the
    rest of the path into VBScript that runs. `install` wrote such a launcher
    and reported success. It now refuses with an error naming the path, and
    the Startup folder is not touched. The ordinary path still installs."""
    monkeypatch.setattr(autostart, "_launcher", lambda: "/home/jane/.local/bin/figcite")
    startup = tmp_path / "Startup"
    monkeypatch.setattr(autostart, "_ps", lambda script, timeout=120: _cp(stdout="C:\\S\r\n"))
    monkeypatch.setattr(autostart, "win_to_wsl", lambda p: str(startup / autostart.VBS_NAME))

    monkeypatch.setattr(store, "DATA_DIR", tmp_path / bad)
    with pytest.raises(ValueError) as err:
        autostart.install(start_now=False)
    assert repr(str(tmp_path / bad / "watch.log")) in str(err.value)
    assert not startup.exists()

    monkeypatch.setattr(store, "DATA_DIR", tmp_path / "fine")
    got = autostart.install(start_now=False)
    assert got["ok"] is True
    assert (startup / autostart.VBS_NAME).read_bytes() == autostart.vbs_source().encode("ascii")


# ------------------------------------------------------------- the deadline


@pytest.mark.parametrize("hours", [0.0, -1.0, -0.0, math.nan, math.inf, -math.inf])
def test_a_deadline_that_is_already_over_is_refused_before_anything_is_written(
    monkeypatch, tmp_path, hours
):
    """The watcher's loop is `if ($remainingMs -le 0) { break }` against
    `(Get-Date).AddHours($MaxHours)`: with zero or negative hours it stops
    before it watches anything, and a non-finite one is no deadline at all.
    `install --hours 0` wrote that launcher and said "installed", and the
    supervisor then restarted a watcher that never watched, once a minute,
    forever. Refused now, naming the value, with nothing written; a short
    positive deadline still installs."""
    monkeypatch.setattr(autostart, "_launcher", lambda: "/home/jane/.local/bin/figcite")
    startup = tmp_path / "Startup"
    monkeypatch.setattr(autostart, "_ps", lambda script, timeout=120: _cp(stdout="C:\\S\r\n"))
    monkeypatch.setattr(autostart, "win_to_wsl", lambda p: str(startup / autostart.VBS_NAME))

    with pytest.raises(ValueError) as err:
        autostart.install(hours=hours, start_now=False)
    assert repr(hours) in str(err.value)
    assert not startup.exists()

    got = autostart.install(hours=0.25, start_now=False)
    assert got["hours"] == 0.25
    assert b" watch --hours 0.25 >> " in (startup / autostart.VBS_NAME).read_bytes()


# ----------------------------------------------- the Startup folder's WSL path


def test_a_startup_path_wslpath_could_not_convert_is_not_written_relative_to_cwd(
    monkeypatch, tmp_path
):
    """`win_to_wsl` answers a failed `wslpath` with the Windows path it was
    given. `install` wrote the launcher to that string as a POSIX path: a
    file named `C:\\Users\\...\\figcite-watch.vbs` in whatever directory the
    user ran the command from, then reported ok -- and `installed_path`, run
    from that same directory, found it there and called autostart installed.
    Nothing was in Startup, so nothing ran at logon.

    Through the real `win_to_wsl`. A path `wslpath` did convert is still
    written where it points."""
    _no_wslpath()
    work = tmp_path / "cwd"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setattr(autostart, "_launcher", lambda: "/home/jane/.local/bin/figcite")
    startup_win = (
        "C:\\Users\\REX\\AppData\\Roaming\\Microsoft\\Windows\\Start Menu\\Programs\\Startup"
    )
    monkeypatch.setattr(
        autostart, "_ps", lambda script, timeout=120: _cp(stdout=startup_win + "\r\n")
    )

    with pytest.raises(RuntimeError) as err:
        autostart.install(start_now=False)
    assert str(err.value) == (
        f"wslpath could not translate {startup_win}\\{autostart.VBS_NAME} into a WSL path"
    )
    assert list(work.iterdir()) == []

    # What the unfixed install left behind, put there by hand: status must not
    # read a file in the current directory as the installed launcher.
    (work / (startup_win + "\\" + autostart.VBS_NAME)).write_text("' stray\n", encoding="ascii")
    assert autostart.installed_path() is None

    converted = tmp_path / "mnt" / "c" / "Startup" / autostart.VBS_NAME
    monkeypatch.setattr(autostart, "win_to_wsl", lambda p: str(converted))
    assert autostart.install(start_now=False)["ok"] is True
    assert converted.exists()
    assert autostart.installed_path() == converted


# -------------------------------------------------------- install's ordering


def test_an_install_whose_log_cannot_be_made_leaves_no_launcher(monkeypatch, tmp_path):
    """`install` wrote the launcher into Startup and only then made the log's
    folder. When that failed (the data dir's parent is a file, or not
    writable) the CLI printed the error -- and the launcher stayed, running at
    every logon a bash command whose first `>> log` fails, so the watcher was
    never started. Everything that can fail now happens before the launcher
    is written; a writable data dir still installs."""
    monkeypatch.setattr(autostart, "_launcher", lambda: "/home/jane/.local/bin/figcite")
    vbs = tmp_path / "Startup" / autostart.VBS_NAME
    monkeypatch.setattr(autostart, "_ps", lambda script, timeout=120: _cp(stdout="C:\\S\r\n"))
    monkeypatch.setattr(autostart, "win_to_wsl", lambda p: str(vbs))
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("", encoding="ascii")
    monkeypatch.setattr(store, "DATA_DIR", blocker / "figcite")

    with pytest.raises(NotADirectoryError):
        autostart.install(start_now=False)
    assert not vbs.exists()
    assert not vbs.parent.exists()

    monkeypatch.setattr(store, "DATA_DIR", tmp_path / "figcite")
    assert autostart.install(start_now=False)["ok"] is True
    assert vbs.exists() and (tmp_path / "figcite" / "watch.log").exists()


# ----------------------------------------------------------------- uninstall


def test_uninstall_still_stops_the_watcher_when_the_launcher_vanished_first(monkeypatch, tmp_path):
    """`installed_path` checks the launcher exists, then `uninstall` unlinks
    it. A launcher removed in between (a second uninstall, the user emptying
    Startup) raised FileNotFoundError out of `unlink`, so `stop()` never ran
    and the watcher kept running. Now it is reported as not removed by this
    call and the stop still happens; a launcher that is there is removed."""
    stops = []
    monkeypatch.setattr(autostart, "stop", lambda: stops.append(1) or {"ok": True, "stderr": ""})
    gone = tmp_path / autostart.VBS_NAME
    monkeypatch.setattr(autostart, "installed_path", lambda: gone)

    assert autostart.uninstall() == {"ok": True, "removed_launcher": False, "stderr": ""}
    assert stops == [1]

    gone.write_text("' launcher\n", encoding="ascii")
    assert autostart.uninstall() == {"ok": True, "removed_launcher": True, "stderr": ""}
    assert not gone.exists()
    assert stops == [1, 1]


# ----------------------------------------------------- properties (hypothesis)

# Path text a user's FIGCITE_HOME or HOME can hold and the launcher can carry:
# printable ASCII without the double quote (install encodes the launcher as
# ASCII and refuses the rest before touching anything; see the atomic-text test).
_carriable = st.text(
    alphabet=st.characters(min_codepoint=0x20, max_codepoint=0x7E, blacklist_characters='"/'),
    min_size=1,
    max_size=20,
).filter(lambda s: s not in (".", ".."))


@_fast(150)
@given(data=_carriable, home=_carriable)
def test_every_carriable_path_reaches_bash_as_one_word(data, home):
    """For any data dir and home a launcher can carry, the `-lc` argument
    holds no quote, and bash's own word splitting (shlex, POSIX mode) gives
    back the log path and the launcher path intact, in their places."""
    log = Path("/d") / data / "watch.log"
    launcher = f"/h/{home}/.local/bin/figcite"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(store, "DATA_DIR", log.parent)
        mp.setattr(autostart, "_launcher", lambda: launcher)
        mp.setattr(autostart, "wsl_to_win", lambda p: str(p))
        mp.setenv("WSL_DISTRO_NAME", "Debian")
        cmd = _bash_command(autostart.vbs_source(24.0))
    words = shlex.split(cmd.replace("$(date -Is)", "DATE"))
    assert words == [
        "echo", "===", "figcite", "watch", "session", "DATE", "===", ">>", str(log) + ";",
        "exec", launcher, "watch", "--hours", "24", ">>", str(log), "2>&1",
    ]  # fmt: skip


@_fast(200)
@given(st.floats(min_value=0.0, exclude_min=True, allow_nan=False, allow_infinity=False))
def test_every_positive_deadline_is_written_as_a_positive_finite_number(hours):
    """The `--hours` the launcher passes reads back as a float that is
    positive and finite and within `:g`'s six significant digits of the one
    asked for."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(autostart, "_launcher", lambda: "/h/figcite")
        mp.setattr(autostart, "wsl_to_win", lambda p: str(p))
        cmd = _bash_command(autostart.vbs_source(hours))
    words = shlex.split(cmd.replace("$(date -Is)", "DATE"))
    got = float(words[words.index("--hours") + 1])
    assert got > 0 and math.isfinite(got)
    assert math.isclose(got, hours, rel_tol=1e-5)


@_fast(200)
@given(st.one_of(st.floats(max_value=0.0), st.just(math.nan), st.just(math.inf)))
def test_no_deadline_that_never_watches_is_rendered(hours):
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(autostart, "_launcher", lambda: "/h/figcite")
        mp.setattr(autostart, "wsl_to_win", lambda p: str(p))
        with pytest.raises(ValueError):
            autostart.vbs_source(hours)


_pid = st.integers(min_value=0, max_value=2**32).map(str)
_date = st.text(
    alphabet=st.characters(min_codepoint=0x21, max_codepoint=0x7E), min_size=1, max_size=10
)
_noise = st.text(
    alphabet=st.characters(min_codepoint=0x20, max_codepoint=0x7E), max_size=30
).filter(lambda s: not s.startswith("PROC ") and "PROBE_OK" not in s)


@_fast(200)
@given(
    procs=st.lists(st.tuples(_pid, st.lists(_date, max_size=3).map(" ".join)), max_size=6),
    noise=st.lists(_noise, max_size=4),
    newline=st.sampled_from(["\n", "\r\n"]),
)
def test_every_process_line_is_read_back_and_nothing_else(procs, noise, newline):
    """For any set of processes PowerShell prints (a creation date with
    spaces in it, or none) among lines that are not ours, in either line
    ending, `_enumerate` returns each one, in order, and nothing else."""
    lines = [f"PROC {pid} {date}".rstrip(" ") for pid, date in procs] + noise + ["PROBE_OK"]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            autostart, "_ps", lambda script, timeout=120: _cp(stdout=newline.join(lines) + newline)
        )
        got = autostart._enumerate("MATCH", "things")
    assert got == [{"pid": pid, "started": date} for pid, date in procs]


@_fast(100)
@given(stdout=_noise, stderr=st.text(max_size=400))
def test_a_probe_without_its_sentinel_is_never_an_empty_answer(stdout, stderr):
    """Whatever else PowerShell printed, a probe that never reached its last
    line raises, and the error carries at most 300 characters of stderr."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(autostart, "_ps", lambda script, timeout=120: _cp(stdout=stdout, stderr=stderr))
        with pytest.raises(RuntimeError) as err:
            autostart._enumerate("MATCH", "things")
    assert str(err.value).endswith("stderr=" + stderr.strip()[:300])
