"""Exact-value contract for how `figcite.store` makes its folders and writes
its manifest (issue #19, the `figcite.store` mutation sweep).

Each test compares the folders, bytes or message whole, so a mutant that
changes a flag, a mode, a separator or the refusal's wording changes the
answer. The encoding is checked in a second Python under a C locale with
UTF-8 mode off, because every test here otherwise runs in a UTF-8 process,
where `encoding=None` and `encoding="utf-8"` cannot be told apart.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from figcite import store
from figcite.provenance import Record

# ------------------------------------------------------------------ _ensure


def test_ensure_makes_every_folder_under_missing_parents_and_can_run_again(tmp_path, monkeypatch):
    """`parents=True` and `exist_ok=True` on each of the three `mkdir`s.

    `FIGCITE_HOME` and `FIGCITE_LIBRARY` can name folders whose parents do
    not exist yet (a fresh machine, a library on a new drive), and `_ensure`
    runs before every write, so it must create the parents and must not
    fail the second time. Each folder sits under its own missing parents
    here, so no `mkdir` gets its parent made by another.
    """
    home = tmp_path / "a" / "b" / "home"
    staging = tmp_path / "c" / "d" / "staging"
    library = tmp_path / "e" / "f" / "library"
    monkeypatch.setattr(store, "DATA_DIR", home)
    monkeypatch.setattr(store, "STAGING", staging)
    monkeypatch.setattr(store, "LIBRARY", library)

    assert store._ensure() is None
    assert store._ensure() is None  # the second call finds all three in place

    made = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    assert made == [
        "a",
        "a/b",
        "a/b/home",
        "c",
        "c/d",
        "c/d/staging",
        "e",
        "e/f",
        "e/f/library",
    ]
    assert all(p.is_dir() for p in tmp_path.rglob("*"))


# ---------------------------------------------------------------------- put


def test_put_refuses_a_record_with_no_sha256_by_message_and_appends_one_line_per_record():
    """The refusal's wording, and the manifest as bytes.

    A record without a sha256 can never be looked up again, so `put`
    refuses it before anything is created. A real record is appended as its
    JSON and one newline, and a second record is appended after it, not
    written over it: the manifest is the file's whole history.
    """
    with pytest.raises(ValueError) as refused:
        store.put(Record(doi="10.1/no-sha"))
    assert str(refused.value) == "refusing to store a record with no sha256"
    assert not store.MANIFEST.exists()
    assert not store.DATA_DIR.exists()  # refused before `_ensure` ran

    first = Record(sha256="a" * 64, doi="10.1/first", citation="Gómez (2020) — Ökologie")
    second = Record(sha256="b" * 64, doi="10.1/second")
    assert store.put(first) is None
    assert store.put(second) is None

    assert store.MANIFEST.read_bytes() == (
        first.to_json().encode("utf-8") + b"\n" + second.to_json().encode("utf-8") + b"\n"
    )
    assert sorted(p.name for p in store.DATA_DIR.iterdir()) == [
        "library",
        "manifest.jsonl",
        "staging",
    ]


# ------------------------------------------- a second Python, under a C locale

_DRIVER = r"""
import json, locale, sys
from figcite import store
from figcite.provenance import Record

if sys.argv[1] == "put":
    store.put(Record.from_dict(json.loads(sys.argv[2])))
    out = None
else:
    out = [json.loads(r.to_json()) for r in store.iter_records()]
print(json.dumps({
    "encoding": locale.getpreferredencoding(False),
    "utf8_mode": sys.flags.utf8_mode,
    "records": out,
}))
"""


def under_ascii_locale(home: Path, *args: str) -> dict:
    """Run the driver against this checkout's `figcite` (under mutmut, the
    mutated copy, with the same mutant active) in a C locale with UTF-8 mode
    off, with `FIGCITE_HOME` at `home`: the locale a bare container or a
    Windows code page gives."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LC_", "PYTHON"))}
    env.pop("FIGCITE_LIBRARY", None)
    env.update(
        LANG="C",
        LC_ALL="C",
        PYTHONUTF8="0",
        PYTHONCOERCECLOCALE="0",
        PYTHONPATH=str(Path(store.__file__).resolve().parents[1]),
        FIGCITE_HOME=str(home),
    )
    # The timeout is only a hang guard; the driver touches no network.
    done = subprocess.run(
        [sys.executable, "-c", _DRIVER, *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, f"the driver failed:\n{done.stderr}"
    out = json.loads(done.stdout)
    # The control that this ran where it matters.
    assert out["utf8_mode"] == 0
    assert "utf" not in out["encoding"].lower().replace("-", ""), out["encoding"]
    return out


ACCENTED = Record(
    sha256="c" * 64,
    doi="10.1234/x",
    citation="Gómez, J. & Müller, Ö. (2020). Ökologie — 5: 1–9.",
    authors=["Gómez, J", "Müller, Ö"],
    confirmed=True,
)


def test_put_writes_utf8_whatever_the_locale(tmp_path):
    """`encoding=None` and no encoding: in a C locale they write ASCII,
    which cannot hold `ó`, so `put` raises and the capture is never filed.

    Written there, the manifest is the record's JSON in UTF-8, byte for
    byte, exactly what this process writes for the same record.
    """
    expected = ACCENTED.to_json().encode("utf-8") + b"\n"

    # In this process (which mutmut traces), the same call and bytes.
    store.put(Record.from_dict(json.loads(ACCENTED.to_json())))
    assert store.MANIFEST.read_bytes() == expected

    home = tmp_path / "c-locale-home"
    # argv is ASCII-escaped JSON: a C-locale child decodes raw non-ASCII
    # argv into surrogates, which would test the driver, not `put`.
    under_ascii_locale(home, "put", json.dumps(json.loads(ACCENTED.to_json())))
    assert (home / "manifest.jsonl").read_bytes() == expected
