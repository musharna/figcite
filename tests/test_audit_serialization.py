"""Serialization audit: every format figcite writes, read back by its own reader.

Each test writes a value through one of figcite's writers and reads it back
through the reader that consumes it in production, then compares the result
with the exact value that went in. The values are chosen to hold what breaks
serialisers: non-ASCII letters, an emoji (a UTF-16 surrogate pair), U+2028 and
U+2029 (line breaks to `str.splitlines`, not to `json`), NUL, a JSON null,
nested containers, and NaN.

Formats covered:
  - a Record as JSON (`Record.to_json` / `Record.from_dict`);
  - the manifest, JSONL (`store.put` / `store.iter_records`);
  - a sidecar (`write_sidecar` / `read_sidecar`);
  - a PNG's tEXt/iTXt chunks and XMP packet, a JPEG's EXIF (`embed` /
    `read_embedded`, and Pillow's own `getxmp`);
  - the CrossRef cache (`crossref.fetch_work`, network mocked);
  - the deck and PDF apply manifests, CSV + JSON (`_write_manifest`), and the
    JSON half read back by `figcite bib` (`cli._records_for_bib`);
  - the figure corpus, sqlite rows (`corpus.upsert` / `corpus.all_rows`);
  - the web API's JSON replies (`web._json_reply`);
  - the Zotero credentials file (`save_credentials` / `_from_file`);
  - a staged capture's `.pending.json` (`clipboard.enrich` / `list_pending`);
  - BibTeX (`bibtex.records_to_bibtex`), read back by BibTeX's own name and
    key rules.

Tests marked `xfail(strict=True)` reproduce a bug present in the code today;
each names it in its `reason`, and `raises=` pins the failure to that bug so a
different breakage does not pass as the expected one. No source module is
edited here: when a bug is fixed, its test starts passing, strict xfail turns
that into a failure, and the marker comes off.
"""

from __future__ import annotations

import csv
import json
import math
import re
import sqlite3
import stat
from dataclasses import asdict
from xml.etree.ElementTree import ParseError

import pytest
import requests
from PIL import Image

from figcite import bibtex, cli, clipboard, corpus, crossref, deck, pdfdeck, service, store, web
from figcite import provenance as P
from figcite import zotero
from figcite.provenance import Record

