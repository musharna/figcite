"""Audit: time, time zones and locale.

Daylight-saving transitions, naive against aware times, dates written in
more than one format, output from a process that does not speak UTF-8, and
Windows paths handed to POSIX tools.

Each bug found here is kept as a `strict` xfail: the test asserts what the
caller should see, so it fails today, and the day the code is fixed it
XPASSes and the `strict` marker turns the run red until the marker comes off.
Every test, xfail or not, runs its positive control before the assertion
the bug breaks.

In an xfail, the positive control and the setup run inside `control()`, which
turns their AssertionError into `ControlFailed`, and the marker names the one
exception the bug raises (`raises=`). So a positive control that stops
holding, or setup that breaks, is a hard failure, never the expected one.

Two bugs this audit found were fixed on master while it was in review (the
fall-back library name, 291682f; a PDF name holding `[`, febda83), and a
third by #123 (the autostart log path with a space, e2896dd). Their tests
stay here as regression tests, with no marker.

Nothing here touches the network, PowerShell or any GUI. Where figcite talks
to another process (`find`, `bash`, `powershell.exe`, a Python interpreter
in another locale), the test runs a real process: the real binary where this
machine has it, and otherwise an executable stand-in that writes the bytes
the real one writes.
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import sys
import textwrap
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image

from figcite import _actions, autostart, browser, clipboard, crossref, provenance, store, zotero

UTC = timezone.utc

# America/New_York's 2026 transitions, which is the zone `now_stamps` writes
# (tests/test_provenance_contract.py pins that zone on purpose).
#   spring forward: 2026-03-08 02:00 EST -> 03:00 EDT, at 07:00Z
#   fall back:      2026-11-01 02:00 EDT -> 01:00 EST, at 06:00Z
FALL_BACK_FIRST_0130 = datetime(2026, 11, 1, 5, 30, tzinfo=UTC)  # 01:30 EDT
FALL_BACK_SECOND_0130 = datetime(2026, 11, 1, 6, 30, tzinfo=UTC)  # 01:30 EST


class ControlFailed(Exception):
    """A positive control or a setup step did not hold.

    Deliberately not an AssertionError: an xfail pinned to the AssertionError
    of the bug it documents must not take a broken control for that bug.
    """


@contextmanager
def control():
    """Run a positive control or setup step; its failure is `ControlFailed`."""
    try:
        yield
    except AssertionError as e:
        raise ControlFailed(f"positive control failed: {e}") from e


def _freeze(monkeypatch, instant: datetime) -> None:
    """`provenance.datetime` with a clock that reads `instant`.

    `now(tz)` behaves as the real one: aware in `tz`, or naive on the host's
    local clock when no zone is given.
    """

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return instant.astimezone().replace(tzinfo=None)
            return instant.astimezone(tz)

    monkeypatch.setattr(provenance, "datetime", Frozen)


@pytest.fixture
def host_zone():
    """Set the host's zone for the test; `tzset` runs after it is restored."""
    before = os.environ.get("TZ")

    def set_zone(name: str) -> None:
        os.environ["TZ"] = name
        time.tzset()

    yield set_zone
    if before is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = before
    time.tzset()


