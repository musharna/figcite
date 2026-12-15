"""One bad record in the session store costs that record, not the listing.

`open_tabs` reads Firefox's session JSON and `tab_candidates` filters what it
reads. Both trusted the shape of every window, tab and entry: a tab that was a
string, an `index` that was not a number, a `url` that was not text, or a URL
Python's own parser refuses raised out of the whole call. The callers then
lost every open tab, not just the odd one: `service.whereis` swallows the
exception and shows no tabs, and `clipboard._infer_from_open_tabs` reports the
whole store as unreadable. Each test below puts the bad record BETWEEN two
good ones, so the positive control (the good tabs still come back, in order)
lives in the same assertion as the negative one.

Two narrower defects are pinned here too: a DOI open in two tabs under two
spellings of its case was offered twice (a DOI is case-insensitive, and every
other de-duplication in figcite lower-cases it), and a truncated block or
header raised IndexError / struct.error where every other corrupt input to
the decoder raises ValueError.
"""

from __future__ import annotations

import json
import struct

import pytest

from figcite import session_tabs as st

# ------------------------------------------------------------------ builders


def _literal_block(payload: bytes) -> bytes:
    """A literal-only LZ4 block: one token, its length escape, the bytes."""
    n = len(payload)
    if n < 15:
        return bytes([n << 4]) + payload
    rest = n - 15
    return bytes([0xF0]) + b"\xff" * (rest // 255) + bytes([rest % 255]) + payload


def _store_bytes(raw: bytes) -> bytes:
    return st.MAGIC + struct.pack("<I", len(raw)) + _literal_block(raw)


def _write(tmp_path, session, name="recovery.jsonlz4"):
    # json.dumps writes inf/nan as Infinity/NaN, which json.loads reads back:
    # the same tokens Python's parser accepts from any file.
    p = tmp_path / name
    p.write_bytes(_store_bytes(json.dumps(session).encode()))
    return p


GOOD_A = {"index": 1, "entries": [{"url": "https://example.org/a", "title": "A"}]}
GOOD_B = {"index": 1, "entries": [{"url": "https://example.org/b", "title": "B"}]}
GOOD_TABS = [
    {"url": "https://example.org/a", "title": "A"},
    {"url": "https://example.org/b", "title": "B"},
]


# ----------------------------------------------------------------- open_tabs


BAD_TABS = [
    pytest.param("a string", id="tab-is-a-string"),
    pytest.param(None, id="tab-is-null"),
    pytest.param(7, id="tab-is-a-number"),
    pytest.param([GOOD_A], id="tab-is-a-list"),
    pytest.param({"index": None, "entries": GOOD_A["entries"]}, id="index-null"),
    pytest.param({"index": "x", "entries": GOOD_A["entries"]}, id="index-not-numeric"),
    pytest.param({"index": [1], "entries": GOOD_A["entries"]}, id="index-a-list"),
    pytest.param({"index": {"i": 1}, "entries": GOOD_A["entries"]}, id="index-an-object"),
    pytest.param({"index": float("inf"), "entries": GOOD_A["entries"]}, id="index-infinity"),
    pytest.param({"index": float("nan"), "entries": GOOD_A["entries"]}, id="index-nan"),
    pytest.param({"index": 1, "entries": {"0": GOOD_A["entries"][0]}}, id="entries-an-object"),
    pytest.param({"index": 1, "entries": "https://example.org/x"}, id="entries-a-string"),
    pytest.param({"index": 1, "entries": 3}, id="entries-a-number"),
    pytest.param({"index": 1, "entries": ["https://example.org/x"]}, id="entry-a-string"),
    pytest.param({"index": 1, "entries": [None]}, id="entry-null"),
    pytest.param({"index": 1, "entries": [["https://example.org/x"]]}, id="entry-a-list"),
    pytest.param({"index": 1, "entries": [{"url": 5}]}, id="url-a-number"),
    pytest.param({"index": 1, "entries": [{"url": ["https://example.org/x"]}]}, id="url-a-list"),
    pytest.param({"index": 1, "entries": [{"url": {"href": "https://e/x"}}]}, id="url-an-object"),
    pytest.param({"index": 1, "entries": [{"url": True}]}, id="url-true"),
]


@pytest.mark.parametrize("bad", BAD_TABS)
def test_a_malformed_tab_is_skipped_and_its_neighbours_are_read(tmp_path, bad):
    p = _write(tmp_path, {"windows": [{"tabs": [GOOD_A, bad, GOOD_B]}]})

    assert st.open_tabs(p) == GOOD_TABS


@pytest.mark.parametrize(
    "bad_window",
    [
        pytest.param("a string", id="window-a-string"),
        pytest.param(None, id="window-null"),
        pytest.param(4, id="window-a-number"),
        pytest.param([GOOD_A], id="window-a-list"),
        pytest.param({"tabs": {"t": GOOD_A}}, id="tabs-an-object"),
        pytest.param({"tabs": "abc"}, id="tabs-a-string"),
        pytest.param({"tabs": 9}, id="tabs-a-number"),
    ],
)
def test_a_malformed_window_is_skipped_and_its_neighbours_are_read(tmp_path, bad_window):
    p = _write(tmp_path, {"windows": [{"tabs": [GOOD_A]}, bad_window, {"tabs": [GOOD_B]}]})

    assert st.open_tabs(p) == GOOD_TABS


@pytest.mark.parametrize(
    "session",
    [
        pytest.param(None, id="null"),
        pytest.param([{"tabs": [GOOD_A]}], id="a-list"),
        pytest.param(12, id="a-number"),
        pytest.param("windows", id="a-string"),
        pytest.param({"windows": 3}, id="windows-a-number"),
        pytest.param({"windows": "abc"}, id="windows-a-string"),
        pytest.param({"windows": {"w": {"tabs": [GOOD_A]}}}, id="windows-an-object"),
    ],
)
def test_a_store_that_is_not_a_session_is_no_tabs(tmp_path, session):
    """Valid JSON that is not a session object reads as an unreadable store
    does: no tabs. Positive control: the same file, holding a session, is read."""
    assert st.open_tabs(_write(tmp_path, session)) == []

    good = _write(tmp_path, {"windows": [{"tabs": [GOOD_A, GOOD_B]}]}, name="good.jsonlz4")
    assert st.open_tabs(good) == GOOD_TABS


@pytest.mark.parametrize("title", [5, 1.5, True, ["A"], {"t": "A"}])
def test_a_title_that_is_not_text_is_empty_and_the_tab_is_kept(tmp_path, title):
    """A missing or null title already reads as ""; any other non-text title
    does too, so every value `open_tabs` returns is the str it is typed as."""
    tab = {"index": 1, "entries": [{"url": "https://example.org/t", "title": title}]}
    p = _write(tmp_path, {"windows": [{"tabs": [GOOD_A, tab, GOOD_B]}]})

    assert st.open_tabs(p) == [
        GOOD_TABS[0],
        {"url": "https://example.org/t", "title": ""},
        GOOD_TABS[1],
    ]


def test_a_numeric_index_still_selects_the_entry_it_names(tmp_path):
    """Positive control for the index checks: Firefox writes an integer, and
    a numeric string or a whole float names the same entry."""
    entries = [{"url": f"https://example.org/{n}", "title": n} for n in ("one", "two", "three")]
    tabs = [{"index": i, "entries": entries} for i in (2, "3", 1.0)]
    p = _write(tmp_path, {"windows": [{"tabs": tabs}]})

    assert st.open_tabs(p) == [
        {"url": "https://example.org/two", "title": "two"},
        {"url": "https://example.org/three", "title": "three"},
        {"url": "https://example.org/one", "title": "one"},
    ]


# ------------------------------------------------------------ tab_candidates


NATURE = "https://www.nature.com/articles/s41598-019-42976-3"
WILEY = "https://nph.onlinelibrary.wiley.com/doi/full/10.1111/nph.71477"


def _cand(url, doi, title, container):
    return {
        "source": "open-tab",
        "score": "",
        "doi": doi,
        "title": title,
        "container": container,
        "year": "",
        "type": "",
        "url": url,
    }


@pytest.mark.parametrize(
    "bad_url",
    [
        # An unbalanced '[' in the host: urlsplit raises "Invalid IPv6 URL".
        # The second one carries a DOI the publisher pattern would extract.
        "https://[nature.com/articles/s41586-020-2649-2",
        "http://[www.nature.com/articles/s41586-020-2649-2",
        # A bracketed IPv4 address is refused by urlsplit as well.
        "https://[127.0.0.1]/doi/10.1234/abc",
    ],
)
def test_a_url_python_cannot_split_is_skipped_and_its_neighbours_offered(tmp_path, bad_url):
    tabs = [
        {"index": 1, "entries": [{"url": NATURE, "title": "N"}]},
        {"index": 1, "entries": [{"url": bad_url, "title": "bad"}]},
        {"index": 1, "entries": [{"url": WILEY, "title": "W"}]},
    ]
    p = _write(tmp_path, {"windows": [{"tabs": tabs}]})

    assert st.tab_candidates(p) == [
        _cand(NATURE, "10.1038/s41598-019-42976-3", "N", "www.nature.com"),
        _cand(WILEY, "10.1111/nph.71477", "W", "nph.onlinelibrary.wiley.com"),
    ]


def test_a_url_that_is_not_text_is_not_a_candidate(tmp_path):
    """`tab_candidates` called `url.startswith` on whatever `open_tabs` handed
    it; a number there was AttributeError for the whole listing."""
    tabs = [
        {"index": 1, "entries": [{"url": NATURE, "title": "N"}]},
        {"index": 1, "entries": [{"url": 10.1038, "title": "number"}]},
        {"index": 1, "entries": [{"url": WILEY, "title": "W"}]},
    ]
    p = _write(tmp_path, {"windows": [{"tabs": tabs}]})

    assert [c["doi"] for c in st.tab_candidates(p)] == [
        "10.1038/s41598-019-42976-3",
        "10.1111/nph.71477",
    ]


def test_a_doi_open_under_two_spellings_of_its_case_is_offered_once(tmp_path):
    """A DOI is case-insensitive: 10.1111/NPH.71477 and 10.1111/nph.71477 name
    one paper, and `crossref.find_dois`, `bibtex` and `zotero` all de-duplicate
    on the lower-cased DOI. The first tab's spelling is the one offered.
    Positive control: a different DOI in a third tab is still offered."""
    upper = "https://nph.onlinelibrary.wiley.com/doi/full/10.1111/NPH.71477"
    nature_upper = "https://www.nature.com/articles/S41598-019-42976-3"
    tabs = [
        {"index": 1, "entries": [{"url": upper, "title": "first"}]},
        {"index": 1, "entries": [{"url": WILEY, "title": "again"}]},
        {"index": 1, "entries": [{"url": nature_upper, "title": "N1"}]},
        {"index": 1, "entries": [{"url": NATURE, "title": "N2"}]},
    ]
    p = _write(tmp_path, {"windows": [{"tabs": tabs}]})

    assert st.tab_candidates(p) == [
        _cand(upper, "10.1111/NPH.71477", "first", "nph.onlinelibrary.wiley.com"),
        _cand(nature_upper, "10.1038/S41598-019-42976-3", "N1", "www.nature.com"),
    ]


# ----------------------------------------------------- truncated LZ4 / header


@pytest.mark.parametrize(
    "block, message",
    [
        # Token says 15+ literals; the length's continuation byte is missing.
        (b"\xf0", "truncated LZ4 block: literal length at byte 1 runs past its 1 bytes"),
        # A continuation of 255 says "more follows", and nothing does.
        (b"\xf0\xff", "truncated LZ4 block: literal length at byte 2 runs past its 2 bytes"),
        # One literal, then only the low byte of the 2-byte back-offset.
        (b"\x10a\x01", "truncated LZ4 block: back-offset at byte 2 runs past its 3 bytes"),
        # A whole offset, then the match length's continuation byte is missing.
        (b"\x1fa\x01\x00", "truncated LZ4 block: match length at byte 4 runs past its 4 bytes"),
        (
            b"\x1fa\x01\x00\xff",
            "truncated LZ4 block: match length at byte 5 runs past its 5 bytes",
        ),
        # Later in a block, after a whole first sequence.
        (
            b"\x20ab\x01\x00\x10c\x02",
            "truncated LZ4 block: back-offset at byte 7 runs past its 8 bytes",
        ),
    ],
)
def test_a_block_cut_inside_a_length_or_offset_is_a_valueerror(block, message):
    """Every other corrupt block raises ValueError ("corrupt LZ4 back-offset");
    one cut short inside a length escape or an offset raised IndexError from
    indexing past the end. The cut point is named."""
    with pytest.raises(ValueError) as e:
        st.lz4_block_decompress(block, 1000)
    assert str(e.value) == message

    # Positive control: the same sequences, whole, decode.
    assert st.lz4_block_decompress(b"\x1fa\x01\x00\x00\x10z", 1000) == b"a" * 20 + b"z"
    assert st.lz4_block_decompress(b"\x10a\x01\x00\x10z", 1000) == b"aaaaaz"


def test_a_header_cut_short_is_a_valueerror_naming_the_file(tmp_path):
    """The magic was checked and the 4-byte size then unpacked from whatever
    followed; a file cut after its magic raised struct.error, which a caller
    catching the documented ValueError lets escape."""
    for tail in (b"", b"\x01", b"\x01\x02\x03"):
        p = tmp_path / f"cut{len(tail)}.jsonlz4"
        p.write_bytes(st.MAGIC + tail)
        with pytest.raises(ValueError) as e:
            st.read_mozlz4(p)
        assert str(e.value) == (
            f"{p} is cut short: a mozLz4 header is 12 bytes, the file has {8 + len(tail)}"
        )

    # Positive control: a whole header with an empty block is an empty payload,
    # and a whole header with a block decodes it.
    empty = tmp_path / "empty.jsonlz4"
    empty.write_bytes(st.MAGIC + struct.pack("<I", 0))
    assert st.read_mozlz4(empty) == b""
    whole = tmp_path / "whole.jsonlz4"
    whole.write_bytes(_store_bytes(b'{"windows":[]}'))
    assert st.read_mozlz4(whole) == b'{"windows":[]}'
