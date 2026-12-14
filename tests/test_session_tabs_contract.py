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
    decoder that stepped BACK over it (`pos += 2 -> pos -= 2`, which otherwise
    loops for ever on any match) reports byte 0 here and fails at once."""
    # Positive control: the same shape with a legal offset decodes.
    assert st.lz4_block_decompress(_seq(b"A", offset=1, match=4), 100) == b"AAAAA"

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
