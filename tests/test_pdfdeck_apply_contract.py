"""`pdfdeck.apply`: what it stamps, hands on and returns, compared whole.

`apply` is the PDF route's writer: it matches each placed image to a record,
numbers the credits (one number per thing a credit will SAY, so two figures
from one paper share it), captions each figure on its own page, appends the
credits page(s) with a note naming the pages whose images have no source, and
saves the copy.

mutmut run on the function alone left 35 of its 201 mutants alive (issue #19
counts the same 35). The tests before these ran it on one-page PDFs and read
the joined text of the result for a name or "[1]", so nothing looked at which
page a caption was drawn on, what number it carried, an image placed nowhere,
an image exactly one inch along one side, a credit deduped by citation or by
short cite alone, a PDF with no unsourced image, the note's page list, the
output folder's parents, or the `rows` key of the result.

So each test here compares complete values:

- every `_caption` call (page, rect, text), every `_credits_pages` call
  (pages before it, entries, note) and every `_write_manifest` call (path,
  rows), each bound to the real function's signature and passed through to it;
- the dict `apply` returns;
- the saved PDF: its page count, and each figure page's text line by line.

The PDF, the record store and the image matching are all real: PyMuPDF writes
and reads the files under `tmp_path`, the store is this test's own manifest,
and every figure is matched back through its perceptual hash, as a real PDF
export forces. Nothing here touches the network or opens an application.

Eight mutants are left alive because no input can tell them apart from the
original (the PR for this file lists them by id): `w_in`/`h_in` of 1.0 rather
than 0.0 for an image with no placement (read only after `bool(r)`, which is
then False), and six changes to the default of `entry_counts.get(i + 1, ...)`
(every credit's number is a key by then).
"""

from __future__ import annotations

import inspect
import random
from dataclasses import asdict

import fitz
import pytest
from PIL import Image, ImageDraw

from figcite import pdfdeck, store
from figcite.provenance import Record, dhash_bytes, embed, hamming

LICENCE = "https://creativecommons.org/licenses/by/4.0/"
DOI_A = "10.1234/alpha.1"
DOI_E = "10.1234/epsilon.5"

# Three figures of one paper: same DOI, different citation and short cite,
# so the credit is shared only if it is keyed on the DOI first. Three, so no
# other credit stands for as many figures as this one.
A1 = Record(
    doi=DOI_A,
    citation="Alpha, A. (2019). Stomata at dawn. Plant J 1: 1-9.",
    short_cite="Alpha 2019",
    license_url=LICENCE,
    reuse="reuse-ok-attribution-required",
    confirmed=True,
    source_kind="pdf-crop",
)
A2 = Record(
    doi=DOI_A,
    citation="Alpha, A. (2019). Stomata at dawn, Fig. 3. Plant J 1: 1-9.",
    short_cite="Alpha 2019, Fig. 3",
    confirmed=True,
    source_kind="pdf-crop",
)
A3 = Record(
    doi=DOI_A,
    citation="Alpha, A. (2019). Stomata at dawn, Fig. 5. Plant J 1: 1-9.",
    short_cite="Alpha 2019, Fig. 5",
    confirmed=True,
    source_kind="pdf-crop",
)
# No DOI: shared only if keyed on the citation before the short cite.
B1 = Record(
    citation="Beta, B. (2020). Roots in sand. Soil 2: 20-29.",
    short_cite="Beta 2020",
    confirmed=True,
    source_kind="download",
)
B2 = Record(
    citation=B1.citation,
    short_cite="Beta 2020, Fig. 4",
    confirmed=True,
    source_kind="download",
)
# Neither DOI nor citation, and unconfirmed: shared only if keyed on the
# short cite before the image's own hash.
C1 = Record(short_cite="Gamma 2021", source_detail={"app": "AcroRd32"}, source_kind="clipboard")
C2 = Record(short_cite="Gamma 2021", source_detail={"app": "SumatraPDF"}, source_kind="clipboard")
# Own work: credited, but captioned only when asked to be.
G = Record(short_cite="This work", confirmed=True, source_kind="generated")
# Placed nowhere: in the page's resources, painted by nothing.
E = Record(
    doi=DOI_E,
    citation="Epsilon, E. (2022). Leaf hairs. Botany 5: 50-59.",
    short_cite="Epsilon 2022",
    confirmed=True,
    source_kind="pdf-crop",
)

MATCHED = "manifest-dhash(d=0)"
NOTE = "[matched perceptually, hamming=0; PDF export re-encodes images so sha256 cannot match]"
UNMATCHED = "no match"


@pytest.fixture(autouse=True)
def _own_manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "MANIFEST", tmp_path / "manifest.jsonl")
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)