@pytest.fixture
def library(monkeypatch, tmp_path):
    """The real store, in folders of this test's own."""
    home = tmp_path / "home"
    monkeypatch.setattr(store, "DATA_DIR", home)
    monkeypatch.setattr(store, "MANIFEST", home / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", home / "staging")
    monkeypatch.setattr(store, "LIBRARY", tmp_path / "lib")
    return tmp_path / "lib"


def _png(path: Path, colour: tuple[int, int, int]) -> Path:
    Image.new("RGB", (24, 16), colour).save(path, "PNG")
    return path


# ===================================================== now_stamps across DST


@pytest.mark.parametrize(
    "instant, utc, local",
    [
        # The last second of EST before spring forward, and the first of EDT.
        (
            datetime(2026, 3, 8, 6, 59, 59, tzinfo=UTC),
            "2026-03-08T06:59:59+00:00",
            "2026-03-08T01:59:59-05:00",
        ),
        (
            datetime(2026, 3, 8, 7, 0, 0, tzinfo=UTC),
            "2026-03-08T07:00:00+00:00",
            "2026-03-08T03:00:00-04:00",
        ),
        # Fall back: the same wall-clock minute, an hour apart, told apart only
        # by the offset.
        (FALL_BACK_FIRST_0130, "2026-11-01T05:30:00+00:00", "2026-11-01T01:30:00-04:00"),
        (FALL_BACK_SECOND_0130, "2026-11-01T06:30:00+00:00", "2026-11-01T01:30:00-05:00"),
        # Microseconds are dropped from both, never rounded into the next second.
        (
            datetime(2026, 12, 31, 23, 59, 59, 999_999, tzinfo=UTC),
            "2026-12-31T23:59:59+00:00",
            "2026-12-31T18:59:59-05:00",
        ),
    ],
)
def test_now_stamps_carry_the_offset_in_force_at_each_dst_edge(
    monkeypatch, host_zone, instant, utc, local
):
    """The host's own zone must not leak in: run on a host in Tokyo, which
    has no DST, and still get New York's offset for that instant."""
    host_zone("Asia/Tokyo")
    _freeze(monkeypatch, instant)

    got_utc, got_local = provenance.now_stamps()

    assert (got_utc, got_local) == (utc, local)
    # Both name the same instant.
    assert datetime.fromisoformat(got_utc) == datetime.fromisoformat(got_local)


# ========================================== library file names across DST


def _file_two(monkeypatch, tmp_path, file_it, instants):
    """Two different figures of the same paper, captured at `instants`,
    filed through `file_it`. Returns the records as filed."""
    recs = []
    colours = [(200, 30, 30), (30, 30, 200)]
    for i, (instant, colour) in enumerate(zip(instants, colours)):
        _freeze(monkeypatch, instant)
        rec = _actions.record_for(None, "Lee 2019", None, True, "manual", {})
        src = _png(tmp_path / f"fig{i}-{instant:%H%M}.png", colour)
        file_it(src, rec)
        recs.append(rec)
    return recs


FILERS = {
    # `figcite tag` / `grab` / the web UI's confirm
    "actions.finalize": lambda src, rec: _actions.finalize(src, rec, None),
    # the clipboard watcher's auto-file
    "store.finalize_into_library": lambda src, rec: store.finalize_into_library(src, rec),
}


@pytest.mark.parametrize("filer", sorted(FILERS))
def test_two_captures_an_hour_apart_on_fall_back_night_are_both_kept(
    monkeypatch, tmp_path, library, filer
):
    """The library file name dropped the UTC offset, so the two 01:30 captures
    of fall-back night got one name and the second overwrote the first figure.
    Found by this audit, fixed on master by 291682f."""
    file_it = FILERS[filer]

    # Positive control: an hour apart on an ordinary night, two files.
    ordinary = tmp_path / "ordinary"
    ordinary.mkdir()
    monkeypatch.setattr(store, "LIBRARY", ordinary)
    recs = _file_two(
        monkeypatch,
        tmp_path,
        file_it,
        [datetime(2026, 10, 31, 5, 30, tzinfo=UTC), datetime(2026, 10, 31, 6, 30, tzinfo=UTC)],
    )
    assert sorted(p.name for p in ordinary.glob("*.png")) == [
        "Lee-2019--20261031T013000.png",
        "Lee-2019--20261031T023000.png",
    ]
    assert recs[0].sha256 != recs[1].sha256

    # Fall-back night: the two instants are an hour apart and are stamped so.
    monkeypatch.setattr(store, "LIBRARY", library)
    recs = _file_two(monkeypatch, tmp_path, file_it, [FALL_BACK_FIRST_0130, FALL_BACK_SECOND_0130])
    assert [r.captured_local for r in recs] == [
        "2026-11-01T01:30:00-04:00",
        "2026-11-01T01:30:00-05:00",
    ]
    assert recs[0].sha256 != recs[1].sha256

    # Both figures must still be in the library, each with its own record.
    kept = sorted(library.glob("*.png"))
    assert len(kept) == 2, [p.name for p in kept]
    on_disk = {provenance.read_embedded(p.read_bytes()).captured_local for p in kept}
    assert on_disk == {"2026-11-01T01:30:00-04:00", "2026-11-01T01:30:00-05:00"}


# ================================== the capture clock against Firefox history


def _places(path: Path, visits) -> None:
    """A places.sqlite with the two tables figcite reads; one row in each per
    (url, title, visit time)."""
    con = sqlite3.connect(path)
    con.execute(
        "create table moz_places (id integer primary key, url text, title text, "
        "last_visit_date integer)"
    )
    con.execute(
        "create table moz_historyvisits (id integer primary key, place_id integer, "
        "visit_date integer)"
    )
    for url, title, when in visits:
        us = int(when.timestamp()) * 1_000_000
        pid = con.execute(
            "insert into moz_places (url, title, last_visit_date) values (?, ?, ?)",
            (url, title, us),
        ).lastrowid
        con.execute("insert into moz_historyvisits (place_id, visit_date) values (?, ?)", (pid, us))
    con.commit()
    con.close()


@pytest.mark.parametrize(
    "captured_local, epoch",
    [
        # What the watcher writes: PowerShell's round-trip "o" format, seven
        # fractional digits and the machine's offset.
        (
            "2026-11-01T01:30:00.1234567-05:00",
            datetime(2026, 11, 1, 6, 30, 0, 123456, tzinfo=UTC).timestamp(),
        ),
        (
            "2026-11-01T01:30:00.1234567-04:00",
            datetime(2026, 11, 1, 5, 30, 0, 123456, tzinfo=UTC).timestamp(),
        ),
        # A machine east of UTC, and one on UTC written with a Z.
        ("2026-07-04T18:05:09+02:00", datetime(2026, 7, 4, 16, 5, 9, tzinfo=UTC).timestamp()),
        ("2026-07-04T16:05:09Z", datetime(2026, 7, 4, 16, 5, 9, tzinfo=UTC).timestamp()),
        # A naive time is read on the host's clock (New York here): on
        # fall-back night Python takes the first 01:30 (fold=0, EDT).
        ("2026-11-01T01:30:00", FALL_BACK_FIRST_0130.timestamp()),
        # Not ISO 8601: no clock, not an error.
        ("01/11/2026 01:30", None),
        ("", None),
        (None, None),
    ],
)
def test_capture_epoch_reads_every_offset_the_watcher_can_write(host_zone, captured_local, epoch):
    host_zone("America/New_York")
    assert browser._capture_epoch(captured_local) == epoch


def test_nearest_visit_on_fall_back_night_is_found_by_instant_not_wall_clock(tmp_path, host_zone):
    """Two visits at 01:31 by the wall clock, an hour apart. The capture's
    offset says which 01:30 it was, and the nearest visit is the one in the
    same hour of real time."""
    host_zone("UTC")
    db = tmp_path / "places.sqlite"
    _places(
        db,
        [
            ("https://a.example/edt", "A", FALL_BACK_FIRST_0130 + timedelta(minutes=1)),
            ("https://b.example/est", "B", FALL_BACK_SECOND_0130 + timedelta(minutes=1)),
        ],
    )

    first = browser._capture_epoch("2026-11-01T01:30:00.5000000-04:00")
    second = browser._capture_epoch("2026-11-01T01:30:00.5000000-05:00")

    # Positive control: the first 01:30 finds the first visit.
    assert browser.lookup_by_time(db, first) == {
        "url": "https://a.example/edt",
        "title": "A",
        "visited": "2026-11-01T05:31:00",
        "match": "nearest-visit",
        "ambiguous": True,
    }
    assert browser.lookup_by_time(db, second) == {
        "url": "https://b.example/est",
        "title": "B",
        "visited": "2026-11-01T06:31:00",
        "match": "nearest-visit",
        "ambiguous": True,
    }


# ======================================================= dates in many formats


@pytest.mark.parametrize(
    "msg, year",
    [
        ({"issued": {"date-parts": [[2020, 1, 15]]}}, 2020),
        # CrossRef writes an unknown issued date as [[null]]; the next field
        # that has a year answers.
        (
            {
                "issued": {"date-parts": [[None]]},
                "published-print": {"date-parts": [[2019, 3]]},
            },
            2019,
        ),
        ({"issued": {"date-parts": [["2018"]]}}, 2018),
        ({"issued": {"date-parts": [[1859, 11, 24]]}}, 1859),
        ({"issued": {"date-parts": [[]]}, "created": {"date-parts": [[2021, 6, 1]]}}, 2021),
        ({"issued": {"date-parts": [[None]]}}, None),
    ],
)
def test_crossref_year_is_read_from_the_first_date_field_that_has_one(msg, year):
    assert crossref._year(msg) == year


def _zitem(date: str, creators=("Darwin",)) -> dict:
    return {"key": "K", "title": "T", "date": date, "creators": list(creators)}


@pytest.mark.parametrize(
    "date",
    [
        "2020-01-15",
        "2020/01/15",
        "15/01/2020",
        "01/15/2020",
        "15.01.2020",
        "January 15, 2020",
        "15 January 2020",
        "Jan 2020",
        "20200115",
        "2020-01-15 12:34:56",
        "Winter 2020",
    ],
)
def test_zotero_reads_the_year_out_of_every_common_date_form(date):
    assert zotero._year(_zitem(date)) == 2020
    assert zotero._short_cite(_zitem(date)) == "Darwin 2020"


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="zotero._year only matches 19xx/20xx, so a work dated before 1900 has no "
    "year in its short cite or candidate",
)
def test_a_zotero_item_dated_before_1900_keeps_its_year():
    with control():  # the same item a century later
        assert zotero._short_cite(_zitem("1959-11-24")) == "Darwin 1959"
        assert zotero._candidate(_zitem("1959-11-24"), "exact-title")["year"] == 1959

    assert zotero._year(_zitem("1859-11-24")) == 1859
    assert zotero._short_cite(_zitem("1859-11-24")) == "Darwin 1859"
    assert zotero._candidate(_zitem("1859-11-24"), "exact-title")["year"] == 1859


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Zotero's attachment name '<who> - <year> - <title>.pdf' is only cut for a "
    "19xx/20xx year, so a pre-1900 paper's title is searched with its author and year",
)
def test_the_title_is_cut_from_a_zotero_file_name_of_a_pre_1900_paper():
    with control():  # the same paper a century later
        assert (
            zotero.title_from_pdf_name("Darwin - 1959 - On the Origin of Species.pdf")
            == "On the Origin of Species"
        )

    assert (
        zotero.title_from_pdf_name("Darwin - 1859 - On the Origin of Species.pdf")
        == "On the Origin of Species"
    )


