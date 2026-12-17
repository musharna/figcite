"""Fuzz audit: every decoder of input figcite did not write, driven with
generated and adversarial input.

Two kinds of test live here.

* Property tests (hypothesis, derandomized) that hold today. Each compares the
  parser's answer with an independent oracle -- an LZ4 encoder written here, a
  session store built from a known tab list, a DOI planted in generated prose
  or a URL -- so they assert exact values, not "it did not crash".
* One `xfail(strict=True, raises=...)` test per defect found. `raises` names
  the exception the defect produces today, so each xfail counts only while it
  fails FOR THAT REASON; any other failure, or a pass once fixed, turns the
  run red. Every one starts with a positive control on the valid path.

No network: every HTTP reply is a real `requests.Response` built in memory and
handed to the code through a patched `requests.get` / `throttled_get`
(conftest's socket guard backs that up). Nothing here opens PowerPoint, a GUI
or a browser.

Cost tests follow `tests/test_fuzz_crashes_issue11.py`: a parser's cost is
measured against one linear regex pass over the SAME text on the same host,
never against a wall-clock budget, so a slow machine slows both sides.
"""

from __future__ import annotations

import json
import math
import re
import struct
import tempfile
import time
from pathlib import Path

import pymupdf
import pytest
import requests
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from PIL import Image

from figcite import (
    browser,
    clipboard,
    crossref,
    deck,
    pdfgrab,
    pmc,
    provenance,
    service,
    session_tabs,
    store,
    zotero,
)


def _fast(n: int):
    return settings(
        max_examples=n,
        derandomize=True,
        database=None,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
    )


def _response(body, status: int = 200, url: str = "https://example.invalid/") -> requests.Response:
    """A real `requests.Response`, so `.json()` and `.raise_for_status()` raise
    exactly what they raise on the wire, not what a stand-in believes."""
    r = requests.Response()
    r.status_code = status
    r.url = url
    r.encoding = "utf-8"
    if isinstance(body, bytes):
        r._content = body
    elif isinstance(body, str):
        r._content = body.encode("utf-8")
    else:
        r._content = json.dumps(body).encode("utf-8")
        r.headers["Content-Type"] = "application/json"
    return r


def _best_of(fn, reps: int = 3) -> float:
    best = math.inf
    for _ in range(reps):
        t0 = time.perf_counter()
        fn()
        best = min(best, time.perf_counter() - t0)
    return best


def _cost_in_passes(fn, text: str, one_pass_pattern: str) -> float:
    """How many linear regex passes over `text` one call of `fn` costs."""
    one = _best_of(lambda: re.findall(one_pass_pattern, text))
    cost = _best_of(lambda: fn(text), reps=2)
    return cost / one


# A linear parser costs a handful of passes; the quadratic ones below cost
# thousands at these lengths. 50x sits far from both, as in issue #11's test.
_LINEAR_BUDGET = 50


# ===================================================================== LZ4


