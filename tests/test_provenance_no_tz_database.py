"""`import figcite` where Python has no time zone database.

`LOCAL_TZ = ZoneInfo("America/New_York")` ran at import. Windows Python
ships no tz database (zoneinfo falls back to the `tzdata` package, which
figcite does not depend on), so the import raised ZoneInfoNotFoundError
there -- and the README says everything but the clipboard watcher "runs
anywhere". Driven in a real interpreter, with the database made unreachable
the way it is on Windows: no TZPATH, no tzdata.
"""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime
from pathlib import Path

from figcite import provenance

REPO = Path(__file__).resolve().parent.parent

_NO_DATABASE = (
    "import sys, zoneinfo\n"
    "sys.modules['tzdata'] = None\n"
    "zoneinfo.reset_tzpath(to=[])\n"
    "try:\n"
    "    zoneinfo.ZoneInfo('America/New_York')\n"
    "except zoneinfo.ZoneInfoNotFoundError:\n"
    "    pass\n"
    "else:\n"
    "    raise SystemExit('the tz database is still reachable')\n"
)


def _run(code: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", _NO_DATABASE + code],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_figcite_imports_and_stamps_a_capture_with_no_tz_database():
    out = _run(
        "from datetime import datetime\n"
        "import figcite\n"
        "from figcite.provenance import now_stamps\n"
        "u, loc = now_stamps()\n"
        "a, b = datetime.fromisoformat(u), datetime.fromisoformat(loc)\n"
        "assert a == b and a.utcoffset().total_seconds() == 0, (u, loc)\n"
        "assert b.utcoffset() is not None, loc\n"
        "print('ok')\n"
    )
    assert out.returncode == 0, out.stderr[-1500:]
    assert out.stdout.strip() == "ok"


def test_captured_local_is_new_york_time_where_the_database_exists():
    """Positive control: with tz data present the local stamp is unchanged."""
    assert provenance.LOCAL_TZ is not None
    assert str(provenance.LOCAL_TZ) == "America/New_York"
    u, loc = provenance.now_stamps()
    a, b = datetime.fromisoformat(u), datetime.fromisoformat(loc)
    assert a == b
    assert b.utcoffset() == b.astimezone(provenance.LOCAL_TZ).utcoffset()
    assert b.utcoffset().total_seconds() / 3600 in (-5.0, -4.0)
