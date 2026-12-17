"""`figcite.corpus` on the inputs its other tests never handed it.

Each section is one defect found in the correctness review of the module: the
test was run against the unfixed code and seen to fail for the reason its
docstring gives, and each holds the legitimate path beside the refusal, so a
fix that refuses everything cannot pass it.

The network is replaced at `pmc`'s four calls and at `corpus._download`; the
file system and SQLite are the real ones, in a temporary folder.
"""

from __future__ import annotations

import io
import random
import sqlite3
from pathlib import Path, PureWindowsPath

import pytest
from PIL import Image, ImageDraw

from figcite import corpus, pmc
from figcite.provenance import dhash_bytes


def _textured(seed: int, size: tuple[int, int] = (96, 72)) -> bytes:
    """A PNG with gradients, so its dhash is comparable and unlike any other seed's."""
    rnd = random.Random(seed)
    im = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(im)
    for _ in range(40):
        x, y = rnd.randrange(size[0] - 10), rnd.randrange(size[1] - 10)
        col = (rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
        d.rectangle([x, y, x + rnd.randrange(3, 10), y + rnd.randrange(3, 10)], fill=col)
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


@pytest.fixture()
def where(tmp_path, monkeypatch):
    """Every corpus location under `tmp_path/home`, so a write that escapes the
    image folder lands somewhere this test can still see."""
    home = tmp_path / "home"
    paths = {
        "CORPUS_DIR": home / "corpus",
        "DB_PATH": home / "corpus" / "figures.sqlite",
        "IMAGE_DIR": home / "corpus" / "images",
        "DESCRIPTOR_DIR": home / "corpus" / "descriptors",
    }
    for name, path in paths.items():
        monkeypatch.setattr(corpus, name, path)
    return paths


class Library:
    """Europe PMC and the PMC bucket as `build` meets them: papers by DOI, each
    with its figures, and the bytes behind every image URL."""

    def __init__(self, monkeypatch):
        self.records: list[pmc.PmcRecord] = []
        self.figures: dict[str, list[pmc.FigureRef]] = {}
        self.blobs: dict[str, bytes] = {}
        self.asked: list[tuple[str, str]] = []
        monkeypatch.setattr(pmc, "lookup_dois", self._lookup)
        monkeypatch.setattr(pmc, "figures_of", self._figures_of)
        monkeypatch.setattr(pmc, "image_urls", self._image_urls)
        monkeypatch.setattr(pmc, "licence_of", lambda pmcid: "CC BY")
        monkeypatch.setattr(corpus, "_download", self._download)

    def paper(self, doi: str, pmcid: str, figures: list[tuple[str, str, bytes]]) -> None:
        self.records.append(pmc.PmcRecord(doi.lower(), pmcid, "t", "2024", True))
        self.figures[pmcid] = [
            pmc.FigureRef(label, name, f"caption {name}") for label, name, _ in figures
        ]
        for _, name, blob in figures:
            self.blobs[self.url(pmcid, name)] = blob

    @staticmethod
    def url(pmcid: str, name: str) -> str:
        return f"https://bucket.example/{pmcid}.1/{name}"

    def _lookup(self, dois, batch=8):
        return pmc.Lookup(records=list(self.records), unreachable={})

    def _figures_of(self, pmcid):
        self.asked.append(("figures_of", pmcid))
        return list(self.figures[pmcid])

    def _image_urls(self, pmcid):
        return {f.filename: self.url(pmcid, f.filename) for f in self.figures[pmcid]}

    def _download(self, url):
        return self.blobs[url]


@pytest.fixture()
def library(where, monkeypatch):
    return Library(monkeypatch)


def _rows(where) -> list[tuple[str, str, str]]:
    """(pmcid, label, image_path) of every row, read through a connection of
    the test's own so an uncommitted row is not there to be read."""
    conn = sqlite3.connect(where["DB_PATH"])
    try:
        return sorted(conn.execute("SELECT pmcid, label, image_path FROM figures").fetchall())
    finally:
        conn.close()


def _files_outside(root: Path, inside: Path) -> list[str]:
    return sorted(
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file() and inside not in p.parents and p.suffix != ".sqlite"
    )


# ---------------------------------------------------- can_compare_dhash


A, B, C = _textured(1), _textured(2), _textured(3)


@pytest.mark.parametrize(
    "dh",
    [
        # `int(x, 16)` reads every one of these, so each was "comparable"
        # although none is a hash `dhash_bytes` could have written.
        "-1",
        "+1",
        "0x1",
        "1_1",
        " 0000000000000001",
        "0000000000000001\n",
        "\u0660" * 15 + "\u0661",  # Arabic-Indic digits: int() reads them as 0...1
        # All ones for its own length is the flat-fill degeneracy from the
        # other end, whatever the length; 64 was right only for 16 digits.
        "ff",
        "f" * 15,
    ],
)
def test_a_hash_dhash_bytes_could_not_have_written_is_not_comparable(dh):
    assert corpus.can_compare_dhash(dh) is False
    # Positive control, in the same test: a real hash of a textured image,
    # and the same hash as a hand-edited row may hold it, upper-cased.
    real = dhash_bytes(A)
    assert corpus.can_compare_dhash(real) is True
    assert corpus.can_compare_dhash(real.upper()) is True


def test_a_wider_hash_is_judged_by_its_own_width():
    """`dhash_bytes(size=16)` writes 256 bits; with 64 as the ceiling any such
    hash with 64 bits or more set was called featureless."""
    wide = dhash_bytes(A, size=16)
    assert len(wide) == 64 and bin(int(wide, 16)).count("1") >= 64
    assert corpus.can_compare_dhash(wide) is True
    assert corpus.can_compare_dhash("0" * 64) is False
    assert corpus.can_compare_dhash("f" * 64) is False


def test_a_garbage_corpus_hash_is_not_a_candidate_for_a_duplicate(where):
    """The consequence where it is read: a row whose hash is garbage takes no
    part, and a row beside it with the same figure's real hash still does."""
    conn = corpus.connect()
    try:
        real = dhash_bytes(A)
        good = corpus.FigureRow(
            "PMC1", "10.1/other", "Figure 1", "", "", "", real, 1, 1, "PMC1/a.png"
        )
        bad = corpus.FigureRow(
            "PMC2", "10.1/junk", "Figure 1", "", "", "", "-1", 1, 1, "PMC2/a.png"
        )
        corpus.upsert(conn, good)
        corpus.upsert(conn, bad)
    finally:
        conn.close()
    assert corpus.can_compare_dhash(bad.dhash) is False
    assert corpus.duplicates_of_dhash(real, "10.1/mine") == [good]


# --------------------------------------------- figures without a unique label


def test_every_unlabelled_figure_of_a_paper_is_indexed(library, where):
    """`figures_of` gives "" for a <fig> with no <label> (a graphical abstract,
    a figure in a box), and the row key is (pmcid, label): every unlabelled
    figure of a paper wrote the same row, and only the last one survived."""
    library.paper(
        "10.1/x",
        "PMC1",
        [("", "ga.png", A), ("", "box1.png", B), ("Figure 1", "f1.png", C)],
    )
    assert corpus.build(["10.1/x"]) == [corpus.BuildOutcome("10.1/x", "PMC1", "indexed")]
    assert _rows(where) == [
        ("PMC1", "Figure 1", "PMC1/f1.png"),  # a labelled figure keeps its label
        ("PMC1", "box1.png", "PMC1/box1.png"),
        ("PMC1", "ga.png", "PMC1/ga.png"),
    ]
    # Still a natural key: a re-run overwrites, it does not add a row.
    corpus.build(["10.1/x"])
    assert len(_rows(where)) == 3


def test_two_figures_sharing_a_label_are_both_indexed(library, where):
    """Two <fig>s labelled alike (a figure split across pages) are two images;
    the same image referenced twice is one."""
    library.paper(
        "10.1/x",
        "PMC1",
        [("Figure 2", "f2a.png", A), ("Figure 2", "f2b.png", B), ("Figure 2", "f2a.png", A)],
    )
    corpus.build(["10.1/x"])
    assert _rows(where) == [
        ("PMC1", "Figure 2", "PMC1/f2a.png"),
        ("PMC1", "Figure 2 (f2b.png)", "PMC1/f2b.png"),
    ]


def test_a_label_left_free_by_a_figure_with_no_image_is_used_as_it_is(library, where, monkeypatch):
    """Only an INDEXED figure takes its label: when the first "Figure 1" has
    no image in the bucket, the second one is stored as plain "Figure 1"."""
    library.paper("10.1/x", "PMC1", [("Figure 1", "gone.png", A), ("Figure 1", "f1.png", B)])
    monkeypatch.setattr(pmc, "image_urls", lambda pmcid: {"f1.png": library.url(pmcid, "f1.png")})
    corpus.build(["10.1/x"])
    assert _rows(where) == [("PMC1", "Figure 1", "PMC1/f1.png")]


# ----------------------------------------------------- paths from the network


@pytest.mark.parametrize(
    ("pmcid", "filename"),
    [
        ("../../escaped", "f.png"),  # a pmcid that climbs out of the image folder
        ("/abs", "f.png"),
        ("PMC1", ".."),
        ("PMC1", "..\\..\\escaped.png"),  # Windows reads the backslash as a separator
        ("PMC1", "C:escaped.png"),  # and this as a drive-relative path
        ("PMC1", "f.png:stream"),  # and this as an NTFS alternate data stream
    ],
)
def test_a_path_from_europe_pmc_cannot_write_outside_the_image_folder(
    library, where, pmcid, filename
):
    """`pmcid` comes from Europe PMC's JSON and `filename` from the article's
    XML, and both were joined onto IMAGE_DIR as they came. The paper that
    carries one is failed with the reason; the paper beside it is indexed."""
    library.paper("10.1/bad", pmcid, [("Figure 1", filename, A)])
    library.paper("10.1/good", "PMC9", [("Figure 1", "f1.png", B)])
    out = corpus.build(["10.1/bad", "10.1/good"])
    assert [(o.doi, o.status) for o in out] == [("10.1/bad", "failed"), ("10.1/good", "indexed")]
    assert "not a plain name" in out[0].detail
    assert _rows(where) == [("PMC9", "Figure 1", "PMC9/f1.png")]
    assert _files_outside(where["CORPUS_DIR"].parent.parent, where["IMAGE_DIR"]) == []
    assert sorted(p.name for p in where["IMAGE_DIR"].rglob("*") if p.is_file()) == ["f1.png"]


def test_the_windows_names_refused_above_do_escape_on_windows():
    """Why the backslash and drive cases are refused on every platform: this is
    where the old join would have written them on Windows."""
    root = PureWindowsPath("C:/Users/u/figcite/corpus/images")
    assert (root / "PMC1/..\\..\\escaped.png").parent != root / "PMC1"
    assert (root / "PMC1/C:escaped.png").drive == "C:"


def test_a_bad_pmcid_is_refused_before_anything_is_asked_about_it(library, where):
    library.paper("10.1/bad", "../x", [("Figure 1", "f.png", A)])
    corpus.build(["10.1/bad"])
    assert library.asked == []


# ------------------------------------------------- bytes that are not an image


@pytest.mark.parametrize(
    "served",
    [
        b"<html><body>503 Slow Down</body></html>",  # an error page served as 200
        A[: len(A) // 2],  # a download cut short: the header reads, the pixels do not
    ],
)
def test_bytes_that_are_not_an_image_never_replace_the_one_on_disk(
    library, where, monkeypatch, served
):
    """The image was written to disk BEFORE it was decoded, so a re-run that
    was served something else overwrote a good, indexed figure with it (and
    left the file behind for a new one), while its row still described the
    old image."""
    library.paper("10.1/x", "PMC1", [("Figure 1", "f1.png", A)])
    assert corpus.build(["10.1/x"])[0].status == "indexed"  # positive control
    stored = where["IMAGE_DIR"] / "PMC1" / "f1.png"
    assert stored.read_bytes() == A

    library.figures["PMC1"].append(pmc.FigureRef("Figure 2", "f2.png", "c"))
    library.blobs[library.url("PMC1", "f1.png")] = served
    library.blobs[library.url("PMC1", "f2.png")] = served
    out = corpus.build(["10.1/x"])
    assert out[0].status == "failed"
    assert stored.read_bytes() == A
    assert not (where["IMAGE_DIR"] / "PMC1" / "f2.png").exists()
    assert _rows(where) == [("PMC1", "Figure 1", "PMC1/f1.png")]


# --------------------------------------------------------- sqlite connections


class Counted:
    """A real connection that counts `close()`. sqlite3.Connection's own
    attributes are read-only, so it is wrapped rather than patched."""

    opened: list[Counted] = []

    def __init__(self, real: sqlite3.Connection):
        self._real = real
        self.closed = 0
        Counted.opened.append(self)

    def __getattr__(self, name):
        return getattr(self._real, name)

    def close(self):
        self.closed += 1
        self._real.close()


@pytest.fixture()
def counted(monkeypatch):
    Counted.opened = []
    real_connect = corpus.connect
    monkeypatch.setattr(corpus, "connect", lambda: Counted(real_connect()))
    return Counted.opened


def _all_closed(opened) -> bool:
    return bool(opened) and all(c.closed == 1 for c in opened)


def test_build_closes_its_connection(library, where, counted):
    """Each call opened the index and left it to the garbage collector: a
    ResourceWarning on Python 3.13, and on Windows a database file held open
    for as long as the process runs."""
    library.paper("10.1/x", "PMC1", [("Figure 1", "f1.png", A)])
    assert corpus.build(["10.1/x"])[0].status == "indexed"
    assert _all_closed(counted)


def test_build_closes_its_connection_when_the_lookup_fails(where, counted, monkeypatch):
    def down(dois, batch=8):
        raise pmc.DnsUnreachable("no DNS")

    monkeypatch.setattr(pmc, "lookup_dois", down)
    assert corpus.build(["10.1/x"])[0].status == "failed"
    assert _all_closed(counted)


def test_status_closes_its_connection(library, where, counted):
    library.paper("10.1/x", "PMC1", [("Figure 1", "f1.png", A)])
    corpus.build(["10.1/x"])
    counted.clear()
    assert corpus.status() == {"figures": 1, "papers": 1}
    assert _all_closed(counted)


def test_duplicates_of_dhash_closes_its_connection(library, where, counted):
    library.paper("10.1/x", "PMC1", [("Figure 1", "f1.png", A)])
    corpus.build(["10.1/x"])
    counted.clear()
    assert [r.doi for r in corpus.duplicates_of(A, "10.1/mine")] == ["10.1/x"]
    assert _all_closed(counted)
