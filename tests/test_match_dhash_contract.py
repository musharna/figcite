"""`match.by_dhash`: every verdict compared whole, on every route.

`by_dhash` is `figcite whereis`' first answer, and each of its five refusals
says WHY it could not decide -- the corpus is empty, the query is unreadable,
the query is too smooth, no corpus figure is comparable, or the nearest one is
too far for dhash to vouch for. The reason is the next action a reader takes
(build a corpus, re-export the image, crop a busier region), and the existing
tests read it by a word or the type alone, so 11 of the 17 survivors in this
function were a reason replaced, blanked or upper-cased (issue #19).

The other six: the margin was only ever read with a perfect best hit
(distance 0), where `runner_up - best_d` and `runner_up + best_d` agree, and
no corpus held two figures at the same distance, where sorting the
(distance, row) pairs without a key compares two rows and raises.

Every assertion compares the dataclass whole (`==` on the verdict), and each
refusal test makes the same call with one thing changed and expects the exact
Match back, so a matcher that refuses everything fails here too.
"""

from __future__ import annotations

import io
import random

from PIL import Image

from figcite import corpus, match
from figcite.provenance import dhash_bytes


def _png(img) -> bytes:
    b = io.BytesIO()
    img.save(b, "PNG")
    return b.getvalue()