# ============================================ Windows names, POSIX tools


def test_a_pdf_name_is_read_from_windows_and_posix_window_titles():
    """A reader shows either the bare name or the whole path, and on WSLg a
    POSIX one. Brackets and spaces are legal in a Windows file name and
    stay in the name."""
    assert (
        clipboard.pdf_name_from_title(
            r"C:\Users\ada\Downloads\Smith 2020 [suppl].pdf - Adobe Acrobat Reader (64-bit)"
        )
        == "Smith 2020 [suppl].pdf"
    )
    assert (
        clipboard.pdf_name_from_title("/home/ada/Downloads/Smith 2020 [suppl].pdf — Okular")
        == "Smith 2020 [suppl].pdf"
    )
    assert clipboard.pdf_name_from_title("Smith 2020.PDF - SumatraPDF") == "Smith 2020.PDF"
    assert clipboard.pdf_name_from_title("Inbox - Outlook") is None


def test_a_pdf_whose_name_holds_brackets_is_found_on_disk(tmp_path, monkeypatch):
    """Drives the real `find`. `find -iname` read the name as a glob, so
    `[suppl]` was a character class and the file was never found. Found by
    this audit, fixed on master by febda83."""
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: None)
    root = tmp_path / "Downloads"
    (root / "papers").mkdir(parents=True)
    plain = root / "papers" / "Smith 2020 suppl.pdf"
    bracketed = root / "papers" / "Smith 2020 [suppl].pdf"
    plain.write_bytes(b"%PDF-1.4\n")
    bracketed.write_bytes(b"%PDF-1.4\n")

    # Positive control: a name with no glob characters, in another case.
    assert clipboard.find_pdf_on_disk("SMITH 2020 SUPPL.PDF", roots=[root]) == str(plain)

    name = clipboard.pdf_name_from_title(
        r"C:\Users\ada\Downloads\Smith 2020 [suppl].pdf - Adobe Acrobat Reader (64-bit)"
    )
    assert name == "Smith 2020 [suppl].pdf"
    assert clipboard.find_pdf_on_disk(name, roots=[root]) == str(bracketed)


