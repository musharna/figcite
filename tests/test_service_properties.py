"""Property-based tests for `figcite.service`'s invariants.

Each property is one a front end relies on, checked over generated input
rather than the handful of values a hand-written test picks. Settings follow
`tests/test_property_fuzz.py`: `derandomize=True` (the same examples every
run), no example database, a bounded `max_examples`, and nothing reaches the
network (`record_for` is replaced wherever a confirm could reach CrossRef).

conftest's store is private per TEST, not per example, so every property that
writes records points the store at a fresh directory of its own first.

The last section pins the three branches the suite never took before this
file (a ref skipped twice, a library folder that does not exist yet, and an
ORB search that could not decide after dhash found no match).
"""

from __future__ import annotations

import io
import json
import string
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
from hypothesis import HealthCheck, assume, example, given, settings
from hypothesis import strategies as st
from PIL import Image

from figcite import deck, match, service, session_tabs, store
from figcite.provenance import Record, now_stamps


def _fast(n: int):
    return settings(
        max_examples=n,
        derandomize=True,
        database=None,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
    )


json_leaf = (
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=12)
)
json_value = st.recursive(
    json_leaf,
    lambda c: st.lists(c, max_size=3) | st.dictionaries(st.text(max_size=8), c, max_size=3),
    max_leaves=10,
)
# The keys `pending_items` reads, each given any JSON value, plus noise.
detail_strategy = st.fixed_dictionaries(
    {},
    optional={
        "clipboard_capture": json_value
        | st.fixed_dictionaries({}, optional={"width": json_value, "height": json_value}),
        "candidates": json_value | st.lists(json_value, max_size=3),
        "doi_evidence": json_value,
        "original_file": json_value,
    },
)
sha_strategy = st.text(alphabet="0123456789abcdef", min_size=64, max_size=64)


def _fresh_store(monkeypatch, tmp_path):
    """A new, empty store and staging folder for one Hypothesis example."""
    home = Path(tempfile.mkdtemp(prefix="example-", dir=tmp_path))
    for name, value in (
        ("DATA_DIR", home),
        ("MANIFEST", home / "manifest.jsonl"),
        ("STAGING", home / "staging"),
        ("LIBRARY", home / "library"),
    ):
        monkeypatch.setattr(store, name, value)
    staging = home / "clips"
    staging.mkdir()
    monkeypatch.setattr(service.clipboard, "staging_dirs", lambda: (None, staging))
    service._skipped.clear()
    return staging


def _stage(staging, name, inference, capture=None):
    png = staging / f"{name}.png"
    Image.new("RGB", (4, 4), (30, 90, 140)).save(png)
    (staging / f"{name}.pending.json").write_text(
        json.dumps({"png": str(png), "capture": capture or {}, "inference": inference}),
        encoding="utf-8",
    )
    return png


def _record_for(doi, cite, url, *, confirmed, kind, detail, adapted_from=None, note=""):
    u, loc = now_stamps()
    return Record(
        doi=doi,
        citation=cite or "",
        source_kind=kind,
        source_detail=detail,
        captured_utc=u,
        captured_local=loc,
        confirmed=confirmed,
    )


# ---------------------------------------------------------------- the queue


@_fast(60)
@given(
    st.lists(
        st.tuples(
            detail_strategy,
            st.booleans(),  # confirmed
            st.booleans(),  # dismissed
            st.sampled_from(["clipboard", "generated", "pdf"]),
        ),
        max_size=5,
    ),
    st.lists(st.tuples(json_value, json_value), max_size=3),
)
def test_the_queue_lists_every_open_capture_whatever_it_holds(
    monkeypatch, tmp_path, records, staged
):
    """Every unconfirmed, undismissed clipboard record and every staged
    capture is listed exactly once, with fields of the types PendingItem
    declares, and the short names count up from zero in list order."""
    staging = _fresh_store(monkeypatch, tmp_path)
    expected = set()
    for n, (detail, confirmed, dismissed, kind) in enumerate(records):
        sha = f"{n:064x}"
        store.put(
            Record(
                sha256=sha,
                source_kind=kind,
                source_detail=detail,
                confirmed=confirmed,
                citation="c" if confirmed else "",
                dismissed="why" if dismissed else "",
            )
        )
        if kind == "clipboard" and not confirmed and not dismissed:
            expected.add(f"filed:{sha}")
    for n, (inference, capture) in enumerate(staged):
        _stage(staging, f"clip-{n}", inference, capture)
        expected.add(f"staged:clip-{n}.png")

    items = service.pending_items()

    assert sorted(i.ref for i in items) == sorted(expected)
    for it in items:
        assert all(isinstance(c, dict) for c in it.candidates)
        for size in (it.width, it.height):
            assert size is None or (isinstance(size, int) and not isinstance(size, bool))
        assert isinstance(it.doi_evidence, str) and isinstance(it.context, str)
        assert it.doi is None or isinstance(it.doi, str)
        assert it.error is None or isinstance(it.error, str)
        assert isinstance(it.grounded, bool)
    filed = [i.cli_ref for i in items if i.kind == "filed"]
    staged_refs = [i.cli_ref for i in items if i.kind == "staged"]
    assert filed == [f"m{n}" for n in range(len(filed))]
    assert staged_refs == [str(n) for n in range(len(staged_refs))]


