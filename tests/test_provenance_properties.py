"""Property tests for figcite/provenance.py's invariants.

tests/test_property_fuzz.py already holds: a Record from any JSON is a Record
or a ValueError; read_embedded on short random bytes never raises; embed then
read gives the record back. These add the invariants that fuzz does not reach:
hamming is a metric, dhash has one width, a sidecar round-trips byte for byte,
a cut-short real image is a Record or None, display() says what it must, and
embed either writes a readable record or leaves the destination untouched.
"""

from __future__ import annotations

import io
import os
import tempfile
from pathlib import Path

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from PIL import Image

from figcite import provenance
from figcite.provenance import (
    Record,
    _exif_text,
    _replace_with,
    dhash_bytes,
    embed,
    hamming,
    read_embedded,
    read_sidecar,
    sha256_bytes,
    sidecar_path,
    write_sidecar,
)


def _fast(n: int):
    return settings(
        max_examples=n,
        derandomize=True,
        database=None,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
    )


HEX = "0123456789abcdef"


def _hashes(n: int):
    return st.text(alphabet=HEX + HEX.upper(), min_size=n, max_size=n)


# ------------------------------------------------------------------ hamming


@_fast(300)
@given(st.integers(1, 20).flatmap(lambda n: st.tuples(_hashes(n), _hashes(n), _hashes(n))))
def test_hamming_is_a_metric_on_equal_length_hex(abc):
    a, b, c = abc
    assert hamming(a, a) == 0
    assert hamming(a, a.upper()) == 0  # case is not a difference
    assert hamming(a, b) == hamming(b, a)
    assert 0 <= hamming(a, b) <= 4 * len(a)
    assert (hamming(a, b) == 0) == (a.lower() == b.lower())
    assert hamming(a, c) <= hamming(a, b) + hamming(b, c)


@_fast(300)
@given(st.text(max_size=20), st.text(max_size=20))
@example("ab", "abc")
@example("0x12", "0012")
@example(" 12", "012")
@example("１２", "12")  # full-width digits are not hex
def test_hamming_answers_999_exactly_when_it_cannot_compare(a, b):
    comparable = bool(a) and len(a) == len(b) and set(a + b) <= set(HEX + HEX.upper())
    d = hamming(a, b)
    if comparable:
        assert 0 <= d <= 4 * len(a)
    else:
        assert d == 999


# -------------------------------------------------------------------- dhash


def _image(seed: int, w: int, h: int, mode: str) -> Image.Image:
    return Image.effect_noise((w, h), 20 + seed % 80).convert(mode)


images = st.builds(
    _image,
    st.integers(0, 1000),
    st.integers(9, 120),
    st.integers(8, 120),
    st.sampled_from(["L", "RGB", "RGBA", "P", "CMYK", "I;16"]),
)


def _png(im: Image.Image) -> bytes:
    b = io.BytesIO()
    im.save(b, "PNG" if im.mode != "CMYK" else "TIFF")
    return b.getvalue()


@_fast(60)
@given(images, st.integers(1, 12))
def test_dhash_is_hex_of_one_width_and_survives_lossless_reencoding(im, size):
    blob = _png(im)
    h = dhash_bytes(blob, size)
    assert len(h) == (size * size + 3) // 4
    assert set(h) <= set(HEX)
    assert int(h, 16) < 2 ** (size * size)
    # Lossless re-encoding changes the bytes, never the hash.
    again = io.BytesIO()
    Image.open(io.BytesIO(blob)).save(again, "TIFF", compression="tiff_deflate")
    assert dhash_bytes(again.getvalue(), size) == h
    assert hamming(h, dhash_bytes(blob, size)) == 0


# ------------------------------------------------------------------ records

json_leaf = st.none() | st.booleans() | st.integers() | st.text(max_size=20)
json_value = st.recursive(
    json_leaf,
    lambda c: st.lists(c, max_size=3) | st.dictionaries(st.text(max_size=8), c, max_size=3),
    max_leaves=8,
)
opt_text = st.none() | st.text(max_size=30)

records = st.builds(
    Record,
    sha256=st.text(max_size=8),
    dhash=st.text(max_size=8),
    doi=opt_text,
    url=opt_text,
    citation=st.text(max_size=60),
    short_cite=st.text(max_size=20),
    authors=st.lists(st.text(max_size=15), max_size=3),
    year=st.none() | st.integers(-5000, 5000),
    title=st.text(max_size=30),
    license_url=opt_text,
    retracted=st.booleans(),
    adapted_from=opt_text,
    source_detail=st.dictionaries(st.text(max_size=8), json_value, max_size=3),
    captured_local=st.text(max_size=25),
    confirmed=st.booleans(),
    dismissed=st.text(max_size=10),
    note=st.text(max_size=20),
)


@_fast(150)
@given(records, st.booleans())
def test_a_sidecar_round_trips_any_record(rec, bom):
    with tempfile.TemporaryDirectory() as d:
        img = Path(d) / "fig.png"
        p = write_sidecar(img, rec)
        assert Path(p).read_bytes() == rec.to_json().encode("utf-8")
        assert read_sidecar(img) == rec
        if bom:
            Path(p).write_bytes(b"\xef\xbb\xbf" + Path(p).read_bytes())
            assert read_sidecar(img) == rec
        assert os.listdir(d) == ["fig.png.figcite.json"]