def _lz4_lengths(n: int) -> bytes:
    """The 255-chunk continuation of a length that reached the 15 escape."""
    rest = n - 15
    return b"\xff" * (rest // 255) + bytes([rest % 255])


def _lz4_encode(data: bytes, window: int = 64) -> bytes:
    """A small greedy LZ4 block encoder: the oracle the decoder is checked against.

    Emits real back-references, including ones that overlap their own output
    (offset 1, a run), so a round trip exercises the match path as well as the
    literal path and both 15/255 length escapes.
    """
    out = bytearray()
    lit_start = i = 0
    n = len(data)

    def emit(literals: bytes, offset: int = 0, match: int = 0) -> None:
        lit = len(literals)
        mcode = match - 4 if match else 0
        out.append((min(lit, 15) << 4) | min(mcode, 15))
        if lit >= 15:
            out.extend(_lz4_lengths(lit))
        out.extend(literals)
        if match:
            out.extend(struct.pack("<H", offset))
            if mcode >= 15:
                out.extend(_lz4_lengths(mcode))

    while i < n:
        best_len = best_off = 0
        for off in range(1, min(i, window) + 1):
            k = 0
            while i + k < n and data[i + k - off] == data[i + k]:
                k += 1
            if k > best_len:
                best_len, best_off = k, off
        if best_len >= 4:
            emit(data[lit_start:i], best_off, best_len)
            i += best_len
            lit_start = i
        else:
            i += 1
    if lit_start < n:
        emit(data[lit_start:])
    return bytes(out)


def _mozlz4(payload: bytes) -> bytes:
    return session_tabs.MAGIC + struct.pack("<I", len(payload)) + _lz4_encode(payload)


repetitive_bytes = st.lists(
    st.sampled_from([b"a", b"b", b"ab", b"\x00", b"\xff" * 20]), max_size=60
).map(b"".join) | st.binary(max_size=80)


@_fast(300)
@given(repetitive_bytes)
@example(b"x" * 300)  # one literal, then a 295-long overlapping run
@example(bytes(range(40)))  # 40 literals: the 15 escape plus a continuation
def test_lz4_decodes_every_block_the_reference_encoder_writes(data):
    block = _lz4_encode(data)
    assert session_tabs.lz4_block_decompress(block, len(data)) == data
    # `expected` truncates, and only truncates.
    assert session_tabs.lz4_block_decompress(block, len(data) // 2) == data[: len(data) // 2]


def test_lz4_refuses_a_back_offset_with_valueerror_and_still_decodes_a_good_one():
    # Positive control: literal "ab", then offset 2, match 4 -> "ababab".
    assert session_tabs.lz4_block_decompress(b"\x20ab\x02\x00", 6) == b"ababab"
    with pytest.raises(ValueError, match="corrupt LZ4 back-offset 0 at byte 5"):
        session_tabs.lz4_block_decompress(b"\x20ab\x00\x00", 6)
    with pytest.raises(ValueError, match="corrupt LZ4 back-offset 3 at byte 5"):
        session_tabs.lz4_block_decompress(b"\x20ab\x03\x00", 6)


# Was a strict xfail until the fix landed: lz4_block_decompress raises IndexError on a block cut
# inside a length escape or back-offset
def test_lz4_a_block_cut_anywhere_is_bytes_or_valueerror_never_indexerror():
    # Positive control: the one truncation the decoder already handles (cut
    # inside a literal run) returns the bytes that survived.
    assert session_tabs.lz4_block_decompress(b"\x90abc", 16) == b"abc"

    whole = _lz4_encode(b"0123456789abcdefghij" + b"z" * 40)  # escape + match
    assert session_tabs.lz4_block_decompress(whole, 60) == b"0123456789abcdefghij" + b"z" * 40
    for cut in range(1, len(whole)):
        try:
            got = session_tabs.lz4_block_decompress(whole[:cut], 60)
        except ValueError:
            continue
        assert isinstance(got, bytes)


def _write(tmp_path: Path, name: str, blob: bytes) -> Path:
    p = tmp_path / name
    p.write_bytes(blob)
    return p


# Was a strict xfail until the fix landed: read_mozlz4 raises struct.error on a file cut inside its
# 4-byte size header
def test_read_mozlz4_refuses_a_short_file_with_valueerror(tmp_path):
    good = _write(tmp_path, "good.jsonlz4", _mozlz4(b'{"windows": []}'))
    assert session_tabs.read_mozlz4(good) == b'{"windows": []}'
    with pytest.raises(ValueError, match="is not a mozLz4 file"):
        session_tabs.read_mozlz4(_write(tmp_path, "magic.jsonlz4", b"mozLz41\0" + b"\0" * 8))

    short = _write(tmp_path, "short.jsonlz4", session_tabs.MAGIC + b"\x0f")
    with pytest.raises(ValueError):
        session_tabs.read_mozlz4(short)


# ============================================================ session store

tab_entry = st.fixed_dictionaries(
    {"url": st.sampled_from(["", "https://a.org/1", "https://b.org/x", "about:blank"])},
    optional={"title": st.none() | st.text(max_size=6)},
)
session_tab = st.fixed_dictionaries(
    {"entries": st.lists(tab_entry, max_size=3)},
    optional={"index": st.integers(-1, 4)},
)
session_doc = st.fixed_dictionaries(
    {
        "windows": st.lists(
            st.fixed_dictionaries(
                {}, optional={"tabs": st.none() | st.lists(session_tab, max_size=3)}
            ),
            max_size=3,
        )
    }
)


def _tabs_oracle(doc: dict) -> list[dict[str, str]]:
    want = []
    for w in doc["windows"]:
        for t in w.get("tabs") or []:
            entries = t["entries"]
            i = t.get("index", len(entries)) - 1
            if 0 <= i < len(entries) and entries[i]["url"]:
                want.append({"url": entries[i]["url"], "title": entries[i].get("title") or ""})
    return want


@_fast(150)
@given(session_doc)
def test_open_tabs_reads_the_shown_entry_of_every_tab_in_any_wellformed_store(doc):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "recovery.jsonlz4"
        p.write_bytes(_mozlz4(json.dumps(doc).encode("utf-8")))
        assert session_tabs.open_tabs(p) == _tabs_oracle(doc)
        # A store cut mid-write reads as no tabs, not a crash.
        p.write_bytes(p.read_bytes()[:-3] if len(p.read_bytes()) > 15 else b"mozLz40\0")
        assert session_tabs.open_tabs(p) in ([], _tabs_oracle(doc))


def test_tab_candidates_keep_one_lead_per_doi_and_never_the_local_ui(tmp_path):
    doc = {
        "windows": [
            {
                "tabs": [
                    {"entries": [{"url": "https://doi.org/10.1234/abc", "title": "A"}]},
                    {"entries": [{"url": "https://x.org/10.1234/abc/full", "title": "dup"}]},
                    {"entries": [{"url": "http://127.0.0.1:8765/10.1234/ui", "title": "ui"}]},
                    {"entries": [{"url": "file:///10.1234/local.pdf", "title": "f"}]},
                    {
                        "entries": [
                            {"url": "https://www.nature.com/articles/s41586-020-2649-2#Fig1"}
                        ]
                    },
                ]
            }
        ]
    }
    p = _write(tmp_path, "r.jsonlz4", _mozlz4(json.dumps(doc).encode()))
    got = [(c["doi"], c["title"], c["container"]) for c in session_tabs.tab_candidates(p)]
    assert got == [
        ("10.1234/abc", "A", "doi.org"),
        ("10.1038/s41586-020-2649-2", "", "www.nature.com"),
    ]


# Was a strict xfail until the fix landed: open_tabs raises on one tab whose index is null, losing
# every well-formed tab
def test_one_malformed_tab_does_not_cost_the_others(tmp_path):
    good = {"entries": [{"url": "https://doi.org/10.1234/kept", "title": "kept"}], "index": 1}
    ok = _write(
        tmp_path, "ok.jsonlz4", _mozlz4(json.dumps({"windows": [{"tabs": [good]}]}).encode())
    )
    assert session_tabs.open_tabs(ok) == [{"url": "https://doi.org/10.1234/kept", "title": "kept"}]

    bad = {"entries": [{"url": "https://doi.org/10.1234/odd"}], "index": None}
    store_ = {"windows": [{"tabs": [bad, good]}]}
    p = _write(tmp_path, "bad.jsonlz4", _mozlz4(json.dumps(store_).encode()))
    assert session_tabs.open_tabs(p) == [{"url": "https://doi.org/10.1234/kept", "title": "kept"}]


# ========================================================= embedded records


@pytest.fixture(scope="module")
def tagged_images():
    """A PNG and a JPEG carrying one record, written by figcite's own `embed`."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        im = Image.effect_noise((48, 40), 70).convert("RGB")
        out = {}
        for ext, fmt in (("png", "PNG"), ("jpg", "JPEG")):
            # `embed` picks the container by the SOURCE's format first, so a
            # JPEG out needs a JPEG in.
            im.save(d / f"src.{ext}", fmt)
            rec = provenance.Record(
                doi="10.1234/fig.1", citation="Müller, A. (2020). Figures.", confirmed=True
            )
            provenance.embed(d / f"src.{ext}", d / f"out.{ext}", rec)
            out[ext] = (d / f"out.{ext}").read_bytes()
        assert out["png"][:8] == b"\x89PNG\r\n\x1a\n" and out["jpg"][:2] == b"\xff\xd8"
        yield out


@_fast(250)
@given(st.data())
def test_a_damaged_png_reads_as_its_record_or_as_none_never_as_another(tagged_images, data):
    blob = tagged_images["png"]
    whole = provenance.read_embedded(blob)
    assert (whole.doi, whole.citation, whole.sha256) == (
        "10.1234/fig.1",
        "Müller, A. (2020). Figures.",
        provenance.sha256_bytes(blob),
    )

    pos = data.draw(st.integers(0, len(blob) - 1))
    if data.draw(st.booleans()):
        damaged = blob[:pos]
    else:
        damaged = blob[:pos] + bytes([blob[pos] ^ data.draw(st.integers(1, 255))]) + blob[pos + 1 :]
    got = provenance.read_embedded(damaged)
    # PNG chunks carry a CRC: damage either leaves the record whole or loses it.
    if got is not None:
        assert (got.doi, got.citation) == ("10.1234/fig.1", "Müller, A. (2020). Figures.")
        assert got.sha256 == provenance.sha256_bytes(damaged)


@pytest.mark.xfail(
    strict=True,
    raises=OSError,
    reason="read_embedded's JPEG/EXIF branch hashes the pixels outside its try: OSError on damaged pixels",
)
@_fast(250)
@given(st.data())
def test_a_damaged_jpeg_reads_as_a_citation_or_none_never_an_exception(tagged_images, data):
    blob = tagged_images["jpg"]
    whole = provenance.read_embedded(blob)
    assert (whole.citation, whole.confirmed) == ("Müller, A. (2020). Figures.", False)

    pos = data.draw(st.integers(0, len(blob) - 1))
    if data.draw(st.booleans()):
        damaged = blob[:pos]
    else:
        damaged = blob[:pos] + bytes([blob[pos] ^ data.draw(st.integers(1, 255))]) + blob[pos + 1 :]
    got = provenance.read_embedded(damaged)
    # EXIF has no checksum, so a flipped byte may change the text; it must
    # still come back as an unconfirmed text record or as nothing.
    assert got is None or (isinstance(got.citation, str) and got.confirmed is False)


def _deck_of(tmp_path: Path, *images: bytes) -> Path:
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    for i, blob in enumerate(images):
        p = tmp_path / f"pic{i}.jpg"
        p.write_bytes(blob)
        slide.shapes.add_picture(str(p), Inches(1 + 3 * i), Inches(1), Inches(2.5), Inches(2))
    out = tmp_path / f"deck{len(images)}.pptx"
    prs.save(out)
    return out


@pytest.mark.xfail(
    strict=True,
    raises=OSError,
    reason="read_embedded hashes a cut-off JPEG outside its try, so `figcite audit` crashes on the deck",
)
def test_a_cut_off_tagged_jpeg_in_a_deck_is_one_row_not_a_crashed_audit(tagged_images, tmp_path):
    blob = tagged_images["jpg"]
    whole = deck.audit(_deck_of(tmp_path, blob))
    assert [(r["matched_by"], r["record"].citation) for r in whole["rows"]] == [
        ("embedded-metadata", "Müller, A. (2020). Figures.")
    ]

    cut = blob[: len(blob) * 2 // 3]
    got = deck.audit(_deck_of(tmp_path, blob, cut))
    assert got["pictures"] == 2
    assert (got["rows"][0]["matched_by"], got["rows"][0]["record"].citation) == (
        "embedded-metadata",
        "Müller, A. (2020). Figures.",
    )


# ================================================================== DOIs

doi_prefix = st.integers(1000, 999_999_999).map(lambda n: f"10.{n}")
doi_suffix = st.from_regex(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,24}[A-Za-z0-9]", fullmatch=True)
planted_doi = st.builds(lambda p, s: f"{p}/{s}", doi_prefix, doi_suffix)
prose = st.text(alphabet="abcdefghij XYZ", max_size=30)


@_fast(300)
@given(prose, planted_doi, st.sampled_from(["", ".", ",", ";", ":", ").", "]", "),"]), prose)
def test_find_dois_reads_a_planted_doi_exactly_through_prose_punctuation(pre, doi, trail, post):
    text = f"{pre} ({doi}{trail} {post}" if trail.startswith(")") else f"{pre} {doi}{trail} {post}"
    assert crossref.find_dois(text) == [doi]
    assert crossref.find_dois(pre + " " + post) == []


@_fast(200)
@given(
    planted_doi,
    st.sampled_from(["", "doi:", "DOI: ", "https://doi.org/", "http://dx.doi.org/", "  doi:  "]),
    st.sampled_from(["", ".", " ", ",", ";", ")", "]", "}", ">"]),
)
def test_normalize_doi_strips_one_known_wrapper_to_the_exact_doi(doi, wrapper, trail):
    assert crossref.normalize_doi(wrapper + doi + trail) == doi
    assert crossref.normalize_doi(doi) == doi


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="normalize_doi leaves 'DOI: https://doi.org/<doi>' (as journals print it) a URL",
)
def test_a_labelled_doi_url_normalizes_to_the_doi_and_is_asked_for_as_one(monkeypatch, tmp_path):
    assert crossref.normalize_doi("doi: 10.1016/j.cell.2020.01.001") == "10.1016/j.cell.2020.01.001"
    assert (
        crossref.normalize_doi("https://doi.org/10.1016/j.cell.2020.01.001")
        == "10.1016/j.cell.2020.01.001"
    )

    asked = []

    def fake_get(url, **kw):
        asked.append(url)
        return _response({"message": {"title": ["T"], "DOI": "10.1016/j.cell.2020.01.001"}})

    monkeypatch.setattr(crossref, "CACHE", tmp_path)
    monkeypatch.setattr(crossref, "throttled_get", fake_get)
    crossref.fetch_work("DOI: https://doi.org/10.1016/j.cell.2020.01.001", use_cache=False)
    assert asked == ["https://api.crossref.org/works/10.1016/j.cell.2020.01.001"]


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="find_dois yields '10.1234/' (empty suffix) for '10.1234/.', and discover_doi grounds it",
)
def test_a_bare_prefix_is_not_a_doi_and_does_not_hide_the_real_one(tmp_path):
    def pdf(text: str) -> Path:
        doc = pymupdf.open()
        doc.new_page().insert_text((72, 72), text)
        p = tmp_path / f"p{len(list(tmp_path.iterdir()))}.pdf"
        doc.save(p)
        doc.close()
        return p

    assert pdfgrab.discover_doi(pdf("Article doi: 10.1234/real.5")) == (
        "10.1234/real.5",
        "text of page 1",
    )

    assert crossref.find_dois("member prefix (10.1234/).") == []
    got = pdfgrab.discover_doi(
        pdf("Crossref member prefix (10.1234/). Article doi: 10.1234/real.5")
    )
    assert got == ("10.1234/real.5", "text of page 1")


url_tail = st.builds(
    lambda parts, slash: "".join(parts) + slash,
    st.lists(
        st.sampled_from(["/full", "/abstract", "/pdf", "/epdf", ".pdf", ".full", "v2"]), max_size=3
    ),
    st.sampled_from(["", "/"]),
)
url_doi_suffix = st.from_regex(r"[a-uw-z0-9]{1,12}(?:[.-][0-9]{1,5}){0,3}", fullmatch=True)


@_fast(300)
@given(doi_prefix, url_doi_suffix, url_tail, st.sampled_from(["", "?af=R", "#fig1", "&x=1"]))
def test_doi_from_url_text_reads_the_planted_doi_through_publisher_tails(
    prefix, suffix, tail, query
):
    doi = f"{prefix}/{suffix}"
    url = f"https://journals.example.org/doi/{doi}{tail}{query}"
    assert browser.doi_from_url_text(url) == doi
    assert browser.doi_from_url_text(f"https://journals.example.org/doi/{suffix}{query}") is None


@_fast(200)
@given(
    st.from_regex(r"s[0-9]{5}-0[0-9]{2}-[0-9]{4,5}-[0-9x]", fullmatch=True),
    st.sampled_from(["", ".pdf", "/", "?error=cookies_not_supported", "#Fig1"]),
)
def test_nature_article_ids_map_to_their_doi_whatever_follows(article, tail):
    url = f"https://www.nature.com/articles/{article}{tail}"
    assert browser.doi_from_publisher_pattern(url) == f"10.1038/{article}"
    assert browser.doi_from_publisher_pattern(f"https://www.example.org/articles/{article}") is None


@_fast(300)
@given(st.text(max_size=40))
@example("2020-01-01T00:00:00+00:00")
def test_a_capture_time_reads_as_epoch_seconds_or_none(text):
    assert browser._capture_epoch("2020-01-01T00:00:00+00:00") == 1577836800.0
    got = browser._capture_epoch(text)
    assert got is None or isinstance(got, float)


# ========================================================== remote replies


json_leaf = (
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=8)
)
reply_keys = st.sampled_from(
    ["resultList", "result", "doi", "pmcid", "title", "message", "items", "DOI", "score", "records"]
)
json_reply = st.recursive(
    json_leaf,
    lambda c: (
        st.lists(c, max_size=3) | st.dictionaries(reply_keys | st.text(max_size=4), c, max_size=4)
    ),
    max_leaves=12,
)


@_fast(300)
@given(json_reply)
def test_lookup_dois_accounts_for_its_batch_whatever_europe_pmc_answers(monkeypatch, body):
    good = {
        "resultList": {
            "result": [
                {
                    "doi": "10.1/A",
                    "pmcid": "PMC9",
                    "title": "T",
                    "pubYear": "2020",
                    "isOpenAccess": "Y",
                }
            ]
        }
    }
    monkeypatch.setattr(pmc, "_get_with_retry", lambda url, **kw: json.dumps(good).encode())
    assert pmc.lookup_dois(["10.1/A"]) == pmc.Lookup(
        records=[pmc.PmcRecord("10.1/a", "PMC9", "T", "2020", True)], unreachable={}
    )

    monkeypatch.setattr(pmc, "_get_with_retry", lambda url, **kw: json.dumps(body).encode())
    got = pmc.lookup_dois(["10.1/A"])
    if got.unreachable:
        assert list(got.unreachable) == ["10.1/a"] and got.records == []
        assert got.unreachable["10.1/a"].startswith("lookup did not complete: ")
    else:
        assert all(isinstance(r, pmc.PmcRecord) for r in got.records)


@_fast(300)
@given(json_reply)
def test_search_bibliographic_answers_candidates_or_says_it_failed(monkeypatch, body):
    good = {
        "message": {
            "items": [
                {
                    "DOI": "10.1/x",
                    "score": 12.34,
                    "title": ["T"],
                    "type": "journal-article",
                    "issued": {"date-parts": [[2020]]},
                }
            ]
        }
    }
    monkeypatch.setattr(crossref, "throttled_get", lambda url, **kw: _response(good))
    assert crossref.search_bibliographic("q") == [
        {
            "doi": "10.1/x",
            "score": 12.3,
            "title": "T",
            "year": 2020,
            "container": "",
            "type": "journal-article",
            "source": "crossref",
        }
    ]

    monkeypatch.setattr(crossref, "throttled_get", lambda url, **kw: _response(body))
    try:
        got = crossref.search_bibliographic("q")
    except RuntimeError as e:
        assert str(e).startswith("CrossRef search failed: ")
    else:
        assert all(
            set(c) == {"doi", "score", "title", "year", "container", "type", "source"} for c in got
        )


@pytest.mark.xfail(
    strict=True,
    raises=KeyError,
    reason="fetch_work lets a 200 that is not a work escape as KeyError('message'), unlike a failed request",
)
def test_fetch_work_says_crossref_failed_when_a_200_holds_no_work(monkeypatch, tmp_path):
    monkeypatch.setattr(crossref, "CACHE", tmp_path)
    monkeypatch.setattr(
        crossref, "throttled_get", lambda url, **kw: _response({"message": {"DOI": "10.1/x"}})
    )
    assert crossref.fetch_work("10.1/x", use_cache=False) == {"DOI": "10.1/x"}

    monkeypatch.setattr(crossref, "throttled_get", lambda url, **kw: _response({"status": "ok"}))
    with pytest.raises(RuntimeError, match="CrossRef"):
        crossref.fetch_work("10.1/y", use_cache=False)


def _pmc_xml(body: str) -> bytes:
    return f'<article xmlns:xlink="http://www.w3.org/1999/xlink"><body>{body}</body></article>'.encode()


_FIG = (
    "<fig><label>Figure 1</label><caption><p>Cells.</p></caption>"
    '<graphic content-type="thumb" xlink:href="t.jpg"/><graphic xlink:href="g1.jpg"/></fig>'
)


@_fast(300)
@given(
    st.text(max_size=120)
    | st.sampled_from(
        ["<a>", "<fig>", "<fig><graphic/></fig>", "<!DOCTYPE a [<!ENTITY e 'x'>]><a>&e;</a>"]
    )
)
def test_figures_of_reads_fig_xml_or_refuses_it_as_xml(monkeypatch, text):
    monkeypatch.setattr(pmc, "_get", lambda url, **kw: _pmc_xml(_FIG))
    assert pmc.figures_of("PMC1") == [pmc.FigureRef("Figure 1", "g1.jpg", "Figure 1 Cells.")]

    from defusedxml import DefusedXmlException
    from xml.etree.ElementTree import ParseError

    monkeypatch.setattr(pmc, "_get", lambda url, **kw: text.encode("utf-8"))
    try:
        got = pmc.figures_of("PMC1")
    except (ParseError, DefusedXmlException):
        return
    assert all(isinstance(f, pmc.FigureRef) and f.filename for f in got)


def test_figures_of_refuses_entity_expansion_rather_than_expanding_it(monkeypatch):
    from defusedxml import EntitiesForbidden

    monkeypatch.setattr(pmc, "_get", lambda url, **kw: _pmc_xml(_FIG))
    assert [f.filename for f in pmc.figures_of("PMC1")] == ["g1.jpg"]

    bomb = (
        '<?xml version="1.0"?><!DOCTYPE a [<!ENTITY l "lol">'
        '<!ENTITY l2 "&l;&l;&l;&l;&l;&l;&l;&l;&l;&l;">]><a>&l2;</a>'
    )
    monkeypatch.setattr(pmc, "_get", lambda url, **kw: bomb.encode())
    with pytest.raises(EntitiesForbidden):
        pmc.figures_of("PMC1")


def _listing(*prefixes: str) -> bytes:
    return "".join(
        f"<CommonPrefixes><Prefix>{p}</Prefix></CommonPrefixes>" for p in prefixes
    ).encode()


@_fast(200)
@given(
    st.lists(st.integers(0, 10_000), min_size=1, max_size=6),
    st.lists(st.text(max_size=4), max_size=3),
)
def test_s3_prefix_picks_the_newest_numbered_version(monkeypatch, versions, noise):
    noise = [f"PMC7.{n}/" for n in noise if not n.isdecimal() and "<" not in n]
    monkeypatch.setattr(
        pmc, "_get", lambda url, **kw: _listing(*[f"PMC7.{v}/" for v in versions], *noise)
    )
    assert pmc.s3_prefix("PMC7") == f"PMC7.{max(versions)}/"

    monkeypatch.setattr(pmc, "_get", lambda url, **kw: _listing(*noise))
    assert pmc.s3_prefix("PMC7") is None


@pytest.mark.xfail(
    strict=True,
    raises=ValueError,
    reason="s3_prefix tests a version with str.isdigit(), which passes '²' that int() rejects",
)
def test_s3_prefix_skips_a_version_that_is_a_digit_but_not_a_number(monkeypatch):
    monkeypatch.setattr(pmc, "_get", lambda url, **kw: _listing("PMC1.1/", "PMC1.2/"))
    assert pmc.s3_prefix("PMC1") == "PMC1.2/"

    monkeypatch.setattr(pmc, "_get", lambda url, **kw: _listing("PMC1.1/", "PMC1.2/", "PMC1.²/"))
    assert pmc.s3_prefix("PMC1") == "PMC1.2/"


# ---------------------------------------------------------------- zotero


@pytest.fixture
def zotero_configured(monkeypatch):
    monkeypatch.setattr(zotero, "credentials", lambda: ("k", "123", "user"))
    monkeypatch.setattr(time, "sleep", lambda s: None)


@_fast(300)
@given(
    st.dictionaries(
        st.sampled_from(["DOI", "url", "title", "key"]),
        st.text(alphabet="abc10./:dxoirg ", max_size=40),
        max_size=4,
    )
)
@example({"DOI": "0"})
@example({"DOI": "0", "url": "https://doi.org/10.1234/X.y"})
@example({"DOI": "10.1234/ab", "url": "https://doi.org/10.9999/c"})
@example({"DOI": "doi.org/10.1234/ab"})
def test_zotero_doi_of_reads_the_field_first_then_a_doi_org_url(item):
    assert zotero._doi_of({"DOI": "", "url": "https://doi.org/10.1234/X.y"}) == (
        "10.1234/X.y",
        "url",
    )
    # The DOI field is free text: it is the answer when it IS a DOI, or holds
    # exactly one; anything else ("0", "n/a") falls through to the url, as an
    # empty field does (PR #119; it used to be cited as the DOI itself).
    doi, src = zotero._doi_of(item)
    field = crossref.normalize_doi(item.get("DOI") or "")
    inside = crossref.find_dois(item.get("DOI") or "")
    if field and re.fullmatch(r"10\.\d+(?:\.\d+)*/\S+", field):
        assert (doi, src) == (field, "doi-field")
    elif len(inside) == 1:
        assert (doi, src) == (inside[0], "doi-field")
    elif src:
        assert src == "url" and doi.startswith("10.") and doi in item["url"]
    else:
        assert doi == ""


def test_a_zotero_page_that_is_not_json_reads_as_unreachable(monkeypatch, zotero_configured):
    page = [
        {
            "data": {
                "key": "K1",
                "title": "A title",
                "DOI": "10.1/x",
                "creators": [{"lastName": "Li"}],
            }
        }
    ]
    monkeypatch.setattr(zotero.requests, "get", lambda url, **kw: _response(page))
    assert zotero.fetch_library() == [
        {
            "key": "K1",
            "title": "A title",
            "doi": "10.1/x",
            "doi_source": "doi-field",
            "url": "",
            "date": "",
            "itemType": "",
            "creators": ["Li"],
        }
    ]

    portal = _response("<html><body>Sign in to the Wi-Fi</body></html>")
    portal.headers["Content-Type"] = "text/html"
    monkeypatch.setattr(zotero.requests, "get", lambda url, **kw: portal)
    with pytest.raises(zotero.LookupUnavailable):
        zotero.fetch_library()
    monkeypatch.setattr(zotero, "library", lambda max_age_hours=None: zotero.fetch_library())
    assert zotero.resolve("A long enough title")["available"] is False


# ---------------------------------------------------------------- NCBI / PII

_PUBMED = "https://pubmed.ncbi.nlm.nih.gov/31234567/"
_PII = "https://www.sciencedirect.com/science/article/pii/S0092867420301234"


@pytest.mark.xfail(
    strict=True,
    raises=TypeError,
    reason="doi_from_ncbi_id iterates a null records/articleids; the TypeError escapes url_to_doi",
)
def test_an_ncbi_reply_without_an_answer_is_a_failed_lookup(monkeypatch):
    monkeypatch.setattr(browser, "fetch_work", lambda doi: {"DOI": doi})
    ok = {"result": {"31234567": {"articleids": [{"idtype": "doi", "value": "10.1/pm"}]}}}
    monkeypatch.setattr(browser.requests, "get", lambda url, **kw: _response(ok))
    assert browser.url_to_doi(_PUBMED, allow_fetch=False) == (
        "10.1/pm",
        "a PubMed/PMC identifier in the URL, resolved and verified in CrossRef",
    )

    for url, body in (
        (_PUBMED, {"result": {"31234567": {"articleids": None}}}),
        ("https://pmc.ncbi.nlm.nih.gov/articles/PMC123/", {"records": None}),
    ):
        monkeypatch.setattr(browser.requests, "get", lambda u, _b=body, **kw: _response(_b))
        doi, why = browser.url_to_doi(url, allow_fetch=False)
        assert doi is None and why.startswith("LOOKUP FAILED"), why


@pytest.mark.xfail(
    strict=True,
    raises=TypeError,
    reason="doi_from_alternative_id takes len() of a null items list; the TypeError escapes url_to_doi",
)
def test_an_alternative_id_reply_without_items_is_a_failed_lookup(monkeypatch):
    monkeypatch.setattr(browser, "fetch_work", lambda doi: {"DOI": doi})
    ok = {"message": {"items": [{"DOI": "10.1016/j.cell.2020.02.012"}]}}
    monkeypatch.setattr(browser, "throttled_get", lambda url, **kw: _response(ok))
    assert browser.url_to_doi(_PII, allow_fetch=False)[0] == "10.1016/j.cell.2020.02.012"

    monkeypatch.setattr(
        browser, "throttled_get", lambda url, **kw: _response({"message": {"items": None}})
    )
    doi, why = browser.url_to_doi(_PII, allow_fetch=False)
    assert doi is None and why.startswith("LOOKUP FAILED"), why


# ============================================================ library files


@pytest.mark.xfail(
    strict=True,
    raises=AttributeError,
    reason="_library_path_for calls .get on a sidecar that holds a JSON array (/api/thumb answers 500)",
)
def test_a_sidecar_that_is_not_an_object_is_skipped_like_one_that_does_not_parse(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(store, "LIBRARY", tmp_path)
    sha = "ab" * 32
    (tmp_path / "b.png").write_bytes(b"png")
    (tmp_path / "b.png.figcite.json").write_text(json.dumps({"sha256": sha}), encoding="utf-8")
    (tmp_path / "a.png").write_bytes(b"png")
    (tmp_path / "a.png.figcite.json").write_text("{not json", encoding="utf-8")
    assert service._library_path_for(sha) == tmp_path / "b.png"

    (tmp_path / "a.png.figcite.json").write_text("[1, 2]", encoding="utf-8")
    assert service._library_path_for(sha) == tmp_path / "b.png"


# ============================================================ titles


title_words = (
    st.text(alphabet="abcdefghij 0123", min_size=1, max_size=30).map(str.strip).filter(bool)
)


@_fast(300)
@given(
    title_words,
    st.sampled_from(
        [
            " - Mozilla Firefox",
            " — Mozilla Firefox Private Browsing",
            " - Google Chrome",
            " – Microsoft Edge",
            "",
        ]
    ),
)
def test_strip_browser_suffix_gives_back_the_page_title(title, suffix):
    assert browser.strip_browser_suffix(title + suffix) == title


@_fast(300)
@given(
    title_words,
    st.sampled_from(
        [
            " - Mozilla Firefox",
            " — Google Chrome",
            " | Microsoft Edge",
            " - ScienceDirect",
            " | PubMed",
            " and 3 more pages - Microsoft Edge",
            "",
        ]
    ),
    st.sampled_from(["", "(3) "]),
)
def test_clean_browser_title_gives_back_the_searchable_title(title, suffix, unread):
    assert clipboard.clean_browser_title(unread + title + suffix) == title


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="clean_browser_title keeps ' — Mozilla Firefox Private Browsing', which reaches CrossRef search",
)
def test_a_private_window_title_is_searched_without_the_browser_name(monkeypatch):
    asked = []
    monkeypatch.setattr(
        clipboard, "browser_resolve", lambda cap: {"doi": None, "evidence": "no history"}
    )
    monkeypatch.setattr(
        clipboard.zotero, "resolve_page_title", lambda q: {"evidence": "z", "candidates": []}
    )
    monkeypatch.setattr(
        clipboard, "search_bibliographic", lambda q, rows=5: asked.append(q) or [{"doi": "10.1/c"}]
    )

    clipboard.infer_source(
        {"process": "firefox", "title": "Array programming with NumPy — Mozilla Firefox"}
    )
    assert asked == ["Array programming with NumPy"]

    asked.clear()
    clipboard.infer_source(
        {
            "process": "firefox",
            "title": "Array programming with NumPy — Mozilla Firefox Private Browsing",
        }
    )
    assert asked == ["Array programming with NumPy"]


@_fast(300)
@given(st.text(max_size=60))
def test_title_variants_are_trimmed_prefixes_of_the_title_most_literal_first(title):
    assert zotero.title_variants("Array programming | Nature") == [
        "Array programming | Nature",
        "Array programming",
    ]
    got = zotero.title_variants(title)
    stripped = title.strip()
    if stripped:
        assert got[0] == stripped
    else:
        assert got == []
    for v in got:
        assert stripped.startswith(v)
    assert len({v.lower() for v in got}) == len(got)


@_fast(200)
@given(
    st.from_regex(r"[A-Z][a-z]{1,10}( et al\.)?", fullmatch=True),
    st.integers(1900, 2099),
    title_words,
)
def test_title_from_pdf_name_recovers_the_title_of_a_zotero_attachment(who, year, title):
    assert zotero.title_from_pdf_name(f"{who} - {year} - {title}.pdf") == title
    assert zotero.title_from_pdf_name(f"{title}.PDF") == title


_NBSP_RUN = " " * 6000  # a whitespace run HTML <title> does not collapse


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="strip_browser_suffix is quadratic in a whitespace run (unanchored \\s+ before the suffix)",
)
def test_strip_browser_suffix_costs_a_few_passes_not_n_squared():
    title = "Paper" + _NBSP_RUN + "x"
    assert browser.strip_browser_suffix(title + " - Mozilla Firefox") == title
    cost = _cost_in_passes(browser.strip_browser_suffix, title, r"\s")
    assert cost < _LINEAR_BUDGET, f"{cost:.0f} passes"


# Was a strict xfail until the fix landed: clean_browser_title is quadratic in a whitespace run
# (unanchored \s+ before the suffix)
def test_clean_browser_title_costs_a_few_passes_not_n_squared():
    title = "Paper" + _NBSP_RUN + "x"
    assert clipboard.clean_browser_title(title + " | ScienceDirect") == title
    cost = _cost_in_passes(clipboard.clean_browser_title, title, r"\s")
    assert cost < _LINEAR_BUDGET, f"{cost:.0f} passes"


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="zotero.title_variants (_TAB_TAIL) is quadratic in a whitespace run",
)
def test_title_variants_costs_a_few_passes_not_n_squared():
    title = "Paper" + _NBSP_RUN + "x"
    assert zotero.title_variants(title + " | Nature") == [title + " | Nature", title]
    cost = _cost_in_passes(zotero.title_variants, title, r"\s")
    assert cost < _LINEAR_BUDGET, f"{cost:.0f} passes"


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="doi_from_url_text (URL_DOI_TAIL) is quadratic in a run of version-like segments",
)
def test_doi_from_url_text_costs_a_few_passes_not_n_squared():
    assert (
        browser.doi_from_url_text("https://x.org/10.1234/abc" + "v1" * 3000 + "/full")
        == "10.1234/abc"
    )
    url = "https://x.org/10.1234/" + "v1" * 3000 + "x"
    assert browser.doi_from_url_text(url) == "10.1234/" + "v1" * 3000 + "x"
    cost = _cost_in_passes(browser.doi_from_url_text, url, r"v\d")
    assert cost < _LINEAR_BUDGET, f"{cost:.0f} passes"


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="doi_from_page_meta's CITATION_DOI_META is quadratic in '<meta' tags left unclosed",
)
def test_reading_a_pages_citation_doi_costs_a_few_passes_not_n_squared(monkeypatch):
    page = '<html><head><meta name="citation_doi" content="10.1234/page.7"></head>'
    monkeypatch.setattr(browser.requests, "get", lambda url, **kw: _response(page))
    assert browser.doi_from_page_meta("https://x.org/a") == "10.1234/page.7"

    hostile = "<meta " * 1500
    monkeypatch.setattr(browser.requests, "get", lambda url, **kw: _response(hostile))
    assert browser.doi_from_page_meta("https://x.org/a") is None
    cost = _cost_in_passes(lambda t: browser.doi_from_page_meta("https://x.org/a"), hostile, r"<")
    assert cost < _LINEAR_BUDGET, f"{cost:.0f} passes"
