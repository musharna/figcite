"""`store.put` must not glue its record onto a manifest line left unfinished.

The manifest is one JSON record per line, and `put` appended its record
with no look at how the file ended. A manifest whose last line has no
newline -- a write cut short by a crash, a full disk or a killed process,
or a hand edit saved by an editor that drops the final newline -- then
took the new record onto the end of that line. `iter_records` cannot parse
the joined line, so it skipped it, and the record just filed was gone
without a word, together with the line before it when that line was a
whole record. `put` now ends an unfinished last line before it appends.

Each test reads the manifest back through the real reader, and compares
the bytes whole, so a fix that wrote a blank line where none was needed,
or rewrote the earlier text, fails as well.
"""

from __future__ import annotations

from figcite import store
from figcite.provenance import Record

FIRST = Record(sha256="1" * 64, doi="10.1/first", citation="Gómez (2020)")
SECOND = Record(sha256="2" * 64, doi="10.1/second")


def _line(rec: Record) -> bytes:
    return rec.to_json().encode("utf-8")


def test_a_record_put_after_a_whole_record_with_no_final_newline_keeps_both():
    """A hand edit saved without a final newline: the last line is a whole
    record. Both it and the record put after it are read back."""
    store.DATA_DIR.mkdir(parents=True)
    store.MANIFEST.write_bytes(_line(FIRST))

    store.put(SECOND)

    assert store.MANIFEST.read_bytes() == _line(FIRST) + b"\n" + _line(SECOND) + b"\n"
    assert store.all_records() == {FIRST.sha256: FIRST, SECOND.sha256: SECOND}


def test_a_record_put_after_a_torn_write_is_kept_and_only_the_torn_line_lost():
    """A write cut short: the last line is half a record. That half is
    lost (it was never a record), and nothing else is."""
    torn = _line(Record(sha256="9" * 64, doi="10.1/torn"))[:40]
    store.DATA_DIR.mkdir(parents=True)
    store.MANIFEST.write_bytes(_line(FIRST) + b"\n" + torn)

    store.put(SECOND)

    assert store.MANIFEST.read_bytes() == (
        _line(FIRST) + b"\n" + torn + b"\n" + _line(SECOND) + b"\n"
    )
    assert [r.sha256 for r in store.iter_records()] == [FIRST.sha256, SECOND.sha256]
    assert store.get(SECOND.sha256) == SECOND


def test_a_finished_or_empty_manifest_gets_no_blank_line():
    """Positive control: a manifest that ends in a newline, a CRLF, or holds
    nothing yet is appended to exactly as before, one record and one
    newline, with no blank line in front."""
    store.DATA_DIR.mkdir(parents=True)
    store.MANIFEST.write_bytes(b"")
    store.put(FIRST)
    assert store.MANIFEST.read_bytes() == _line(FIRST) + b"\n"

    store.put(SECOND)
    assert store.MANIFEST.read_bytes() == _line(FIRST) + b"\n" + _line(SECOND) + b"\n"

    store.MANIFEST.write_bytes(_line(FIRST) + b"\r\n")
    store.put(SECOND)
    assert store.MANIFEST.read_bytes() == _line(FIRST) + b"\r\n" + _line(SECOND) + b"\n"
    assert store.all_records() == {FIRST.sha256: FIRST, SECOND.sha256: SECOND}
