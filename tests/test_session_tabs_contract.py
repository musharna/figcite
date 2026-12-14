"""Every function in `figcite.session_tabs`, compared whole.

The older files (`test_session_tabs.py`, `test_session_tabs_decoder.py`) decode
one LZ4 sequence per block, pass each call the exact size the right answer
has, read a refusal through a substring, and read a candidate's keys rather
than its values. So the nightly mutation run (issue #19) kept alive a decoder
that lost its place on the SECOND sequence, copied one byte too many (cut back
by the size argument), read a back-offset's high byte wrongly; a header read as
signed; a candidate whose score, year, type or container was "XXXX"; and a
de-duplication that never remembered a DOI.

Every assertion here compares a whole value: the bytes decoded, the message
raised, the list of tabs, the candidate dicts. Blocks are built byte by byte by
`_seq`, so a length can be put exactly on an escape boundary.
"""

from __future__ import annotations

import struct

import pytest

from figcite import session_tabs as st


# ------------------------------------------------------------------ builders


def _len_tail(n: int) -> bytes:
    """The continuation bytes that carry a length past the nibble's 15."""
    out = bytearray()
    while n >= 255:
        out.append(255)
        n -= 255
    out.append(n)
    return bytes(out)


def _seq(lit: bytes, offset: int | None = None, match: int = 4) -> bytes:
    """One LZ4 sequence: `lit` as literals, then (unless `offset` is None) a
    match of `match` bytes copied from `offset` back. Both lengths escape."""
    hi = min(len(lit), 15)
    lo = 0 if offset is None else min(match - 4, 15)
    out = bytearray([(hi << 4) | lo])
    if len(lit) >= 15:
        out += _len_tail(len(lit) - 15)
    out += lit
    if offset is not None:
        out += struct.pack("<H", offset)
        if match - 4 >= 15:
            out += _len_tail(match - 4 - 15)
    return bytes(out)


# ------------------------------------------------------ lz4_block_decompress


def test_a_literal_length_escape_ending_below_255():
    """15 + 3 = 18 literals. The older escape test went through two 255s and a
    35, and under `pos += 1 -> pos = 1` inside the loop that block re-reads its
    first 255 for ever (mutmut records a timeout). This one ends on its first
    continuation byte, so the same mutant copies the length byte as a literal,
    loses its place and fails at once. It sits first in this file so a run
    that stops at the first failure reaches it before any block that hangs."""
    lit = b"ABCDEFGHIJKLMNOPQR"
    block = _seq(lit)
    assert block[:2] == b"\xf0\x03"

    assert st.lz4_block_decompress(block, 1000) == lit


def test_a_block_of_two_sequences_decodes_both_whole():
    """Every older block held one sequence, so the token's position was always
    byte 0 and `pos += 1 -> pos = 1` after reading it changed nothing. The size
    passed is far above the real one, so a match that copies one byte too many
    (`+= 4 -> += 5`) is not cut back to the right answer."""
    block = _seq(b"abcd", offset=2, match=6) + _seq(b"XY")

    assert block == b"\x42abcd\x02\x00\x20XY"
    assert st.lz4_block_decompress(block, 1000) == b"abcdcdcdcdXY"


def test_three_sequences_each_with_a_match():
    """Matches in the middle of a block, each reading its own token."""
    block = _seq(b"ab", offset=1, match=5) + _seq(b"c", offset=4, match=4) + _seq(b"!")

    assert st.lz4_block_decompress(block, 1000) == b"ab" + b"bbbbb" + b"c" + b"bbbc" + b"!"


def test_a_back_offset_above_255_reads_its_high_byte():
    """Every older offset fit in one byte, so the high byte was always 0 and
    `<< 8 -> >> 8` or `-> << 9` read it the same. Here the offset is 300
    (0x012C): the high byte is 1."""
    lit = bytes((i * 7 + 3) % 251 for i in range(300))
    block = _seq(lit, offset=300, match=8)
    assert block[-2:] == b"\x2c\x01"

    got = st.lz4_block_decompress(block, 1000)

    assert got == lit + lit[:8]
    # The bytes a misread offset of 44 (0x2C, the low byte alone) would copy
    # differ, so the assertion above can tell the two apart.
    assert lit[256:264] != lit[:8]


def test_a_literal_escape_followed_by_a_match():
    """The literal escape and the match on the same token."""
    lit = bytes(range(65, 65 + 20))
    block = _seq(lit, offset=20, match=20) + _seq(b"z")

    assert st.lz4_block_decompress(block, 1000) == lit + lit + b"z"


