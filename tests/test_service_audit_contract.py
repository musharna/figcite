"""`service.audit`: the deck screen's report, compared whole.

`deck.audit` (python-pptx) and `pdfdeck.audit` (PyMuPDF) each describe a file
in their own key names; `service.audit` turns either into the one report that
`/api/audit` returns and the deck screen draws. The screen's headline prints
the four tallies, and in each row `ref` decides whether a thumbnail is
requested, `reuse` whether a licence badge is drawn at all (an empty one draws
none), `retracted` the RETRACTED flag, `decorative` the "(decorative)" mark,
and `duplicate_of` the "also published under" note. `label`, `doi`,
`license_url`, `kind` and `path` are not drawn, but `/api/audit` returns them.

mutmut run on the function alone left 47 of its 142 mutants alive; issue #19
lists the nightly run's survivors. The tests before these each read a few
keys. None read the row of an unconfirmed or a retracted record, a PDF's
`path`, three of the four tallies, `label`, `decorative`, `doi` or
`license_url`, or what an untagged row or a record missing an optional field
reads as. None passed a `min_inches` or checked the default handed on, and
none looked at what the duplicate lookup was handed, so a lookup made without
the credited DOI, or made for a record that has no hash, went unseen.

So each test here compares complete values: the returned dict, every call
made to either auditor, and every corpus lookup. Calls are recorded bound to
the real function's signature, so a stand-in can be called only as the real
one could be, and an argument reads the same passed by position or keyword.
No two of the fields `audit` reads hold the same value in CREDITED, so a
column read from the wrong field shows up, and between them the records leave
each optional field empty at least once. The corpus is the real one, on this
test's private sqlite file. The last two tests drive a real deck and a real
PDF through the real auditors, manifest and corpus, so a key `audit` reads
that an auditor stops writing fails there, though the stand-ins still write
it.
"""

from __future__ import annotations

import inspect
import io
import random

import fitz
import pytest
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches

from figcite import corpus, deck, pdfdeck, service, store
from figcite.provenance import Record, dhash_bytes, sha256_bytes

# Confirmed, and no two of the fields `audit` reads hold the same value. Its
# figure is indexed in the corpus under its own DOI (never reported) and under
# another paper's.
CREDITED = Record(
    sha256="5c1b2e9d7a3f08e4" * 4,
    dhash="3f5a91c02de4b678",
    doi="10.1234/credited.7",
    url="https://doi.org/10.1234/credited.7",
    citation=(
        "Okafor, N. & Lindqvist, E. (2019). Stomatal density under drought. Plant Cell 31: 88-97."
    ),
    short_cite="Okafor & Lindqvist 2019",
    license_url="https://creativecommons.org/licenses/by/4.0/",
    reuse="reuse-ok-attribution-required",
    retracted=False,
    source_kind="pdf-crop",
    confirmed=True,
)

# Unconfirmed and its paper retracted. It has a DOI and a full citation but no
# short cite, so the citation cell must show the DOI ahead of the citation. No
# licence, an empty reuse verdict, no source kind, and no hash, so the corpus
# is never asked about it.
DOI_ONLY = Record(
    sha256="7e04a6f3c2d19b58" * 4,
    dhash="",
    doi="10.5555/doi-only.12",
    citation="Bergström, K. (2021). Root hair patterning. Dev. Biol. 14: 3-9.",
    short_cite="",
    license_url=None,
    reuse="",
    retracted=True,
    source_kind="",
    confirmed=False,
)

# What `provenance.read_embedded` recovers from a JPEG's EXIF: a citation and
# no DOI, so the citation cell falls back to it and the corpus is asked with no
# credited DOI to leave out.
CITATION_ONLY = Record(
    sha256="a9d3c0b1e8f74265" * 4,
    dhash="a1b2c3d4e5f60718",
    doi=None,
    citation="Tanaka, H. (2018). Guard cell turgor, via EXIF.",
    short_cite="",
    license_url="https://creativecommons.org/licenses/by-nc/4.0/",
    reuse="noncommercial-only",
    retracted=False,
    source_kind="clipboard",
    confirmed=False,
)