@_fast(40)
@given(st.integers(min_value=1, max_value=6), st.data())
def test_skipping_moves_an_item_back_and_keeps_every_other_order(monkeypatch, tmp_path, n, data):
    staging = _fresh_store(monkeypatch, tmp_path)
    for k in range(n):
        if data.draw(st.booleans(), label=f"staged {k}"):
            _stage(staging, f"clip-{k}", {})
        else:
            store.put(Record(sha256=f"{k:064x}", source_kind="clipboard"))
    before = [i.ref for i in service.pending_items()]
    skipped = data.draw(st.lists(st.sampled_from(before), max_size=n), label="skips")

    for ref in skipped:
        service.skip(ref)
    after = [i.ref for i in service.pending_items()]

    # Skipped items go to the back: filed before staged, as in the rest of the
    # queue, and each kind in the order of its last skip.
    last = {ref: n for n, ref in enumerate(skipped)}
    back = sorted(last, key=lambda r: (r.startswith("staged:"), last[r]))
    assert after == [r for r in before if r not in last] + back


# ------------------------------------------------------------- confirming


@given(st.none() | st.text(max_size=6) | st.integers() | st.booleans())
@_fast(200)
@example("  ")
@example("x")
def test_only_text_with_a_non_blank_character_is_a_selector(value):
    assert service._said(value) == (isinstance(value, str) and value.strip() != "")


blank = st.text(alphabet=" \t\n\r\x0b\x0c  　", max_size=4)


@_fast(40)
@given(blank, st.sampled_from(["doi", "cite"]), st.booleans())
def test_a_blank_selector_never_files_a_capture(monkeypatch, tmp_path, value, which, filed):
    """Over every blank spelling, for both paths: refused with ValueError,
    `record_for` never reached, nothing written, the capture still queued."""
    staging = _fresh_store(monkeypatch, tmp_path)

    def reached(*a, **kw):
        raise AssertionError("a blank selector reached record_for")

    monkeypatch.setattr(service, "record_for", reached)
    if filed:
        sha = "ab" * 32
        store.put(Record(sha256=sha, source_kind="clipboard"))
        ref = f"filed:{sha}"
    else:
        png = _stage(staging, "clip-1", {"candidates": [{"doi": "10.1/x"}]})
        ref = "staged:clip-1.png"

    with pytest.raises(ValueError):
        service.confirm(ref, **{which: value})

    assert [i.ref for i in service.pending_items()] == [ref]
    if filed:
        assert store.get(sha).confirmed is False
    else:
        assert png.is_file() and png.with_name("clip-1.pending.json").is_file()
        assert store.all_records() == {}


@_fast(25)
@given(
    st.lists(st.dictionaries(st.sampled_from(["doi", "title"]), json_value), max_size=4),
    st.integers(min_value=-6, max_value=6),
)
def test_a_pick_files_the_doi_shown_at_that_number_or_is_refused(
    monkeypatch, tmp_path, candidates, pick
):
    staging = _fresh_store(monkeypatch, tmp_path)
    monkeypatch.setattr(service, "record_for", _record_for)
    _stage(staging, "clip-1", {"candidates": candidates})
    (item,) = service.pending_items()

    try:
        if pick < 0:  # the numbers shown run 0, 1, ...; a negative one names none
            raise IndexError(pick)
        shown = item.candidates[pick]["doi"]
    except (IndexError, KeyError):
        with pytest.raises(KeyError):
            service.confirm("staged:clip-1.png", pick=pick)
        return
    if not service._said(shown):
        with pytest.raises(ValueError):
            service.confirm("staged:clip-1.png", pick=pick)
        assert (staging / "clip-1.pending.json").is_file()
        return
    assert service.confirm("staged:clip-1.png", pick=pick).record.doi == shown


