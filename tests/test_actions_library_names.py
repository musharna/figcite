"""`_actions.finalize` never files one image over another.

A library file is named `<slug>--<local capture time to the second><ext>`.
That name is not unique: two figures from one paper filed within the same
second share it (`for f in fig*.png; do figcite tag "$f" --doi ...; done`
with CrossRef answering from its cache, or two quick Confirms in `figcite
ui`), and so do two figures filed an hour apart across a daylight-saving
fall-back, because the stamp keeps the local clock and drops its offset.
`finalize` wrote the second image over the first. The manifest still held
both records, so `figcite list` showed two filed figures while the library
held one, and the first record's sidecar, the only pointer from its sha to a
file, was overwritten too.

And a filing that failed after the image was written (the manifest append
refused: disk full, a read-only data folder) left the image and its sidecar
in the library with no record, where `clipboard._filed_copy_of` reads the
sidecar as a filed copy.

Driven over the real `store` (in `tmp_path`) and the real `embed`.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from PIL import Image

from figcite import _actions, service, store
from figcite.provenance import Record, read_embedded, sha256_bytes

LOCAL = "2026-12-09T10:04:05-05:00"


@pytest.fixture
def library(monkeypatch, tmp_path):
    home = tmp_path / "home"
    monkeypatch.setattr(store, "DATA_DIR", home)
    monkeypatch.setattr(store, "MANIFEST", home / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", home / "staging")
    monkeypatch.setattr(store, "LIBRARY", tmp_path / "lib")
    return tmp_path / "lib"


def _image(path: Path, colour, fmt: str = "PNG") -> Path:
    Image.new("RGB", (24, 16), colour).save(path, fmt)
    return path


def _manifest() -> list[dict]:
    return [json.loads(line) for line in store.MANIFEST.read_text(encoding="utf-8").splitlines()]


def _names(library: Path) -> list[str]:
    return sorted(p.name for p in library.iterdir())


def test_two_images_filed_under_one_name_are_both_kept(library, tmp_path):
    srcs = [
        _image(tmp_path / "fig1.png", (200, 30, 30)),
        _image(tmp_path / "fig2.png", (30, 30, 200)),
        _image(tmp_path / "fig3.png", (30, 200, 30)),
    ]
    recs = [Record(doi="10.5555/fig", captured_local=LOCAL) for _ in srcs]

    got = [_actions.finalize(s, r, None) for s, r in zip(srcs, recs)]

    # The first keeps the name it always had; the later ones are numbered.
    assert got == [
        library / "10.5555-fig--20261209T100405.png",
        library / "10.5555-fig--20261209T100405-2.png",
        library / "10.5555-fig--20261209T100405-3.png",
    ]
    assert _names(library) == sorted(
        [p.name for p in got] + [p.name + ".figcite.json" for p in got]
    )
    # Each file holds its own pixels and the record filed for it, and each
    # record in the manifest leads back to its own file.
    for src, rec, path in zip(srcs, recs, got):
        blob = path.read_bytes()
        assert rec.sha256 == sha256_bytes(blob)
        assert Image.open(path).getpixel((0, 0)) == Image.open(src).getpixel((0, 0))
        assert read_embedded(blob).sha256 == rec.sha256
        assert service._library_path_for(rec.sha256) == path
    assert [m["sha256"] for m in _manifest()] == [r.sha256 for r in recs]
    assert len({r.sha256 for r in recs}) == 3


def test_the_hour_a_clock_goes_back_does_not_reuse_a_name(library, tmp_path):
    """01:30 EDT and 01:30 EST are an hour apart and print the same local time."""
    first = _image(tmp_path / "a.png", (200, 30, 30))
    second = _image(tmp_path / "b.png", (30, 30, 200))
    edt = Record(short_cite="Lee 2019", captured_local="2026-11-01T01:30:00-04:00")
    est = Record(short_cite="Lee 2019", captured_local="2026-11-01T01:30:00-05:00")

    a = _actions.finalize(first, edt, None)
    b = _actions.finalize(second, est, None)

    assert (a.name, b.name) == ("Lee-2019--20261101T013000.png", "Lee-2019--20261101T013000-2.png")
    assert sha256_bytes(a.read_bytes()) == edt.sha256
    assert sha256_bytes(b.read_bytes()) == est.sha256


def test_a_converted_image_claims_the_name_it_is_written_under(library, tmp_path):
    """A WebP is filed as a PNG, so the name that must be free is the PNG's:
    one filed PNG and two WebPs, all for one figure and second, are three files."""
    png = _image(tmp_path / "fig.png", (200, 30, 30))
    webp1 = _image(tmp_path / "fig1.webp", (30, 30, 200), "WEBP")
    webp2 = _image(tmp_path / "fig2.webp", (30, 200, 30), "WEBP")
    recs = [Record(doi="10.5555/w", captured_local=LOCAL) for _ in range(3)]

    got = [_actions.finalize(s, r, None) for s, r in zip((png, webp1, webp2), recs)]

    assert [p.name for p in got] == [
        "10.5555-w--20261209T100405.png",
        "10.5555-w--20261209T100405-2.png",
        "10.5555-w--20261209T100405-3.png",
    ]
    for rec, path in zip(recs, got):
        assert Image.open(path).format == "PNG"
        assert sha256_bytes(path.read_bytes()) == rec.sha256
    # No .webp name was left behind, empty or otherwise.
    assert not any(n.endswith(".webp") for n in _names(library))


def test_filings_racing_for_one_name_each_get_their_own(library, tmp_path):
    """The name is claimed by creating the file, not by looking first: eight
    threads filing at once for one name end with eight files."""
    srcs = [_image(tmp_path / f"f{i}.png", (i * 30, 10, 10)) for i in range(8)]
    recs = [Record(doi="10.5555/race", captured_local=LOCAL) for _ in srcs]
    start = threading.Barrier(len(srcs))
    got: list[Path] = [Path()] * len(srcs)
    errors: list[BaseException] = []

    def run(i: int) -> None:
        start.wait()
        try:
            got[i] = _actions.finalize(srcs[i], recs[i], None)
        except BaseException as e:  # reported below, not swallowed
            errors.append(e)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(srcs))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert len(set(got)) == len(srcs)
    for rec, path in zip(recs, got):
        assert sha256_bytes(path.read_bytes()) == rec.sha256


def test_out_still_writes_where_it_is_told(library, tmp_path):
    """`-o` names the user's own file: a file already there is replaced, as
    before; numbering is only for names figcite makes up."""
    out = _image(tmp_path / "mine.png", (1, 2, 3))
    src = _image(tmp_path / "capture.png", (200, 30, 30))
    rec = Record(doi="10.5555/out", captured_local=LOCAL)

    assert _actions.finalize(src, rec, str(out)) == out
    assert sha256_bytes(out.read_bytes()) == rec.sha256
    assert list(library.iterdir()) == []


def test_a_filing_that_fails_leaves_nothing_in_the_library(library, tmp_path, monkeypatch):
    src = _image(tmp_path / "capture.png", (200, 30, 30))

    def refused(rec):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(store, "put", refused)
    with pytest.raises(OSError, match="No space left on device"):
        _actions.finalize(src, Record(doi="10.5555/full", captured_local=LOCAL), None)

    # Neither the image nor its sidecar: a sidecar with no record behind it
    # reads as a filed copy to `clipboard._filed_copy_of`.
    assert _names(library) == []
    assert not store.MANIFEST.exists()

    # Positive control: the same filing, once the manifest takes it, lands
    # under the plain name the failed one had claimed.
    monkeypatch.undo()
    monkeypatch.setattr(store, "DATA_DIR", tmp_path / "home")
    monkeypatch.setattr(store, "MANIFEST", tmp_path / "home" / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", tmp_path / "home" / "staging")
    monkeypatch.setattr(store, "LIBRARY", library)
    rec = Record(doi="10.5555/full", captured_local=LOCAL)
    got = _actions.finalize(src, rec, None)
    assert got == library / "10.5555-full--20261209T100405.png"
    assert _names(library) == [got.name, got.name + ".figcite.json"]
    assert [m["sha256"] for m in _manifest()] == [rec.sha256]


def test_a_failed_write_does_not_hold_a_name(library, tmp_path, monkeypatch):
    """The name is claimed before the image is written; if writing fails the
    claim goes too, or every later filing for that second would skip it."""
    src = _image(tmp_path / "capture.png", (200, 30, 30))
    real_embed = _actions.embed

    def broken(src, dst, rec):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(_actions, "embed", broken)
    with pytest.raises(OSError, match="Input/output error"):
        _actions.finalize(src, Record(doi="10.5555/io", captured_local=LOCAL), None)
    assert _names(library) == []

    monkeypatch.setattr(_actions, "embed", real_embed)
    rec = Record(doi="10.5555/io", captured_local=LOCAL)
    assert _actions.finalize(src, rec, None) == library / "10.5555-io--20261209T100405.png"


def test_a_failure_does_not_touch_a_file_already_filed(library, tmp_path, monkeypatch):
    """Cleaning up after a failed filing removes only what that filing made."""
    src = _image(tmp_path / "capture.png", (200, 30, 30))
    first = Record(doi="10.5555/keep", captured_local=LOCAL)
    kept = _actions.finalize(src, first, None)
    before = sorted((p.name, p.read_bytes()) for p in library.iterdir())

    def refused(rec):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(store, "put", refused)
    other = _image(tmp_path / "other.png", (30, 30, 200))
    with pytest.raises(OSError, match="No space left on device"):
        _actions.finalize(other, Record(doi="10.5555/keep", captured_local=LOCAL), None)

    assert sorted((p.name, p.read_bytes()) for p in library.iterdir()) == before
    assert sha256_bytes(kept.read_bytes()) == first.sha256
