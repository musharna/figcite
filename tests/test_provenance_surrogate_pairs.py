"""`Record.to_json` writes what reads back as the same record, or refuses.

A lone surrogate (what `json.loads` makes of an unpaired `\\ud835` escape) is
written as that escape and reads back unchanged. A high surrogate followed by
a low one, as two characters, has no JSON form that reads back as itself:
escaped, `json.loads` joins `\\ud83d\\ude00` into one emoji; raw, UTF-8 cannot
hold it. Escaping each surrogate on its own turned that record into a
different one, silently, so it is refused with ValueError, and every writer
(`store.put`, `write_sidecar`, `embed`) leaves its file as it was.

Hypothesis's default `st.text()` never draws a surrogate, which is how the
fuzz property in tests/test_property_fuzz.py missed this; the property here
draws from every code point.
"""

from __future__ import annotations

import json

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from PIL import Image

from figcite import provenance as P
from figcite import store
from figcite.provenance import Record

SPLIT = "\ud83d\ude00"  # two characters: the UTF-16 halves of U+1F600
REFUSED = (
    r"Record holds the surrogates '\ud83d\ude00' as two characters, which JSON reads "
    "back as the one character they encode: refusing to write it"
)


@pytest.fixture
def home(tmp_path, monkeypatch):
    data = tmp_path / "home"
    monkeypatch.setattr(store, "DATA_DIR", data)
    monkeypatch.setattr(store, "MANIFEST", data / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", data / "staging")
    monkeypatch.setattr(store, "LIBRARY", data / "library")
    return data


def _read_back(rec: Record) -> Record:
    return Record.from_dict(json.loads(rec.to_json().encode("utf-8")))


def test_a_split_surrogate_pair_is_refused_by_every_writer_and_lone_ones_round_trip(home, tmp_path):
    # Positive control: the real character, and lone surrogates in every
    # arrangement that is not a high-then-low pair, round-trip exactly.
    for text in (
        "a\U0001f600b",
        "a\ud83db",
        "a\ude00b",
        "\ude00\ud83d",
        "x\ud83d",
        "\ud83d\\ude00",
    ):
        rec = Record(sha256="ab" * 32, title=text, authors=[text], source_detail={text: text})
        assert _read_back(rec) == rec, ascii(text)
    lone = Record(sha256="ab" * 32, title="\ude00\ud83d")
    store.put(lone)
    assert store.get(lone.sha256) == lone

    rec = Record(sha256="cd" * 32, title=f"a{SPLIT}b")
    assert len(rec.title) == 4
    for write in (rec.to_json, lambda: store.put(rec)):
        with pytest.raises(ValueError) as e:
            write()
        assert str(e.value) == REFUSED
    assert store.get(rec.sha256) is None

    img = tmp_path / "fig.jpg"
    Image.new("RGB", (16, 16), (40, 90, 10)).save(img)
    before = img.read_bytes()
    P.write_sidecar(img, Record(citation="kept"))
    with pytest.raises(ValueError) as e:
        P.write_sidecar(img, rec)
    assert str(e.value) == REFUSED
    assert P.read_sidecar(img) == Record(citation="kept")

    # embed's JPEG branch writes the image before the sidecar; it must refuse first.
    with pytest.raises(ValueError) as e:
        P.embed(img, img, Record(citation=f"Smith {SPLIT}"))
    assert str(e.value) == REFUSED
    assert img.read_bytes() == before
    assert P.read_sidecar(img) == Record(citation="kept")


_ANY_CHAR = st.characters(exclude_categories=())  # surrogates included


@settings(
    max_examples=400,
    derandomize=True,
    database=None,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
@given(
    st.text(_ANY_CHAR | st.sampled_from('\ud800\udbff\udc00\udfff\\"u'), max_size=12),
    st.lists(st.text(_ANY_CHAR, max_size=6), max_size=3),
)
@example(f"a{SPLIT}b", [])
@example("\ud835", ["\ude00\ud83d"])
def test_to_json_reads_back_as_the_same_record_or_raises(title, authors):
    rec = Record(sha256="ef" * 32, title=title, authors=authors, source_detail={"t": title})
    try:
        line = rec.to_json()
    except ValueError:
        assert any(P._SPLIT_PAIR.search(t) for t in [title, *authors])
        return
    assert "\n" not in line
    assert Record.from_dict(json.loads(line.encode("utf-8"))) == rec
