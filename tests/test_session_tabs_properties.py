"""Properties of `figcite.session_tabs`, checked over generated input.

The example tests pin particular blocks and sessions; these state what must
hold for ALL of them:

* the decoder inverts the encoder: any sequence of literal runs and legal
  matches, encoded as LZ4 sequences, decodes to exactly what LZ4's semantics
  say it means;
* the decoder's only failure is its deliberate one (ValueError), and its
  output never exceeds the size it is asked for, on any bytes at all;
* `open_tabs` never raises on any JSON a session file can hold, returns only
  non-empty str URLs and str titles, and one malformed tab never hides a
  well-formed one next to it;
* `tab_candidates` offers each DOI once (case-insensitively), only from http(s)
  non-loopback tabs, with the DOI the URL itself yields.

Deterministic, as `test_property_fuzz.py`: derandomized, no example database,
bounded example counts. Nothing here reaches the network or a real profile.
"""

from __future__ import annotations

import json
import string
import struct
import tempfile
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as hs

from figcite import session_tabs as st
from figcite.browser import doi_from_publisher_pattern, doi_from_url_text


def _fast(n: int):
    return settings(
        max_examples=n,
        derandomize=True,
        database=None,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow],
    )


# ------------------------------------------------------------- LZ4 encoder


def _len_tail(n: int) -> bytes:
    out = bytearray()
    while n >= 255:
        out.append(255)
        n -= 255
    out.append(n)
    return bytes(out)


def _seq(lit: bytes, offset: int | None = None, match: int = 4) -> bytes:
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


@hs.composite
def lz4_programs(draw):
    """(block, expected): sequences with legal matches, then a final literal
    run, and the output a reference model of LZ4 gives for them. The model
    copies a match byte at a time, as the format defines an overlapping one."""
    model = bytearray()
    block = bytearray()
    for _ in range(draw(hs.integers(0, 6))):
        lit = draw(hs.binary(min_size=0 if model else 1, max_size=300))
        model += lit
        offset = draw(hs.integers(1, min(len(model), 65535)))
        match = draw(hs.integers(4, 600))
        start = len(model) - offset
        for k in range(match):
            model.append(model[start + k])
        block += _seq(lit, offset, match)
    final = draw(hs.binary(max_size=300))
    block += _seq(final)
    model += final
    return bytes(block), bytes(model)


@_fast(300)
@given(lz4_programs())
def test_the_decoder_inverts_the_encoder(program):
    block, expected = program
    # A size far above the answer, so an overrun is not cut back to it.
    assert st.lz4_block_decompress(block, len(expected) + 1000) == expected
    # And the exact size, as the mozLz4 header carries.
    assert st.lz4_block_decompress(block, len(expected)) == expected


@_fast(300)
@given(lz4_programs(), hs.integers(0, 2000))
def test_the_size_argument_is_an_upper_bound_and_a_prefix(program, size):
    block, expected = program
    assert st.lz4_block_decompress(block, size) == expected[:size]


@_fast(500)
@given(hs.binary(max_size=200), hs.integers(0, 5000))
def test_any_bytes_decode_or_raise_valueerror_and_never_overrun(block, size):
    try:
        got = st.lz4_block_decompress(block, size)
    except ValueError as e:
        assert str(e).startswith(("corrupt LZ4 back-offset ", "truncated LZ4 block: ")), e
    else:
        assert isinstance(got, bytes)
        assert len(got) <= size


@_fast(300)
@given(lz4_programs(), hs.data())
def test_a_cut_block_never_raises_anything_but_valueerror(program, data):
    """A store Firefox was killed while writing ends at an arbitrary byte."""
    block, expected = program
    cut = data.draw(hs.integers(0, len(block)))
    try:
        got = st.lz4_block_decompress(block[:cut], len(expected))
    except ValueError as e:
        assert str(e).startswith(("corrupt LZ4 back-offset ", "truncated LZ4 block: ")), e
    else:
        # What survives a cut is a prefix of the whole answer.
        assert expected.startswith(got)


@_fast(200)
@given(hs.binary(max_size=40))
def test_read_mozlz4_refuses_any_file_with_valueerror_or_reads_it(raw):
    with tempfile.TemporaryDirectory() as d:
        for body in (raw, st.MAGIC + raw):
            p = Path(d) / "store.jsonlz4"
            p.write_bytes(body)
            try:
                got = st.read_mozlz4(p)
            except ValueError:
                continue
            assert body[:8] == st.MAGIC and len(body) >= 12
            assert isinstance(got, bytes)
            assert len(got) <= struct.unpack("<I", body[8:12])[0]


# ------------------------------------------------------------- open_tabs


json_leaf = (
    hs.none()
    | hs.booleans()
    | hs.integers(-5, 5)
    | hs.floats(allow_nan=True, allow_infinity=True)
    | hs.text(max_size=12)
    | hs.sampled_from(["https://example.org/p", "http://localhost/doi/10.1/x", "1", "x"])
)
json_any = hs.recursive(
    json_leaf,
    lambda kids: (
        hs.lists(kids, max_size=4) | hs.dictionaries(hs.text(max_size=8), kids, max_size=4)
    ),
    max_leaves=25,
)
# Values under the keys the reader looks for, so junk reaches every branch
# rather than failing at the top level.
junk_entry = json_any | hs.fixed_dictionaries({}, optional={"url": json_any, "title": json_any})
junk_tab = json_any | hs.fixed_dictionaries(
    {}, optional={"index": json_any, "entries": json_any | hs.lists(junk_entry, max_size=3)}
)
junk_window = json_any | hs.fixed_dictionaries(
    {}, optional={"tabs": json_any | hs.lists(junk_tab, max_size=4)}
)
junk_session = json_any | hs.fixed_dictionaries(
    {}, optional={"windows": json_any | hs.lists(junk_window, max_size=3)}
)


