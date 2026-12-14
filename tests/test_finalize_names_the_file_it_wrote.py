"""`_actions.finalize` returns the path of the file it wrote.

`provenance.embed` keeps a PNG or a JPEG where it was asked to write it,
and writes any other format (WebP, GIF, TIFF, BMP) as a PNG next to that
name, because only those two formats carry the record. `finalize` returned
the name it asked for, so `figcite tag figure.webp` printed
`tagged -> …/<slug>--<stamp>.webp`, a file that does not exist, and the same
for `-o mine.webp` (found while killing `library_dest`'s suffix mutants,
issue #19). The file and its sidecar were written; only the name handed back
was wrong.

Everything here is real: the store (pointed at `tmp_path`), `embed`, and the
CLI's `tag` with a typed citation, which asks no network.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from figcite import _actions, cli, store
from figcite.provenance import Record, sha256_bytes

LOCAL = "2026-12-09T10:04:05-05:00"
NAME = "Lee-2019--20261209T100405"


@pytest.fixture
def library(monkeypatch, tmp_path):
    home = tmp_path / "home"
    monkeypatch.setattr(store, "DATA_DIR", home)
    monkeypatch.setattr(store, "MANIFEST", home / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", home / "staging")
    monkeypatch.setattr(store, "LIBRARY", tmp_path / "lib")
    return tmp_path / "lib"


def _image(path: Path, fmt: str) -> Path:
    Image.new("RGB", (24, 16), (40, 120, 200)).save(path, fmt)
    return path


def _filed(got: Path, rec: Record) -> None:
    """`got` is the file written: it holds the bytes the record was filed under."""
    assert got.is_file()
    assert sha256_bytes(got.read_bytes()) == rec.sha256
    assert Path(str(got) + ".figcite.json").read_text(encoding="utf-8") == rec.to_json()


@pytest.mark.parametrize(
    "name, fmt, want",
    [
        # Converted: the file written is a PNG beside the name asked for.
        ("fig.webp", "WEBP", NAME + ".png"),
        ("fig.gif", "GIF", NAME + ".png"),
        ("fig.tif", "TIFF", NAME + ".png"),
        ("fig.bmp", "BMP", NAME + ".png"),
        # Kept: a PNG or JPEG is written under the name asked for.
        ("fig.png", "PNG", NAME + ".png"),
        ("fig.JPG", "JPEG", NAME + ".jpg"),
        ("fig.jpeg", "JPEG", NAME + ".jpeg"),
    ],
)
def test_the_library_path_returned_is_the_file_written(library, tmp_path, name, fmt, want):
    src = _image(tmp_path / name, fmt)
    rec = Record(short_cite="Lee 2019", captured_local=LOCAL)

    got = _actions.finalize(src, rec, None)

    assert got == library / want
    _filed(got, rec)
    assert sorted(p.name for p in library.iterdir()) == [want, want + ".figcite.json"]


@pytest.mark.parametrize(
    "src_name, fmt, out_name, want",
    [
        # A WebP asked to go to `mine.webp` goes to `mine.png`.
        ("fig.webp", "WEBP", "mine.webp", "mine.png"),
        ("fig.tif", "TIFF", "mine", "mine.png"),
        # The format decides as well as the name: PNG or JPEG bytes stay
        # under whatever name `-o` gave, as they always did.
        ("fig.png", "PNG", "mine.tif", "mine.tif"),
        ("fig.jpg", "JPEG", "mine.webp", "mine.webp"),
        # And a name that says PNG or JPEG keeps a converted format there.
        ("fig.webp", "WEBP", "mine.PNG", "mine.PNG"),
        ("fig.webp", "WEBP", "mine.jpg", "mine.jpg"),
        ("fig.tif", "TIFF", "mine.Jpeg", "mine.Jpeg"),
    ],
)
def test_the_out_path_returned_is_the_file_written(
    library, tmp_path, src_name, fmt, out_name, want
):
    src = _image(tmp_path / src_name, fmt)
    out = tmp_path / "out"
    out.mkdir()
    rec = Record(short_cite="Lee 2019", captured_local=LOCAL)

    got = _actions.finalize(src, rec, str(out / out_name))

    assert got == out / want
    _filed(got, rec)
    assert sorted(p.name for p in out.iterdir()) == [want, want + ".figcite.json"]


def test_tag_prints_the_file_it_wrote(library, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(_actions, "now_stamps", lambda: ("2026-12-09T15:04:05+00:00", LOCAL))
    webp = _image(tmp_path / "fig.webp", "WEBP")
    png = _image(tmp_path / "fig.png", "PNG")

    assert cli.main(["tag", str(webp), "--cite", "Lee 2019"]) == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert cli.main(["tag", str(png), "--cite", "Lee 2019", "-o", str(tmp_path / "o.png")]) == 0
    second = capsys.readouterr().out.splitlines()[0]

    assert first == f"tagged -> {library / (NAME + '.png')}"
    assert (library / (NAME + ".png")).is_file()
    assert second == f"tagged -> {tmp_path / 'o.png'}"
    assert (tmp_path / "o.png").is_file()
