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

import subprocess

import pytest

from figcite import autostart, store


def _cp(stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess(
        args=["ps"], returncode=returncode, stdout=stdout, stderr=stderr
    )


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