def _figure(path, seed, size=(260, 180)):
    """A structured image whose dhash is far from every other seed's."""
    rng = random.Random(seed)
    im = Image.new("RGB", size, (250, 250, 248))
    d = ImageDraw.Draw(im)
    for _ in range(28):
        x0, y0 = rng.randrange(size[0] - 60), rng.randrange(size[1] - 60)
        w, h = rng.randrange(20, 90), rng.randrange(15, 70)
        col = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        d.rectangle([x0, y0, x0 + w, y0 + h], fill=col)
    im.save(path)
    return path


def _inches(x, y, w, h):
    return fitz.Rect(x * 72, y * 72, (x + w) * 72, (y + h) * 72)


# (name, record or None for an unsourced image, rect in inches or None for
# an image placed nowhere), page by page. Unsourced sizes straddle the
# one-inch threshold one axis at a time.
LAYOUT = [
    [
        ("A1", A1, _inches(1, 1, 3, 2)),
        ("U-3x2", None, _inches(1, 4, 3, 2)),
        ("B1", B1, _inches(4.5, 1, 3, 2)),
    ],
    [
        ("A2", A2, _inches(1, 1, 3, 2)),
        ("B2", B2, _inches(4.5, 1, 3, 2)),
        ("C1", C1, _inches(1, 4, 3, 2)),
        ("G", G, _inches(4.5, 4, 3, 2)),
    ],
    [
        ("C2", C2, _inches(1, 1, 3, 2)),
        ("A3", A3, _inches(4.5, 1, 3, 2)),
        ("U-half-by-1", None, _inches(1, 4, 0.5, 1)),
        ("U-1-by-half", None, _inches(2, 4, 1, 0.5)),
        ("U-half-by-half", None, _inches(3.5, 4, 0.5, 0.5)),
        ("U-2-by-half", None, _inches(4.5, 4, 2, 0.5)),
    ],
    [
        ("E", E, None),
        ("U-unplaced", None, None),
    ],
]


def _build(tmp_path, layout, name="export.pdf"):
    """Write the figures, file the sourced ones, and place them all in a PDF.

    Returns (pdf path, {name: the record as `apply` will see it}).
    """
    filed = {}
    hashes = []
    doc = fitz.open()
    for placed in layout:
        page = doc.new_page(width=612, height=792)
        for name_, rec, rect in placed:
            seed = 1000 + 37 * len(hashes)
            raw = _figure(tmp_path / f"raw-{name_}.png", seed)
            img = raw
            if rec is not None:
                img = tmp_path / f"{name_}.png"
                stored = embed(raw, img, rec)
                store.put(stored)
                filed[name_] = Record.from_dict({**asdict(stored), "note": NOTE})
            hashes.append((name_, dhash_bytes(img.read_bytes())))
            page.insert_image(
                rect if rect is not None else fitz.Rect(40, 40, 240, 240),
                filename=str(img),
                keep_proportion=False,
            )
        if all(rect is None for _, _, rect in placed):
            # Leave the images in /Resources but paint nothing.
            for xref in page.get_contents():
                doc.update_stream(xref, b" ")
    pdf = tmp_path / name
    doc.save(str(pdf))
    doc.close()

    # The test is only as good as its figures are distinguishable: each must
    # match its own record and nothing else (store.find_similar's cut is 6).
    for i, (na, ha) in enumerate(hashes):
        for nb, hb in hashes[i + 1 :]:
            assert hamming(ha, hb) > 12, f"{na} and {nb} are too alike to discriminate"
    return pdf, filed


class _Calls:
    """Record each call of a pdfdeck helper, bound to its real signature, then run it."""

    def __init__(self, monkeypatch, name, snap):
        self.real = getattr(pdfdeck, name)
        self.sig = inspect.signature(self.real)
        self.snap = snap
        self.seen: list = []
        monkeypatch.setattr(pdfdeck, name, self)

    def __call__(self, *args, **kwargs):
        bound = self.sig.bind(*args, **kwargs)
        bound.apply_defaults()
        self.seen.append(self.snap(**bound.arguments))
        return self.real(*args, **kwargs)


def _spies(monkeypatch):
    return (
        _Calls(
            monkeypatch,
            "_caption",
            lambda page, rect, text: (page.number, tuple(rect), text),
        ),
        _Calls(
            monkeypatch,
            "_credits_pages",
            lambda doc, entries, missing_note: (doc.page_count, list(entries), missing_note),
        ),
        _Calls(
            monkeypatch,
            "_write_manifest",
            lambda path, rows: (path, [dict(r) for r in rows]),
        ),
    )


def _figure_pages(out, n):
    """(page count, text lines of each of the first n pages) of the saved PDF."""
    with fitz.open(str(out)) as doc:
        return doc.page_count, [doc[i].get_text().splitlines() for i in range(n)]


