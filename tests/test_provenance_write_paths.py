"""The edges of provenance.py's write and read paths that the fix tests do not
reach: a symlinked destination, a directory that does not exist, a time zone
lookup that fails in-process, an EXIF block Pillow cannot parse, and
`sha256_file`.
"""

from __future__ import annotations

import hashlib
import json
import io
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfoNotFoundError

import pytest
from PIL import Image

from figcite import provenance
from figcite.provenance import (
    EXIF_IMAGE_DESCRIPTION,
    Record,
    embed,
    read_embedded,
    read_sidecar,
    sha256_bytes,
    sha256_file,
    sidecar_path,
    write_sidecar,
)


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_a_symlinked_sidecar_is_written_through_and_stays_a_link(tmp_path):
    """Truncating in place wrote through a symlink; a rename over the path
    would have replaced the link with a file. The target is what changes."""
    store = tmp_path / "store"
    store.mkdir()
    real = store / "real.json"
    img = tmp_path / "fig.png"
    write_sidecar(store / "seed.png", Record(citation="old"))
    os.replace(sidecar_path(store / "seed.png"), real)
    os.symlink(real, sidecar_path(img))
    assert read_sidecar(img).citation == "old"  # positive control: reads through

    write_sidecar(img, Record(citation="new"))
    assert os.path.islink(sidecar_path(img))
    assert read_sidecar(img).citation == "new"
    assert Record.from_dict(json.loads(real.read_text("utf-8"))).citation == "new"
    assert sorted(p.name for p in store.iterdir()) == ["real.json"]


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_a_symlinked_image_is_embedded_through_the_link(tmp_path):
    real = tmp_path / "real.png"
    Image.effect_noise((32, 24), 50).convert("RGB").save(real)
    link = tmp_path / "link.png"
    os.symlink(real, link)
    rec = embed(link, link, Record(citation="Harris 2020"))
    assert os.path.islink(link)
    assert read_embedded(real.read_bytes()).citation == "Harris 2020"
    assert rec.sha256 == sha256_bytes(real.read_bytes())


def test_writing_into_a_missing_directory_raises_and_leaves_nothing(tmp_path):
    """The failure is the one `open` gave before (FileNotFoundError), and no
    temporary file is left behind for a directory that does not exist."""
    with pytest.raises(FileNotFoundError):
        write_sidecar(tmp_path / "nope" / "fig.png", Record(citation="x"))
    assert list(tmp_path.iterdir()) == []
    write_sidecar(tmp_path / "fig.png", Record(citation="x"))  # positive control
    assert read_sidecar(tmp_path / "fig.png").citation == "x"


def test_a_missing_zone_falls_back_to_the_machines_own(monkeypatch):
    def no_zone(key):
        raise ZoneInfoNotFoundError(key)

    assert provenance._capture_zone() is not None  # positive control
    monkeypatch.setattr(provenance, "ZoneInfo", no_zone)
    assert provenance._capture_zone() is None
    monkeypatch.setattr(provenance, "LOCAL_TZ", None)
    u, loc = provenance.now_stamps()
    a, b = datetime.fromisoformat(u), datetime.fromisoformat(loc)
    assert a == b
    assert b.utcoffset() == datetime.now().astimezone().utcoffset()


def test_an_exif_block_pillow_cannot_parse_is_no_citation(monkeypatch):
    im = Image.effect_noise((32, 24), 50).convert("RGB")
    exif = im.getexif()
    exif[EXIF_IMAGE_DESCRIPTION] = b"Harris 2020"
    b = io.BytesIO()
    im.save(b, "JPEG", exif=exif.tobytes())
    assert read_embedded(b.getvalue()).citation == "Harris 2020"  # positive control

    def broken(self):
        raise SyntaxError("not a TIFF file")

    monkeypatch.setattr(Image.Image, "getexif", broken)
    assert read_embedded(b.getvalue()) is None


@pytest.mark.parametrize("data", [b"", b"x", os.urandom(1 << 20)])
def test_sha256_file_is_the_hash_of_the_files_bytes(tmp_path, data):
    p = tmp_path / "f.bin"
    p.write_bytes(data)
    assert sha256_file(p) == sha256_bytes(data) == hashlib.sha256(data).hexdigest()
    assert sha256_file(str(p)) == sha256_file(Path(p))
    with pytest.raises(FileNotFoundError):
        sha256_file(tmp_path / "missing.bin")
