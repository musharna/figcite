"""Property-based tests for `figcite.store`'s invariants, and the contract of
`register_existing`, which no store test drove.

The invariants, each checked over generated input:

* `put` only appends: the manifest afterwards is the bytes it held before,
  one newline if they ended mid-line, then each record's JSON and a newline.
* Whatever the manifest held before (any bytes at all), every record `put`
  after it is read back, in order, and `all_records`/`get` answer the last
  one put under each sha256. Reading never raises.
* `find_similar` answers a record that is the newest under its sha256, at
  its true distance, within the reach asked for, with no comparable record
  strictly closer; and None only when no comparable record is in reach.

Deterministic like `test_property_fuzz.py`: `derandomize=True`, no example
database, bounded `max_examples`. The store is the conftest's private one,
reset at the start of each example.
"""

from __future__ import annotations

import json

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from PIL import Image, UnidentifiedImageError

from figcite import store
from figcite.corpus import can_compare_dhash
from figcite.provenance import Record, dhash_bytes, hamming, sha256_bytes


def _fast(n: int):
    return settings(
        max_examples=n,
        derandomize=True,
        database=None,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
    )


def _reset(manifest: bytes | None) -> None:
    store.DATA_DIR.mkdir(parents=True, exist_ok=True)
    if manifest is None:
        store.MANIFEST.unlink(missing_ok=True)
    else:
        store.MANIFEST.write_bytes(manifest)


# Text a record can hold, including the line separators U+2028/U+2029/U+0085,
# a CR, and newlines, which `to_json` escapes or leaves raw.
_text = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",)) | st.sampled_from("\n\r  \x85"),
    max_size=30,
)
# Few distinct hashes, so a run puts the same sha256 more than once.
_sha = st.sampled_from(["a" * 64, "b" * 64, "c" * 64, "d" * 64])

records = st.builds(
    Record,
    sha256=_sha,
    dhash=st.text(alphabet="0123456789abcdef", min_size=16, max_size=16),
    doi=st.none() | _text,
    citation=_text,
    short_cite=_text,
    title=_text,
    authors=st.lists(_text, max_size=3),
    year=st.none() | st.integers(min_value=-(10**6), max_value=10**6),
    confirmed=st.booleans(),
    source_detail=st.dictionaries(_text, _text, max_size=3),
)


# ------------------------------------------------------- put / read invariants


@_fast(150)
@given(before=st.none() | st.binary(max_size=200), recs=st.lists(records, max_size=6))
@example(before=None, recs=[])
@example(before=b"", recs=[Record(sha256="a" * 64)])
@example(before=b'{"sha256": "', recs=[Record(sha256="a" * 64)])  # a torn write
@example(before=b"\xff\xfe\n{}", recs=[Record(sha256="a" * 64), Record(sha256="a" * 64, doi="x")])
def test_put_appends_and_every_record_put_is_read_back_last_one_winning(before, recs):
    _reset(before)

    for rec in recs:
        assert store.put(rec) is None

    prior = before or b""
    sep = b"\n" if prior and not prior.endswith(b"\n") else b""
    body = b"".join(r.to_json().encode("utf-8") + b"\n" for r in recs)
    if before is None and not recs:
        assert not store.MANIFEST.exists()
    else:
        assert store.MANIFEST.read_bytes() == (prior + sep if recs else prior) + body

    read = list(store.iter_records())
    assert read[len(read) - len(recs) :] == recs
    newest = {r.sha256: r for r in recs}
    everything = store.all_records()
    for sha, rec in newest.items():
        assert everything[sha] == rec
        assert store.get(sha) == rec


@_fast(100)
@given(blob=st.binary(max_size=400))
def test_reading_any_manifest_never_raises(blob):
    """Positive control alongside: whatever else the file holds, a whole
    record on a line of its own after it is read."""
    good = Record(sha256="e" * 64, doi="10.1/good")
    _reset(blob + b"\n" + good.to_json().encode("utf-8") + b"\n")

    assert all(isinstance(r, Record) for r in store.iter_records())
    assert store.get(good.sha256) == good


# ---------------------------------------------------------- find_similar


_hash = st.text(alphabet="0123456789abcdef", min_size=16, max_size=16) | st.sampled_from(
    ["", "0" * 16, "f" * 16, "f0f0", "0x" + "f0" * 7, "zz" * 8]
)


@_fast(200)
@given(
    filed=st.lists(st.tuples(_sha, _hash), max_size=8),
    query=_hash,
    reach=st.integers(min_value=-1, max_value=70),
)
def test_find_similar_answers_the_nearest_newest_record_in_reach(filed, query, reach):
    _reset(None)
    for i, (sha, dh) in enumerate(filed):
        store.put(Record(sha256=sha, dhash=dh, doi=f"10.1/{i}"))
    newest = store.all_records()
    comparable = [
        (r, hamming(query, r.dhash))
        for r in newest.values()
        if can_compare_dhash(query) and can_compare_dhash(r.dhash)
    ]
    in_reach = [d for _, d in comparable if d < 999 and d <= reach]

    got = store.find_similar(query, max_distance=reach)

    if not in_reach:
        assert got is None
        return
    assert got is not None
    rec, d = got
    assert newest[rec.sha256] == rec  # never a record a newer one replaced
    assert d == hamming(query, rec.dhash) == min(in_reach)
    # A wider reach finds the same distance.
    assert store.find_similar(query, max_distance=reach + 10)[1] == d


# ------------------------------------------------------ register_existing


def _png(path):
    im = Image.new("RGB", (48, 32))
    im.putdata([(x * 5, y * 7, (x * y) % 256) for y in range(32) for x in range(48)])
    im.save(path, "PNG")
    return path


def test_register_existing_files_the_bytes_as_they_are_and_leaves_the_file_alone(tmp_path):
    figs = tmp_path / "project"  # the conftest's store lives in tmp_path too
    figs.mkdir()
    src = _png(figs / "fig.png")
    before = src.read_bytes()
    rec = Record(doi="10.1/x", citation="Lee (2019)", confirmed=True)

    got = store.register_existing(str(src), rec)

    assert got is rec
    assert src.read_bytes() == before  # not rewritten
    assert sorted(p.name for p in figs.iterdir()) == ["fig.png"]  # no sidecar
    assert (rec.sha256, rec.dhash) == (sha256_bytes(before), dhash_bytes(before))
    assert [json.loads(r.to_json()) for r in store.iter_records()] == [json.loads(rec.to_json())]
    assert store.find_similar(rec.dhash) == (rec, 0)


def test_register_existing_files_nothing_for_a_file_that_is_not_an_image(tmp_path):
    """The refusal is Pillow's own, and nothing reaches the manifest; the
    image beside it is still registered (the positive control)."""
    junk = tmp_path / "notes.txt"
    junk.write_bytes(b"not an image")

    with pytest.raises(UnidentifiedImageError):
        store.register_existing(junk, Record(doi="10.1/junk"))
    assert not store.MANIFEST.exists()

    rec = store.register_existing(_png(tmp_path / "fig.png"), Record(doi="10.1/fig"))
    assert store.all_records() == {rec.sha256: rec}
