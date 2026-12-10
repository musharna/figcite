"""`autostart.status()`, compared whole.

`figcite autostart status` answers one question -- is my clipboard actually
being watched -- and `status()` gathers everything that answer is made of.
37 of its 68 mutants survived the nightly run (issue #19). Its four tests read
`sessions`, `clipboard_records`, `watching` and the first process's pid from
the dict it returns, and whether `log_tail` was empty; all four handed it a
launcher that was not installed, a staging folder that did not exist and a log
with nothing in it to decode wrongly. So nothing read `installed`, `launcher`,
`supervisors`, `log`, `log_mtime`, which twelve lines the tail kept, or
`staged_pngs`, and the branches that count staged captures, and the one that
gives up on finding them, never ran.

Each test here puts the machine in one state and compares the WHOLE dict, so a
key that is renamed, dropped, inverted or computed from the wrong thing fails
by name.

Real here: the watch log, the staging folder and the manifest are files on
disk, read by the real code. The manifest is written by the real `store.put`;
the staging folder is found by the real `clipboard.staging_dirs`, through
`FIGCITE_STAGING_WIN` as conftest already does; and one test runs the
launcher's own bash command, so the session banner `status()` counts is the
one the launcher writes, not one typed here.

Stood in: `installed_path`, `watcher_processes` and `supervisor_processes`.
Each asks PowerShell, which the unit suite must not start; how `_enumerate`
and `_startup_dir_win` read its answers is tested in test_autostart_logic.py,
and what `status()` makes of the three answers is what is checked here. The
captures in staging are files named as `watch_clipboard.ps1` names them, not
written by it.
"""

from __future__ import annotations

import io
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from figcite import autostart, clipboard, store
from figcite.provenance import Record

# What the two probes answer on a watched machine. `status()` must hand them
# back as it got them.
WATCHER = {"pid": "4242", "started": "12/10/2026 09:15:02"}
SUPERVISOR = {"pid": "4240", "started": "12/10/2026 09:14:58"}

# The launcher as `installed_path` reports it: the WSL view of the Windows
# Startup folder. `status()` only renders it, so it need not exist here.
LAUNCHER = (
    Path("/mnt/c/Users/Jane Doe/AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup")
    / autostart.VBS_NAME
)

# Whole seconds, which every filesystem's timestamps hold exactly.
LOG_MTIME = datetime(2026, 12, 10, 9, 20, tzinfo=timezone.utc).timestamp()

PNG = b"\x89PNG\r\n\x1a\n"

# Two runs of `figcite watch` as the launcher logs them: the banner it echoes
# before each run, then what the watcher prints. Fourteen lines, so the twelve
# kept are neither all of them nor the first twelve.
LOG = [
    "=== figcite watch session 2026-12-09T08:58:02+00:00 ===",
    "watching clipboard -> /mnt/c/Users/Jane Doe/.figcite/staging  (deadline 24.0h; Ctrl-C to stop)",
    "  captured clip-20261209-090114-3f9a1c2e.png",
    "    source: 10.1038/s41586-020-2649-2  (from browser history)",
    "    AUTO-TAGGED -> harris2020-fig1.png",
    "      Harris et al. 2020 | unknown",
    "    clipboard now carries the tagged file: harris2020-fig1.png",
    "      pasting into PowerPoint adds: Harris et al. 2020 — doi.org/10.1038/s41586-020-2649-2",
    "=== figcite watch session 2026-12-10T09:14:58+00:00 ===",
    "watching clipboard -> /mnt/c/Users/Jane Doe/.figcite/staging  (deadline 24.0h; Ctrl-C to stop)",
    "  captured clip-20261210-091702-b71e04d9.png",
    '    no source inferred: "Müller et al. – Figure 2.pdf" is not in the history',
    "    filed unconfirmed -> clip-20261210-091702-b71e04d9.png",
    "      (resolve later with `figcite pending`)",
]

BANNER = r"=== figcite watch session \d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d ==="


def _machine(monkeypatch, tmp_path, *, launcher=None, watchers=(), supervisors=()):
    """Point `status()` at a machine whose PowerShell probes answer as given.

    The log is the real `_log_path()`, inside the private home conftest gives
    each test, and staging is whatever the real `staging_dirs()` finds, sent
    to a folder of this test's own. Neither is created here.
    """
    staging = tmp_path / "staging"
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(staging))
    monkeypatch.setattr(autostart, "installed_path", lambda: launcher)
    monkeypatch.setattr(autostart, "watcher_processes", lambda: list(watchers))
    monkeypatch.setattr(autostart, "supervisor_processes", lambda: list(supervisors))
    log = autostart._log_path()
    # Premise: the log this test writes is the one `status()` reads, and it is
    # this test's own, not a real ~/.local/share/figcite/watch.log.
    assert log == store.DATA_DIR / "watch.log" and log.is_relative_to(tmp_path), log
    return log, staging


