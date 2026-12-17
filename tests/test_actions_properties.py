"""Properties of `figcite._actions`, over generated input.

The contract tests (`test_actions_contract.py`) compare chosen values whole;
these check the invariants the rest of figcite leans on, for any input:

- `slug` is a non-empty run of filename-safe characters no longer than asked,
  and leaves a string that is already one unchanged;
- `library_dest` always names a file directly inside the library, never a
  path out of it, and its numbered names for one record are all different;
- every `finalize` into the library gets a file of its own that holds its
  own record, however many filings share a DOI, citation and second;
- `record_for` without a DOI says exactly what it was told, and confirms
  exactly when it was told something.

Deterministic and bounded, like `test_property_fuzz.py`: `derandomize=True`,
no example database, nothing reaches the network.
"""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from PIL import Image

from figcite import _actions, store
from figcite.crossref import normalize_doi
from figcite.provenance import Record, read_embedded, sha256_bytes

SAFE = re.compile(r"[A-Za-z0-9._-]+")


def _fast(n: int):
    return settings(
        max_examples=n,
        derandomize=True,
        database=None,
        deadline=None,
        suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
    )


@pytest.fixture
def library(monkeypatch, tmp_path):
    home = tmp_path / "home"
    monkeypatch.setattr(store, "DATA_DIR", home)
    monkeypatch.setattr(store, "MANIFEST", home / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", home / "staging")
    monkeypatch.setattr(store, "LIBRARY", tmp_path / "lib")
    return tmp_path / "lib"


# ---------------------------------------------------------------- slug


@_fast(400)
@given(st.one_of(st.none(), st.text(max_size=200)), st.integers(min_value=1, max_value=120))
def test_slug_is_a_short_safe_non_empty_name(s, n):
    got = _actions.slug(s, n)
    assert SAFE.fullmatch(got)
    assert 1 <= len(got) <= max(n, len("image"))
    assert not got.startswith("-")
    # Only "image" stands in for nothing usable; anything else came from `s`.
    canonical = re.sub(r"[^A-Za-z0-9._-]+", "-", s or "").strip("-")
    assert got == (canonical[:n] or "image")


@_fast(300)
@given(st.from_regex(r"[A-Za-z0-9._][A-Za-z0-9._-]{0,58}[A-Za-z0-9._]", fullmatch=True))
def test_a_name_that_is_already_safe_is_left_as_it_is(s):
    assert _actions.slug(s) == s


# ---------------------------------------------------------------- library_dest

# What `now_stamps` writes: ISO 8601 to the second, with any UTC offset.
iso_local = st.builds(
    lambda d, h, m, s, off: f"{d.isoformat()}T{h:02d}:{m:02d}:{s:02d}{off}",
    st.dates(),
    st.integers(0, 23),
    st.integers(0, 59),
    st.integers(0, 59),
    st.sampled_from(["+00:00", "-05:00", "+05:30", "+14:00", "-12:00"]),
)
file_names = st.text(
    st.characters(blacklist_characters="/\\\x00", blacklist_categories=("Cs",)),
    min_size=1,
    max_size=40,
).filter(lambda t: t not in (".", ".."))


@_fast(300)
@given(
    doi=st.one_of(st.none(), st.text(max_size=120)),
    short=st.text(max_size=80),
    local=st.one_of(st.just(""), iso_local),
    src_name=file_names,
    n=st.integers(1, 50),
)
def test_library_dest_stays_inside_the_library(library, doi, short, local, src_name, n):
    rec = Record(doi=doi, short_cite=short, captured_local=local)
    got = _actions.library_dest(rec, Path(src_name), n)
    assert got.parent == library
    assert "/" not in got.name and "\\" not in got.name
    assert got.name not in (".", "..")
    assert (library / got.name).resolve().parent == library.resolve()


@_fast(200)
@given(
    doi=st.one_of(st.none(), st.text(max_size=80)),
    local=st.one_of(st.just(""), iso_local),
    suffix=st.sampled_from(["", ".png", ".PNG", ".jpg", ".webp", ".tif"]),
    k=st.integers(2, 12),
)
def test_the_numbered_names_for_one_record_are_all_different(library, doi, local, suffix, k):
    rec = Record(doi=doi, captured_local=local)
    names = [_actions.library_dest(rec, Path("capture" + suffix), n) for n in range(1, k + 1)]
    assert len(set(names)) == k
    # The first is the name a lone filing has always had.
    assert names[0] == _actions.library_dest(rec, Path("capture" + suffix))


# ---------------------------------------------------------------- finalize

FORMATS = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp", "GIF": ".gif"}

filing = st.tuples(
    st.sampled_from(sorted(FORMATS)),
    st.sampled_from(["10.5555/a", "10.5555/b", None]),
    st.sampled_from(["2026-12-09T10:04:05-05:00", "2026-12-09T10:04:05-04:00", ""]),
)


@_fast(25)
@given(st.lists(filing, min_size=1, max_size=8))
def test_every_filing_gets_a_file_of_its_own(filings):
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        saved = (store.DATA_DIR, store.MANIFEST, store.STAGING, store.LIBRARY)
        store.DATA_DIR = root / "home"
        store.MANIFEST = root / "home" / "manifest.jsonl"
        store.STAGING = root / "home" / "staging"
        store.LIBRARY = root / "lib"
        try:
            recs, paths = [], []
            for i, (fmt, doi, local) in enumerate(filings):
                src = root / f"src{i}{FORMATS[fmt]}"
                im = Image.new("RGB", (20, 12), (i * 29 % 256, 255 - i * 13 % 256, 7))
                im.convert("P" if fmt == "GIF" else "RGB").save(src, fmt)
                rec = Record(doi=doi, short_cite="Same 2020", captured_local=local)
                paths.append(_actions.finalize(src, rec, None))
                recs.append(rec)

            assert len(set(paths)) == len(filings)
            on_disk = sorted(p.name for p in store.LIBRARY.iterdir())
            assert on_disk == sorted(
                [p.name for p in paths] + [p.name + ".figcite.json" for p in paths]
            )
            for rec, path in zip(recs, paths):
                blob = path.read_bytes()
                assert sha256_bytes(blob) == rec.sha256
                assert path.parent == store.LIBRARY
                side = json.loads(Path(str(path) + ".figcite.json").read_text(encoding="utf-8"))
                assert side["sha256"] == rec.sha256
                if path.suffix == ".png":
                    assert read_embedded(blob).doi == rec.doi
            manifest = store.MANIFEST.read_text(encoding="utf-8").splitlines()
            assert [json.loads(line)["sha256"] for line in manifest] == [r.sha256 for r in recs]
        finally:
            store.DATA_DIR, store.MANIFEST, store.STAGING, store.LIBRARY = saved


# ---------------------------------------------------------------- record_for


@_fast(300)
@given(
    cite=st.one_of(st.none(), st.text(max_size=120)),
    url=st.one_of(st.none(), st.text(max_size=60)),
    confirmed=st.booleans(),
    adapted=st.one_of(st.none(), st.text(max_size=60)),
    note=st.text(max_size=40),
)
def test_record_for_without_a_doi_says_what_it_was_told(cite, url, confirmed, adapted, note):
    detail = {"k": "v"}
    rec = _actions.record_for(
        None,
        cite,
        url,
        confirmed=confirmed,
        kind="manual",
        detail=detail,
        adapted_from=adapted,
        note=note,
    )
    assert rec.doi is None
    assert rec.citation == (cite or "")
    assert rec.short_cite == (cite or "")[:40]
    assert rec.citation.startswith(rec.short_cite)
    assert rec.url == url
    assert rec.confirmed is bool(cite or url)
    assert rec.source_kind == "manual" and rec.source_detail is detail
    assert rec.adapted_from == (normalize_doi(adapted) if adapted else None)
    assert rec.note == note
    assert rec.captured_utc and rec.captured_local
    # The record survives its own JSON, which is how the manifest keeps it.
    assert Record.from_dict(json.loads(rec.to_json())) == rec