def _launcher_line(vbs: str) -> str:
    """The bash command line inside the generated launcher, as bash gets it."""
    (run,) = [ln for ln in vbs.splitlines() if ln.startswith("  sh.Run ")]
    quoted = run[len("  sh.Run ") :].rsplit(", 0, True", 1)[0]
    assert quoted[0] == quoted[-1] == '"'
    cmd = quoted[1:-1].replace('""', '"')
    head, inner = cmd.split(' -lc "', 1)
    assert head.endswith("-e /bin/bash")
    assert inner.endswith('"')
    return inner[:-1]


def _stub_launcher(tmp_path: Path) -> Path:
    """An executable standing in for ~/.local/bin/figcite: records its argv."""
    argv_file = tmp_path / "argv.json"
    stub = tmp_path / "bin" / "figcite"
    stub.parent.mkdir()
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"open({str(argv_file)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
        "print('watcher ran')\n",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    return stub


def test_the_autostart_command_logs_to_a_data_folder_whose_path_has_a_space(tmp_path, monkeypatch):
    """Runs the generated command line in the real bash. autostart.vbs_source
    put the log path into the bash command unquoted, so a data folder with a
    space (a Windows folder under /mnt/c) split the redirect. Found by this
    audit, fixed by #123 (e2896dd)."""
    stub = _stub_launcher(tmp_path)
    monkeypatch.setattr(autostart, "_launcher", lambda: str(stub))
    monkeypatch.setattr(autostart, "wsl_to_win", lambda p: str(p))

    def run_with_log(log: Path) -> list[str]:
        log.parent.mkdir(parents=True)
        monkeypatch.setattr(autostart, "_log_path", lambda: log)
        with control():  # setup: the launcher parses and bash runs it
            inner = _launcher_line(autostart.vbs_source(8))
            r = subprocess.run(
                ["bash", "-c", inner], cwd=tmp_path, capture_output=True, text=True, timeout=60
            )
            assert r.returncode == 0, r.stderr
        return json.loads((tmp_path / "argv.json").read_text(encoding="utf-8"))

    with control():  # no space anywhere in the path
        plain = tmp_path / "plain" / "watch.log"
        assert run_with_log(plain) == ["watch", "--hours", "8"]
        lines = plain.read_text(encoding="utf-8").splitlines()
        assert lines[0].startswith("=== figcite watch session ") and lines[1] == "watcher ran"

    spaced = tmp_path / "Ada Lovelace" / "figcite" / "watch.log"
    assert run_with_log(spaced) == ["watch", "--hours", "8"]
    lines = spaced.read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("=== figcite watch session ") and lines[1] == "watcher ran"


