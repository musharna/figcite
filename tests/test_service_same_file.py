"""One file, two names: `apply` and `confirm` ask the filesystem, not the spelling.

Both compared paths to decide whether two names are the same file:

  - `apply` promises never to overwrite its input and checked that with
    `Path.resolve()`, which sees through a symlink but not a hard link, nor
    a name in another case on a case-insensitive disk (a WSL `/mnt/c` path,
    where figcite is meant to run). With `force=True` the input was
    rewritten in place.
  - `confirm` deletes the staged PNG after filing it unless it IS the filed
    file, and decided that with `png != dest` on the paths as typed. An
    `out` naming the staged file by a relative path (`figcite confirm 0 -o
    clip-1.png`, run in the staging folder) was "another file", so the image
    just filed -- and recorded in the manifest -- was deleted.

A case-insensitive disk is not available here; a hard link is the same
failure through the same comparison, and is what these tests drive.
"""

from __future__ import annotations

import json
import os

import pytest
from PIL import Image
from pptx import Presentation

from figcite import service, store
from figcite.provenance import Record, now_stamps


def _deck(path):
    Presentation().save(path)
    return path


def test_apply_refuses_its_input_under_another_name(tmp_path):
    deck = _deck(tmp_path / "talk.pptx")
    before = deck.read_bytes()
    alias = tmp_path / "alias.pptx"
    os.link(deck, alias)

    with pytest.raises(ValueError) as e:
        service.apply(str(deck), str(alias), force=True)
    assert e.value.args == ("apply refuses to overwrite its input",)
    assert deck.read_bytes() == before

    # Positive control: a different, existing file is overwritten when asked,
    # and a fresh name is written without force.
    other = _deck(tmp_path / "other.pptx")
    os.utime(other, (0, 0))
    service.apply(str(deck), str(other), force=True)
    assert deck.read_bytes() == before and other.stat().st_mtime > 0
    service.apply(str(deck), str(tmp_path / "fresh.pptx"))
    assert (tmp_path / "fresh.pptx").is_file()


def _stage(tmp_path, monkeypatch, name):
    staging = tmp_path / "staging"
    staging.mkdir(exist_ok=True)
    png = staging / f"{name}.png"
    Image.new("RGB", (4, 4), (30, 90, 140)).save(png)
    (staging / f"{name}.pending.json").write_text(
        json.dumps({"png": str(png), "capture": {}, "inference": {}}), encoding="utf-8"
    )
    monkeypatch.setattr(service.clipboard, "staging_dirs", lambda: (None, staging))
    return png


def _record_for(doi, cite, url, *, confirmed, kind, detail, adapted_from=None, note=""):
    u, loc = now_stamps()
    return Record(
        doi=doi,
        source_kind=kind,
        source_detail=detail,
        captured_utc=u,
        captured_local=loc,
        confirmed=confirmed,
    )


def test_confirm_keeps_the_file_it_filed_when_out_names_the_capture(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "record_for", _record_for)
    png = _stage(tmp_path, monkeypatch, "clip-1")
    monkeypatch.chdir(png.parent)

    res = service.confirm("staged:clip-1.png", doi="10.1/x", out="clip-1.png")

    assert png.is_file() and res.path.resolve() == png
    assert not png.with_name("clip-1.pending.json").exists()
    assert store.all_records()[res.record.sha256].doi == "10.1/x"

    # Positive control: an `out` elsewhere still removes the staged copy.
    png2 = _stage(tmp_path, monkeypatch, "clip-2")
    res = service.confirm("staged:clip-2.png", doi="10.1/y", out=str(tmp_path / "kept.png"))
    assert not png2.exists() and not png2.with_name("clip-2.pending.json").exists()
    assert res.path.is_file()
