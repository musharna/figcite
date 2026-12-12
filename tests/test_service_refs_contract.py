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
