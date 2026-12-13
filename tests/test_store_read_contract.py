"""Exact-value contract for how `figcite.store` reads its manifest back
(issue #19, the `figcite.store` mutation sweep): `iter_records`,
`all_records` and `get`.

The manifest is what `put` writes: one record's JSON per line, each line
ended by `\\n`, appended in order. Each test writes such a file (through
`put`, or as bytes when the point is a line `put` would never write) and
compares what comes back whole.
"""

from __future__ import annotations


from figcite import store
from figcite.provenance import Record


def _shas(records) -> list[str]:
    return [r.sha256 for r in records]


# ------------------------------------------------------------- iter_records


def test_a_title_holding_a_unicode_line_separator_is_still_read_back():
    """`put` writes with `ensure_ascii=False`, so U+2028, U+2029 and U+0085
    (NEL) reach the file as themselves, inside a JSON string, where they are
    legal. `iter_records` split the text with `str.splitlines()`, which also
    breaks a line at those three, so each half failed to parse and the
    record silently left the store: `figcite tag` said it was filed, and the
    deck audit found no provenance for it.

    Every record comes back whole, in the order written, beside a plain one.
    """
    titles = ["plain", "line separator", "paragraph separator", "next\x85line"]
    written = [Record(sha256=f"{i:064x}", title=t) for i, t in enumerate(titles)]
    for rec in written:
        store.put(rec)

    got = list(store.iter_records())

    assert got == written
    assert [r.title for r in got] == titles


def test_one_line_that_is_not_utf8_is_skipped_and_every_other_record_is_read():
    """`iter_records` skips a line it cannot parse, so one bad line costs one
    record. But it decoded the WHOLE file before splitting it, so a single
    byte that is not UTF-8 (a write cut off inside a multi-byte letter, a
    line saved by an editor in a Windows code page) raised
    UnicodeDecodeError out of every `all_records()`, and every command that
    reads the store failed, for every record in it.

    The line that does not decode is skipped like any unparseable line; the
    records before and after it, a non-ASCII one among them, are read.
    """
    before = Record(sha256="1" * 64, citation="Müller, Ö. (2020)")
    after = Record(sha256="3" * 64, title="after")
    store.put(before)
    with open(store.MANIFEST, "ab") as fh:
        fh.write(b'{"sha256": "' + b"2" * 64 + b'", "title": "caf\xe9"}\n')
        fh.write(b'{"sha256": "' + b"4" * 64 + b'", "title": "cut \xc3\n')
    store.put(after)

    assert list(store.iter_records()) == [before, after]


def test_blank_and_unreadable_lines_are_passed_over_and_the_lines_after_them_read():
    """`continue` -> `break`, on the blank-line skip and on the parse skip.

    The manifest is append-only, so a blank line (a hand edit, a trailing
    newline doubled) or a line that is not a record (a write cut short,
    JSON that is not an object, a field of the wrong type) can sit anywhere,
    with every record filed since it written after it. Stopping there would
    drop all of them. A line ended "\\r\\n" (the file saved on Windows) reads
    as the same record.
    """
    a = Record(sha256="a" * 64, title="first")
    b = Record(sha256="b" * 64, title="after a blank line")
    c = Record(sha256="c" * 64, title="after a line that is not JSON")
    d = Record(sha256="d" * 64, title="after a record of the wrong type")
    e = Record(sha256="e" * 64, title="ended with CRLF")
    lines = [
        a.to_json(),
        "",
        "   \t",
        b.to_json(),
        '{"sha256": "' + "f" * 64 + '", "title": ',  # cut short
        c.to_json(),
        "[1, 2]",  # JSON, not an object
        '{"sha256": "' + "0" * 64 + '", "doi": [null]}',  # wrong type
        d.to_json(),
        e.to_json() + "\r",
    ]
    store._ensure()
    store.MANIFEST.write_bytes("\n".join(lines).encode("utf-8") + b"\n")

    assert list(store.iter_records()) == [a, b, c, d, e]


def test_no_manifest_reads_as_no_records_and_one_written_reads_back():
    """Before the first `put` there is no file, which is an empty store, not
    an error; after it, that record is the store."""
    assert not store.MANIFEST.exists()
    assert list(store.iter_records()) == []

    rec = Record(sha256="9" * 64, doi="10.1/x")
    store.put(rec)
    assert list(store.iter_records()) == [rec]


# ------------------------------------------------------- all_records / get


def test_the_newest_record_for_a_sha_wins_and_get_finds_it_or_nothing():
    """The manifest is append-only, so confirming or dismissing a capture
    appends a new record under the same sha256: the newest one is the
    record, kept in the place its sha was first filed."""
    old = Record(sha256="a" * 64, doi="10.1/old")
    other = Record(sha256="b" * 64, doi="10.1/other")
    new = Record(sha256="a" * 64, doi="10.1/new", confirmed=True)
    for rec in (old, other, new):
        store.put(rec)

    got = store.all_records()

    assert list(got.items()) == [("a" * 64, new), ("b" * 64, other)]
    assert store.get("a" * 64) == new
    assert store.get("c" * 64) is None