def _store(session) -> bytes:
    raw = json.dumps(session).encode()
    n = len(raw)
    token = bytes([n << 4]) if n < 15 else bytes([0xF0]) + _len_tail(n - 15)
    return st.MAGIC + struct.pack("<I", n) + token + raw


def _read(session, fn):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "recovery.jsonlz4"
        p.write_bytes(_store(session))
        return fn(p)


@_fast(400)
@given(junk_session)
def test_open_tabs_never_raises_and_returns_only_text(session):
    tabs = _read(session, st.open_tabs)
    assert isinstance(tabs, list)
    for t in tabs:
        assert set(t) == {"url", "title"}
        assert isinstance(t["url"], str) and t["url"]
        assert isinstance(t["title"], str)


GOOD_HOST = "good.figcite-test.invalid"


@_fast(300)
@given(hs.lists(junk_tab, max_size=6), hs.integers(1, 4), hs.data())
def test_a_malformed_tab_never_hides_a_well_formed_one(junk, n_good, data):
    """Well-formed tabs scattered among junk are all read, in order."""
    good = [
        {
            "index": 1,
            "entries": [{"url": f"https://{GOOD_HOST}/{k}", "title": f"t{k}"}],
        }
        for k in range(n_good)
    ]
    tabs = list(junk)
    at = 0
    for g in good:
        # Each one after the last, so the good tabs keep their order.
        at = data.draw(hs.integers(at, len(tabs)))
        tabs.insert(at, g)
        at += 1
    windows = [{"tabs": tabs}]

    got = _read({"windows": windows}, st.open_tabs)

    mine = [t for t in got if t["url"].startswith(f"https://{GOOD_HOST}/")]
    assert mine == [{"url": f"https://{GOOD_HOST}/{k}", "title": f"t{k}"} for k in range(n_good)]


# --------------------------------------------------------- tab_candidates


doi_suffix = hs.text(alphabet=string.ascii_letters + string.digits + ".-", min_size=1, max_size=12)
doi_url = hs.builds(
    lambda scheme, host, reg, suffix: f"{scheme}://{host}/doi/10.{reg}/{suffix}",
    hs.sampled_from(["http", "https", "ftp"]),
    hs.sampled_from(
        ["example.org", "LOCALHOST:8765", "127.0.0.1", "[::1]", "[bad", "www.Wiley.com"]
    ),
    hs.integers(1000, 1003),
    doi_suffix,
)
nature_url = hs.builds(
    lambda a: f"https://www.nature.com/articles/{a}",
    hs.text(alphabet="abcsABCS0123456789-", min_size=2, max_size=10).filter(
        lambda s: s[0].isalnum()
    ),
)
cand_url = doi_url | nature_url | hs.text(max_size=20) | hs.just("")
cand_tab = hs.builds(
    lambda u, t: {"index": 1, "entries": [{"url": u, "title": t}]},
    cand_url,
    hs.text(max_size=6),
)


@_fast(400)
@given(hs.lists(cand_tab | junk_tab, max_size=10))
def test_candidates_are_unique_http_non_loopback_and_carry_their_urls_doi(tabs):
    cands = _read({"windows": [{"tabs": tabs}]}, st.tab_candidates)
    shown = _read({"windows": [{"tabs": tabs}]}, st.open_tabs)

    dois = [c["doi"].lower() for c in cands]
    assert len(dois) == len(set(dois))

    shown_urls = [t["url"] for t in shown]
    last = -1
    for c in cands:
        assert set(c) == {"source", "score", "doi", "title", "container", "year", "type", "url"}
        assert (c["source"], c["score"], c["year"], c["type"]) == ("open-tab", "", "", "")
        assert all(isinstance(v, str) for v in c.values())
        url = c["url"]
        assert url.startswith(("http://", "https://"))
        assert not st._is_loopback(url)
        assert c["doi"] == (doi_from_url_text(url) or doi_from_publisher_pattern(url))
        # In the order the tabs were read, from the first tab with that DOI.
        i = shown_urls.index(url)
        assert i > last
        last = i
        earlier = [
            u
            for u in shown_urls[:i]
            if u.startswith(("http://", "https://"))
            and (doi_from_url_text(u) or doi_from_publisher_pattern(u) or "").lower()
            == c["doi"].lower()
        ]
        for u in earlier:
            # An earlier tab with the same DOI was passed over only because
            # it could not be offered at all.
            try:
                passed_over = st._is_loopback(u)
            except ValueError:
                passed_over = True
            assert passed_over, (u, url)


# ------------------------------------------------------------- _is_loopback


@_fast(300)
@given(hs.integers(0, 2**32 - 1), hs.sampled_from(["http", "https"]), hs.integers(1, 65535))
def test_an_ipv4_host_is_loopback_exactly_when_it_is_in_127_slash_8(addr, scheme, port):
    dotted = ".".join(str((addr >> s) & 0xFF) for s in (24, 16, 8, 0))
    assert st._is_loopback(f"{scheme}://{dotted}:{port}/x") is (addr >> 24 == 127)


@pytest.mark.parametrize(
    "host, expected",
    [
        ("localhost", True),
        ("LocalHost", True),
        ("localhost.localdomain", True),
        ("LOCALHOST.LOCALDOMAIN", True),
        ("[::1]", True),
        ("[0:0:0:0:0:0:0:1]", True),
        ("[::2]", False),
        ("localhostx", False),
        ("xlocalhost", False),
        ("localhost.example", False),
        ("example.org", False),
    ],
)
def test_loopback_names_and_v6_addresses(host, expected):
    assert st._is_loopback(f"http://{host}:8765/doi/10.1111/a") is expected
