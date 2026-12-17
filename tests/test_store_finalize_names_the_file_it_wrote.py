"""`store.finalize_into_library` returns the path of the file it wrote.

Its docstring says it "Returns the final path". `provenance.embed` keeps a
PNG or a JPEG where it was asked to write it, and writes any other format
(WebP, GIF, TIFF, BMP) as a PNG next to that name, because only those two
formats carry the record. `finalize_into_library` returned the name it
asked for, so a WebP was filed as `<slug>--<stamp>.png` and reported as
`<slug>--<stamp>.webp`, a file that does not exist. `_actions.finalize`
had the same bug and was fixed for it (LESSONS.md, 2026-12-14), which
noted that this copy of the code "still has it".

Everything here is real: the store (the conftest's private one), `embed`,
and the image files, and each returned path is checked against the bytes
the manifest filed it under.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from figcite import store
from figcite.provenance import Record, sha256_bytes

LOCAL = "2026-12-09T10:04:05-05:00"
NAME = "Lee-2019--20261209T100405"


def _image(path: Path, fmt: str) -> Path:
    Image.new("RGB", (24, 16), (40, 120, 200)).save(path, fmt)
    return path


def _filed(got: Path) -> None:
    """`got` is the file written, and the manifest's one record names its bytes."""
    assert got.is_file()
    (rec,) = store.iter_records()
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
        # Positive control: a PNG or JPEG is written under the name asked for.
        ("fig.png", "PNG", NAME + ".png"),
        ("fig.JPG", "JPEG", NAME + ".jpg"),
        ("fig.jpeg", "JPEG", NAME + ".jpeg"),
    ],
)
def test_the_library_path_returned_is_the_file_written(tmp_path, name, fmt, want):
    src = _image(tmp_path / name, fmt)

    got = store.finalize_into_library(str(src), Record(short_cite="Lee 2019", captured_local=LOCAL))

    assert got == store.LIBRARY / want
    _filed(got)
    assert sorted(p.name for p in store.LIBRARY.iterdir()) == [want, want + ".figcite.json"]


@pytest.mark.parametrize(
    "src_name, fmt, out_name, want",
    [
        # A WebP asked to go to `mine.webp` goes to `mine.png`.
        ("fig.webp", "WEBP", "mine.webp", "mine.png"),
        ("fig.tif", "TIFF", "mine", "mine.png"),
        # Positive control: PNG or JPEG bytes stay under the name given,
        # and so does a converted format sent to a name that says PNG/JPEG.
        ("fig.png", "PNG", "mine.tif", "mine.tif"),
        ("fig.jpg", "JPEG", "mine.webp", "mine.webp"),
        ("fig.webp", "WEBP", "mine.PNG", "mine.PNG"),
    ],
)
def test_the_out_path_returned_is_the_file_written(tmp_path, src_name, fmt, out_name, want):
    src = _image(tmp_path / src_name, fmt)
    out = tmp_path / "out"
    out.mkdir()

    got = store.finalize_into_library(
        src, Record(short_cite="Lee 2019", captured_local=LOCAL), out=out / out_name
    )

    assert got == out / want
    _filed(got)
    assert sorted(p.name for p in out.iterdir()) == [want, want + ".figcite.json"]
