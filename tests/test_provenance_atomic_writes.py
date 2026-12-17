"""`embed` and `write_sidecar` replace their file whole, or leave it as it was.

Both opened the destination for writing -- truncating it -- before the new
content existed: `write_sidecar` serialised the record after `open(p, "w")`,
and Pillow opens its output before it encodes. A failure in between left the
old file as zero bytes, which reads as "no record" (a sidecar) or as a
destroyed figure (an image, the source itself when `-o` names it).
"""

from __future__ import annotations

import gc
import os
import sys
import warnings
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image

from figcite import provenance
from figcite.provenance import (
    Record,
    embed,
    read_embedded,
    read_sidecar,
    sidecar_path,
    write_sidecar,
)


def _figure(mode: str = "RGB") -> Image.Image:
    im = Image.effect_noise((48, 40), 60).convert("RGB")
    if mode == "RGBA":
        im.putalpha(Image.linear_gradient("L").resize(im.size))
        return im
    if mode == "P+transparency":
        p = im.convert("P")
        p.info["transparency"] = 0
        return p
    return im.convert(mode)


# ----------------------------------------------------------------- sidecar


def test_a_sidecar_write_that_fails_leaves_the_previous_sidecar_whole(tmp_path):
    """`source_detail` is free-form; a value json cannot encode raised
    TypeError after the old record was already truncated away."""
    img = tmp_path / "fig.png"
    good = Record(citation="Harris et al. 2020", doi="10.1038/s41586-020-2649-2")
    write_sidecar(img, good)
    assert read_sidecar(img) == good  # positive control

    with pytest.raises(TypeError, match="not JSON serializable"):
        write_sidecar(img, Record(citation="new", source_detail={"when": datetime(2026, 1, 1)}))
    assert read_sidecar(img) == good
    assert sorted(p.name for p in tmp_path.iterdir()) == ["fig.png.figcite.json"]


def test_a_sidecar_write_cut_off_midway_leaves_the_previous_sidecar_whole(tmp_path, monkeypatch):
    """A write that fails after the new bytes exist (a full disk at the
    rename) leaves neither half a record nor a stray temporary file."""
    img = tmp_path / "fig.png"
    good = Record(citation="Harris et al. 2020")
    write_sidecar(img, good)

    real_replace = os.replace

    def full_disk(a, b):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(provenance.os, "replace", full_disk)
    with pytest.raises(OSError, match="No space left"):
        write_sidecar(img, Record(citation="new"))
    assert read_sidecar(img) == good
    assert sorted(p.name for p in tmp_path.iterdir()) == ["fig.png.figcite.json"]

    monkeypatch.setattr(provenance.os, "replace", real_replace)
    write_sidecar(img, Record(citation="new"))
    assert read_sidecar(img).citation == "new"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_a_replaced_sidecar_keeps_its_permissions_and_a_new_one_follows_the_umask(tmp_path):
    img = tmp_path / "fig.png"
    old = os.umask(0o022)
    try:
        write_sidecar(img, Record(citation="a"))
    finally:
        os.umask(old)
    assert os.stat(sidecar_path(img)).st_mode & 0o777 == 0o644
    os.chmod(sidecar_path(img), 0o640)
    write_sidecar(img, Record(citation="b"))
    assert read_sidecar(img).citation == "b"
    assert os.stat(sidecar_path(img)).st_mode & 0o777 == 0o640


def test_the_sidecar_holds_exactly_the_records_json(tmp_path):
    rec = Record(citation="Müller 2020", authors=["Müller, A"])
    p = write_sidecar(tmp_path / "x.png", rec)
    assert p == sidecar_path(tmp_path / "x.png")
    assert Path(p).read_bytes() == rec.to_json().encode("utf-8")


# ------------------------------------------------------------------- embed


@pytest.mark.parametrize("mode", ["RGBA", "P+transparency"])
def test_a_refused_embed_leaves_the_file_at_its_destination(tmp_path, mode):
    """JPEG has no alpha, so a transparent figure bound for a .jpg name is
    refused (dropping the alpha is what turned transparent figures black).
    Pillow opened the destination for writing before refusing, so an
    existing file at that name was left as zero bytes."""
    # GIF keeps a palette with a transparent index; WebP stores RGBA.
    src = tmp_path / ("t.gif" if mode.startswith("P") else "t.webp")
    _figure(mode).save(src)
    dst = tmp_path / "existing.jpg"
    _figure().save(dst, "JPEG")
    before = dst.read_bytes()

    with pytest.raises(OSError, match="JPEG"):
        embed(src, dst, Record(citation="x"))
    assert dst.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["existing.jpg", src.name]

    # Positive control: the same image bound for a PNG name keeps its alpha.
    out = embed(src, tmp_path / "ok.png", Record(citation="x"))
    with Image.open(tmp_path / "ok.png") as im:
        assert "A" in im.getbands() or "transparency" in im.info
    assert out.sha256 == provenance.sha256_bytes((tmp_path / "ok.png").read_bytes())


def test_embed_over_its_own_source_rewrites_it_in_place(tmp_path):
    """`finalize` documents `-o` naming the source: embed rewrites it."""
    src = tmp_path / "fig.png"
    _figure().save(src)
    rec = embed(src, src, Record(citation="Harris et al. 2020"))
    blob = src.read_bytes()
    assert read_embedded(blob).citation == "Harris et al. 2020"
    assert rec.sha256 == provenance.sha256_bytes(blob)
    assert rec.dhash == provenance.dhash_bytes(blob)
    assert read_sidecar(src) == rec
    assert sorted(p.name for p in tmp_path.iterdir()) == ["fig.png", "fig.png.figcite.json"]


def test_embed_closes_every_file_it_opens(tmp_path):
    """`blob = open(dst, "rb").read()` left its handle to the garbage
    collector: a ResourceWarning on every embed, and on Windows an open
    handle blocks deleting or replacing the file."""
    src = tmp_path / "a.webp"
    _figure().save(src)
    gc.collect()  # what earlier tests left unclosed is theirs, not embed's
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        for name in ("o.png", "o.jpg", "o.webp"):
            embed(src, tmp_path / name, Record(citation="x"))
        gc.collect()
    leaks = [
        str(w.message)
        for w in caught
        if issubclass(w.category, ResourceWarning) and str(tmp_path) in str(w.message)
    ]
    assert leaks == []
    assert read_embedded((tmp_path / "o.png").read_bytes()).citation == "x"
    assert read_embedded((tmp_path / "o.jpg").read_bytes()).citation == "x"
