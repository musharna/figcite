r"""`clipboard.list_pending`: every capture in staging that is waiting for a human.

It returns each `<base>.pending.json` that `enrich` wrote, in name order, then
each staged `clip-*.png` that has no pending file yet (the watcher died
before enriching it), marked `unenriched`. `figcite pending` lists these.

Issue #19: the nightly mutation run left 5 of its 34 mutants alive: no test
compared an unenriched entry whole, put an unreadable pending file ahead of a
good one, or read one in a locale that is not UTF-8.
"""

from __future__ import annotations

import io
import json

import pytest

from figcite import clipboard

WIN = r"C:\Users\Ágnes\.figcite\staging"


@pytest.fixture
def staging(tmp_path, monkeypatch):
    folder = tmp_path / "staging"
    monkeypatch.setattr(clipboard, "staging_dirs", lambda: (WIN, folder))
    return folder


def _pending(folder, base, title):
    doc = {
        "png": f"{folder}/{base}.png",
        "capture": {"process": "firefox", "title": title},
        "inference": {"kind": "clipboard-from-web", "doi": None},
    }
    (folder / f"{base}.png").write_bytes(b"\x89PNG stand-in")
    (folder / f"{base}.pending.json").write_text(
        json.dumps(doc, ensure_ascii=False), encoding="utf-8"
    )
    return doc


def test_pending_files_in_order_then_captures_never_enriched(staging):
    staging.mkdir()
    # Sorts first and cannot be read: skipped, and the search goes on.
    (staging / "clip-0-broken.pending.json").write_text("{", encoding="utf-8")
    b = _pending(staging, "clip-2-b", "Árbol — Mozilla Firefox")
    a = _pending(staging, "clip-1-a", "A conserved ARF-DNA interface")
    (staging / "clip-3-raw.png").write_bytes(b"\x89PNG stand-in")
    (staging / "notes.png").write_bytes(b"not a capture")

    assert clipboard.list_pending() == [
        a,
        b,
        # The broken file's capture was never written, so it is not listed.
        {
            "png": str(staging / "clip-3-raw.png"),
            "capture": {},
            "inference": {"kind": "unenriched"},
        },
    ]


def test_no_staging_folder_is_an_empty_list(staging):
    assert clipboard.list_pending() == []
    # Positive control: the same folder, once made and holding a capture.
    staging.mkdir()
    (staging / "clip-1.png").write_bytes(b"\x89PNG stand-in")
    assert clipboard.list_pending() == [
        {"png": str(staging / "clip-1.png"), "capture": {}, "inference": {"kind": "unenriched"}}
    ]


def test_a_pending_file_is_read_as_utf_8_whatever_the_locale(staging, monkeypatch):
    r"""`enrich` writes UTF-8. "Á" is C3 81 in UTF-8, and 0x81 has no
    character in Windows-1252, so read in that locale's encoding the file
    fails to decode and the capture drops out of `figcite pending`. pathlib
    asks `io.text_encoding` what an unnamed encoding means, so the locale is
    modelled there."""
    staging.mkdir()
    monkeypatch.setattr(io, "text_encoding", lambda encoding, stacklevel=2: encoding or "cp1252")
    probe = staging / "probe.txt"
    probe.write_bytes("Á".encode("utf-8"))
    with pytest.raises(UnicodeDecodeError):
        probe.read_text()
    probe.unlink()

    doc = _pending(staging, "clip-1", "Árbol — Mozilla Firefox")
    assert clipboard.list_pending() == [doc]
