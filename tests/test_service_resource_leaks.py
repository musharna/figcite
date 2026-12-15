"""`thumbnail` and `whereis` close what they open.

Both run inside `figcite ui`'s long-lived server process, once per request:

  - `thumbnail` opened the image with `Image.open` and never closed it.
    Pillow closes a single-frame PNG once it is loaded, which is why no test
    saw it, but keeps a multi-frame file (an animated GIF, a TIFF stack)
    open, so each preview of one held a descriptor until the collector ran.
  - `whereis` opened the real sqlite corpus with `corpus.connect()` and
    dropped the connection, on the early return over an empty corpus and on
    the full search alike. Python 3.13 names it: "unclosed database".

Each test drives the real boundary (Pillow on a real file, sqlite on a real
index) and reads the ResourceWarning the interpreter raises for a leak,
after a collection, in the same test as the result the call must still give.
"""

from __future__ import annotations

import gc
import io
import json
import warnings

from PIL import Image

from figcite import corpus, service, session_tabs


def _resource_warnings(fn):
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        result = fn()
        gc.collect()
    return result, [str(w.message) for w in seen if issubclass(w.category, ResourceWarning)]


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

    (blob, mime), leaked = _resource_warnings(lambda: service.thumbnail("staged:clip-1.png"))

    assert leaked == []
    out = Image.open(io.BytesIO(blob))
    assert (mime, out.format, out.size, out.getpixel((0, 0))) == (
        "image/png",
        "PNG",
        (40, 20),
        (255, 0, 0),
    )


def test_whereis_closes_the_corpus_it_opened(tmp_path, monkeypatch):
    monkeypatch.setattr(session_tabs, "tab_candidates", lambda path=None: [])
    q = tmp_path / "q.png"
    Image.new("RGB", (32, 32), (90, 10, 10)).save(q)

    res, leaked = _resource_warnings(lambda: service.whereis(str(q)))
    assert leaked == []
    assert res["verdict"] == "could-not-decide" and res["matches"] == []

    conn = corpus.connect()
    corpus.upsert(
        conn,
        corpus.FigureRow("PMC1", "10.1/x", "Figure 1", "c", "CC BY", "", "0f" * 8, 32, 32, ""),
    )
    conn.close()
    res, leaked = _resource_warnings(lambda: service.whereis(str(q)))
    assert leaked == []
    assert res["verdict"] in {"no-match", "could-not-decide"}
    assert res["reason"] != "the corpus is empty"