# ================================== PowerShell output that is not UTF-8

# Windows PowerShell 5.1 writes a redirected stdout in [Console]::OutputEncoding,
# which is the console's OEM code page (437 in the US, 850 in western Europe)
# unless a script sets it; tests/test_live.py sets it to UTF-8 for exactly this
# reason. The stand-in below does the same: OEM 850 by default, UTF-8 once the
# command or the -File script it runs sets the output encoding to UTF-8.
_PS_STANDIN = r"""
import os, sys

args = sys.argv[1:]
script = ""
if "-Command" in args:
    script = args[args.index("-Command") + 1]
elif "-File" in args:
    with open(args[args.index("-File") + 1], encoding="utf-8-sig") as fh:
        script = fh.read()
utf8 = "OutputEncoding" in script and "UTF8" in script
enc = "utf-8" if utf8 else "cp850"
if "-Command" in args and "$env:USERPROFILE" in script:
    out = os.environ["FAKE_USERPROFILE"] + "\r\n"
else:
    out = os.environ["FAKE_PS_LINES"]
sys.stdout.buffer.write(out.encode(enc))
sys.stdout.buffer.flush()
"""


@pytest.fixture
def ps_standin(tmp_path, monkeypatch):
    """`clipboard.PS_EXE` pointed at an executable that writes what
    powershell.exe writes, in the encoding it writes it."""
    body = tmp_path / "ps_standin.py"
    body.write_text(_PS_STANDIN, encoding="utf-8")
    # Named so that nothing in its argv says "powershell": conftest blocks
    # launching anything that does, and this is not Windows.
    exe = tmp_path / "ps51-standin"
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{body}" "$@"\n', encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(clipboard, "PS_EXE", str(exe))
    return exe