# A record that names no source at all: its citation cell is empty, not a
# placeholder.
UNCREDITED = Record(
    sha256="0f8e7d6c5b4a3921" * 4,
    dhash="f0e1d2c3b4a59687",
    doi=None,
    citation="",
    short_cite="",
    license_url=None,
    reuse="unknown",
    retracted=False,
    source_kind="download",
    confirmed=False,
)

UNRELATED_DHASH = "6c0d8e9f17a2b354"  # 25+ bits from every hash above

# What each record reads as on the deck screen, whichever auditor found it.
# Written out rather than derived from the records above.
CREDITED_COLUMNS = {
    "ref": "sha:" + "5c1b2e9d7a3f08e4" * 4,
    "status": "ok",
    "citation": "Okafor & Lindqvist 2019",
    "doi": "10.1234/credited.7",
    "license_url": "https://creativecommons.org/licenses/by/4.0/",
    "reuse": "reuse-ok-attribution-required",
    "retracted": False,
    "source_kind": "pdf-crop",
    "duplicate_of": ["10.9999/republished.3"],
}
DOI_ONLY_COLUMNS = {
    "ref": "sha:" + "7e04a6f3c2d19b58" * 4,
    "status": "unconfirmed",
    "citation": "10.5555/doi-only.12",
    "doi": "10.5555/doi-only.12",
    "license_url": "",
    "reuse": "unknown",
    "retracted": True,
    "source_kind": "",
    "duplicate_of": [],
}
CITATION_ONLY_COLUMNS = {
    "ref": "sha:" + "a9d3c0b1e8f74265" * 4,
    "status": "unconfirmed",
    "citation": "Tanaka, H. (2018). Guard cell turgor, via EXIF.",
    "doi": "",
    "license_url": "https://creativecommons.org/licenses/by-nc/4.0/",
    "reuse": "noncommercial-only",
    "retracted": False,
    "source_kind": "clipboard",
    "duplicate_of": ["10.2468/reprinted.5"],
}
UNCREDITED_COLUMNS = {
    "ref": "sha:" + "0f8e7d6c5b4a3921" * 4,
    "status": "unconfirmed",
    "citation": "",
    "doi": "",
    "license_url": "",
    "reuse": "unknown",
    "retracted": False,
    "source_kind": "download",
    "duplicate_of": [],
}
# A picture nothing matched: blank, so the screen requests no thumbnail and
# draws no badge -- not a record's defaults, such as reuse's "unknown".
UNTAGGED_COLUMNS = {
    "ref": "",
    "status": "no-source",
    "citation": "",
    "doi": "",
    "license_url": "",
    "reuse": "",
    "retracted": False,
    "source_kind": "",
    "duplicate_of": [],
}

# One lookup per record that has a hash, in row order, each leaving out the
# DOI that record credits; none for DOI_ONLY, which has no hash.
LOOKUPS = [
    {"dh": "3f5a91c02de4b678", "credited_doi": "10.1234/credited.7"},
    {"dh": "a1b2c3d4e5f60718", "credited_doi": ""},
    {"dh": "f0e1d2c3b4a59687", "credited_doi": ""},
]


def _pptx_report(pptx_path, min_inches):
    """Six pictures in the shape `deck.audit` reports them (the real-deck test
    below runs the real one, so a key it stops writing fails there). Four
    tallies, no two equal."""
    rows = [
        (2, "Picture 3", [4.0, 3.0], False, "manifest-sha256", CREDITED),
        (2, "Picture 7", [2.5, 1.8], False, "embedded-metadata", DOI_ONLY),
        (5, "Picture 2", [3.0, 2.0], False, "manifest-dhash(d=3)", CITATION_ONLY),
        (6, "Picture 4", [0.6, 0.6], True, "manifest-sha256", UNCREDITED),
        (8, "Picture 9", [5.0, 3.5], False, "no match", None),
        (8, "Picture 10", [0.4, 0.3], True, "no match", None),
    ]
    return {
        "pptx": str(pptx_path),
        "pictures": 6,
        "tagged": 4,
        "unconfirmed": 3,
        "untagged_substantive": 1,
        "rows": [
            {
                "slide": slide,
                "shape": shape,
                "size_in": size,
                "decorative": decorative,
                "matched_by": how,
                "record": rec,
                "alt_text": "",
            }
            for slide, shape, size, decorative, how, rec in rows
        ],
    }