# Text that has broken a serialiser somewhere: Latin-1 and CJK letters, an
# emoji outside the BMP, JSON's own quote and backslash, markup, the three
# line breaks `str.splitlines` honours that JSON leaves raw, CR LF, a tab and
# NUL.
AWKWARD = 'Müller 张伟 😀 "q" \\ <i>&amp;</i> a b c\x85d\r\ne\tf\x00g'


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A private manifest, library and staging folder for one test."""
    data = tmp_path / "home"
    monkeypatch.setattr(store, "DATA_DIR", data)
    monkeypatch.setattr(store, "MANIFEST", data / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", data / "staging")
    monkeypatch.setattr(store, "LIBRARY", data / "library")
    return data


def _full_record(**kw) -> Record:
    """A Record with every field set away from its default."""
    base = dict(
        sha256="ab" * 32,
        dhash="0f0f0f0f0f0f0f0f",
        doi="10.1002/(SICI)1097-4636(199706)35:4<443::AID-JBM4>3.0.CO;2-L",
        url="https://example.org/a?b=1&c=ü",
        citation=AWKWARD,
        short_cite="Müller et al. 2020",
        authors=["Müller, Anna", "张, 伟", "O'Brien & Sons"],
        year=2020,
        title="Title — with U+2028 inside",
        container="Genes & Development",
        license_url="https://creativecommons.org/licenses/by/4.0/",
        reuse="reuse-ok-attribution-required",
        retracted=True,
        adapted_from="10.1/upstream",
        source_kind="clipboard",
        source_detail={
            "clipboard_capture": {"process": "firefox.exe", "title": "窓 😀", "width": 640},
            "candidates": [{"doi": None, "title": "t", "score": 60.0}],
            "nested": {"empty": {}, "list": [None, True, 0, -1.5, "x"]},
        },
        captured_utc="2026-12-15T12:00:00+00:00",
        captured_local="2026-12-15T07:00:00-05:00",
        confirmed=True,
        dismissed="",
        note="note\nwith newline",
    )
    base.update(kw)
    return Record(**base)


def _gradient_png(path) -> None:
    """A picture with gradients in both directions, so its dhash carries signal."""
    im = Image.new("RGB", (64, 48))
    im.putdata([(x * 4, y * 5, (x * y) % 256) for y in range(48) for x in range(64)])
    im.save(path, "PNG")


# ------------------------------------------------------------ Record JSON


def test_record_json_round_trip_keeps_every_field_value_and_type():
    """`to_json` -> `json.loads` -> `from_dict` gives back the same Record.

    NaN and infinity can only live in the free-form `source_detail`; Python's
    json writes them as bare `NaN`/`Infinity` and reads them back, so they
    survive this round trip and are compared by `isnan` (NaN != NaN).
    """
    rec = _full_record()
    rec.source_detail["nan"] = float("nan")
    rec.source_detail["inf"] = float("-inf")

    back = Record.from_dict(json.loads(rec.to_json()))

    got, want = asdict(back), asdict(rec)
    got_nan = got["source_detail"].pop("nan")
    want["source_detail"].pop("nan")
    assert math.isnan(got_nan)
    assert got == want
    assert back.source_detail["inf"] == float("-inf")
    # Types, not only values: 2020 stays an int, True stays a bool.
    assert type(back.year) is int and type(back.retracted) is bool


def test_record_from_dict_reads_null_as_default_and_refuses_a_wrong_type():
    """JSON null in a field with no None form reads as the default; a value of
    the wrong type is refused rather than carried into a renderer."""
    d = json.loads(_full_record().to_json())
    d.update(title=None, authors=None, doi=None, year=None, source_detail=None)
    back = Record.from_dict(d)
    assert (back.title, back.authors, back.doi, back.year, back.source_detail) == (
        "",
        [],
        None,
        None,
        {},
    )
    # Positive control: the untouched fields came through as written.
    assert back.citation == AWKWARD and back.confirmed is True

    d["year"] = "2020"
    with pytest.raises(ValueError, match=r"Record\.year must be an integer or null, not str"):
        Record.from_dict(d)
    d["year"] = 2020.0
    with pytest.raises(ValueError, match=r"Record\.year must be an integer or null, not float"):
        Record.from_dict(d)


# ------------------------------------------------------------ manifest JSONL


def test_manifest_round_trip_keeps_awkward_text_and_last_write_wins(home):
    """Two records for one image and one for another, with an unreadable line
    between them: the reader returns the newest record per sha256, exactly as
    written, and drops only the bad line."""
    first = _full_record(title="first version")
    second = _full_record(title="second version", note=AWKWARD)
    other = _full_record(sha256="cd" * 32, doi=None, url=None, year=None, authors=[])

    store.put(first)
    with open(store.MANIFEST, "ab") as fh:
        fh.write(b'{"sha256": "ee", "year": "not a year"}\n\xff\xfe not utf-8\n')
    store.put(second)
    store.put(other)

    assert list(store.iter_records()) == [first, second, other]
    assert store.all_records() == {first.sha256: second, other.sha256: other}
    assert store.get(first.sha256) == second
    # The manifest holds the text raw (ensure_ascii=False), one record a line.
    raw = store.MANIFEST.read_bytes()
    assert raw.count(b"\n") == 5
    assert "张伟 😀".encode() in raw


def test_manifest_refuses_a_record_without_a_sha256_and_writes_nothing(home):
    with pytest.raises(ValueError, match="refusing to store a record with no sha256"):
        store.put(_full_record(sha256=""))
    assert not store.MANIFEST.exists()
    # Positive control: the same record with a hash is stored.
    store.put(_full_record())
    assert list(store.iter_records()) == [_full_record()]


@pytest.mark.xfail(
    strict=True,
    raises=UnicodeEncodeError,
    reason="Record.to_json (ensure_ascii=False) cannot be written as UTF-8 when a field "
    "holds a lone surrogate: store.put and write_sidecar raise, and write_sidecar "
    "leaves a 0-byte sidecar",
)
def test_a_record_holding_a_lone_surrogate_round_trips_through_manifest_and_sidecar(home, tmp_path):
    """`json.loads` turns an unpaired `\\ud835` escape -- legal JSON syntax --
    into a lone surrogate, so any JSON figcite reads (CrossRef, Zotero, the
    web UI's POST body) can put one into a Record. `json.dumps` with its
    default ensure_ascii=True escapes it back and round-trips; with
    ensure_ascii=False the text cannot be encoded as UTF-8 at all.
    """
    img = tmp_path / "fig.png"
    _gradient_png(img)
    good = _full_record()
    # Positive control: an ordinary record round-trips through both stores.
    P.write_sidecar(img, good)
    assert P.read_sidecar(img) == good
    store.put(good)
    assert store.get(good.sha256) == good

    bad = _full_record(sha256="cd" * 32, title="Bold \ud835 maths")
    P.write_sidecar(img, bad)
    assert P.read_sidecar(img) == bad
    store.put(bad)
    assert store.get(bad.sha256) == bad


# ------------------------------------------------------------ image metadata


def test_png_embed_round_trip_returns_every_field_and_the_output_hashes(tmp_path):
    """The record embedded in a PNG, the sidecar beside it, and the record
    `embed` returns are one and the same, and they name the OUTPUT's bytes."""
    src, dst = tmp_path / "src.png", tmp_path / "out.png"
    _gradient_png(src)
    rec = _full_record(sha256="", dhash="")

    written = P.embed(src, dst, rec)
    blob = dst.read_bytes()

    assert written.sha256 == P.sha256_bytes(blob)
    assert written.dhash == P.dhash_bytes(blob)
    assert P.read_embedded(blob) == written
    assert P.read_sidecar(dst) == written
    expected = asdict(_full_record(sha256=written.sha256, dhash=written.dhash))
    assert asdict(written) == expected
    # Negative: bytes that are not an image carry no record.
    assert P.read_embedded(b"not an image") is None


def test_jpeg_exif_round_trip_keeps_utf8_and_cuts_by_character(tmp_path):
    """JPEG carries only the citation. It is stored as UTF-8 and cut at 900
    CHARACTERS, so a long non-ASCII citation comes back whole letters only."""
    src = tmp_path / "src.jpg"
    Image.new("RGB", (32, 32), (200, 10, 10)).save(src, "JPEG")

    dst = tmp_path / "short.jpg"
    P.embed(src, dst, Record(citation="Müller 张 😀 et al. 2020", short_cite="M"))
    back = P.read_embedded(dst.read_bytes())
    assert back is not None
    assert back.citation == "Müller 张 😀 et al. 2020"
    # Only the citation survives JPEG; nothing else may be invented.
    assert (back.doi, back.confirmed, back.authors) == (None, False, [])
    assert back.note == "recovered from JPEG EXIF; full record not embeddable in JPEG"

    long_dst = tmp_path / "long.jpg"
    P.embed(src, long_dst, Record(citation="é" * 1000))
    assert P.read_embedded(long_dst.read_bytes()).citation == "é" * 900


def _xmp_title(path) -> str:
    """The dc:title an XMP reader gets from the PNG, via Pillow's own parser."""
    xmp = Image.open(path).getxmp()
    return xmp["xmpmeta"]["RDF"]["Description"]["title"]["Alt"]["li"]["text"]


@pytest.mark.xfail(
    strict=True,
    raises=ParseError,
    reason="provenance._xmp_packet escapes & < > only, so a title or citation holding an "
    "XML-illegal control character (e.g. U+000B) writes an XMP packet no XML parser accepts",
)
def test_png_xmp_packet_parses_for_a_title_with_a_control_character(tmp_path):
    """`figcite.deck._xml_text` already maps the characters XML cannot hold to
    a space before they reach a slide; the PNG's XMP packet has no such step,
    so the image figcite writes carries a packet that Pillow's `getxmp`
    (and any other XMP reader) rejects outright."""
    src = tmp_path / "src.png"
    _gradient_png(src)

    ok = tmp_path / "ok.png"
    P.embed(src, ok, Record(title="Müller & <Lee> 😀", citation="C"))
    assert _xmp_title(ok) == "Müller & <Lee> 😀"  # positive control

    bad = tmp_path / "bad.png"
    P.embed(src, bad, Record(title="Vertical\x0btab", citation="C"))
    # A space is what deck._xml_text makes of it; dropping it is also sound.
    assert _xmp_title(bad) in ("Vertical tab", "Verticaltab")


# ------------------------------------------------------------ CrossRef cache


class _Reply:
    def __init__(self, message):
        self.status_code = 200
        self.headers = {}
        self._message = message

    def json(self):
        return {"status": "ok", "message": self._message}

    def raise_for_status(self):
        return None


def test_crossref_cache_round_trip_returns_the_fetched_work_unchanged(tmp_path, monkeypatch):
    """The second fetch of a DOI is served from the cache file, with no
    request, and equals the first answer value for value."""
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "cache")
    msg = {
        "DOI": "10.1/ü",
        "title": [AWKWARD],
        "author": [{"family": "张", "given": "伟", "ORCID": None}],
        "issued": {"date-parts": [[2020, 1, 2]]},
        "score": 1.5,
    }
    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        return _Reply(msg)

    monkeypatch.setattr(crossref, "throttled_get", fake_get)
    assert crossref.fetch_work("doi:10.1/Ü") == msg
    # The DOI is normalised (prefix stripped) and handed to requests as is;
    # requests percent-encodes the path when it prepares the request
    # (`.../works/10.1/%C3%9C`), so the raw f-string target is not a defect.
    assert calls == ["https://api.crossref.org/works/10.1/Ü"]
    assert requests.Request("GET", calls[0]).prepare().url == (
        "https://api.crossref.org/works/10.1/%C3%9C"
    )

    def no_network(url, **kw):
        raise AssertionError(f"cache miss: {url}")

    monkeypatch.setattr(crossref, "throttled_get", no_network)
    assert crossref.fetch_work("10.1/ü") == msg
    # Negative: use_cache=False skips the cache and so reaches the network.
    with pytest.raises(RuntimeError, match="cache miss"):
        crossref.fetch_work("10.1/ü", use_cache=False)


