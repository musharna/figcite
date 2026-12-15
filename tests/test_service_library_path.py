"""`_library_path_for`: a sidecar is an answer only if it is a record of a file
that is there.

The library is an ordinary folder a user can tidy by hand. Two states of it
broke the lookup that `thumbnail`, `whereis` and `duplicates` all go through:

  - a sidecar that parses but is not a JSON object (`[]`, a number, `null`)
    raised AttributeError on `.get`, so every lookup that sorted past it --
    every thumbnail of a filed figure named after it -- failed, though the
    loop already skips a sidecar it cannot parse;
  - a sidecar left behind after its image was deleted was returned as the
    answer, so `thumbnail` raised a bare FileNotFoundError out of Pillow
    (`LibraryFileMissing` exists so that never happens: the web answers it
    410, not 500), a second, real copy of the same figure further down was
    never found, and a registered figure never fell back to its original.

`_library_path_for` reads the sidecars in sorted order, so the names below
put the bad sidecar ahead of the good one.
"""

from __future__ import annotations

import io

import pytest
from PIL import Image

from figcite import service, store
from figcite.provenance import Record, write_sidecar

SHA = "5e" * 32


def _library_image(name, sha, *, image=True):
    store.LIBRARY.mkdir(parents=True, exist_ok=True)
    img = store.LIBRARY / name
    if image:
        Image.new("RGB", (8, 8), (9, 9, 9)).save(img)
    write_sidecar(img, Record(sha256=sha))
    return img


@pytest.mark.parametrize("body", ["[]", "3", '"a string"', "null", '[{"sha256": "x"}]'])
def test_a_sidecar_that_is_not_an_object_is_passed_over(body):
    store.LIBRARY.mkdir(parents=True, exist_ok=True)
    (store.LIBRARY / "a-odd.png.figcite.json").write_text(body, encoding="utf-8")
    real = _library_image("b-real.png", SHA)

    assert service._library_path_for(SHA) == real


def test_a_sidecar_whose_image_is_gone_is_not_an_answer():
    _library_image("a-gone.png", SHA, image=False)
    real = _library_image("b-real.png", SHA)
    assert service._library_path_for(SHA) == real

    real.unlink()
    with pytest.raises(service.LibraryFileMissing) as e:
        service._library_path_for(SHA)
    assert e.value.args == (
        f"manifest has a record for sha256={SHA!r} but no library file carries it",
    )


def test_a_thumbnail_of_a_record_whose_library_image_is_gone(tmp_path):
    """The record is real, the bytes are not: LibraryFileMissing, and a
    registered figure still falls back to the original its record names."""
    store.put(Record(sha256=SHA, source_kind="clipboard"))
    _library_image("gone.png", SHA, image=False)
    with pytest.raises(service.LibraryFileMissing):
        service.thumbnail(f"filed:{SHA}")

    original = tmp_path / "fig.png"
    Image.new("RGB", (20, 10), (1, 2, 3)).save(original)
    store.put(
        Record(sha256=SHA, source_kind="generated", source_detail={"original_file": str(original)})
    )
    blob, _ = service.thumbnail(f"filed:{SHA}")
    assert Image.open(io.BytesIO(blob)).size == (20, 10)