def _pdf_report(pdf_path, min_inches):
    """The same six pictures in the shape `pdfdeck.audit` reports them."""
    rows = [
        (1, 12, [4.0, 3.0], False, "manifest-dhash(d=0)", CREDITED),
        (1, 15, [2.5, 1.8], False, "embedded-metadata", DOI_ONLY),
        (3, 21, [3.0, 2.0], False, "manifest-dhash(d=3)", CITATION_ONLY),
        (4, 30, [0.6, 0.6], True, "manifest-sha256", UNCREDITED),
        (6, 41, [5.0, 3.5], False, "no match", None),
        (6, 44, [0.4, 0.3], True, "no match", None),
    ]
    return {
        "file": str(pdf_path),
        "pictures": 6,
        "tagged": 4,
        "unconfirmed": 3,
        "untagged_substantive": 1,
        "rows": [
            {
                "page": page,
                "xref": xref,
                "size_in": size,
                "decorative": decorative,
                "matched_by": how,
                "record": rec,
            }
            for page, xref, size, decorative, how, rec in rows
        ],
    }


def _row(location, label, matched_by, decorative, columns) -> dict:
    """One expected report row: the picture's own four columns and its record's,
    in the order `service.audit` writes them, so that a failing comparison's
    diff shows only the values that differ."""
    rest = dict(columns)
    return {
        "ref": rest.pop("ref"),
        "location": location,
        "label": label,
        "status": rest.pop("status"),
        "matched_by": matched_by,
        "decorative": decorative,
        **rest,
    }


# What `service.audit` makes of those six rows, route by route.
PPTX_ROWS = [
    _row("slide 2", "Picture 3", "manifest-sha256", False, CREDITED_COLUMNS),
    _row("slide 2", "Picture 7", "embedded-metadata", False, DOI_ONLY_COLUMNS),
    _row("slide 5", "Picture 2", "manifest-dhash(d=3)", False, CITATION_ONLY_COLUMNS),
    _row("slide 6", "Picture 4", "manifest-sha256", True, UNCREDITED_COLUMNS),
    _row("slide 8", "Picture 9", "no match", False, UNTAGGED_COLUMNS),
    _row("slide 8", "Picture 10", "no match", True, UNTAGGED_COLUMNS),
]
PDF_ROWS = [
    _row("page 1", "xref 12", "manifest-dhash(d=0)", False, CREDITED_COLUMNS),
    _row("page 1", "xref 15", "embedded-metadata", False, DOI_ONLY_COLUMNS),
    _row("page 3", "xref 21", "manifest-dhash(d=3)", False, CITATION_ONLY_COLUMNS),
    _row("page 4", "xref 30", "manifest-sha256", True, UNCREDITED_COLUMNS),
    _row("page 6", "xref 41", "no match", False, UNTAGGED_COLUMNS),
    _row("page 6", "xref 44", "no match", True, UNTAGGED_COLUMNS),
]


def _recorded(real, answer, record):
    """A stand-in for `real` that hands its arguments to `record` and returns
    `answer(...)`. The arguments are bound to `real`'s own signature with its
    defaults applied, so a call the real function would refuse raises here
    too, and an argument reads the same passed by position or keyword."""
    sig = inspect.signature(real)

    def stand_in(*args, **kwargs):
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        record(dict(bound.arguments))
        return answer(*bound.args, **bound.kwargs)

    return stand_in


