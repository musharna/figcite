"""`figcite.corpus`'s invariants, over inputs Hypothesis chooses.

Each property states what must hold for ANY input of its kind, not the answer
for one: a hash is comparable exactly when it is hex with some but not all bits
set, and then `hamming` can read it; a name `build` accepts stays inside the
folder it is joined onto, on POSIX and Windows alike; no two images of one
paper share a row; a row read back is the row written; the duplicate check
returns every match and nothing else; and a build answers every DOI once,
indexes every figure it was served and writes nothing outside its folders.

Bounded and derandomised, so a run is repeatable and stays a few seconds; the
network is four stubs, and the file system and SQLite are real, in a fresh
temporary folder per example.
"""

from __future__ import annotations

import io
import random
import string
import tempfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from PIL import Image, ImageDraw

from figcite import corpus, pmc
from figcite.match import DHASH_THRESHOLD
from figcite.provenance import dhash_bytes, hamming


def _fast(n: int):
    return settings(
        max_examples=n,
        derandomize=True,
        database=None,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow],
    )


@contextmanager
def _private_corpus():
    with tempfile.TemporaryDirectory() as d, pytest.MonkeyPatch.context() as mp:
        root = Path(d)
        mp.setattr(corpus, "CORPUS_DIR", root / "corpus")
        mp.setattr(corpus, "DB_PATH", root / "corpus" / "figures.sqlite")
        mp.setattr(corpus, "IMAGE_DIR", root / "corpus" / "images")
        mp.setattr(corpus, "DESCRIPTOR_DIR", root / "corpus" / "descriptors")
        yield root, mp