def test_a_match_length_escape_ending_below_255():
    """4 + 15 + 7 = 26 bytes of match: one continuation byte, then a token."""
    block = _seq(b"q", offset=1, match=26) + _seq(b"!")
    assert block == b"\x1fq\x01\x00\x07\x10!"

    assert st.lz4_block_decompress(block, 1000) == b"q" * 27 + b"!"


def test_the_size_argument_cuts_the_output_and_never_pads_it():
    """`expected` is an upper bound: more output is cut to it, less is
    returned as it is."""
    block = _seq(b"abcd", offset=2, match=6) + _seq(b"XY")

    assert st.lz4_block_decompress(block, 5) == b"abcdc"
    assert st.lz4_block_decompress(block, 12) == b"abcdcdcdcdXY"
    assert st.lz4_block_decompress(block, 13) == b"abcdcdcdcdXY"
    assert st.lz4_block_decompress(block, 0) == b""
    assert st.lz4_block_decompress(b"", 10) == b""


def test_a_corrupt_back_offset_is_refused_with_its_value_and_position():
    """The older refusal tests matched a substring, which a message with text
    around it still contains. The position is the byte after the offset, so a
    decoder that stepped BACK over it (`pos += 2 -> pos -= 2`) reports byte 0
    here and fails at once. The positive control comes LAST: under that mutant
    a one-literal block with a legal match re-reads its own token for ever, so
    asked first it would turn a fast failure into a timeout."""
    with pytest.raises(ValueError) as zero:
        st.lz4_block_decompress(_seq(b"A", offset=0, match=4), 100)
    assert str(zero.value) == "corrupt LZ4 back-offset 0 at byte 4"

    with pytest.raises(ValueError) as past:
        st.lz4_block_decompress(_seq(b"A", offset=2, match=4), 100)
    assert str(past.value) == "corrupt LZ4 back-offset 2 at byte 4"

    # Later in a block, the position moves with it.
    with pytest.raises(ValueError) as later:
        st.lz4_block_decompress(_seq(b"ab", offset=1, match=4) + _seq(b"c", offset=9), 100)
    assert str(later.value) == "corrupt LZ4 back-offset 9 at byte 9"

    # Positive control: the same shape with a legal offset decodes.
    assert st.lz4_block_decompress(_seq(b"A", offset=1, match=4), 100) == b"AAAAA"


# --------------------------------------------------------------- read_mozlz4


def _mozlz4(block: bytes, size: int, magic: bytes = st.MAGIC) -> bytes:
    return magic + struct.pack("<I", size) + block


def test_read_mozlz4_returns_what_the_block_decodes_to(tmp_path):
    payload = b'{"windows":[{"tabs":[]}]}'
    p = tmp_path / "recovery.jsonlz4"
    p.write_bytes(_mozlz4(_seq(payload), len(payload)))

    assert st.read_mozlz4(p) == payload
    assert st.read_mozlz4(str(p)) == payload


def test_the_size_in_the_header_cuts_the_output(tmp_path):
    """The header's size is handed to the decoder, not dropped: a header that
    claims less than the block holds gets that much."""
    payload = b"0123456789abcdef"
    p = tmp_path / "short.jsonlz4"
    p.write_bytes(_mozlz4(_seq(payload), 10))

    assert st.read_mozlz4(p) == b"0123456789"


def test_the_size_in_the_header_is_unsigned(tmp_path):
    """mozLz4's size is a little-endian uint32. Read as signed (`<i`), a size
    of 2**31 or more comes out negative, and a negative cut drops bytes from
    the END of the output: here, all of them."""
    payload = b'{"windows":[]}'
    p = tmp_path / "big.jsonlz4"
    p.write_bytes(_mozlz4(_seq(payload), 0x80000005))
    assert struct.unpack("<i", p.read_bytes()[8:12]) == (-2147483643,)

    assert st.read_mozlz4(p) == payload


def test_a_file_without_the_magic_is_refused_with_what_it_held(tmp_path):
    payload = b'{"windows":[]}'
    good = tmp_path / "good.jsonlz4"
    good.write_bytes(_mozlz4(_seq(payload), len(payload)))
    # Positive control in the same test.
    assert st.read_mozlz4(good) == payload

    bad = tmp_path / "bad.jsonlz4"
    bad.write_bytes(_mozlz4(_seq(payload), len(payload), magic=b"mozLz41\0"))
    with pytest.raises(ValueError) as e:
        st.read_mozlz4(bad)
    assert str(e.value) == (
        f"{bad} is not a mozLz4 file (magic was b'mozLz41\\x00', expected b'mozLz40\\x00')"
    )

    # A file shorter than the magic reports the bytes it had.
    tiny = tmp_path / "tiny.jsonlz4"
    tiny.write_bytes(b"moz")
    with pytest.raises(ValueError) as e:
        st.read_mozlz4(tiny)
    assert (
        str(e.value) == f"{tiny} is not a mozLz4 file (magic was b'moz', expected b'mozLz40\\x00')"
    )