@pytest.mark.xfail(
    strict=True,
    raises=UnicodeEncodeError,
    reason="crossref.fetch_work writes its cache with ensure_ascii=False, so a CrossRef "
    "reply holding an unpaired \\uD8xx escape raises UnicodeEncodeError and leaves "
    "a 0-byte cache file",
)
def test_crossref_reply_with_an_unpaired_surrogate_escape_is_returned_and_cached(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "cache")
    good = {"DOI": "10.1/good", "title": ["Ordinary 😀"]}
    bad = json.loads('{"DOI": "10.1/bad", "title": ["Bold \\ud835 maths"]}')
    replies = {"10.1/good": good, "10.1/bad": bad}
    monkeypatch.setattr(
        crossref, "throttled_get", lambda url, **kw: _Reply(replies[url.rsplit("works/", 1)[1]])
    )

    assert crossref.fetch_work("10.1/good") == good  # positive control
    assert crossref.fetch_work("10.1/bad") == bad
    # ...and served from the cache the second time.
    monkeypatch.setattr(crossref, "throttled_get", lambda url, **kw: 1 / 0)
    assert crossref.fetch_work("10.1/bad") == bad


# ------------------------------------------------------------ apply manifests


def _rows_for_deck(rec: Record) -> list[dict]:
    return [
        {
            "n": 1,
            "slide": 2,
            "shape": "Picture 3, “quoted”",
            "size_in": [3.5, 2.25],
            "decorative": False,
            "matched_by": "manifest-sha256",
            "record": rec,
            "alt_text": None,
        },
        {
            "n": 2,
            "slide": 4,
            "shape": "Picture 5",
            "size_in": [0.4, 0.4],
            "decorative": True,
            "matched_by": "no match",
            "record": None,
            "alt_text": "logo",
        },
    ]