def _quiet(log: Path, **changed) -> dict:
    """`status()` of a machine where nothing runs, nothing is logged and
    nothing waits, with `changed` in place of what a test changed.

    Every key is spelled out, so a key the code drops or renames fails the
    comparison rather than going unread.
    """
    st = {
        "installed": False,
        "launcher": None,
        "watching": False,
        "processes": [],
        "supervisors": [],
        "log": str(log),
        "log_mtime": None,
        "log_tail": [],
        "sessions": 0,
        "staged_pngs": 0,
        "clipboard_records": 0,
    }
    unknown = set(changed) - set(st)
    assert not unknown, f"not a key of status(): {unknown}"
    return {**st, **changed}


def test_a_watched_machine_is_reported_whole(monkeypatch, tmp_path):
    """Installed, one watcher and its supervisor alive, two sessions logged,
    two captures waiting in staging, two clipboard captures filed.

    Before this, no test installed the launcher, ran a supervisor, had more
    than twelve log lines, read the log's path or mtime, or put a file in
    staging. So all of these survived: no launcher at all, `installed`
    computed as `inst is None`, the launcher rendered as None or as the
    string "None", the log's path rendered as "None", the supervisors and
    the mtime replaced by None, thirteen lines kept instead of twelve, a
    staging folder that was never looked in, and the six keys no test read
    spelled any way at all.
    """
    log, staging = _machine(
        monkeypatch, tmp_path, launcher=LAUNCHER, watchers=[WATCHER], supervisors=[SUPERVISOR]
    )
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("\n".join(LOG) + "\n", encoding="utf-8")
    os.utime(log, (LOG_MTIME, LOG_MTIME))
    # What the watcher leaves in staging: each capture's PNG and its
    # .capture.json, and a .pending.json once inference has run on one.
    staging.mkdir()
    for stem in ("clip-20261210-091702-b71e04d9", "clip-20261210-093318-5e0f7a11"):
        (staging / f"{stem}.png").write_bytes(PNG)
        (staging / f"{stem}.capture.json").write_text("{}", encoding="utf-8")
    (staging / "clip-20261210-091702-b71e04d9.pending.json").write_text("{}", encoding="utf-8")
    for i, kind in enumerate(("clipboard", "pdf-crop", "clipboard", "generated", "download")):
        store.put(Record(sha256=f"{i:064x}", dhash="0" * 16, source_kind=kind))
    assert len(LOG) == 14  # premise: more lines than the twelve kept

    assert autostart.status() == {
        "installed": True,
        "launcher": str(LAUNCHER),
        "watching": True,
        "processes": [WATCHER],
        "supervisors": [SUPERVISOR],
        "log": str(log),
        "log_mtime": LOG_MTIME,
        "log_tail": LOG[2:],
        "sessions": 2,
        "staged_pngs": 2,
        "clipboard_records": 2,
    }


def test_a_machine_where_nothing_has_run_reports_none_and_zero(monkeypatch, tmp_path):
    """No launcher, no processes, no log, no staging folder, no manifest: a
    fresh install before its first logon.

    Each was looked for and is not there, so each reads as False, None, empty
    or zero. A session count that starts at 1, a missing staging folder
    counted as 1, and a missing launcher reported installed or rendered as
    the string "None" all survived, because no test asked about a log or a
    launcher that was not there.
    """
    log, staging = _machine(monkeypatch, tmp_path)
    assert not log.exists() and not staging.exists() and not store.MANIFEST.exists()

    assert autostart.status() == _quiet(log)


def test_a_staging_folder_that_cannot_be_found_counts_minus_one_not_zero(monkeypatch, tmp_path):
    """`staged = -1` survived becoming None, +1 and -2, and the unpacking of
    `staging_dirs()` survived becoming None, because no test made finding
    staging fail, or let it succeed on a folder that existed.

    -1 is what `status()` reports when it could not look. Off Windows interop
    `staging_dirs()` cannot read %USERPROFILE% and raises; 0 there would say
    "nothing is waiting" about a folder nobody looked in, the error
    `_enumerate` refuses to make about processes, and +1 would invent a
    capture.

    Positive control, in the same test: the same machine with staging found
    counts what is in it.
    """
    log, staging = _machine(monkeypatch, tmp_path)
    staging.mkdir()
    (staging / "clip-20261210-091702-b71e04d9.png").write_bytes(PNG)

    assert autostart.status() == _quiet(log, staged_pngs=1)

    # No override, and %USERPROFILE% unreadable: what a shell with no Windows
    # interop gets. The real lookup then fails, as it does there.
    monkeypatch.delenv("FIGCITE_STAGING_WIN")
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: None)
    with pytest.raises(RuntimeError, match=r"could not read \$env:USERPROFILE"):
        clipboard.staging_dirs()

    assert autostart.status() == _quiet(log, staged_pngs=-1)