def _textured(seed: int) -> bytes:
    rnd = random.Random(seed)
    im = Image.new("RGB", (64, 48), "white")
    d = ImageDraw.Draw(im)
    for _ in range(25):
        x, y = rnd.randrange(56), rnd.randrange(40)
        col = (rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
        d.rectangle([x, y, x + rnd.randrange(2, 8), y + rnd.randrange(2, 8)], fill=col)
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


BLOBS = [_textured(s) for s in range(4)]
NOT_AN_IMAGE = b"<html>503</html>"

HEX = "0123456789abcdefABCDEF"
hex_hashes = st.text(alphabet=HEX, min_size=1, max_size=64)


# ---------------------------------------------------------- can_compare_dhash


@_fast(300)
@given(dh=hex_hashes)
@example(dh="0" * 16)
@example(dh="f" * 16)
@example(dh="0" * 15 + "1")
def test_a_hex_hash_is_comparable_exactly_when_some_but_not_all_bits_are_set(dh):
    bits = bin(int(dh, 16)).count("1")
    assert corpus.can_compare_dhash(dh) is (0 < bits < 4 * len(dh))
    assert corpus.can_compare_dhash(dh.upper()) is corpus.can_compare_dhash(dh.lower())


@_fast(300)
@given(dh=st.text(max_size=24))
@example(dh="-1")
@example(dh="0x1")
@example(dh="\u0661")
def test_any_text_is_answered_and_a_non_hex_character_is_refused(dh):
    got = corpus.can_compare_dhash(dh)
    assert isinstance(got, bool)
    if not dh or not set(dh) <= set(HEX):
        assert got is False


@_fast(200)
@given(a=hex_hashes, data=st.data())
def test_two_comparable_hashes_of_one_width_are_always_a_distance_hamming_can_read(a, data):
    """The guard and the distance must agree on what a hash is: a pair the
    guard passes, `hamming` must not answer with its "cannot compare" 999."""
    b = data.draw(st.text(alphabet=HEX, min_size=len(a), max_size=len(a)))
    if corpus.can_compare_dhash(a) and corpus.can_compare_dhash(b):
        assert 0 <= hamming(a, b) <= 4 * len(a)


# ----------------------------------------------------------------- _plain_name


@_fast(400)
@given(name=st.text(max_size=12))
@example(name="..")
@example(name="a/b")
@example(name="a\\b")
@example(name="C:x")
@example(name="f1.png")
def test_a_name_is_refused_or_stays_one_entry_inside_its_folder_on_every_platform(name):
    bad = name in ("", ".", "..") or any(c in name for c in "/\\:\0")
    try:
        got = corpus._plain_name(name, "file name")
    except ValueError as e:
        assert bad, f"a plain name was refused: {name!r}"
        assert "not a plain name" in str(e)
        return
    assert not bad
    assert got == name
    for root in (PurePosixPath("/r/images/PMC1"), PureWindowsPath("C:/r/images/PMC1")):
        joined = root / name
        assert joined.parent == root and joined.name == name


# ----------------------------------------------------------------- _row_label

labels = st.sampled_from(["", "Figure 1", "Figure 2", "Figure 1 (b.png)", "a.png"])
filenames = st.sampled_from(["a.png", "b.png", "c.png", "Figure 1"])


@_fast(400)
@given(figs=st.lists(st.tuples(labels, filenames), max_size=10))
@example(figs=[("Figure 1", "a.png"), ("Figure 1", "b.png"), ("", "Figure 1 (b.png)")])
def test_no_two_images_of_a_paper_share_a_row_and_a_rerun_picks_the_same_rows(figs):
    def run():
        taken: dict[str, str] = {}
        return [corpus._row_label(pmc.FigureRef(lab, name, ""), taken) for lab, name in figs], taken

    got, taken = run()
    for i, ((lab, name), row_label) in enumerate(zip(figs, got)):
        # A row label names exactly one image, across the whole paper.
        assert all(n == name for (_, n), g in zip(figs, got) if g == row_label)
        assert taken[row_label] == name
        # Never the empty key, and always readable as the paper's own name for it.
        assert row_label and row_label.startswith(lab or name)
        # A name not yet given to any row is used as the paper gives it.
        if (lab or name) not in got[:i]:
            assert row_label == (lab or name)
    assert run()[0] == got


# ------------------------------------------------------------ upsert / all_rows

row_text = st.text(max_size=20)
rows = st.builds(
    corpus.FigureRow,
    pmcid=st.sampled_from(["PMC1", "PMC2"]),
    doi=row_text,
    label=st.sampled_from(["", "Figure 1", "Figure 2", "\u56fe 1"]),
    caption=row_text,
    licence=row_text,
    source_url=row_text,
    dhash=row_text,
    width=st.integers(0, 2**31),
    height=st.integers(0, 2**31),
    image_path=row_text,
)


@_fast(100)
@given(written=st.lists(rows, max_size=8))
def test_the_index_reads_back_the_last_row_written_under_each_key(written):
    with _private_corpus():
        conn = corpus.connect()
        try:
            for r in written:
                corpus.upsert(conn, r)
            back = corpus.all_rows(conn)
            assert corpus.count(conn) == len(back)
        finally:
            conn.close()
        expected = {(r.pmcid, r.label): r for r in written}
        assert sorted(back, key=lambda r: (r.pmcid, r.label)) == sorted(
            expected.values(), key=lambda r: (r.pmcid, r.label)
        )
        assert corpus.status() == {
            "figures": len(expected),
            "papers": len({p for p, _ in expected}),
        }


# --------------------------------------------------------- duplicates_of_dhash

near_hashes = st.integers(0, 2**64 - 1).map(lambda n: format(n, "016x"))
stored_hashes = near_hashes | st.sampled_from(["", "-1", "0" * 16, "f" * 16, "zz"])
dois = st.sampled_from(["10.1/a", "10.1/A ", "10.1/b", ""])


@_fast(150)
@given(
    query=near_hashes,
    stored=st.lists(st.tuples(stored_hashes, dois), max_size=6),
    credited=dois,
    flips=st.lists(st.integers(0, 63), max_size=DHASH_THRESHOLD + 2),
)
def test_the_duplicate_check_returns_every_near_copy_under_another_doi_and_nothing_else(
    query, stored, credited, flips
):
    # One stored row is the query a few bits away, so a near copy is in reach.
    near = int(query, 16)
    for bit in flips:
        near ^= 1 << bit
    stored = [*stored, (format(near, "016x"), "10.1/near")]
    with _private_corpus():
        conn = corpus.connect()
        try:
            for i, (dh, doi) in enumerate(stored):
                corpus.upsert(
                    conn, corpus.FigureRow("PMC1", doi, f"F{i}", "", "", "", dh, 1, 1, "")
                )
        finally:
            conn.close()
        got = corpus.duplicates_of_dhash(query, credited)

    want_credited = credited.strip().lower()
    expected = [
        f"F{i}"
        for i, (dh, doi) in enumerate(stored)
        if corpus.can_compare_dhash(query)
        and corpus.can_compare_dhash(dh)
        and not (want_credited and doi.strip().lower() == want_credited)
        and hamming(query, dh) <= DHASH_THRESHOLD
    ]
    assert sorted(r.label for r in got) == sorted(expected)


# ----------------------------------------------------------------------- build

names = st.sampled_from(["f1.png", "f2.png", "ga.png", "..", "a\\b.png"])
figure = st.tuples(st.sampled_from(["", "Figure 1", "Figure 2"]), names, st.integers(0, 4))
papers = st.lists(
    st.tuples(st.sampled_from(["PMC1", "PMC2", "../up"]), st.lists(figure, max_size=4)),
    max_size=3,
    unique_by=lambda p: p[0],
)


@_fast(100)
@given(papers=papers, extra=st.lists(st.sampled_from(["10.1/ghost", "10.1/p0"]), max_size=2))
# The shapes of the defects fixed with these tests, so every run holds them
# whatever Hypothesis draws: two unlabelled figures, a pmcid that climbs out,
# a file name that does, and bytes that are not an image after a good figure.
@example(papers=[("PMC1", [("", "f1.png", 0), ("", "f2.png", 1)])], extra=[])
@example(papers=[("../up", [("Figure 1", "f1.png", 0)]), ("PMC2", [("", "ga.png", 2)])], extra=[])
@example(papers=[("PMC1", [("Figure 1", "..", 0)])], extra=["10.1/p0"])
@example(papers=[("PMC1", [("Figure 1", "f1.png", 0), ("Figure 2", "f2.png", 4)])], extra=[])
def test_a_build_answers_every_doi_indexes_every_figure_served_and_writes_only_in_its_folders(
    papers, extra
):
    """Blob index 4 is not an image; ".." and "a\\b.png" are not plain names,
    nor is the pmcid "../up": each fails its paper, and only its paper."""
    with _private_corpus() as (root, mp):
        records, figs, served = [], {}, {}
        for n, (pmcid, fl) in enumerate(papers):
            records.append(pmc.PmcRecord(f"10.1/p{n}", pmcid, "t", "2024", True))
            figs[pmcid] = [pmc.FigureRef(lab, name, "c") for lab, name, _ in fl]
            # The bucket holds one image per name: the last <fig> naming it wins.
            for _, name, b in fl:
                served[(pmcid, name)] = (BLOBS + [NOT_AN_IMAGE])[b]
        mp.setattr(pmc, "lookup_dois", lambda d, batch=8: pmc.Lookup(list(records), {}))
        mp.setattr(pmc, "figures_of", lambda p: list(figs[p]))
        urls = {f"u://{i}": key for i, key in enumerate(served)}
        mp.setattr(pmc, "image_urls", lambda p: {n: u for u, (q, n) in urls.items() if q == p})
        mp.setattr(pmc, "licence_of", lambda p: "")
        mp.setattr(corpus, "_download", lambda u: served[urls[u]])

        asked = [f"10.1/p{n}" for n in range(len(papers))] + extra
        out = corpus.build(asked)

        # Every DOI asked about is answered once, in the order asked.
        assert [o.doi for o in out] == asked
        indexed = {o.pmcid for o in out if o.status == "indexed"}
        # A paper fails exactly when it carries something that cannot be
        # stored: every figure here has an image, so nothing else can.
        for o in out:
            if o.pmcid:
                fl = dict(papers)[o.pmcid]
                bad_names = o.pmcid == "../up" or any(n in ("..", "a\\b.png") for _, n, _ in fl)
                bad_bytes = any(served[(o.pmcid, n)] == NOT_AN_IMAGE for _, n, _ in fl)
                assert o.status == ("failed" if bad_names or bad_bytes else "indexed"), o

        conn = corpus.connect()
        try:
            stored = corpus.all_rows(conn)
        finally:
            conn.close()
        # Every figure of an indexed paper has a row. A failed paper may keep
        # the figures stored before its failure (as `build` does today), but
        # never a path it was not served, and each row describes its file.
        for p in indexed:
            assert {r.image_path for r in stored if r.pmcid == p} == {
                f"{q}/{n}" for (q, n) in served if q == p
            }
        assert {r.image_path for r in stored} <= {f"{q}/{n}" for (q, n) in served}
        for r in stored:
            blob = (corpus.IMAGE_DIR / r.image_path).read_bytes()
            assert r.dhash == dhash_bytes(blob)
            assert (r.width, r.height) == Image.open(io.BytesIO(blob)).size
        # And every image on disk is one a row points at: bytes refused are
        # never left behind.
        on_disk = {
            p.relative_to(corpus.IMAGE_DIR).as_posix()
            for p in Path(corpus.IMAGE_DIR).rglob("*")
            if p.is_file()
        }
        assert on_disk == {r.image_path for r in stored}
        # No two images of one paper share a row.
        assert len({(r.pmcid, r.label) for r in stored}) == len(stored)
        # Nothing was written outside the corpus folders.
        inside = (corpus.IMAGE_DIR, corpus.DESCRIPTOR_DIR)
        strays = [
            p
            for p in root.rglob("*")
            if p.is_file() and p != corpus.DB_PATH and not any(d in p.parents for d in inside)
        ]
        assert strays == []


def test_the_alphabet_above_is_every_hex_digit():
    """`HEX` is the property tests' own definition of a hex digit, so check it
    against the standard library's rather than trust it."""
    assert set(HEX) == set(string.hexdigits)