def test_deck_manifest_csv_and_json_round_trip_and_feed_figcite_bib(tmp_path):
    """The citation is `AWKWARD`, so a NUL goes through the CSV on purpose.

    `csv` raised "line contains NUL" on read up to Python 3.10; since 3.11
    the reader returns it as an ordinary character. figcite
    requires Python >= 3.11 (pyproject `requires-python`), so on every
    supported interpreter the field must come back whole; checked here on
    3.11.18 and 3.13.18, while 3.10.20 raises `_csv.Error`.
    """
    rec = _full_record()
    out = deck._write_manifest(tmp_path / "talk.manifest.json", _rows_for_deck(rec))
    assert out == {
        "csv": str(tmp_path / "talk.manifest.csv"),
        "json": str(tmp_path / "talk.manifest.json"),
    }

    with open(out["csv"], newline="", encoding="utf-8") as fh:
        got = list(csv.DictReader(fh))
    # The NUL, the CR LF and U+2028 inside the quoted field all came back.
    assert got[0]["citation"].count("\x00") == 1
    assert got == [
        {
            "n": "1",
            "slide": "2",
            "shape": "Picture 3, “quoted”",
            "matched_by": "manifest-sha256",
            "confirmed": "True",
            "doi": rec.doi,
            "short_cite": "Müller et al. 2020",
            "citation": AWKWARD,
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
            "reuse": "reuse-ok-attribution-required",
            "retracted": "True",
            "adapted_from": "10.1/upstream",
            "source_kind": "clipboard",
            "sha256": "ab" * 32,
            "captured_local": "2026-12-15T07:00:00-05:00",
        },
        {
            "n": "2",
            "slide": "4",
            "shape": "Picture 5",
            "matched_by": "no match",
            "confirmed": "",
            "doi": "",
            "short_cite": "",
            "citation": "",
            "license_url": "",
            "reuse": "",
            "retracted": "",
            "adapted_from": "",
            "source_kind": "",
            "sha256": "",
            "captured_local": "",
        },
    ]

    data = json.loads((tmp_path / "talk.manifest.json").read_text(encoding="utf-8"))
    assert data[0] == {**_rows_for_deck(rec)[0], "record": asdict(rec)}
    assert data[1] == _rows_for_deck(rec)[1]
    # `figcite bib talk.manifest.json` reads the JSON half: the record comes
    # back whole and the unmatched row is skipped, not read as an empty record.
    assert cli._records_for_bib(out["json"]) == [rec]


