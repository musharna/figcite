"""How `service` turns an opaque ref into a record or a file, compared exactly.

A ref is the only address a front end has: "filed:<sha256>", "sha:<sha256>"
or "staged:<png name>", and from the web UI it is a string a browser sent.
Each lookup here must find exactly the record or file the ref names, refuse
anything else with a `KeyError` that says which ref, and never let a ref with
extra text on either side reach a real record.

mutmut left survivors in each lookup (issue #19): `_filed_record` 5,
`dismiss` 4, `_raw_staged` 4, `_resolve_ref_to_path` 6, `_library_path_for`
3 and `thumbnail` 2. The tests before these looked up refs that were there
and refs that were nothing like them, so a lookup that split the ref at every
colon (and so accepted "filed:<sha>:anything") or at the last one (and so
accepted "filed:filed:<sha>"), a bare sha with no prefix, and every refusal's
message went unread.

Every test that asserts a refusal also asserts, in the same test, that the
ref it was derived from is accepted.
"""

from __future__ import annotations

import pytest

from figcite import service, store
from figcite.provenance import Record

SHA = "3c" * 32


def _filed(**kw) -> Record:
    rec = Record(
        sha256=SHA,
        dhash="0f" * 8,
        source_kind="clipboard",
        confirmed=False,
        source_detail={"clipboard_capture": {"process": "firefox"}},
        **kw,
    )
    store.put(rec)
    return rec


# ------------------------------------------------------------ _filed_record


@pytest.mark.parametrize(
    "bad",
    [
        f"filed:{SHA}:x",  # a split at every colon reads the sha out of this
        f"filed:filed:{SHA}",  # a split at the last colon reads the sha out of this
        f"filed:{SHA[:-1]}",
        f"filed:{SHA}0",
    ],
)
def test_filed_record_takes_exactly_the_text_after_the_first_colon(bad):
    _filed()

    with pytest.raises(KeyError) as e:
        service._filed_record(bad)
    assert e.value.args == (f"no filed record {bad!r}",)

    # Positive control: the ref it was made from names the record.
    assert service._filed_record(f"filed:{SHA}").sha256 == SHA
    assert service._filed_record(f"sha:{SHA}").sha256 == SHA


def test_filed_record_takes_a_bare_sha_with_no_prefix():
    """No colon at all: the whole ref is the sha. `figcite dismiss --undo`
    hands the service whatever the user typed."""
    _filed()

    assert service._filed_record(SHA).sha256 == SHA

    with pytest.raises(KeyError) as e:
        service._filed_record("3c" * 31)
    assert e.value.args == (f"no filed record {'3c' * 31!r}",)


def test_dismiss_and_undismiss_reach_the_record_through_each_spelling():
    _filed()

    rec = service.dismiss(SHA, reason="  a blank region  ")
    assert (rec.sha256, rec.dismissed) == (SHA, "a blank region")
    assert store.get(SHA).dismissed == "a blank region"

    rec = service.undismiss(f"filed:{SHA}")
    assert (rec.sha256, rec.dismissed) == (SHA, "")
    assert store.get(SHA).dismissed == ""

    with pytest.raises(KeyError) as e:
        service.dismiss(f"filed:{SHA}:x", reason="blank")
    assert e.value.args == (f"no filed record 'filed:{SHA}:x'",)
    assert store.get(SHA).dismissed == ""


# ------------------------------------------------------------------ dismiss


def test_dismiss_refuses_an_empty_reason_with_its_message():
    _filed()

    for reason in ("", "   ", None):
        with pytest.raises(ValueError) as e:
            service.dismiss(f"filed:{SHA}", reason=reason)
        assert e.value.args == ("a dismissal needs a reason: say why this is not attributable",)
    assert store.get(SHA).dismissed == ""

    assert service.dismiss(f"filed:{SHA}", reason="x").dismissed == "x"


@pytest.mark.parametrize(
    "citation,doi,shown",
    [
        ("Okafor 2019", "10.1/okafor", "'Okafor 2019'"),  # the citation, when there is one
        ("", "10.1/okafor", "'10.1/okafor'"),  # else the DOI
    ],
)
def test_dismiss_refuses_a_confirmed_record_and_names_what_was_accepted(citation, doi, shown):
    """The message names the citation someone accepted, so they can see what
    a dismissal would have thrown away."""
    _filed()
    store.put(
        Record(
            sha256=SHA,
            dhash="0f" * 8,
            source_kind="clipboard",
            confirmed=True,
            citation=citation,
            doi=doi,
        )
    )

    with pytest.raises(ValueError) as e:
        service.dismiss(f"filed:{SHA}", reason="oops")
    assert e.value.args == (
        f"filed:{SHA} is already confirmed as {shown}; "
        "dismissing it would discard a citation someone accepted",
    )
    assert store.get(SHA).dismissed == ""

    # Positive control: unconfirmed again, the same call dismisses it.
    _filed()
    assert service.dismiss(f"filed:{SHA}", reason="oops").dismissed == "oops"