@pytest.fixture
def auditor_calls(monkeypatch):
    """Both auditors replaced by stand-ins returning the reports above."""
    calls: list = []
    monkeypatch.setattr(
        deck,
        "audit",
        _recorded(deck.audit, _pptx_report, lambda args: calls.append(("deck.audit", args))),
    )
    monkeypatch.setattr(
        pdfdeck,
        "audit",
        _recorded(pdfdeck.audit, _pdf_report, lambda args: calls.append(("pdfdeck.audit", args))),
    )
    return calls


def _index(*rows) -> None:
    """File `(pmcid, doi, dhash)` rows in this test's private corpus."""
    conn = corpus.connect()
    for pmcid, doi, dh in rows:
        corpus.upsert(
            conn,
            corpus.FigureRow(
                pmcid=pmcid,
                doi=doi,
                label="Figure 1",
                caption="",
                licence="CC BY",
                source_url="",
                dhash=dh,
                width=640,
                height=480,
                image_path=f"{pmcid}/f1.png",
            ),
        )
    conn.close()


def _record_lookups(monkeypatch) -> list:
    """Every corpus lookup goes through to the real corpus and is recorded."""
    made: list = []
    real = corpus.duplicates_of_dhash
    monkeypatch.setattr(corpus, "duplicates_of_dhash", _recorded(real, real, made.append))
    return made


@pytest.fixture
def lookups(monkeypatch):
    """The corpus holds CREDITED's figure under its own DOI and under another
    paper's, CITATION_ONLY's under one paper, and an unrelated figure."""
    _index(
        ("PMC1001", "10.1234/credited.7", "3f5a91c02de4b678"),
        ("PMC2002", "10.9999/republished.3", "3f5a91c02de4b678"),
        ("PMC3003", "10.2468/reprinted.5", "a1b2c3d4e5f60718"),
        ("PMC4004", "10.7777/unrelated.1", UNRELATED_DHASH),
    )
    return _record_lookups(monkeypatch)


# ------------------------------------------------- through the stand-ins


def test_a_pptx_is_reported_whole(auditor_calls, lookups):
    """Each row's columns, the tallies, the path and kind; only `deck.audit`
    asked, with the threshold given; the corpus asked about every record that
    has a hash, leaving out the DOI it credits, and about no other."""
    rep = service.audit("/talks/lab-meeting.pptx", min_inches=2.5)

    assert rep == {
        "path": "/talks/lab-meeting.pptx",
        "kind": "pptx",
        "pictures": 6,
        "tagged": 4,
        "unconfirmed": 3,
        "untagged_substantive": 1,
        "rows": PPTX_ROWS,
    }
    assert auditor_calls == [
        ("deck.audit", {"pptx_path": "/talks/lab-meeting.pptx", "min_inches": 2.5}),
    ]
    assert lookups == LOOKUPS


def test_a_pdf_is_reported_whole(auditor_calls, lookups):
    """The same, for a PDF: `path` comes from the PDF report's own key, and
    the rows say page and xref."""
    rep = service.audit("/talks/lab-meeting.pdf", min_inches=2.5)

    assert rep == {
        "path": "/talks/lab-meeting.pdf",
        "kind": "pdf",
        "pictures": 6,
        "tagged": 4,
        "unconfirmed": 3,
        "untagged_substantive": 1,
        "rows": PDF_ROWS,
    }
    assert auditor_calls == [
        ("pdfdeck.audit", {"pdf_path": "/talks/lab-meeting.pdf", "min_inches": 2.5}),
    ]
    assert lookups == LOOKUPS


def test_with_no_threshold_given_each_auditor_is_handed_one_inch(auditor_calls):
    """One inch is the CLI's `--min-inches` default, and the only threshold the
    deck screen ever uses: `/api/audit` passes a path and nothing else."""
    service.audit("/talks/lab-meeting.pptx")
    service.audit("/talks/lab-meeting.pdf")

    assert auditor_calls == [
        ("deck.audit", {"pptx_path": "/talks/lab-meeting.pptx", "min_inches": 1.0}),
        ("pdfdeck.audit", {"pdf_path": "/talks/lab-meeting.pdf", "min_inches": 1.0}),
    ]


