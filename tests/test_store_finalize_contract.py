"""Exact-value contract for `store.finalize_into_library`, the one
definition of "tagged and filed" shared by the watcher's auto-confirm path
(issue #19, the `figcite.store` mutation sweep).

Each test files a real image through the real `embed`, then compares the
returned path, the library's listing and the manifest whole, so a mutant
that changes the name's slug, cut, stamp, fallbacks or suffix, or where
the file goes, changes the answer.
"""

from __future__ import annotations

import pytest
from PIL import Image

from figcite import store
from figcite.provenance import Record, read_sidecar, sha256_file


def _image(path, fmt: str = "PNG"):
    im = Image.new("RGB", (48, 32))
    im.putdata([(x * 5, y * 7, (x * y) % 256) for y in range(32) for x in range(48)])
    im.save(path, fmt)
    return path


LONG_DOI = "10.1000/" + "a" * 80

CASES = [
    pytest.param(
        # Every run of characters outside [A-Za-z0-9._-] becomes one "-", and
        # the dashes that leaves at either end are stripped, but nothing
        # else: the X at the end is part of the DOI. A positive UTC offset
        # is cut off with the 19 characters of date and time.
        dict(doi="(10.1000/XyZ.1-X)", short_cite="Ng 2020"),
        "2026-07-04T21:05:09+09:00",
        "capture.PNG",
        "PNG",
        "10.1000-XyZ.1-X--20260704T210509.png",
        id="doi-slug-stripped-and-stamped",
    ),
    pytest.param(
        # The DOI's slug is cut to 60 characters.
        dict(doi=LONG_DOI),
        "2026-07-04T12:05:09-04:00",
        "capture.png",
        "PNG",
        ("10.1000-" + "a" * 80)[:60] + "--20260704T120509.png",
        id="long-doi-cut-at-60",
    ),
    pytest.param(
        # No DOI: the short citation names it.
        dict(short_cite="Harris et al. 2020"),
        "2026-07-04T12:05:09-04:00",
        "capture.png",
        "PNG",
        "Harris-et-al.-2020--20260704T120509.png",
        id="short-cite",
    ),
    pytest.param(
        # No DOI, no citation, and a file name with no letter the slug keeps:
        # "image", and "na" for a record with no capture time.
        dict(),
        "",
        "图表.png",
        "PNG",
        "image--na.png",
        id="nothing-to-name-it-by",
    ),
    pytest.param(
        # A source with no suffix is filed as .png.
        dict(short_cite="Ng 2020"),
        "2026-07-04T12:05:09-04:00",
        "capture",
        "PNG",
        "Ng-2020--20260704T120509.png",
        id="no-suffix",
    ),
    pytest.param(
        # A JPEG keeps its suffix, lower-cased.
        dict(short_cite="Ng 2020"),
        "2026-07-04T12:05:09-04:00",
        "photo.JPG",
        "JPEG",
        "Ng-2020--20260704T120509.jpg",
        id="jpeg",
    ),
]


@pytest.mark.parametrize(("fields", "captured_local", "src_name", "fmt", "expected"), CASES)
def test_a_capture_is_filed_in_the_library_under_its_exact_name(
    tmp_path, fields, captured_local, src_name, fmt, expected
):
    src = _image(tmp_path / src_name, fmt)
    rec = Record(captured_local=captured_local, confirmed=True, **fields)

    dest = store.finalize_into_library(str(src), rec)

    assert dest == store.LIBRARY / expected
    assert sorted(p.name for p in store.LIBRARY.iterdir()) == [
        expected,
        expected + ".figcite.json",
    ]
    filed = list(store.iter_records())
    assert [(r.sha256, r.doi, r.short_cite, r.captured_local) for r in filed] == [
        (sha256_file(dest), fields.get("doi"), fields.get("short_cite", ""), captured_local)
    ]
    assert read_sidecar(dest) == filed[0]
    assert src.exists()  # filed as a copy; the capture itself is left alone


def test_an_explicit_out_path_is_written_and_returned_and_the_library_left_empty(tmp_path):
    """`dest = _P(out)`. `figcite tag --out` names the file itself; the
    library is still made (it is where the store lives) but holds nothing."""
    src = _image(tmp_path / "capture.png")
    out = tmp_path / "slides" / "fig1.png"
    out.parent.mkdir()
    rec = Record(doi="10.1/x", captured_local="2026-07-04T12:05:09-04:00", confirmed=True)

    dest = store.finalize_into_library(src, rec, out=str(out))

    assert dest == out
    assert sorted(p.name for p in out.parent.iterdir()) == ["fig1.png", "fig1.png.figcite.json"]
    assert list(store.LIBRARY.iterdir()) == []
    assert [(r.sha256, r.doi) for r in store.iter_records()] == [(sha256_file(out), "10.1/x")]