# ----------------------------------------------------------- addressing


@_fast(150)
@given(st.text(max_size=80))
@example("staged:../../../../etc/passwd")
@example("staged:clip-1.png/")
@example("filed:" + "ab" * 32 + "\x00")
@example("sha:")
def test_a_ref_that_names_nothing_never_resolves_to_a_path(monkeypatch, tmp_path, ref):
    """The security property `_resolve_ref_to_path` documents: a ref is
    looked up, never joined. Anything not naming a capture or record is a
    KeyError, whatever characters it carries -- and the real ones resolve."""
    staging = _fresh_store(monkeypatch, tmp_path)
    png = _stage(staging, "clip-1", {})
    sha = "ab" * 32
    store.put(
        Record(sha256=sha, source_kind="generated", source_detail={"original_file": str(png)})
    )
    real = {"staged:clip-1.png", f"filed:{sha}", f"sha:{sha}"}
    assume(ref not in real)

    with pytest.raises(KeyError):
        service._resolve_ref_to_path(ref)
    for good in real:
        assert service._resolve_ref_to_path(good) == png


# ----------------------------------------------------------- the preview


pixel = st.tuples(*[st.integers(0, 255)] * 4)


@_fast(80)
@given(
    st.integers(1, 5).flatmap(
        lambda w: st.tuples(st.just(w), st.lists(pixel, min_size=w, max_size=w * 4))
    )
)
def test_a_preview_keeps_opaque_pixels_and_lays_the_rest_over_white(shape):
    w, pixels = shape
    h = len(pixels) // w
    assume(h >= 1)
    pixels = pixels[: w * h]
    im = Image.new("RGBA", (w, h))
    im.putdata(pixels)

    out = service._on_white(im)

    assert (out.mode, out.size) == ("RGB", (w, h))
    got_pixels = [out.getpixel((i % w, i // w)) for i in range(w * h)]
    for (r, g, b, a), got in zip(pixels, got_pixels):
        if a == 255:
            assert got == (r, g, b)
        elif a == 0:
            assert got == (255, 255, 255)
        else:
            # Over white, a channel can only get lighter, to within rounding.
            assert all(o >= c - 1 for o, c in zip(got, (r, g, b)))


@_fast(30)
@given(st.integers(1, 700), st.integers(1, 700), st.integers(1, 600))
def test_a_thumbnail_fits_the_box_and_keeps_the_shape(monkeypatch, tmp_path, w, h, box):
    staging = _fresh_store(monkeypatch, tmp_path)
    png = _stage(staging, "clip-1", {})
    Image.new("RGB", (w, h), (5, 6, 7)).save(png)

    blob, mime = service.thumbnail("staged:clip-1.png", max_px=box)
    out = Image.open(io.BytesIO(blob))

    assert (mime, out.format, out.mode) == ("image/png", "PNG", "RGB")
    assert out.width <= max(box, 1) and out.height <= max(box, 1)
    assert out.width <= w and out.height <= h
    if w <= box and h <= box:
        assert out.size == (w, h)


# ------------------------------------------------------------- dismissals


moment = st.datetimes(
    min_value=datetime(2020, 1, 1), max_value=datetime(2030, 1, 1), timezones=st.just(timezone.utc)
)


@_fast(40)
@given(st.lists(st.tuples(moment, st.booleans()), max_size=6))
def test_dismissed_captures_are_listed_oldest_first(monkeypatch, tmp_path, entries):
    _fresh_store(monkeypatch, tmp_path)
    want = []
    for n, (when, confirmed) in enumerate(entries):
        sha = f"{len(entries) - n:064x}"  # hash order runs against insertion
        utc = when.isoformat(timespec="seconds")
        store.put(
            Record(
                sha256=sha,
                source_kind="clipboard",
                captured_utc=utc,
                dismissed="blank",
                confirmed=confirmed,
                citation="c" if confirmed else "",
            )
        )
        if not confirmed:
            want.append((utc, sha))

    got = [i.ref for i in service.dismissed_items()]

    assert got == [f"filed:{sha}" for _, sha in sorted(want)]
    assert all(i.kind == "dismissed" and i.note == "blank" for i in service.dismissed_items())


# ------------------------------------------------------------ audit, apply


name_chars = string.ascii_letters + string.digits + " -_()é"


@_fast(80)
@given(st.text(alphabet=name_chars, min_size=1, max_size=20), st.sampled_from([".pptx", ".pdf"]))
def test_the_default_output_is_a_sibling_with_the_same_suffix(stem, suffix):
    src = Path("talks") / (stem + suffix)
    out = Path(service._default_out(src))
    assert out != src and out.parent == src.parent and out.suffix == src.suffix
    assert out.name == f"{stem}.cited{suffix}"


record_or_none = st.none() | st.builds(
    Record,
    sha256=sha_strategy,
    dhash=st.just(""),
    doi=st.none() | st.text(max_size=10),
    citation=st.text(max_size=10),
    short_cite=st.text(max_size=10),
    confirmed=st.booleans(),
    retracted=st.booleans(),
    source_kind=st.sampled_from(["clipboard", "generated", ""]),
)


@_fast(60)
@given(st.lists(st.tuples(record_or_none, st.booleans()), max_size=5))
def test_every_audit_row_has_one_shape_and_a_status_from_its_record(monkeypatch, rows):
    raw_rows = [
        {
            "record": rec,
            "slide": n,
            "shape": f"Picture {n}",
            "matched_by": "sha256",
            "decorative": d,
        }
        for n, (rec, d) in enumerate(rows)
    ]
    monkeypatch.setattr(
        deck,
        "audit",
        lambda path, min_inches=1.0: {
            "pptx": str(path),
            "pictures": len(rows),
            "tagged": 0,
            "unconfirmed": 0,
            "untagged_substantive": 0,
            "rows": raw_rows,
        },
    )

    report = service.audit("talk.pptx")

    assert report["kind"] == "pptx" and report["path"] == "talk.pptx"
    assert len(report["rows"]) == len(rows)
    for out, (rec, decorative) in zip(report["rows"], rows):
        assert set(out) == {
            "ref",
            "location",
            "label",
            "status",
            "matched_by",
            "decorative",
            "citation",
            "doi",
            "license_url",
            "reuse",
            "retracted",
            "source_kind",
            "duplicate_of",
        }
        if rec is None:
            assert (out["status"], out["ref"], out["citation"]) == ("no-source", "", "")
        else:
            assert out["status"] == ("ok" if rec.confirmed else "unconfirmed")
            assert out["ref"] == f"sha:{rec.sha256}"
            assert out["retracted"] is rec.retracted
        assert isinstance(out["citation"], str) and out["duplicate_of"] == []
        assert out["decorative"] is decorative


# ---------------------------------------- branches the suite never took


def test_skipping_a_ref_twice_queues_it_once():
    service.skip("staged:clip-1.png")
    service.skip("staged:clip-1.png")
    assert service._skipped == ["staged:clip-1.png"]


def test_a_library_folder_that_does_not_exist_yet_holds_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "LIBRARY", tmp_path / "never-made")
    with pytest.raises(service.LibraryFileMissing):
        service._library_path_for("ab" * 32)
    assert not (tmp_path / "never-made").exists()


def test_orb_undecided_after_a_dhash_miss_keeps_the_miss(tmp_path, monkeypatch):
    """dhash searched and found nothing; ORB could not look. A real search
    outranks "could not look", so the verdict stays no-match, with no reason."""
    monkeypatch.setattr(session_tabs, "tab_candidates", lambda path=None: [])
    monkeypatch.setattr(service.corpus, "all_rows", lambda conn: ["a row"])
    monkeypatch.setattr(match, "by_dhash", lambda blob, rows: match.NoMatch())
    monkeypatch.setattr(
        match, "by_orb", lambda *a, **kw: match.CouldNotDecide("opencv is not installed")
    )
    q = tmp_path / "q.png"
    Image.new("RGB", (8, 8)).save(q)

    assert service.whereis(str(q)) == {"verdict": "no-match", "matches": [], "reason": ""}

    # Positive control: dhash undecided too, and both reasons are kept.
    monkeypatch.setattr(match, "by_dhash", lambda blob, rows: match.CouldNotDecide("a crop"))
    assert service.whereis(str(q)) == {
        "verdict": "could-not-decide",
        "matches": [],
        "reason": "a crop; opencv is not installed",
    }