def _noise(seed, size=(64, 64)) -> bytes:
    rnd = random.Random(seed)
    im = Image.new("RGB", size)
    im.putdata(
        [
            (rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
            for _ in range(size[0] * size[1])
        ]
    )
    return _png(im)


def _row(dh, doi="10.1/x", pmcid="PMC1", label="Figure 1", image_path="f.png"):
    return corpus.FigureRow(
        pmcid=pmcid,
        doi=doi,
        label=label,
        caption="",
        licence="",
        source_url="",
        dhash=dh,
        width=64,
        height=64,
        image_path=image_path,
    )


def _flip_bits(hex_hash: str, n: int, start: int = 0) -> str:
    """A hash exactly `n` bits from this one (bits start..start+n-1 flipped)."""
    v = int(hex_hash, 16)
    for i in range(start, start + n):
        v ^= 1 << i
    return format(v, f"0{len(hex_hash)}x")


QUERY = _noise(1)
QDH = dhash_bytes(QUERY)


def _exact_hit(doi="10.1/hit"):
    """The Match a corpus holding only the query's own hash gives."""
    return match.Match(
        doi=doi,
        pmcid="PMC1",
        label="Figure 1",
        method="dhash",
        score=0.0,
        margin=64.0,
        score_label="hamming 0",
    )


def test_the_premise_the_query_hash_is_comparable():
    """Every test below leans on this: a noise image's hash has signal."""
    assert corpus.can_compare_dhash(QDH), QDH
    assert len(QDH) == 16


def test_an_empty_corpus_says_how_to_build_one():
    assert match.by_dhash(QUERY, []) == match.CouldNotDecide(
        "the corpus is empty -- run `figcite corpus build`"
    )
    # The same query against a one-figure corpus is answered.
    assert match.by_dhash(QUERY, [_row(QDH, "10.1/hit")]) == _exact_hit()


def test_an_unreadable_query_says_it_could_not_be_decoded():
    rows = [_row(QDH, "10.1/hit")]

    assert match.by_dhash(b"\x89PNG\r\n\x1a\nchopped off here", rows) == match.CouldNotDecide(
        "the query image could not be decoded"
    )
    assert match.by_dhash(QUERY, rows) == _exact_hit()


def test_a_featureless_query_says_it_is_too_smooth():
    """A flat fill hashes to all zeros; the reason names that, whole."""
    flat = _png(Image.new("RGB", (40, 40), (120, 30, 200)))
    assert dhash_bytes(flat) == "0" * 16, "premise: a flat fill has no gradients"
    rows = [_row(QDH, "10.1/hit")]

    assert match.by_dhash(flat, rows) == match.CouldNotDecide(
        "this image is too smooth to identify: its perceptual hash has no "
        "gradients to compare, so any 'match' would name a figure at random"
    )
    assert match.by_dhash(QUERY, rows) == _exact_hit()


def test_a_corpus_with_no_comparable_hash_says_so():
    """Rows whose hash is empty, all-zero or all-one are skipped, and when
    that is every row the reason says the corpus, not the query, is the gap."""
    unusable = [
        _row("", "10.1/empty"),
        _row("0" * 16, "10.1/zeros"),
        _row("f" * 16, "10.1/ones"),
    ]

    assert match.by_dhash(QUERY, unusable) == match.CouldNotDecide(
        "no corpus figure has a comparable perceptual hash"
    )
    # One comparable figure among them is enough to answer.
    assert match.by_dhash(QUERY, unusable + [_row(QDH, "10.1/hit")]) == _exact_hit()


def test_a_figure_past_the_threshold_says_dhash_cannot_see_a_crop():
    far = _flip_bits(QDH, match.DHASH_THRESHOLD + 1)

    assert match.by_dhash(QUERY, [_row(far, "10.1/far")]) == match.CouldNotDecide(
        "no perceptual-hash hit; dhash cannot see a crop, so this is not "
        "evidence the figure is absent"
    )
    # At the threshold itself the same figure is matched, at its distance.
    at = _flip_bits(QDH, match.DHASH_THRESHOLD)
    assert match.by_dhash(QUERY, [_row(at, "10.1/at")]) == match.Match(
        doi="10.1/at",
        pmcid="PMC1",
        label="Figure 1",
        method="dhash",
        score=float(match.DHASH_THRESHOLD),
        margin=float(64 - match.DHASH_THRESHOLD),
        score_label=f"hamming {match.DHASH_THRESHOLD}",
    )


def test_the_margin_is_the_gap_to_the_runner_up_from_an_imperfect_hit():
    """`margin=float(runner_up - best_d)` survived `-` -> `+` (68).

    Every earlier test scored the best hit at distance 0, where the two agree.
    A best hit at 3 and a runner-up at 10 is a 7-bit gap; 13 would tell the
    reader the hit is further ahead of the next figure than it is. The rows
    are given worst first, so the answer also shows they are ranked by
    distance and not taken in corpus order.
    """
    rows = [
        _row(_flip_bits(QDH, 10), "10.1/runner-up", "PMC2", "Figure 4", "b.png"),
        _row(_flip_bits(QDH, 3), "10.1/best", "PMC3", "Figure 2", "a.png"),
    ]

    assert match.by_dhash(QUERY, rows) == match.Match(
        doi="10.1/best",
        pmcid="PMC3",
        label="Figure 2",
        method="dhash",
        score=3.0,
        margin=7.0,
        score_label="hamming 3",
    )


def test_two_papers_at_the_same_distance_are_both_named_and_neither_chosen():
    """`sorted(..., key=lambda t: t[0])` survived dropping the key (25, 27).

    Without the key, sorted compares whole (distance, row) tuples, and two
    rows at the same distance -- the same figure filed under two papers, which
    a corpus built from PMC holds whenever a figure is reprinted -- are then
    compared with `<`, which a `FigureRow` does not define: the query raised
    TypeError instead of answering. The first of the tied rows used to be
    named, at a margin of 0 that `service.whereis` never showed anyone.
    """
    same = _flip_bits(QDH, 2)
    rows = [
        _row(same, "10.1/first", "PMC7", "Figure 1", "first.png"),
        _row(same, "10.1/second", "PMC8", "Figure 3", "second.png"),
    ]

    both = match.CouldNotDecide(
        "2 papers hold a figure equally close to this one (hamming 2): 10.1/first, 10.1/second",
        dois=("10.1/first", "10.1/second"),
    )
    assert match.by_dhash(QUERY, rows) == match.by_dhash(QUERY, rows[::-1]) == both
    # One paper holding the figure twice is no tie, however its DOI is cased.
    twice = [rows[0], _row(same, "10.1/FIRST", "PMC7", "Figure S1", "s1.png")]
    assert match.by_dhash(QUERY, twice) == match.Match(
        doi="10.1/first",
        pmcid="PMC7",
        label="Figure 1",
        method="dhash",
        score=2.0,
        margin=0.0,
        score_label="hamming 2",
    )
    # Positive control: separated by one bit, the nearer one wins whatever the order.
    rows[0] = _row(_flip_bits(QDH, 3), "10.1/first", "PMC7", "Figure 1", "first.png")
    assert match.by_dhash(QUERY, rows) == match.Match(
        doi="10.1/second",
        pmcid="PMC8",
        label="Figure 3",
        method="dhash",
        score=2.0,
        margin=1.0,
        score_label="hamming 2",
    )