def test_pdf_manifest_csv_round_trip_includes_the_context_line(tmp_path):
    rec = _full_record(citation='Lee, A. (2020). "Cells", line\nbreak.')
    rows = [
        {"n": 1, "page": 3, "matched_by": "embedded-metadata", "record": rec},
        {"n": 2, "page": 5, "matched_by": "no match", "record": None},
    ]
    out = pdfdeck._write_manifest(tmp_path / "paper.pdf", rows)
    assert out == {"csv": str(tmp_path / "paper.csv"), "json": str(tmp_path / "paper.json")}

    with open(out["csv"], newline="", encoding="utf-8") as fh:
        got = list(csv.DictReader(fh))
    assert [(r["n"], r["page"], r["citation"], r["context"]) for r in got] == [
        (
            "1",
            "3",
            'Lee, A. (2020). "Cells", line\nbreak.',
            'captured from firefox.exe — window: "窓 😀" — '
            "https://example.org/a?b=1&c=ü — 2026-12-15 07:00:00",
        ),
        ("2", "5", "", ""),
    ]
    assert cli._records_for_bib(out["json"]) == [rec]


# ------------------------------------------------------------ corpus (sqlite)


def test_corpus_rows_round_trip_and_the_natural_key_overwrites(tmp_path, monkeypatch):
    cdir = tmp_path / "corpus"
    monkeypatch.setattr(corpus, "CORPUS_DIR", cdir)
    monkeypatch.setattr(corpus, "DB_PATH", cdir / "figures.sqlite")
    monkeypatch.setattr(corpus, "IMAGE_DIR", cdir / "images")
    conn = corpus.connect()
    try:
        row = corpus.FigureRow(
            pmcid="PMC123",
            doi="10.1/ü",
            label="Fig. 1",
            caption=AWKWARD,
            licence="CC BY",
            source_url="https://example.org/fig?x=1&y=ü",
            dhash="0f0f0f0f0f0f0f0f",
            width=2**40,
            height=0,
            image_path="PMC123/fig 1.png",
        )
        corpus.upsert(conn, row)
        assert corpus.all_rows(conn) == [row]

        # Same (pmcid, label): replaced, not duplicated.
        newer = corpus.FigureRow(**{**asdict(row), "caption": "newer"})
        corpus.upsert(conn, newer)
        assert corpus.all_rows(conn) == [newer]
        assert corpus.count(conn) == 1

        # Negative: a NULL doi (a NOT NULL column with no default) is refused,
        # and nothing changes.
        with pytest.raises(sqlite3.IntegrityError, match="NOT NULL constraint failed: figures.doi"):
            corpus.upsert(conn, corpus.FigureRow(**{**asdict(row), "label": "Fig. 2", "doi": None}))
        assert corpus.all_rows(conn) == [newer]
        # A NULL caption is NOT refused: under INSERT OR REPLACE, sqlite stores
        # a NOT NULL column's DEFAULT in place of NULL, so it reads back ''.
        corpus.upsert(conn, corpus.FigureRow(**{**asdict(row), "label": "Fig. 3", "caption": None}))
        assert corpus.all_rows(conn) == [
            newer,
            corpus.FigureRow(**{**asdict(row), "label": "Fig. 3", "caption": ""}),
        ]
        newer_rows = corpus.all_rows(conn)
    finally:
        conn.close()

    # A fresh connection reads what the first one committed.
    again = sqlite3.connect(cdir / "figures.sqlite")
    try:
        assert corpus.all_rows(again) == newer_rows
    finally:
        again.close()