@_fast(200)
@given(records)
def test_display_says_what_the_record_is(rec):
    shown = rec.display()
    if rec.retracted:
        assert shown.startswith("RETRACTED — ")
    if not rec.confirmed:
        assert shown.endswith("  [UNCONFIRMED]")
    if rec.doi:
        assert rec.doi in shown
    if rec.adapted_from:
        assert f"[figure adapted from https://doi.org/{rec.adapted_from}]" in shown
    assert shown.strip()  # never empty, even for an empty record
    assert isinstance(rec.context_line(), str)
    assert rec.doi_url == (f"https://doi.org/{rec.doi}" if rec.doi else None)


@_fast(200)
@given(st.text(max_size=60).filter(lambda s: "\x00" not in s))
def test_exif_text_reads_back_what_embed_stores(s):
    """embed stores UTF-8 bytes; Pillow hands an ASCII tag back decoded as
    latin-1 and a BYTE/UNDEFINED tag back as the bytes. Both read as `s`."""
    stored = s.encode("utf-8")
    assert _exif_text(stored.decode("latin-1")) == s
    assert _exif_text(stored) == s
    assert _exif_text(stored + b"\x00") == s


@_fast(50)
@given(st.one_of(st.integers(), st.floats(allow_nan=False), st.none(), st.tuples(st.integers())))
def test_exif_text_of_a_value_that_is_not_text_is_empty(v):
    assert _exif_text(v) == ""


# -------------------------------------------------------------- read_embedded


def _embedded(fmt: str) -> bytes:
    with tempfile.TemporaryDirectory() as d:
        # The source in the target's own format: a PNG source keeps PNG even
        # under a .jpg name, and the JPEG path is the one under test here.
        src = Path(d) / f"src.{fmt}"
        Image.effect_noise((64, 48), 50).convert("RGB").save(src)
        dst = Path(d) / f"out.{fmt}"
        embed(src, dst, Record(citation="Harris et al. 2020", doi="10.1038/x"))
        blob = dst.read_bytes()
    assert Image.open(io.BytesIO(blob)).format == {"png": "PNG", "jpg": "JPEG"}[fmt]
    return blob


EMBEDDED = {fmt: _embedded(fmt) for fmt in ("png", "jpg")}


@_fast(150)
@given(st.sampled_from(sorted(EMBEDDED)), st.floats(0, 1))
@example("jpg", 0.9)
@example("png", 0.9)
def test_a_cut_short_embedded_image_is_a_record_of_its_bytes_or_none(fmt, keep):
    whole = EMBEDDED[fmt]
    blob = whole[: int(len(whole) * keep)]
    got = read_embedded(blob)
    if got is not None:
        assert got.sha256 == sha256_bytes(blob)
        assert got.dhash == dhash_bytes(blob)
    if blob == whole:
        assert got is not None and got.citation == "Harris et al. 2020"


# ---------------------------------------------------------- writes and embed


@_fast(100)
@given(st.binary(max_size=2000), st.none() | st.binary(max_size=200))
def test_replace_with_leaves_exactly_the_new_bytes_and_nothing_else(data, before):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "f.bin")
        if before is not None:
            Path(p).write_bytes(before)
        _replace_with(p, data)
        assert Path(p).read_bytes() == data
        assert os.listdir(d) == ["f.bin"]


MODES = ["1", "L", "LA", "P", "P+t", "RGB", "RGBA", "CMYK", "I", "I;16", "F"]
SOURCES = {"png": "PNG", "jpg": "JPEG", "gif": "GIF", "tif": "TIFF", "webp": "WEBP"}


def _source(mode: str) -> Image.Image:
    im = Image.effect_noise((40, 30), 50)
    if mode == "P+t":
        p = im.convert("P")
        p.info["transparency"] = 3
        return p
    im = im.convert(mode)
    if "A" in mode:
        im.putalpha(Image.linear_gradient("L").resize(im.size))
    return im


@_fast(120)
@given(st.sampled_from(MODES), st.sampled_from(sorted(SOURCES)), st.sampled_from(["png", "jpg"]))
def test_embed_writes_a_readable_record_or_refuses_and_touches_nothing(mode, src_ext, dst_ext):
    im = _source(mode)
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / f"src.{src_ext}"
        try:
            im.save(src, SOURCES[src_ext])
        except (OSError, ValueError, KeyError):
            return  # Pillow cannot write this mode in this format: no such file
        dst = Path(d) / f"out.{dst_ext}"
        dst.write_bytes(b"what was here")
        try:
            rec = embed(src, dst, Record(citation="Harris et al. 2020"))
        except OSError as e:
            assert "cannot store" in str(e)
            assert dst.read_bytes() == b"what was here"
            assert sorted(os.listdir(d)) == sorted([src.name, dst.name])
            return
        blob = dst.read_bytes()
        assert rec.sha256 == sha256_bytes(blob)
        assert read_sidecar(dst) == rec
        got = read_embedded(blob)
        assert got is not None and got.citation == "Harris et al. 2020"
        assert sorted(os.listdir(d)) == sorted([src.name, dst.name, Path(sidecar_path(dst)).name])


@pytest.mark.parametrize("dst_ext", ["png", "jpg"])
def test_the_property_above_sees_both_outcomes(dst_ext):
    """Positive and negative control for the property: one source of each
    outcome, so a property that always took one branch would fail here."""
    with tempfile.TemporaryDirectory() as d:
        ok = Path(d) / "ok.tif"
        _source("RGB").save(ok)
        embed(ok, Path(d) / f"a.{dst_ext}", Record(citation="x"))
        bad = Path(d) / "bad.tif"
        _source("F").save(bad)
        with pytest.raises(OSError, match="cannot store"):
            embed(bad, Path(d) / f"b.{dst_ext}", Record(citation="x"))


def test_provenance_module_is_the_one_under_test():
    assert provenance.__name__ == "figcite.provenance"