def test_the_ps_standin_writes_oem_bytes_unless_told_otherwise(ps_standin, monkeypatch):
    """The stand-in's premise, checked: the bytes for "José" in OEM 850 are
    not UTF-8, and a script that asks for UTF-8 gets it."""
    monkeypatch.setenv("FAKE_USERPROFILE", r"C:\Users\José")
    oem = subprocess.run(
        [str(ps_standin), "-NoProfile", "-Command", "$env:USERPROFILE"],
        capture_output=True,
        timeout=60,
    ).stdout
    assert oem == b"C:\\Users\\Jos\x82\r\n"
    with pytest.raises(UnicodeDecodeError):
        oem.decode("utf-8")
    utf8 = subprocess.run(
        [
            str(ps_standin),
            "-NoProfile",
            "-Command",
            "[Console]::OutputEncoding = [Text.Encoding]::UTF8; $env:USERPROFILE",
        ],
        capture_output=True,
        timeout=60,
    ).stdout
    assert utf8 == "C:\\Users\\José\r\n".encode("utf-8")


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="_win_userprofile decodes powershell.exe's OEM-code-page stdout as UTF-8 and "
    "swallows the error, so a non-ASCII Windows user name reads as 'no interop'",
)
def test_a_windows_profile_with_a_non_ascii_user_name_is_read(ps_standin, monkeypatch):
    with control():  # an ASCII user name
        monkeypatch.setenv("FAKE_USERPROFILE", r"C:\Users\ada")
        assert clipboard._win_userprofile() == r"C:\Users\ada"

    monkeypatch.setenv("FAKE_USERPROFILE", r"C:\Users\José")
    assert clipboard._win_userprofile() == r"C:\Users\José"


@pytest.mark.xfail(
    strict=True,
    raises=UnicodeDecodeError,
    reason="watch() decodes the watcher's OEM-code-page stdout as UTF-8, so one non-ASCII "
    "line (a localized Windows error) raises UnicodeDecodeError and kills the watcher",
)
def test_the_watcher_survives_a_line_of_localized_windows_text(
    ps_standin, monkeypatch, tmp_path, capsys
):
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(tmp_path / "staging"))
    monkeypatch.setattr(clipboard, "wsl_to_win", lambda p: str(p))

    with control():  # an English Windows
        monkeypatch.setenv(
            "FAKE_PS_LINES",
            "WATCH_START C:\\staging\r\nCLIPBOARD_UNREADABLE :: Access denied.\r\n",
        )
        assert clipboard.watch(max_hours=0.01, resolve=False, handback=False) == 0
        out = capsys.readouterr().out
        assert "  WATCH_START C:\\staging\n  CLIPBOARD_UNREADABLE :: Access denied.\n" in out

    # A French one: "Accès refusé."
    monkeypatch.setenv(
        "FAKE_PS_LINES", "WATCH_START C:\\staging\r\nCLIPBOARD_UNREADABLE :: Accès refusé.\r\n"
    )
    assert clipboard.watch(max_hours=0.01, resolve=False, handback=False) == 0
    out = capsys.readouterr().out
    assert "  WATCH_START C:\\staging\n  CLIPBOARD_UNREADABLE :: Accès refusé.\n" in out