# ------------------------------------------------------------ web JSON


def test_web_json_reply_is_ascii_and_parses_back_to_the_same_object():
    obj = {
        "items": [asdict(_full_record())],
        "none": None,
        "lone": "x\ud835y",
        "nested": {"a": [1, 2.5, {"b": AWKWARD}]},
    }
    status, ctype, body, headers = web._json_reply(obj, 201)
    assert (status, ctype, headers) == (201, "application/json", ())
    body.decode("ascii")  # ensure_ascii: every character is escaped
    assert json.loads(body) == obj


# ------------------------------------------------------------ Zotero credentials


def test_zotero_credentials_round_trip_through_the_0600_file(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg" / "zotero.json"
    monkeypatch.setattr(zotero, "CONFIG_FILE", cfg)

    assert zotero.save_credentials("kéy-😀", 12345, "group") == cfg
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o600
    # The library id is written as a string whatever it was handed as.
    assert zotero._from_file() == ("kéy-😀", "12345", "group")

    with pytest.raises(ValueError, match="library type must be 'user' or 'group', got 'org'"):
        zotero.save_credentials("other", "1", "org")
    assert zotero._from_file() == ("kéy-😀", "12345", "group")


# ------------------------------------------------------------ staged capture


def test_enrich_pending_json_round_trips_through_list_pending(tmp_path, monkeypatch):
    """The watcher (PowerShell) writes `.capture.json`; `enrich` reads it with a
    possible BOM, writes `.pending.json`, and `list_pending` reads that back."""
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(staging))
    capture = {"process": "AcroRd32.exe", "title": AWKWARD, "url": None, "width": 640}
    (staging / "clip-1.5-ABCDEF01.capture.json").write_bytes(
        b"\xef\xbb\xbf" + json.dumps(capture).encode("utf-8")
    )
    png = staging / "clip-1.5-ABCDEF01.png"
    png.write_bytes(b"png")
    inference = {
        "kind": "candidates",
        "doi": None,
        "doi_evidence": "窓",
        "candidates": [{"doi": "10.1/a", "score": 40.0}],
    }
    seen = []

    def fake_infer(cap):
        seen.append(cap)
        return inference

    monkeypatch.setattr(clipboard, "infer_source", fake_infer)

    pending = clipboard.enrich(png)

    assert seen == [capture]  # the BOM did not stop the capture being read
    assert pending == {"png": str(png), "capture": capture, "inference": inference}
    assert clipboard.list_pending() == [pending]

    # Positive control for the other branch: a capture never enriched is still
    # listed, as unenriched, beside the enriched one.
    (staging / "clip-2-00000000.png").write_bytes(b"png")
    assert clipboard.list_pending() == [
        pending,
        {
            "png": str(staging / "clip-2-00000000.png"),
            "capture": {},
            "inference": {"kind": "unenriched"},
        },
    ]


