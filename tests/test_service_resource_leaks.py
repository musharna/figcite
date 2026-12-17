"""`thumbnail` and `whereis` close what they open.

Both run inside `figcite ui`'s long-lived server process, once per request:

  - `thumbnail` opened the image with `Image.open` and never closed it.
    Pillow closes a single-frame PNG once it is loaded, which is why no test
    saw it, but keeps a multi-frame file (an animated GIF, a TIFF stack)
    open, so each preview of one held a descriptor until the collector ran.
  - `whereis` opened the real sqlite corpus and dropped the connection, on
    the early return over an empty corpus and on the full search alike.

Each test wraps the REAL opener (Pillow's `Image.open`, `corpus.connect` and
so sqlite) and asserts that the very objects it returned are closed when the
call returns. An earlier version counted every ResourceWarning a
`gc.collect()` released; that also counted connections other tests had
leaked, so it failed in the equivalence registry's subprocess runs on
garbage that had nothing to do with these calls.
"""

from __future__ import annotations

import io
import json
import sqlite3

import pytest
from PIL import Image

from figcite import corpus, service, session_tabs


def _stage(tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir(exist_ok=True)
    png = staging / "clip-1.png"
    (staging / "clip-1.pending.json").write_text(
        json.dumps({"png": str(png), "capture": {}, "inference": {}}), encoding="utf-8"
    )
    monkeypatch.setattr(service.clipboard, "staging_dirs", lambda: (None, staging))
    return png


def test_a_thumbnail_closes_the_image_it_read(tmp_path, monkeypatch):
    png = _stage(tmp_path, monkeypatch)
    frames = [Image.new("RGB", (40, 20), c) for c in ("red", "blue")]
    frames[0].save(png, format="GIF", save_all=True, append_images=frames[1:])

    real_open = Image.open
    files = []

    def spy(*a, **kw):
        im = real_open(*a, **kw)
        files.append(im.fp)  # the file object Pillow opened, before any load
        return im

    monkeypatch.setattr(service.Image, "open", spy)

    blob, mime = service.thumbnail("staged:clip-1.png")

    assert len(files) == 1 and files[0] is not None
    assert files[0].closed
    out = Image.open(io.BytesIO(blob))
    assert (mime, out.format, out.size, out.getpixel((0, 0))) == (
        "image/png",
        "PNG",
        (40, 20),
        (255, 0, 0),
    )


def _closed(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError:  # "Cannot operate on a closed database."
        return True
    return False


def test_whereis_closes_the_corpus_it_opened(tmp_path, monkeypatch):
    monkeypatch.setattr(session_tabs, "tab_candidates", lambda path=None: [])
    q = tmp_path / "q.png"
    Image.new("RGB", (32, 32), (90, 10, 10)).save(q)

    real_connect = corpus.connect
    opened: list[sqlite3.Connection] = []

    def spy():
        conn = real_connect()
        opened.append(conn)
        return conn

    monkeypatch.setattr(corpus, "connect", spy)

    res = service.whereis(str(q))
    assert opened and all(_closed(c) for c in opened)
    assert res["verdict"] == "could-not-decide" and res["matches"] == []

    conn = real_connect()
    corpus.upsert(
        conn,
        corpus.FigureRow("PMC1", "10.1/x", "Figure 1", "c", "CC BY", "", "0f" * 8, 32, 32, ""),
    )
    conn.close()
    opened.clear()
    res = service.whereis(str(q))
    assert opened and all(_closed(c) for c in opened)
    assert res["verdict"] in {"no-match", "could-not-decide"}
    assert res["reason"] != "the corpus is empty"


@pytest.mark.parametrize("closer", ["thumbnail", "whereis"])
def test_the_closed_checks_can_tell_an_open_handle(tmp_path, closer):
    """Positive control for both predicates: an object left open reads open."""
    if closer == "thumbnail":
        p = tmp_path / "a.png"
        Image.new("RGB", (2, 2)).save(p)
        fh = open(p, "rb")
        assert not fh.closed
        fh.close()
        assert fh.closed
    else:
        conn = sqlite3.connect(tmp_path / "x.sqlite")
        assert not _closed(conn)
        conn.close()
        assert _closed(conn)