def _row(page, filed=None, n=None):
    if filed is None:
        return {"page": page, "matched_by": UNMATCHED, "n": None, "record": None}
    return {"page": page, "matched_by": MATCHED, "n": n, "record": filed}


def _rows(f):
    return [
        _row(1, f["A1"], 1),
        _row(1),
        _row(1, f["B1"], 2),
        _row(2, f["A2"], 1),
        _row(2, f["B2"], 2),
        _row(2, f["C1"], 3),
        _row(2, f["G"], 4),
        _row(3, f["C2"], 3),
        _row(3, f["A3"], 1),
        _row(3),
        _row(3),
        _row(3),
        _row(3),
        _row(4, f["E"], 5),
        _row(4),
    ]


CREDIT_A = (
    "[1] Alpha, A. (2019). Stomata at dawn. Plant J 1: 1-9. https://doi.org/10.1234/alpha.1"
    "  License: https://creativecommons.org/licenses/by/4.0/ (reuse-ok-attribution-required)"
    "  (3 figures)"
)
CREDIT_B = "[2] Beta, B. (2020). Roots in sand. Soil 2: 20-29.  (2 figures)"
CREDIT_G = "[4] This work"
CREDIT_E = "[5] Epsilon, E. (2022). Leaf hairs. Botany 5: 50-59. https://doi.org/10.1234/epsilon.5"


def test_a_four_page_export_with_every_default(tmp_path, monkeypatch):
    """Defaults throughout, into a folder that does not exist yet.

    Captions go on the figure's own page under its own number; own work and
    an image placed nowhere get none; unsourced images on pages 1, 3 and 4
    are named, and the half-inch icon is not.
    """
    pdf, f = _build(tmp_path, LAYOUT)
    out = tmp_path / "new" / "deeper" / "cited.pdf"
    man = tmp_path / "man"
    caption, credits, manifest = _spies(monkeypatch)

    rep = pdfdeck.apply(pdf, out, manifest_path=man)

    entries = [
        CREDIT_A,
        CREDIT_B,
        "[3] SOURCE UNCONFIRMED — captured from AcroRd32 — resolve with `figcite pending`"
        "  (2 figures)",
        CREDIT_G,
        CREDIT_E,
    ]
    note = "5 image(s) on page(s) 1, 3, 4 have no recorded source."
    assert caption.seen == [
        (0, (72.0, 72.0, 288.0, 216.0), "[1] Alpha 2019 · doi:10.1234/alpha.1"),
        (0, (324.0, 72.0, 540.0, 216.0), "[2] Beta 2020"),
        (1, (72.0, 72.0, 288.0, 216.0), "[1] Alpha 2019, Fig. 3 · doi:10.1234/alpha.1"),
        (1, (324.0, 72.0, 540.0, 216.0), "[2] Beta 2020, Fig. 4"),
        (1, (72.0, 288.0, 288.0, 432.0), "[3] source unconfirmed"),
        (2, (72.0, 72.0, 288.0, 216.0), "[3] source unconfirmed"),
        (2, (324.0, 72.0, 540.0, 216.0), "[1] Alpha 2019, Fig. 5 · doi:10.1234/alpha.1"),
    ]
    assert credits.seen == [(4, entries, note)]
    assert manifest.seen == [(man, _rows(f))]
    assert rep == {
        "out": str(out),
        "pictures": 15,
        "cited": 5,
        "unsourced": 5,
        "manifest": {"csv": str(man) + ".csv", "json": str(man) + ".json"},
        "entries": entries,
        "rows": _rows(f),
    }
    assert (tmp_path / "man.csv").is_file() and (tmp_path / "man.json").is_file()
    assert _figure_pages(out, 4) == (
        5,
        [
            ["[1] Alpha 2019 · doi:10.1234/alpha.1", "[2] Beta 2020"],
            [
                "[1] Alpha 2019, Fig. 3 · doi:10.1234/alpha.1",
                "[2] Beta 2020, Fig. 4",
                "[3] source unconfirmed",
            ],
            ["[3] source unconfirmed", "[1] Alpha 2019, Fig. 5 · doi:10.1234/alpha.1"],
            [],
        ],
    )