# ------------------------------------------------------------ manifest -> pending queue


@pytest.mark.xfail(
    strict=True,
    raises=AttributeError,
    reason="service.pending_items calls .get/.strip on source_detail values that "
    "Record.from_dict accepts unchecked, so one manifest line whose clipboard_capture "
    "is not an object raises AttributeError and hides every pending capture",
)
def test_pending_items_survives_a_manifest_record_with_a_non_object_capture(home):
    """`Record.context_line` was fixed for exactly this shape (issue #11:
    `source_detail` is free-form, so its values are only what each reader
    checks). `pending_items` reads the same keys without the check."""
    fine = _full_record(sha256="11" * 32, confirmed=False)
    store.put(fine)
    (item,) = service.pending_items()  # positive control
    assert (item.ref, item.width, item.context) == (
        f"filed:{fine.sha256}",
        640,
        fine.context_line(),
    )

    odd = _full_record(
        sha256="22" * 32, confirmed=False, source_detail={"clipboard_capture": "firefox.exe"}
    )
    store.put(odd)
    items = service.pending_items()
    assert [(i.ref, i.width) for i in items] == [
        (f"filed:{fine.sha256}", 640),
        (f"filed:{odd.sha256}", None),
    ]


# ------------------------------------------------------------ BibTeX


def _bib_keys(text: str) -> list[str]:
    return re.findall(r"^@article\{([^,\n]*),$", text, flags=re.M)


def _bibtex_names(field: str) -> list[str]:
    """Split an author field the way BibTeX does: at " and " (any case,
    whitespace-delimited) outside braces only."""
    names, depth, cur, i = [], 0, "", 0
    while i < len(field):
        ch = field[i]
        if ch == "\\" and i + 1 < len(field):
            cur += field[i : i + 2]
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        m = re.match(r"\s+and\s+", field[i:], flags=re.I) if depth == 0 else None
        if m:
            names.append(cur)
            cur = ""
            i += m.end()
            continue
        cur += ch
        i += 1
    names.append(cur)
    return names