def test_the_log_is_read_as_utf8_in_any_locale_and_a_torn_character_does_not_stop_it(
    monkeypatch, tmp_path
):
    """`encoding="utf-8"` survived becoming None and being dropped, and
    `errors="replace"` survived becoming None, being dropped, "XXreplaceXX"
    and "REPLACE".

    Both guard against things no host running this suite has. The log is
    UTF-8, written under WSL's UTF-8 locale, and that is what a missing
    encoding means here anyway (a UTF-8 locale, or Python's UTF-8 mode).
    And a byte that is not UTF-8 reaches the log only by accident, such as a
    write cut short when WSL shuts down under a running watcher; Python
    looks an error handler up only once it needs one, so until then a
    misspelt one works.

    So the reader's locale is modelled as Latin-1, as `figcite autostart
    status` run from a shell with LANG=en_US.ISO-8859-1 has it, and the log
    ends in half a character. Read as UTF-8 it says "José" and ends in
    U+FFFD; read in the locale's encoding it says "JosÃ©"; read strictly,
    or with a handler that does not exist, it raises.
    """
    log, _ = _machine(monkeypatch, tmp_path)
    log.parent.mkdir(parents=True, exist_ok=True)
    torn = (
        "=== figcite watch session 2026-12-10T09:14:58+00:00 ===\n"
        "watching clipboard -> /mnt/c/Users/José/.figcite/staging  (deadline 24.0h; Ctrl-C to stop)\n"
        "  captured clip-20261210-091702-b71e04d9.png\n"
        "=== figcite watch session 2026-12-10T11:02:40+00:00 ===\n"
        "watching clipboard -> /mnt/c/Users/José/.figcite/staging  (deadline 24.0h; Ctrl-C to stop)\n"
        '    no source inferred: "Mü'
    ).encode("utf-8")[:-1]  # the write stopped inside the two bytes of "ü"
    log.write_bytes(torn)
    os.utime(log, (LOG_MTIME, LOG_MTIME))

    # `Path.read_text` asks `io.text_encoding` what "no encoding" means; under
    # a Latin-1 locale the answer is Latin-1.
    monkeypatch.setattr(io, "text_encoding", lambda encoding, stacklevel=2: encoding or "latin-1")
    # Premise, checked rather than assumed: the model reaches `read_text` on
    # this Python, and this log is text the two encodings read differently.
    assert log.read_text(errors="replace") != log.read_text(encoding="utf-8", errors="replace")

    assert autostart.status() == _quiet(
        log,
        log_mtime=LOG_MTIME,
        log_tail=[
            "=== figcite watch session 2026-12-10T09:14:58+00:00 ===",
            "watching clipboard -> /mnt/c/Users/José/.figcite/staging  (deadline 24.0h; Ctrl-C to stop)",
            "  captured clip-20261210-091702-b71e04d9.png",
            "=== figcite watch session 2026-12-10T11:02:40+00:00 ===",
            "watching clipboard -> /mnt/c/Users/José/.figcite/staging  (deadline 24.0h; Ctrl-C to stop)",
            '    no source inferred: "M\ufffd',
        ],
        sessions=2,
    )


def test_each_run_of_the_launchers_own_command_is_one_session(monkeypatch, tmp_path):
    """The session count is the launcher's banner, counted, and the banner is
    written by bash running the command `vbs_source()` puts in the Startup
    launcher. Every other test here types the banner in; this one takes the
    command out of the generated VBScript and runs it, twice, so a banner
    changed at either end, or a redirect that stops appending, fails here.

    The watcher is stood in by echo, which prints the arguments the launcher
    gives it; `date` and the redirects are real, so the banners' timestamps
    are checked against the format `date -Is` prints.
    """
    monkeypatch.setattr(autostart, "_launcher", lambda: "/bin/echo")
    log, _ = _machine(monkeypatch, tmp_path)
    log.parent.mkdir(parents=True, exist_ok=True)

    (run,) = [
        line.strip()
        for line in autostart.vbs_source(24.0).splitlines()
        if line.strip().startswith("sh.Run ")
    ]
    literal = re.fullmatch(r'sh\.Run "(.*)", 0, True', run)
    assert literal, run
    command = literal.group(1).replace('""', '"')  # VBScript writes a quote as two
    bash = re.fullmatch(r'"[^"]+" -d \S+ -e /bin/bash -lc "([^"]*)"', command)
    assert bash, command
    for _ in range(2):
        # `-c`, not `-lc`: a login shell would also run this host's profile,
        # which changes what the watcher inherits, not what reaches the log.
        subprocess.run(["/bin/bash", "-c", bash.group(1)], check=True, timeout=60)

    st = autostart.status()

    tail = st["log_tail"]
    assert [bool(re.fullmatch(BANNER, line)) for line in tail] == [True, False, True, False], tail
    assert tail[1] == tail[3] == "watch --hours 24", tail
    assert st["sessions"] == 2, st
    assert st["log_mtime"] == log.stat().st_mtime, st