def test_every_other_switch_set_against_its_default(tmp_path, monkeypatch):
    """Own work captioned, unconfirmed citations shown, a quarter-inch
    threshold (so the half-inch icon is named too), no credits page and no
    manifest. `captions=False` has a test of its own, below."""
    pdf, f = _build(tmp_path, LAYOUT)
    out = tmp_path / "cited.pdf"
    caption, credits, manifest = _spies(monkeypatch)

    rep = pdfdeck.apply(
        pdf,
        out,
        credits=False,
        caption_own_work=True,
        allow_unconfirmed=True,
        min_inches=0.25,
    )

    assert caption.seen == [
        (0, (72.0, 72.0, 288.0, 216.0), "[1] Alpha 2019 · doi:10.1234/alpha.1"),
        (0, (324.0, 72.0, 540.0, 216.0), "[2] Beta 2020"),
        (1, (72.0, 72.0, 288.0, 216.0), "[1] Alpha 2019, Fig. 3 · doi:10.1234/alpha.1"),
        (1, (324.0, 72.0, 540.0, 216.0), "[2] Beta 2020, Fig. 4"),
        (1, (72.0, 288.0, 288.0, 432.0), "[3] Gamma 2021"),
        (1, (324.0, 288.0, 540.0, 432.0), "[4] This work"),
        (2, (72.0, 72.0, 288.0, 216.0), "[3] Gamma 2021"),
        (2, (324.0, 72.0, 540.0, 216.0), "[1] Alpha 2019, Fig. 5 · doi:10.1234/alpha.1"),
    ]
    assert credits.seen == []
    assert manifest.seen == []
    assert rep == {
        "out": str(out),
        "pictures": 15,
        "cited": 5,
        "unsourced": 6,
        "manifest": None,
        "entries": [
            CREDIT_A,
            CREDIT_B,
            "[3] Gamma 2021  [UNCONFIRMED]  (2 figures)",
            CREDIT_G,
            CREDIT_E,
        ],
        "rows": _rows(f),
    }
    assert _figure_pages(out, 4) == (
        4,
        [
            ["[1] Alpha 2019 · doi:10.1234/alpha.1", "[2] Beta 2020"],
            [
                "[1] Alpha 2019, Fig. 3 · doi:10.1234/alpha.1",
                "[2] Beta 2020, Fig. 4",
                "[3] Gamma 2021",
                "[4] This work",
            ],
            ["[3] Gamma 2021", "[1] Alpha 2019, Fig. 5 · doi:10.1234/alpha.1"],
            [],
        ],
    )


def test_captions_off_still_credits_every_figure(tmp_path, monkeypatch):
    pdf, f = _build(tmp_path, LAYOUT)
    out = tmp_path / "cited.pdf"
    caption, credits, manifest = _spies(monkeypatch)

    rep = pdfdeck.apply(pdf, out, captions=False, caption_own_work=True)

    entries = [
        CREDIT_A,
        CREDIT_B,
        "[3] SOURCE UNCONFIRMED — captured from AcroRd32 — resolve with `figcite pending`"
        "  (2 figures)",
        CREDIT_G,
        CREDIT_E,
    ]
    assert caption.seen == []
    assert credits.seen == [(4, entries, "5 image(s) on page(s) 1, 3, 4 have no recorded source.")]
    assert manifest.seen == []
    assert rep == {
        "out": str(out),
        "pictures": 15,
        "cited": 5,
        "unsourced": 5,
        "manifest": None,
        "entries": entries,
        "rows": _rows(f),
    }
    assert _figure_pages(out, 4) == (5, [[], [], [], []])


def test_a_fully_sourced_export_carries_no_missing_note(tmp_path, monkeypatch):
    """Nothing unsourced: the credits page gets an empty note, and the copy is
    written into a folder that already exists."""
    pdf, f = _build(tmp_path, [[("A1", A1, _inches(1, 1, 3, 2))]])
    out = tmp_path / "cited.pdf"
    caption, credits, manifest = _spies(monkeypatch)

    rep = pdfdeck.apply(pdf, out)

    entry = (
        "[1] Alpha, A. (2019). Stomata at dawn. Plant J 1: 1-9. https://doi.org/10.1234/alpha.1"
        "  License: https://creativecommons.org/licenses/by/4.0/ (reuse-ok-attribution-required)"
    )
    assert caption.seen == [(0, (72.0, 72.0, 288.0, 216.0), "[1] Alpha 2019 · doi:10.1234/alpha.1")]
    assert credits.seen == [(1, [entry], "")]
    assert manifest.seen == []
    assert rep == {
        "out": str(out),
        "pictures": 1,
        "cited": 1,
        "unsourced": 0,
        "manifest": None,
        "entries": [entry],
        "rows": [_row(1, f["A1"], 1)],
    }
    with fitz.open(str(out)) as doc:
        assert doc.page_count == 2
        assert doc[0].get_text().splitlines() == ["[1] Alpha 2019 · doi:10.1234/alpha.1"]
        credits_page = doc[1].get_text()
    assert credits_page.startswith("Image credits\n"), credits_page
    assert "!" not in credits_page, credits_page