# ------------------------------------------- through the real auditors


def _figure(seed: int) -> bytes:
    """A PNG with structure, so its dhash is neither flat nor near another
    seed's (the four used here are 25+ bits apart; a match needs 6 or less)."""
    rng = random.Random(seed)
    im = Image.new("RGB", (240, 180), (250, 248, 246))
    d = ImageDraw.Draw(im)
    for _ in range(30):
        x, y = rng.randrange(200), rng.randrange(140)
        d.rectangle(
            [x, y, x + rng.randrange(8, 40), y + rng.randrange(8, 40)],
            fill=(rng.randrange(256), rng.randrange(256), rng.randrange(256)),
        )
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def four_figures(tmp_path, monkeypatch):
    """A confirmed figure and an unconfirmed one, both filed in the manifest; a
    1.5-inch unsourced figure (substantive at the default threshold of one
    inch, decorative at two); and a half-inch unsourced icon. The confirmed
    figure is indexed in the corpus under its own DOI and another paper's."""
    for name, seed in (("credited", 3), ("unconfirmed", 5), ("unsourced", 8), ("icon", 13)):
        (tmp_path / f"{name}.png").write_bytes(_figure(seed))
    credited_png = (tmp_path / "credited.png").read_bytes()
    unconfirmed_png = (tmp_path / "unconfirmed.png").read_bytes()
    credited = Record(
        sha256=sha256_bytes(credited_png),
        dhash=dhash_bytes(credited_png),
        doi="10.1234/credited.7",
        citation="Okafor, N. & Lindqvist, E. (2019). Stomatal density under drought.",
        short_cite="Okafor & Lindqvist 2019",
        license_url="https://creativecommons.org/licenses/by/4.0/",
        reuse="reuse-ok-attribution-required",
        source_kind="pdf-crop",
        confirmed=True,
    )
    unconfirmed = Record(
        sha256=sha256_bytes(unconfirmed_png),
        dhash=dhash_bytes(unconfirmed_png),
        doi="10.5555/doi-only.12",
        citation="Bergström, K. (2021). Root hair patterning.",
        source_kind="clipboard",
        confirmed=False,
    )
    store.put(credited)
    store.put(unconfirmed)
    _index(
        ("PMC1001", "10.1234/credited.7", credited.dhash),
        ("PMC2002", "10.9999/republished.3", credited.dhash),
    )
    return tmp_path, credited, unconfirmed, _record_lookups(monkeypatch)


def _real_rows(credited, unconfirmed, locations, labels, how) -> list[dict]:
    """The four figures' rows. Only `location`, `label` and how the two filed
    figures were matched differ between a deck and a PDF."""
    return [
        _row(
            locations[0],
            labels[0],
            how,
            False,
            {
                "ref": f"sha:{credited.sha256}",
                "status": "ok",
                "citation": "Okafor & Lindqvist 2019",
                "doi": "10.1234/credited.7",
                "license_url": "https://creativecommons.org/licenses/by/4.0/",
                "reuse": "reuse-ok-attribution-required",
                "retracted": False,
                "source_kind": "pdf-crop",
                "duplicate_of": ["10.9999/republished.3"],
            },
        ),
        _row(
            locations[1],
            labels[1],
            how,
            False,
            {
                "ref": f"sha:{unconfirmed.sha256}",
                "status": "unconfirmed",
                "citation": "10.5555/doi-only.12",
                "doi": "10.5555/doi-only.12",
                "license_url": "",
                "reuse": "unknown",
                "retracted": False,
                "source_kind": "clipboard",
                "duplicate_of": [],
            },
        ),
        _row(locations[2], labels[2], "no match", False, UNTAGGED_COLUMNS),
        _row(locations[3], labels[3], "no match", True, UNTAGGED_COLUMNS),
    ]


