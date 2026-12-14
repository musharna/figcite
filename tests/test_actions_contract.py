"""`figcite._actions`, compared whole: the slug, the library path, the filing
and the Record every capture path builds.

Issue #19: the nightly mutation run left `library_dest` 7, `slug` 6 and
`record_for` 1 mutant alive. The tests that reached this module stubbed
`record_for` out, or read a library path back only through the name the
code under test had just built, so no slug of a title with capitals, a
leading `X` or 61 characters, no file name of a record with no DOI, no
citation, no capture time or a source with no suffix, and no Record of the
manual arm was compared with a value written down.

Each function is driven over the real `store` (pointed at `tmp_path`) and
the real `provenance.embed`; `record_for`'s DOI arm is driven once through a
stand-in bound to `record_from_doi`'s real signature, and once through the
real `record_from_doi`, `fetch_work` and `throttled_get` with the network
replaced at `requests`' transport adapter. 10.5555 is CrossRef's example
prefix.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from figcite import _actions, store
from figcite.provenance import Record

STAMPS = ("2026-12-09T15:04:05+00:00", "2026-12-09T10:04:05-05:00")


@pytest.fixture
def library(monkeypatch, tmp_path):
    """The real store, in a folder of this test's own that does not exist yet."""
    home = tmp_path / "home"
    monkeypatch.setattr(store, "DATA_DIR", home)
    monkeypatch.setattr(store, "MANIFEST", home / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", home / "staging")
    monkeypatch.setattr(store, "LIBRARY", tmp_path / "lib")
    return tmp_path / "lib"


# ---------------------------------------------------------------- slug


@pytest.mark.parametrize(
    "text, want",
    [
        # Every run of characters outside [A-Za-z0-9._-] is one hyphen, and
        # capitals and lower case both stay.
        ("Smith & Jones: Fig 2/b?", "Smith-Jones-Fig-2-b"),
        ("10.5555/ABC.def_g-1", "10.5555-ABC.def_g-1"),
        # Hyphens at either end go, and only hyphens: an `X` is a letter.
        ("--Xenopus  laevis--", "Xenopus-laevis"),
        ("X-ray (X)", "X-ray-X"),
        # Nothing usable, or nothing at all, is "image".
        ("Müller", "M-ller"),
        ("ÄÖÜ", "image"),
        ("---", "image"),
        ("", "image"),
        (None, "image"),
    ],
)
def test_slug_keeps_the_safe_characters_and_joins_the_rest_with_one_hyphen(text, want):
    assert _actions.slug(text) == want


def test_slug_cuts_at_sixty_characters_unless_told_otherwise():
    """Called with no length, the cut is 60; a length passed is the cut."""
    assert _actions.slug("a" * 59 + "bcd") == "a" * 59 + "b"
    assert _actions.slug("a" * 60) == "a" * 60
    assert _actions.slug("abcdef", 3) == "abc"
    # The cut comes after the ends are trimmed, and a cut that leaves
    # nothing is still "image".
    assert _actions.slug("--abcdef", 2) == "ab"
    assert _actions.slug("abc", 0) == "image"


# ---------------------------------------------------------------- library_dest


def _rec(**kw: Any) -> Record:
    return Record(**kw)


@pytest.mark.parametrize(
    "rec, src, want",
    [
        # The DOI names the file even when there is a citation too.
        (
            _rec(
                doi="10.5555/Fig.2020",
                short_cite="Harris et al. 2020",
                captured_local=STAMPS[1],
            ),
            "capture.PNG",
            "10.5555-Fig.2020--20261209T100405.png",
        ),
        # No DOI: the short citation.
        (
            _rec(short_cite="Harris et al. 2020", captured_local=STAMPS[1]),
            "capture.Jpg",
            "Harris-et-al.-2020--20261209T100405.jpg",
        ),
        # Neither: the source file's own stem.
        (
            _rec(captured_local=STAMPS[1]),
            "clip 7.jpeg",
            "clip-7--20261209T100405.jpeg",
        ),
        # The offset east of UTC is cut off with the rest, its `+` included
        # (west of UTC, its `-` would go with the date's hyphens anyway).
        (
            _rec(short_cite="Lee 2019", captured_local="2026-12-09T16:04:05+01:00"),
            "a.png",
            "Lee-2019--20261209T160405.png",
        ),
        # No capture time: "na". No suffix: ".png".
        (_rec(short_cite="Lee 2019"), "clip", "Lee-2019--na.png"),
        # A capture time without seconds is cut short, not padded.
        (
            _rec(short_cite="Lee 2019", captured_local="2026-12-09T10:04"),
            "a.gif",
            "Lee-2019--20261209T1004.gif",
        ),
    ],
)
def test_library_dest_names_the_file_from_the_record(library, rec, src, want):
    got = _actions.library_dest(rec, Path(src))
    assert got == library / want
    # The folders the file goes into exist once the name is handed out.
    assert library.is_dir() and store.STAGING.is_dir() and store.DATA_DIR.is_dir()
