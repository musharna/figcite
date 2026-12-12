"""A launcher that cannot be written must leave the installed one as it was.

`install` wrote the launcher with `Path.write_text(..., encoding="ascii")`.
That opens the file, truncating it, before the text is encoded. So when the
text holds a character ASCII has none for, the encode fails after the old
launcher is already gone. That happens when the log path (FIGCITE_HOME, or a
home folder) or the launcher path is not ASCII. Startup is left holding an
empty figcite-watch.vbs: wscript runs it at the next logon, it does nothing,
and the watcher a working install started never comes back.

Found from surviving mutants 17 and 19 of `install` (issue #19). They drop the
encoding, and nothing fed `install` a path that tells the encodings apart.

The launcher stays ASCII. wscript reads a .vbs with no byte-order mark in the
Windows ANSI code page, so a UTF-8 byte sequence would reach it as other
characters. The fix is in the order: encode first, then touch the file.
"""

from __future__ import annotations

import pytest

from figcite import autostart, store

STARTUP = "C:\\Users\\REX\\Startup"


def _machine(monkeypatch, tmp_path, data_dir):
    vbs = tmp_path / "Startup" / autostart.VBS_NAME
    vbs.parent.mkdir()
    monkeypatch.setattr(store, "DATA_DIR", data_dir)
    monkeypatch.setattr(autostart, "_startup_dir_win", lambda: STARTUP)
    monkeypatch.setattr(autostart, "win_to_wsl", lambda p: str(vbs))
    monkeypatch.setattr(autostart, "wsl_to_win", lambda p: "C:\\log\\watch.log")
    monkeypatch.setattr(autostart, "_launcher", lambda: "/home/rex/.local/bin/figcite")
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    return vbs


def test_a_launcher_that_cannot_be_ascii_leaves_the_installed_one_intact(monkeypatch, tmp_path):
    """A working launcher is in Startup, and a re-install's text holds a
    non-ASCII path. The install is refused (UnicodeEncodeError, as before),
    and the launcher already there keeps every byte. Neither is the log
    folder made for an install that wrote nothing.

    Positive control, in the same test: with an ASCII data folder the same
    install replaces the launcher with the new text.
    """
    vbs = _machine(monkeypatch, tmp_path, tmp_path / "Données")
    working = b"' figcite clipboard watcher -- the launcher a working install wrote\r\n"
    vbs.write_bytes(working)

    with pytest.raises(UnicodeEncodeError) as err:
        autostart.install(hours=24.0, start_now=False)

    assert err.value.object[err.value.start : err.value.end] == "é"
    assert vbs.read_bytes() == working
    assert not (tmp_path / "Données").exists()

    monkeypatch.setattr(store, "DATA_DIR", tmp_path / "Donnees")
    got = autostart.install(hours=24.0, start_now=False)

    assert got["ok"] is True and got["started"] is False
    assert vbs.read_bytes() == autostart.vbs_source(24.0).encode("ascii")
    assert b"/Donnees/watch.log" in vbs.read_bytes()