def test_a_real_deck_is_reported_whole(four_figures):
    """python-pptx, the manifest and the corpus, none of them stood in for."""
    tmp_path, credited, unconfirmed, lookups = four_figures
    prs = Presentation()
    slides = [prs.slides.add_slide(prs.slide_layouts[6]) for _ in range(3)]
    for slide, name, shape_name, w, h in (
        (1, "credited", "Credited figure", 4.0, 3.0),
        (2, "unconfirmed", "Unconfirmed figure", 3.0, 2.0),
        (3, "unsourced", "Unsourced figure", 1.5, 1.5),
        (3, "icon", "Bullet icon", 0.5, 0.5),
    ):
        pic = slides[slide - 1].shapes.add_picture(
            str(tmp_path / f"{name}.png"), Inches(1), Inches(1), Inches(w), Inches(h)
        )
        pic.name = shape_name
    deck_path = tmp_path / "talk.pptx"
    prs.save(str(deck_path))

    expected = {
        "path": str(deck_path),
        "kind": "pptx",
        "pictures": 4,
        "tagged": 2,
        "unconfirmed": 1,
        "untagged_substantive": 1,
        "rows": _real_rows(
            credited,
            unconfirmed,
            ["slide 1", "slide 2", "slide 3", "slide 3"],
            ["Credited figure", "Unconfirmed figure", "Unsourced figure", "Bullet icon"],
            "manifest-sha256",
        ),
    }
    assert service.audit(str(deck_path)) == expected

    # Two inches reaches the real auditor: the 1.5-inch figure turns decorative.
    expected["untagged_substantive"] = 0
    expected["rows"][2]["decorative"] = True
    assert service.audit(str(deck_path), min_inches=2.0) == expected

    # Each audit asked once per filed figure, leaving out the DOI it credits.
    asked = [
        {"dh": credited.dhash, "credited_doi": "10.1234/credited.7"},
        {"dh": unconfirmed.dhash, "credited_doi": "10.5555/doi-only.12"},
    ]
    assert lookups == asked + asked


def test_a_real_pdf_is_reported_whole(four_figures):
    """PyMuPDF re-encodes what it embeds, so the filed figures are found by
    dhash at distance 0, not by sha256: still the manifest's own records."""
    tmp_path, credited, unconfirmed, lookups = four_figures
    doc = fitz.open()
    for name, w, h in (
        ("credited", 4.0, 3.0),
        ("unconfirmed", 3.0, 2.0),
        ("unsourced", 1.5, 1.5),
        ("icon", 0.5, 0.5),
    ):
        page = doc.new_page(width=612, height=792)
        rect = fitz.Rect(72, 72, 72 + w * 72, 72 + h * 72)
        page.insert_image(rect, filename=str(tmp_path / f"{name}.png"))
    pdf_path = tmp_path / "talk.pdf"
    doc.save(str(pdf_path))
    doc.close()
    with fitz.open(str(pdf_path)) as saved:
        xrefs = [saved[i].get_images(full=True)[0][0] for i in range(4)]

    expected = {
        "path": str(pdf_path),
        "kind": "pdf",
        "pictures": 4,
        "tagged": 2,
        "unconfirmed": 1,
        "untagged_substantive": 1,
        "rows": _real_rows(
            credited,
            unconfirmed,
            ["page 1", "page 2", "page 3", "page 4"],
            [f"xref {x}" for x in xrefs],
            "manifest-dhash(d=0)",
        ),
    }
    assert service.audit(str(pdf_path)) == expected

    expected["untagged_substantive"] = 0
    expected["rows"][2]["decorative"] = True
    assert service.audit(str(pdf_path), min_inches=2.0) == expected

    asked = [
        {"dh": credited.dhash, "credited_doi": "10.1234/credited.7"},
        {"dh": unconfirmed.dhash, "credited_doi": "10.5555/doi-only.12"},
    ]
    assert lookups == asked + asked