# ===================================================== a non-UTF-8 locale

_IN_ASCII_LOCALE = textwrap.dedent(
    r"""
    import json, locale, os, sys
    from pathlib import Path

    out = {"preferred": locale.getpreferredencoding(False)}
    tmp = Path(sys.argv[1])

    # The premise: this interpreter's default text encoding cannot write
    # "Müller", so any open() that leaves the encoding to the locale fails.
    try:
        (tmp / "default.txt").open("w").write("Müller")
        out["default_open"] = "wrote"
    except UnicodeEncodeError:
        out["default_open"] = "UnicodeEncodeError"

    from PIL import Image
    from figcite import provenance, store

    rec = provenance.Record(
        sha256="ab" * 32,
        citation="Müller, J. & Ångström, K. (2020) “Ωmega” — a test.",
        short_cite="Müller & Ångström 2020",
        authors=["Müller, J.", "Ångström, K."],
        captured_local="2026-11-01T01:30:00-05:00",
        confirmed=True,
    )
    store.put(rec)
    out["manifest"] = [r.citation for r in store.iter_records()]

    img = tmp / "fig.png"
    Image.new("RGB", (8, 8), (1, 2, 3)).save(img)
    provenance.write_sidecar(img, rec)
    out["sidecar"] = provenance.read_sidecar(img).short_cite

    dst = tmp / "tagged.png"
    provenance.embed(img, dst, rec)
    out["embedded"] = provenance.read_embedded(dst.read_bytes()).citation

    print(json.dumps(out))
    """
)


def test_the_store_and_sidecars_round_trip_non_ascii_under_an_ascii_locale(tmp_path):
    """A second interpreter in the C locale with coercion and UTF-8 mode off:
    the default text encoding is ASCII there, as it is under a cron job or a
    service with no LANG on an older system."""
    home = tmp_path / "home"
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("LC_", "LANG", "PYTHON")) and k != "LANGUAGE"
    }
    env.update(
        LC_ALL="C",
        PYTHONCOERCECLOCALE="0",
        PYTHONUTF8="0",
        PYTHONPATH=str(Path(__file__).resolve().parents[1]),
        FIGCITE_HOME=str(home),
    )
    script = tmp_path / "in_ascii_locale.py"
    script.write_text(_IN_ASCII_LOCALE, encoding="utf-8")  # source is UTF-8 in any locale
    r = subprocess.run(
        [sys.executable, str(script), str(tmp_path)],
        env=env,
        capture_output=True,
        timeout=120,
    )
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    got = json.loads(r.stdout)

    # The premise holds, so this test could fail: the locale's encoding is
    # ASCII and an open() without an encoding raises on "Müller".
    assert got["preferred"] in ("ANSI_X3.4-1968", "ascii", "US-ASCII")
    assert got["default_open"] == "UnicodeEncodeError"

    cite = "Müller, J. & Ångström, K. (2020) “Ωmega” — a test."
    assert got["manifest"] == [cite]
    assert got["sidecar"] == "Müller & Ångström 2020"
    assert got["embedded"] == cite
    # The manifest on disk is UTF-8, whatever the locale was.
    line = (home / "manifest.jsonl").read_bytes().splitlines()[0]
    assert "Ångström".encode("utf-8") in line