# -------------------------------------------------------- session_store_path


def _store(profile, payload: bytes = b'{"windows":[]}'):
    p = profile / "sessionstore-backups" / "recovery.jsonlz4"
    p.parent.mkdir(parents=True)
    p.write_bytes(_mozlz4(_seq(payload), len(payload)))
    return p


def test_the_store_is_taken_from_the_first_profile_that_has_one(tmp_path, monkeypatch):
    """`firefox_profiles` lists the newest history first; the first of them
    holding a session store wins, and a profile without one is passed over."""
    empty, second, third = (tmp_path / n for n in ("a.empty", "b.second", "c.third"))
    for d in (empty, second, third):
        d.mkdir()
    # A store in the wrong place is not a store.
    (empty / "recovery.jsonlz4").write_bytes(b"")
    (empty / "sessionstore-backups").mkdir()
    (empty / "sessionstore-backups" / "previous.jsonlz4").write_bytes(b"")
    _store(second)
    _store(third)
    monkeypatch.setattr(st, "firefox_profiles", lambda: [empty, second, third])

    assert st.session_store_path() == second / "sessionstore-backups" / "recovery.jsonlz4"


def test_no_profile_or_no_store_is_none(tmp_path, monkeypatch):
    bare = tmp_path / "bare"
    bare.mkdir()
    monkeypatch.setattr(st, "firefox_profiles", lambda: [])
    assert st.session_store_path() is None

    monkeypatch.setattr(st, "firefox_profiles", lambda: [bare])
    assert st.session_store_path() is None

    # Positive control: the same profile, once it has a store, is found.
    _store(bare)
    assert st.session_store_path() == bare / "sessionstore-backups" / "recovery.jsonlz4"


def test_the_store_is_found_through_the_real_profile_lookup(tmp_path, monkeypatch):
    """Firefox's own layout, read by the real `browser.firefox_profiles`: only
    the Windows home folder is supplied (no PowerShell), and `win_to_wsl`
    runs for real (no `wslpath` here, or one that leaves a POSIX path as it
    is). The profile whose history was written last is asked first."""
    import os

    from figcite import browser

    root = tmp_path / "AppData" / "Roaming" / "Mozilla" / "Firefox" / "Profiles"
    old, new = root / "x1.default", root / "x2.default-release"
    for i, d in enumerate((old, new)):
        d.mkdir(parents=True)
        (d / "places.sqlite").write_bytes(b"")
        os.utime(d / "places.sqlite", (1_700_000_000 + i, 1_700_000_000 + i))
    old_store = _store(old)
    monkeypatch.setattr(browser, "_win_userprofile", lambda: str(tmp_path))

    # Only the older profile has a store: it is the one found.
    assert st.session_store_path() == old_store

    # Once the newer one has a store too, the newer one wins.
    new_store = _store(new, b'{"windows":[{"tabs":[]}]}')
    assert st.session_store_path() == new_store
    assert st.read_mozlz4(st.session_store_path()) == b'{"windows":[{"tabs":[]}]}'


# ----------------------------------------------------------------- open_tabs


def _session_file(tmp_path, session) -> object:
    import json

    raw = json.dumps(session).encode()
    p = tmp_path / "recovery.jsonlz4"
    p.write_bytes(_mozlz4(_seq(raw), len(raw)))
    return p


def _entries(*names):
    return [{"url": f"https://example.org/{n}", "title": n.upper()} for n in names]


