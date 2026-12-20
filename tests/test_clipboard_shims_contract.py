r"""The three Windows shims in `clipboard`, compared whole: what each runs, how, and what it answers.

`_win_userprofile` asks PowerShell for `$env:USERPROFILE`; `win_to_wsl` and
`wsl_to_win` ask `wslpath` to translate a path one way or the other. Every
staging path, every disk search for a PDF and every handback goes through
them, so a wrong answer moves a capture's files somewhere nobody looks.

Issue #19: the nightly mutation run left 20, 15 and 16 of their mutants alive.
The test before these replaced `subprocess.run` with a lambda that took any
arguments, so the command line, `capture_output`, `text`, the timeout and how
the answer was trimmed could all change unseen.

So each test here compares every `subprocess.run` call whole, with all its
keywords, and the exact string returned. Two tests run the real
`subprocess.run` against a stand-in executable (a shell script in place of
powershell.exe and wslpath): only a real child process shows that the output
was captured and decoded, rather than merely asked for.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from figcite import clipboard


class _Done:
    def __init__(self, returncode=0, stdout=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, ""


class _Run:
    """A `subprocess.run` stand-in that records every call whole, then gives
    the next answer; an answer that is an exception is raised."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


def _profile_call():
    return (
        (
            [
                clipboard.PS_EXE,
                "-NoProfile",
                "-Command",
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; $env:USERPROFILE",
            ],
        ),
        {"capture_output": True, "encoding": "utf-8", "timeout": 30},
    )


def _wslpath_call(flag, path):
    return (
        (["wslpath", flag, path],),
        {"capture_output": True, "text": True, "timeout": 15},
    )


# ------------------------------------------------------------ _win_userprofile


def test_the_profile_is_read_from_powershell_trimmed_and_none_when_it_fails(monkeypatch):
    run = _Run(
        _Done(0, "  C:\\Users\\Jane Doe\r\n"),
        _Done(1, "C:\\Users\\Jane Doe\r\n"),
        _Done(2, ""),
        subprocess.TimeoutExpired(clipboard.PS_EXE, 30),
        FileNotFoundError(clipboard.PS_EXE),
    )
    monkeypatch.setattr(subprocess, "run", run)

    # Succeeded: the answer, with the space inside kept and both ends trimmed.
    assert clipboard._win_userprofile() == "C:\\Users\\Jane Doe"
    # Failed, by exit status or by raising: no profile, whatever was printed.
    assert clipboard._win_userprofile() is None
    assert clipboard._win_userprofile() is None
    assert clipboard._win_userprofile() is None
    assert clipboard._win_userprofile() is None
    assert run.calls == [_profile_call()] * 5


# ------------------------------------------------------------ win_to_wsl / wsl_to_win


def test_a_windows_path_is_translated_by_wslpath_u_and_kept_when_it_fails(monkeypatch):
    src = "C:\\Users\\Jane Doe\\.figcite\\staging"
    run = _Run(
        _Done(0, " /mnt/c/Users/Jane Doe/.figcite/staging \n"),
        _Done(1, "wslpath: C:\\Users: Invalid argument\n"),
        subprocess.TimeoutExpired("wslpath", 15),
        FileNotFoundError("wslpath"),
    )
    monkeypatch.setattr(subprocess, "run", run)

    assert clipboard.win_to_wsl(src) == "/mnt/c/Users/Jane Doe/.figcite/staging"
    assert clipboard.win_to_wsl(src) == src
    assert clipboard.win_to_wsl(src) == src
    assert clipboard.win_to_wsl(src) == src
    assert run.calls == [_wslpath_call("-u", src)] * 4


def test_a_linux_path_is_translated_by_wslpath_w_and_kept_as_text_when_it_fails(monkeypatch):
    src = Path("/home/jane/.figcite/library/fig 1.png")
    run = _Run(
        _Done(0, " \\\\wsl.localhost\\Ubuntu\\home\\jane\\.figcite\\library\\fig 1.png\r\n"),
        _Done(1, "wslpath: /home: Invalid argument\n"),
        subprocess.TimeoutExpired("wslpath", 15),
        FileNotFoundError("wslpath"),
    )
    monkeypatch.setattr(subprocess, "run", run)

    assert (
        clipboard.wsl_to_win(src)
        == "\\\\wsl.localhost\\Ubuntu\\home\\jane\\.figcite\\library\\fig 1.png"
    )
    # A path object handed in comes back as its text, never as the object.
    for _ in range(3):
        kept = clipboard.wsl_to_win(src)
        assert (kept, type(kept)) == (str(src), str)
    # wslpath is handed the path as text: a Path in argv is not what it reads.
    assert run.calls == [_wslpath_call("-w", str(src))] * 4
    assert all(type(call[0][0][2]) is str for call in run.calls)


# ------------------------------------------------------------ real child processes


def _executable(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_a_real_child_process_is_captured_and_decoded(tmp_path, monkeypatch):
    """The stand-ins above cannot show what `capture_output=True` and
    `text=True` DO. Run for real, the answer arrives on a pipe, as text: drop
    the capture and stdout is None, drop text and it is bytes."""
    if not Path("/bin/sh").exists():
        pytest.skip("needs a POSIX shell to stand in for powershell.exe and wslpath")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # Not named powershell*: conftest refuses to launch anything that is.
    profile = _executable(bin_dir / "userprofile", "printf '  C:\\\\Users\\\\Jane Doe\\r\\n'\n")
    _executable(
        bin_dir / "wslpath",
        'case "$1" in\n'
        "  -u) printf '/mnt/c/Users/Jane Doe\\n' ;;\n"
        "  -w) printf '\\\\\\\\wsl.localhost\\\\Ubuntu%s\\n' \"$2\" ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n",
    )
    monkeypatch.setattr(clipboard, "PS_EXE", str(profile))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    assert clipboard._win_userprofile() == "C:\\Users\\Jane Doe"
    assert clipboard.win_to_wsl("C:\\Users\\Jane Doe") == "/mnt/c/Users/Jane Doe"
    assert clipboard.wsl_to_win(Path("/tmp/a b")) == "\\\\wsl.localhost\\Ubuntu/tmp/a b"

    # Negative control in the same process: a command that fails falls back.
    _executable(profile, "echo nope; exit 3\n")
    _executable(bin_dir / "wslpath", "echo nope; exit 1\n")
    assert clipboard._win_userprofile() is None
    assert clipboard.win_to_wsl("C:\\Users\\Jane Doe") == "C:\\Users\\Jane Doe"
    assert clipboard.wsl_to_win(Path("/tmp/a b")) == "/tmp/a b"
