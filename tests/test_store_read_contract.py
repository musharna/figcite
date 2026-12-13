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