def test_open_tabs_reads_every_window_and_every_tab_whole(tmp_path):
    p = _session_file(
        tmp_path,
        {
            "windows": [
                {
                    "tabs": [
                        # No `index`: the tab shows its last entry.
                        {"entries": _entries("a1", "a2", "a3")},
                        # index 2 of 3: the middle entry.
                        {"index": 2, "entries": _entries("b1", "b2", "b3")},
                        # Firefox writes the index as a number; a string of one is read too.
                        {"index": "1", "entries": _entries("c1", "c2")},
                        # index past the end (one and two past): no entry is shown.
                        {"index": 3, "entries": _entries("d1", "d2")},
                        {"index": 4, "entries": _entries("e1", "e2")},
                        # index 0: before the first entry.
                        {"index": 0, "entries": _entries("f1")},
                    ]
                },
                {
                    "tabs": [
                        # An entry with no url, and one with an empty url, are not tabs.
                        {"index": 1, "entries": [{"title": "No URL"}]},
                        {"index": 1, "entries": [{"url": "", "title": "Empty"}]},
                        {"index": 1, "entries": [{"url": None, "title": "Null"}]},
                        # No title, and a null one, read as "".
                        {"index": 1, "entries": [{"url": "https://example.org/untitled"}]},
                        {
                            "index": 1,
                            "entries": [{"url": "https://example.org/null", "title": None}],
                        },
                        # No entries at all, and null entries.
                        {"entries": []},
                        {"index": 1, "entries": None},
                        {"index": 1},
                        {"index": 1, "entries": _entries("last")},
                    ]
                },
            ]
        },
    )

    assert st.open_tabs(p) == [
        {"url": "https://example.org/a3", "title": "A3"},
        {"url": "https://example.org/b2", "title": "B2"},
        {"url": "https://example.org/c1", "title": "C1"},
        {"url": "https://example.org/untitled", "title": ""},
        {"url": "https://example.org/null", "title": ""},
        {"url": "https://example.org/last", "title": "LAST"},
    ]


def test_windows_and_tabs_that_are_missing_or_null_are_empty(tmp_path):
    for session in ({}, {"windows": None}, {"windows": []}):
        assert st.open_tabs(_session_file(tmp_path, session)) == [], session
    for window in ({}, {"tabs": None}, {"tabs": []}):
        session = {"windows": [window, {"tabs": [{"index": 1, "entries": _entries("x")}]}]}
        assert st.open_tabs(_session_file(tmp_path, session)) == [
            {"url": "https://example.org/x", "title": "X"}
        ], window


def test_an_unreadable_store_is_no_tabs_and_a_readable_one_is_read(tmp_path):
    """A store being rewritten under us is normal: no tabs, not an error."""
    good = _session_file(tmp_path, {"windows": [{"tabs": [{"entries": _entries("ok")}]}]})
    # Positive control in the same test.
    assert st.open_tabs(good) == [{"url": "https://example.org/ok", "title": "OK"}]

    half = tmp_path / "half.jsonlz4"
    half.write_bytes(_mozlz4(_seq(b'{"windows": [{"ta'), 17))
    assert st.open_tabs(half) == []

    not_moz = tmp_path / "plain.json"
    not_moz.write_bytes(b'{"windows": []}')
    assert st.open_tabs(not_moz) == []

    assert st.open_tabs(tmp_path / "missing.jsonlz4") == []


def test_with_no_path_the_live_store_is_read(tmp_path, monkeypatch):
    p = _session_file(tmp_path, {"windows": [{"tabs": [{"entries": _entries("live")}]}]})
    monkeypatch.setattr(st, "session_store_path", lambda: p)
    assert st.open_tabs() == [{"url": "https://example.org/live", "title": "LIVE"}]
    assert st.open_tabs(None) == [{"url": "https://example.org/live", "title": "LIVE"}]

    # A path given is read instead of the live store.
    other = tmp_path / "other"
    other.mkdir()
    q = _session_file(other, {"windows": [{"tabs": [{"entries": _entries("given")}]}]})
    assert st.open_tabs(q) == [{"url": "https://example.org/given", "title": "GIVEN"}]

    monkeypatch.setattr(st, "session_store_path", lambda: None)
    assert st.open_tabs() == []


# -------------------------------------------------------------- _is_loopback


@pytest.mark.parametrize(
    "url, expected",
    [
        # Loopback by name, in any case (urlsplit lower-cases the host).
        ("http://localhost:8765/", True),
        ("http://LOCALHOST:8765/doi/10.1111/nph.71477", True),
        ("http://localhost.localdomain/", True),
        # Loopback by address, v4 anywhere in 127/8 and v6.
        ("http://127.0.0.1:8765/", True),
        ("http://127.0.0.2/", True),
        ("http://[::1]:8765/", True),
        # Not loopback: other names and addresses.
        ("https://nph.onlinelibrary.wiley.com/doi/10.1111/nph.71477", False),
        ("http://localhost.example.org/", False),
        ("http://10.0.0.1/", False),
        ("http://[2001:db8::1]/", False),
        # No host at all is not loopback: there is nothing to be.
        ("https:///doi/10.1111/nph.71477", False),
        ("about:blank", False),
        ("", False),
    ],
)
def test_is_loopback(url, expected):
    assert st._is_loopback(url) is expected