# -------------------------------------------------------------- _raw_staged


def _staging(tmp_path, monkeypatch, *names):
    import json

    from PIL import Image

    staging = tmp_path / "staging"
    staging.mkdir(exist_ok=True)
    for name in names:
        png = staging / name
        Image.new("RGB", (6, 4), (200, 40, 40)).save(png)
        (staging / (name[:-4] + ".pending.json")).write_text(
            json.dumps({"png": str(png), "capture": {"process": name}, "inference": {}}),
            encoding="utf-8",
        )
    monkeypatch.setattr(service.clipboard, "staging_dirs", lambda: (None, staging))
    return staging


@pytest.mark.parametrize(
    "bad",
    [
        "staged:clip-2.png:x",  # a split at every colon reads clip-2.png out of this
        "staged:staged:clip-2.png",  # a split at the last colon reads clip-2.png out of this
        "staged:clip-2",
        "staged:",
    ],
)
def test_raw_staged_takes_exactly_the_name_after_the_first_colon(tmp_path, monkeypatch, bad):
    staging = _staging(tmp_path, monkeypatch, "clip-1.png", "clip-2.png")

    with pytest.raises(KeyError) as e:
        service._raw_staged(bad)
    assert e.value.args == (f"no staged capture {bad!r}",)

    # Positive control: the ref it was made from names that capture, whole.
    assert service._raw_staged("staged:clip-2.png") == {
        "png": str(staging / "clip-2.png"),
        "capture": {"process": "clip-2.png"},
        "inference": {},
    }


# ---------------------------------------------------------------- thumbnail


def test_a_thumbnail_is_an_rgb_png_scaled_to_fit(tmp_path, monkeypatch):
    """Whatever the capture's mode, the preview is plain RGB: an RGBA snip's
    alpha channel is dropped, not carried into the preview PNG. (Opaque, so
    the pixel compares exactly: resampling premultiplies a translucent one.)"""
    import io

    from PIL import Image

    staging = _staging(tmp_path, monkeypatch, "clip-1.png")
    Image.new("RGBA", (960, 480), (10, 20, 30, 255)).save(staging / "clip-1.png")

    blob, mime = service.thumbnail("staged:clip-1.png")
    im = Image.open(io.BytesIO(blob))
    assert (mime, im.format, im.mode, im.size) == ("image/png", "PNG", "RGB", (480, 240))
    assert im.getpixel((0, 0)) == (10, 20, 30)

    blob, _ = service.thumbnail("staged:clip-1.png", max_px=100)
    assert Image.open(io.BytesIO(blob)).size == (100, 50)

    with pytest.raises(KeyError) as e:
        service.thumbnail("staged:clip-9.png")
    assert e.value.args == ("no staged capture 'staged:clip-9.png'",)


# ---------------------------------------------------- _resolve_ref_to_path


def _in_library(sha, name="okafor-2019--fig2.png", **record):
    """A library image and the sidecar `provenance.embed` would write for it."""
    from PIL import Image

    from figcite.provenance import write_sidecar

    store.LIBRARY.mkdir(parents=True, exist_ok=True)
    img = store.LIBRARY / name
    Image.new("RGB", (8, 6), (0, 90, 0)).save(img)
    rec = Record(sha256=sha, dhash="0f" * 8, source_kind="pdf-crop", confirmed=True, **record)
    write_sidecar(img, rec)
    store.put(rec)
    return img


def test_a_filed_or_sha_ref_resolves_to_the_library_file_its_sidecar_names():
    """The record itself stores no path; the sidecar carrying its sha is the
    only pointer to the file."""
    _in_library("11" * 32, name="other.png")
    img = _in_library(SHA)

    assert service._resolve_ref_to_path(f"filed:{SHA}") == img
    assert service._resolve_ref_to_path(f"sha:{SHA}") == img


