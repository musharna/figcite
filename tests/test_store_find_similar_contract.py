"""Exact-value contract for `store.find_similar`, the perceptual fallback a
deck or PDF audit uses when PowerPoint has re-encoded a figure (issue #19,
the `figcite.store` mutation sweep).

Records are filed with `put`, so the order they are compared in is the
manifest's own, and each answer is compared whole: the record and its
distance, or None.
"""

from __future__ import annotations

from figcite import store
from figcite.provenance import Record, hamming

QUERY = "f0" * 8  # 32 of 64 bits set: a hash with signal, which can be compared


def _at(distance: int) -> str:
    """QUERY with its lowest `distance` bits flipped."""
    return format(int(QUERY, 16) ^ ((1 << distance) - 1), "016x")


def test_the_default_reach_is_six_bits_inclusive():
    """`max_distance: int = 6`. The deck and PDF audits pass their own
    distance, but every other caller relies on the default, and one bit more
    links a different figure's citation to a picture."""
    six = Record(sha256="6" * 64, dhash=_at(6), doi="10.1/six")
    seven = Record(sha256="7" * 64, dhash=_at(7), doi="10.1/seven")
    assert (hamming(QUERY, six.dhash), hamming(QUERY, seven.dhash)) == (6, 7)

    store.put(seven)
    assert store.find_similar(QUERY) is None

    store.put(six)
    assert store.find_similar(QUERY) == (six, 6)


def test_a_record_whose_hash_cannot_be_compared_is_never_a_match_at_any_reach():
    """`best_d = 999` to start. `hamming` answers 999 for two hashes it cannot
    compare (a different length, a non-hex character `int(x, 16)` still
    takes), and `can_compare_dhash` lets both kinds through. Starting from
    1000, such a record became the best match at "distance 999", and a
    caller with a wide reach was handed it as provenance.

    A record that can be compared is still found at the same reach.
    """
    short = Record(sha256="1" * 64, dhash="f0f0f0f0", doi="10.1/short")
    prefixed = Record(sha256="2" * 64, dhash="0x" + QUERY[2:], doi="10.1/prefixed")
    store.put(short)
    store.put(prefixed)
    assert (hamming(QUERY, short.dhash), hamming(QUERY, prefixed.dhash)) == (999, 999)

    assert store.find_similar(QUERY, max_distance=10_000) is None

    far = Record(sha256="3" * 64, dhash=_at(40), doi="10.1/far")
    store.put(far)
    assert store.find_similar(QUERY, max_distance=10_000) == (far, 40)


def test_records_without_a_usable_hash_are_passed_over_and_the_rest_compared():
    """`continue` -> `break`. A record filed with no dhash, or a featureless
    one (all zeros, all ones), can sit anywhere in the manifest; stopping at
    it hid every record filed after it from the audit.
    """
    blank = Record(sha256="a" * 64, dhash="", doi="10.1/blank")
    flat = Record(sha256="b" * 64, dhash="0" * 16, doi="10.1/flat")
    full = Record(sha256="c" * 64, dhash="f" * 16, doi="10.1/full")
    match = Record(sha256="d" * 64, dhash=_at(2), doi="10.1/match")
    for rec in (blank, flat, full, match):
        store.put(rec)

    assert store.find_similar(QUERY) == (match, 2)
    # The query itself is refused when it is featureless, whatever is filed.
    assert store.find_similar("0" * 16) is None