def _author_field(text: str) -> str:
    (field,) = re.findall(r"^  author = \{(.*)\},?$", text, flags=re.M)
    return field


def test_cite_keys_stay_valid_bibtex_keys_past_twenty_six_collisions():
    """Records with no author and no year all share the base key `anonnd`
    (likewise any first author whose surname has no ASCII letter).

    Was a strict xfail on this PR: `chr(ord('a') + n)` ran past 'z' to '{',
    '|' and '}'. Fixed on master (`bibtex._suffix`), so it now guards the fix."""
    recs = [Record(doi=f"10.1/x{i}", confirmed=True) for i in range(30)]
    keys = _bib_keys(bibtex.records_to_bibtex(recs)["bibtex"])
    # Positive control: the first 27 are the base and a..z, as documented.
    assert keys[:27] == ["anonnd"] + [f"anonnd{c}" for c in "abcdefghijklmnopqrstuvwxyz"]
    assert len(keys) == 30 and len(set(keys)) == 30
    bad = [k for k in keys if not re.fullmatch(r"[a-z0-9]+", k)]
    assert bad == []


def test_an_organisation_author_with_and_in_its_name_stays_one_author():
    """CrossRef gives an organisation as `{"name": ...}` and `crossref._authors`
    keeps it whole; BibTeX splits an author field at a bare " and ", so the
    name must be braced to stay one author. Checked against pybtex 0.26.1 by
    hand: it read the unbraced field as ['for Disease Control, Centers',
    '(CDC), Prevention'].

    Was a strict xfail on this PR; fixed on master by bracing the word "and"
    (`{and}`). How the fix braces the name is its choice, so the name is
    compared with its braces taken out."""
    people = Record(
        doi="10.1/p",
        authors=["Harris, Charles R.", "Millman, K. Jarrod"],
        year=2020,
        confirmed=True,
    )
    org = Record(
        doi="10.1/o",
        authors=["Centers for Disease Control and Prevention (CDC)"],
        year=2020,
        confirmed=True,
    )
    # Positive control: two people are two names.
    assert _bibtex_names(_author_field(bibtex.records_to_bibtex([people])["bibtex"])) == [
        "Harris, Charles R.",
        "Millman, K. Jarrod",
    ]
    names = _bibtex_names(_author_field(bibtex.records_to_bibtex([org])["bibtex"]))
    assert len(names) == 1
    unbraced = names[0].replace("{", "").replace("}", "")
    assert unbraced == "Centers for Disease Control and Prevention (CDC)"


def test_bibtex_escapes_awkward_titles_and_keeps_unicode_verbatim():
    rec = Record(
        doi="10.1/a_b",
        authors=["Müller, Anna"],
        year=2021,
        title="50% of #cells & {braces} ~ ^ $x$ _y_ \\z — 张 😀",
        container="J & K",
        confirmed=True,
    )
    out = bibtex.records_to_bibtex([rec])
    assert out["included"] == 1
    assert out["bibtex"].split("\n\n", 1)[1] == (
        "@article{mller2021,\n"
        "  author = {Müller, Anna},\n"
        "  title = {50\\% of \\#cells \\& \\{braces\\} \\textasciitilde{} "
        "\\textasciicircum{} \\$x\\$ \\_y\\_ \\textbackslash{}z — 张 😀},\n"
        "  year = {2021},\n"
        "  journal = {J \\& K},\n"
        "  doi = {10.1/a_b}\n"
        "}\n"
    )
    # Negative: an unconfirmed record is counted, not emitted.
    skipped = bibtex.records_to_bibtex([Record(doi="10.1/u", confirmed=False)])
    assert (skipped["included"], skipped["skipped_unconfirmed"]) == (0, 1)