@pytest.mark.parametrize(
    "bad",
    [
        f"filed:{SHA}:x",  # a split at every colon reads SHA out of this
        f"sha:{SHA}:x",
        f"sha:sha:{SHA}",  # a split at the last colon reads SHA out of this
        f"filed:filed:{SHA}",
    ],
)
def test_a_ref_with_more_than_the_sha_names_no_record(bad):
    img = _in_library(SHA)

    with pytest.raises(KeyError) as e:
        service._resolve_ref_to_path(bad)
    assert e.value.args == (f"no manifest record {bad!r}",)

    assert service._resolve_ref_to_path(f"sha:{SHA}") == img


@pytest.mark.parametrize("bad", [SHA, f"library:{SHA}", "", "staged", "Filed:" + SHA])
def test_a_ref_of_no_known_kind_is_refused_by_name(bad):
    """No prefix, an unknown one, or one in the wrong case: none is guessed at."""
    img = _in_library(SHA)

    with pytest.raises(KeyError) as e:
        service._resolve_ref_to_path(bad)
    assert e.value.args == (f"unrecognized ref {bad!r}",)

    assert service._resolve_ref_to_path(f"filed:{SHA}") == img


def test_a_registered_figure_resolves_to_the_file_it_was_registered_from(tmp_path):
    """`figcite register` records a figure without copying it, so there is
    no library file; the path its record stores is the answer, while that
    file exists, and LibraryFileMissing once it does not."""
    from PIL import Image

    original = tmp_path / "project" / "fig2.png"
    original.parent.mkdir()
    Image.new("RGB", (8, 6), (0, 0, 90)).save(original)
    store.put(
        Record(
            sha256=SHA,
            dhash="0f" * 8,
            source_kind="generated",
            confirmed=True,
            source_detail={"original_file": str(original)},
        )
    )

    assert service._resolve_ref_to_path(f"sha:{SHA}") == original

    original.unlink()
    with pytest.raises(service.LibraryFileMissing) as e:
        service._resolve_ref_to_path(f"sha:{SHA}")
    assert e.value.args == (
        f"manifest has a record for sha256={SHA!r} but no library file carries it",
    )


# ------------------------------------------------------- _library_path_for

_READ_IN_C_LOCALE = """
import json, locale, sys
from pathlib import Path
from figcite import service, store
store.LIBRARY = Path(sys.argv[1])
try:
    found = str(service._library_path_for(sys.argv[2]))
except service.LibraryFileMissing as e:
    found = "missing: " + str(e)
print(json.dumps({"encoding": locale.getencoding(), "utf8_mode": sys.flags.utf8_mode, "found": found}))
"""


def test_a_sidecar_is_read_as_utf8_whatever_the_locale(tmp_path):
    """`provenance` writes a sidecar as UTF-8 without escaping (ensure_ascii
    off), so a citation with an accent puts non-ASCII bytes in it. Read in
    the locale's codec, a C locale's ASCII fails on them, the sidecar is
    skipped, and a figure that is in the library reads as missing.

    mutmut follows only this process, so the same lookup is made here first;
    the second Python, under a C locale with UTF-8 mode off, runs the same
    code mutmut has switched in (it inherits the environment and runs from
    the tree under test).
    """
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path

    img = _in_library(SHA, citation="Bergström, K. (2021). Root hair patterning.")
    assert "ö".encode() in Path(str(img) + ".figcite.json").read_bytes()
    assert service._library_path_for(SHA) == img

    root = Path(service.__file__).resolve().parents[1]
    env = {
        **os.environ,
        "LC_ALL": "C",
        "LANG": "C",
        "PYTHONUTF8": "0",
        "PYTHONCOERCECLOCALE": "0",
        "PYTHONPATH": str(root),
    }
    out = subprocess.run(
        [sys.executable, "-c", _READ_IN_C_LOCALE, str(store.LIBRARY), SHA],
        env=env,
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got["encoding"].lower() not in ("utf-8", "utf8"), "the child really read in UTF-8"
    assert got["utf8_mode"] == 0, got
    assert got["found"] == str(img), got


def test_a_sha_no_sidecar_carries_is_missing_by_name():
    img = _in_library(SHA)
    store.LIBRARY.joinpath("broken.png.figcite.json").write_text("{not json", encoding="utf-8")

    with pytest.raises(service.LibraryFileMissing) as e:
        service._library_path_for("22" * 32)
    assert e.value.args == (
        f"manifest has a record for sha256={'22' * 32!r} but no library file carries it",
    )

    assert service._library_path_for(SHA) == img