# ------------------------------------------------------------ tab_candidates


def _tab(url, title):
    return {"index": 1, "entries": [{"url": url, "title": title}]}


def test_each_candidate_is_compared_whole(tmp_path):
    """The older test read the keys of a candidate and the value of one; every
    value here is compared. The DOI comes from the URL's text for one tab and
    from the publisher pattern for the other, both through the real
    extractors, and the container is the URL's host (lower-cased, no port)."""
    p = _session_file(
        tmp_path,
        {
            "windows": [
                {
                    "tabs": [
                        _tab(
                            "https://nph.onlinelibrary.wiley.com/doi/full/10.1111/nph.71477",
                            "AUXIN RESPONSE FACTORs",
                        ),
                        _tab(
                            "https://www.nature.com/articles/s41598-019-42976-3", "A Nature paper"
                        ),
                        _tab("http://Example.ORG:8080/doi/10.5555/abc", ""),
                    ]
                }
            ]
        },
    )

    assert st.tab_candidates(p) == [
        {
            "source": "open-tab",
            "score": "",
            "doi": "10.1111/nph.71477",
            "title": "AUXIN RESPONSE FACTORs",
            "container": "nph.onlinelibrary.wiley.com",
            "year": "",
            "type": "",
            "url": "https://nph.onlinelibrary.wiley.com/doi/full/10.1111/nph.71477",
        },
        {
            "source": "open-tab",
            "score": "",
            "doi": "10.1038/s41598-019-42976-3",
            "title": "A Nature paper",
            "container": "www.nature.com",
            "year": "",
            "type": "",
            "url": "https://www.nature.com/articles/s41598-019-42976-3",
        },
        {
            "source": "open-tab",
            "score": "",
            "doi": "10.5555/abc",
            "title": "",
            "container": "example.org",
            "year": "",
            "type": "",
            "url": "http://Example.ORG:8080/doi/10.5555/abc",
        },
    ]


def test_a_doi_open_in_two_tabs_is_offered_once_from_the_first(tmp_path):
    """`seen` must hold the DOI itself: a set that remembered anything else
    lets the second tab through."""
    p = _session_file(
        tmp_path,
        {
            "windows": [
                {
                    "tabs": [
                        _tab(
                            "https://nph.onlinelibrary.wiley.com/doi/full/10.1111/nph.71477",
                            "first",
                        ),
                        _tab("https://www.nature.com/articles/s41598-019-42976-3", "other"),
                    ]
                },
                {
                    "tabs": [
                        _tab(
                            "https://nph.onlinelibrary.wiley.com/doi/pdf/10.1111/nph.71477", "again"
                        )
                    ]
                },
            ]
        },
    )

    got = st.tab_candidates(p)

    assert [(c["doi"], c["title"], c["url"]) for c in got] == [
        (
            "10.1111/nph.71477",
            "first",
            "https://nph.onlinelibrary.wiley.com/doi/full/10.1111/nph.71477",
        ),
        (
            "10.1038/s41598-019-42976-3",
            "other",
            "https://www.nature.com/articles/s41598-019-42976-3",
        ),
    ]


def test_a_url_with_no_host_is_offered_with_an_empty_container(tmp_path):
    """Past the scheme filter, a URL with no host is the one case where
    `urlsplit(url).hostname` is None, so the container falls back to ""."""
    p = _session_file(
        tmp_path, {"windows": [{"tabs": [_tab("https:///doi/10.1111/nph.71477", "t")]}]}
    )

    assert st.tab_candidates(p) == [
        {
            "source": "open-tab",
            "score": "",
            "doi": "10.1111/nph.71477",
            "title": "t",
            "container": "",
            "year": "",
            "type": "",
            "url": "https:///doi/10.1111/nph.71477",
        }
    ]


def test_with_no_path_the_live_stores_tabs_are_offered(tmp_path, monkeypatch):
    p = _session_file(
        tmp_path,
        {"windows": [{"tabs": [_tab("https://www.nature.com/articles/s41598-019-42976-3", "N")]}]},
    )
    monkeypatch.setattr(st, "session_store_path", lambda: p)

    assert [c["doi"] for c in st.tab_candidates()] == ["10.1038/s41598-019-42976-3"]

    monkeypatch.setattr(st, "session_store_path", lambda: None)
    assert st.tab_candidates() == []
