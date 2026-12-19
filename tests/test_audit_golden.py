"""Golden outputs: the exact text figcite renders for representative inputs.

Each test drives a real renderer (the citation formatter, the BibTeX writer,
the XMP packet, a real .pptx and a real PDF through `apply`, and the CLI
commands through `cli.main`) and compares what comes out WHOLE with text
written down here. Every expected string was worked out by hand from the code
that renders it, line by line, and is not read back from the renderer. A test
that only looked for a word in the output could not tell a dropped separator,
a doubled full stop, a field on the wrong line or `None` printed where a label
belongs; these can.

Network: CrossRef is replaced at `crossref.throttled_get`, the one function
every CrossRef request goes through, by a stand-in that records what it was
asked and answers with a CrossRef-shaped message. Nothing here opens a socket
(conftest's guard would refuse it anyway). The store, library, staging folder
and CrossRef cache all live under `tmp_path`.

The `xfail(strict=True)` tests reproduce real bugs. Each holds its positive
control (the legitimate path producing the right text) BEFORE the assertion
that fails, so the test can fail only at the stated defect; and `strict`
turns the day the bug is fixed into a failure here, so the marker is removed
with the fix.
"""

from __future__ import annotations

import csv
import hashlib
import json
import random
import re
import xml.dom.minidom
from pathlib import Path

import pymupdf
import pytest
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from figcite import bibtex, cli, crossref, deck, pdfdeck, store
from figcite.provenance import Record, _xmp_packet, embed

# ------------------------------------------------------------------ fixtures


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A private store, library, staging queue and CrossRef cache."""
    data = tmp_path / "home"
    monkeypatch.setattr(store, "DATA_DIR", data)
    monkeypatch.setattr(store, "MANIFEST", data / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", data / "staging")
    monkeypatch.setattr(store, "LIBRARY", data / "library")
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "crossref-cache")
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(tmp_path / "clip-staging"))
    return data


class _Reply:
    """What `requests.get` hands back, as far as crossref.py reads it."""

    def __init__(self, status: int, body: dict):
        self.status_code = status
        self._body = body
        self.headers: dict = {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


@pytest.fixture
def crossref_net(monkeypatch):
    """CrossRef, answered from `works` (DOI -> message) and `search` (items).

    Records each request's URL and params so a test can check what was asked.
    """
    asked: list = []
    works: dict[str, dict] = {}
    search: list[dict] = []

    def get(url, **kw):
        asked.append((url, kw.get("params")))
        if url == "https://api.crossref.org/works":
            return _Reply(200, {"message": {"items": search}})
        doi = url.rsplit("/works/", 1)[1]
        if doi in works:
            return _Reply(200, {"message": works[doi]})
        return _Reply(404, {})

    monkeypatch.setattr(crossref, "throttled_get", get)
    monkeypatch.setattr(
        crossref,
        "now_stamps",
        lambda: ("2026-03-04T10:06:07+00:00", "2026-03-04T05:06:07-05:00"),
    )
    return {"asked": asked, "works": works, "search": search}


def _noise_png(path: Path, seed: int, size=(96, 72)) -> Path:
    """A PNG of seeded noise: its dhash is far (about 32 bits) from any other seed's."""
    rng = random.Random(seed)
    im = Image.new("RGB", size)
    im.putdata(
        [(rng.randrange(256), rng.randrange(256), rng.randrange(256)) for _ in range(96 * 72)]
    )
    im.save(path, "PNG")
    return path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _filed(path: Path, rec: Record) -> Record:
    """Put `rec` in the store under the hashes of the file at `path`."""
    from figcite.provenance import dhash_bytes

    blob = path.read_bytes()
    rec.sha256 = hashlib.sha256(blob).hexdigest()
    rec.dhash = dhash_bytes(blob)
    store.put(rec)
    return rec


# ------------------------------------------------------------ format_citation

NUMPY = {
    "author": [
        {"family": "Harris", "given": "Charles R."},
        {"family": "Millman", "given": "K. Jarrod"},
        {"family": "van der Walt", "given": "Stéfan J."},
    ],
    "issued": {"date-parts": [[2020, 9, 16]]},
    "title": ["Array programming with NumPy"],
    "container-title": ["Nature"],
    "volume": "585",
    "page": "357-362",
}


def test_format_citation_golden_table():
    """One work per byline shape, year source and closing character."""
    table = [
        # Three or more authors: first author "et al.", volume and pages.
        (
            NUMPY,
            (
                "Harris, Charles R. et al. (2020). Array programming with NumPy. "
                "Nature 585: 357-362.",
                "Harris et al. 2020",
            ),
        ),
        # Two authors, no year: the byline closes itself; a question title
        # and an abbreviated journal keep their own last character.
        (
            {
                "author": [
                    {"family": "Okafor", "given": "C."},
                    {"family": "Lindqvist", "given": "Åsa"},
                ],
                "title": ["Why do leaves turn?"],
                "container-title": ["Mammal Rev."],
            },
            (
                "Okafor, C. & Lindqvist, Åsa. Why do leaves turn? Mammal Rev.",
                "Okafor & Lindqvist",
            ),
        ),
        # One author whose given name ends in an initial, no journal.
        (
            {
                "author": [{"family": "Smith", "given": "J. R."}],
                "issued": {"date-parts": [[1999]]},
                "title": ["Stomata"],
            },
            ("Smith, J. R. (1999). Stomata.", "Smith 1999"),
        ),
        # An organisation byline; `issued` holds null, so the year falls
        # through to `created`.
        (
            {
                "author": [{"name": "The Gene Ontology Consortium"}],
                "issued": {"date-parts": [[None]]},
                "created": {"date-parts": [[2019, 1, 1]]},
                "title": ["The Gene Ontology Resource: 20 years and still GOing strong"],
                "container-title": ["Nucleic Acids Res."],
                "volume": "47",
                "page": "D330-D338",
            },
            (
                "The Gene Ontology Consortium (2019). The Gene Ontology Resource: "
                "20 years and still GOing strong. Nucleic Acids Res. 47: D330-D338.",
                "The Gene Ontology Consortium 2019",
            ),
        ),
        # No byline: the publisher stands in.
        ({"publisher": "Royal Society"}, ("Royal Society.", "Royal Society")),
        # Nothing at all.
        ({}, ("Anon.", "Anon.")),
    ]
    for msg, want in table:
        assert crossref.format_citation(msg) == want, msg


def test_format_citation_reads_crossref_inline_markup_as_text():
    """CrossRef serves titles with JATS face markup (`<i>`, `<sub>`, `<scp>`),
    and `format_citation` copies it verbatim, so the credit on a slide reads
    `Role of <i>E. coli</i> in H<sub>2</sub>O`."""
    plain = {
        "author": [{"family": "Li", "given": "Xia"}],
        "issued": {"date-parts": [[2019]]},
        "title": ["Role of E. coli in water"],
        "container-title": ["J. Bacteriol."],
    }
    # Positive control: a title with no markup.
    assert crossref.format_citation(plain) == (
        "Li, Xia (2019). Role of E. coli in water. J. Bacteriol.",
        "Li 2019",
    )
    marked = dict(plain, title=["Role of <i>E. coli</i> in H<sub>2</sub>O"])
    full, _short = crossref.format_citation(marked)
    assert full == "Li, Xia (2019). Role of E. coli in H2O. J. Bacteriol.", full


def test_record_from_doi_title_is_text_like_its_citation(monkeypatch):
    """The record's `title` (what `figcite bib` writes) is read from the same
    CrossRef field as the citation, and must not keep the markup the citation
    drops. A `<` that opens no element is part of the title."""
    works = {
        "10.1/marked": {
            "DOI": "10.1/marked",
            "issued": {"date-parts": [[2019]]},
            "title": ["Role of <i>E. coli</i> in H<sub>2</sub>O"],
        },
        "10.1/plain": {
            "DOI": "10.1/plain",
            "issued": {"date-parts": [[2019]]},
            "title": ["Effect sizes at p < 0.05 and n > 3"],
        },
    }
    monkeypatch.setattr(crossref, "fetch_work", lambda doi, **kw: works[doi])
    # Positive control: a title with a bare `<` and `>` is kept whole.
    plain = crossref.record_from_doi("10.1/plain", confirmed=True)
    assert plain.title == "Effect sizes at p < 0.05 and n > 3"
    assert plain.citation == "Anon. (2019). Effect sizes at p < 0.05 and n > 3."
    marked = crossref.record_from_doi("10.1/marked", confirmed=True)
    assert marked.title == "Role of E. coli in H2O", marked.title
    assert marked.citation == "Anon. (2019). Role of E. coli in H2O.", marked.citation


# ------------------------------------------------------------------- BibTeX

BIB_HEADER = (
    "% Generated by `figcite bib`. Every entry is a work a figure in this\n"
    "% deck was taken from. Author/year/title come from CrossRef, not from\n"
    "% recall, so they can be cross-checked -- run `ghostcite <this file>`.\n"
)


def _bib_records() -> list:
    numpy = Record(
        doi="10.1038/s41586-020-2649-2",
        url="https://doi.org/10.1038/s41586-020-2649-2",
        authors=["Harris, Charles R.", "Millman, K. Jarrod"],
        year=2020,
        title="Costs & benefits: 50% of $x_1$ in {C} #1 ~ ^ \\",
        container="Nature",
        reuse="reuse-ok-attribution-required",
        source_kind="pdf-crop",
        confirmed=True,
    )
    same_work = Record(
        doi="10.1038/S41586-020-2649-2", authors=["Harris, C."], year=2020, confirmed=True
    )
    guessed = Record(
        doi="10.5555/guessed",
        authors=["Harris, Ann"],
        year=2020,
        title="Leaf venation",
        source_kind="clipboard",
        confirmed=False,
    )
    own = Record(citation="This work", source_kind="generated", confirmed=True)
    no_doi = Record(citation="A poster I saw", confirmed=True)
    retracted = Record(
        doi="10.5555/retracted",
        authors=["O'Brien, Pål"],
        title="Retracted thing",
        retracted=True,
        confirmed=True,
    )
    return [numpy, same_work, guessed, None, own, no_doi, retracted]


NUMPY_ENTRY = (
    "@article{harris2020,\n"
    "  author = {Harris, Charles R. and Millman, K. Jarrod},\n"
    "  title = {Costs \\& benefits: 50\\% of \\$x\\_1\\$ in \\{C\\} \\#1 "
    "\\textasciitilde{} \\textasciicircum{} \\textbackslash{}},\n"
    "  year = {2020},\n"
    "  journal = {Nature},\n"
    "  doi = {10.1038/s41586-020-2649-2},\n"
    "  url = {https://doi.org/10.1038/s41586-020-2649-2},\n"
    "  note = {reuse: reuse-ok-attribution-required}\n"
    "}"
)
RETRACTED_ENTRY = (
    "@article{obriennd,\n"
    "  author = {O'Brien, Pål},\n"
    "  title = {Retracted thing},\n"
    "  doi = {10.5555/retracted},\n"
    "  note = {CrossRef flags this work as RETRACTED}\n"
    "}"
)


def test_bibtex_document_golden():
    rep = bibtex.records_to_bibtex(_bib_records())
    assert rep == {
        "bibtex": BIB_HEADER + "\n" + NUMPY_ENTRY + "\n\n" + RETRACTED_ENTRY + "\n",
        "included": 2,
        "skipped_unconfirmed": 1,
        "skipped_no_doi": 1,
        "skipped_own_work": 1,
    }


def test_bibtex_document_golden_with_unconfirmed_included():
    rep = bibtex.records_to_bibtex(_bib_records(), include_unconfirmed=True)
    guessed = (
        "@article{harris2020a,\n"
        "  author = {Harris, Ann},\n"
        "  title = {Leaf venation},\n"
        "  year = {2020},\n"
        "  doi = {10.5555/guessed},\n"
        "  note = {UNCONFIRMED figure-to-DOI link}\n"
        "}"
    )
    assert rep == {
        "bibtex": (BIB_HEADER + "\n" + "\n\n".join([NUMPY_ENTRY, guessed, RETRACTED_ENTRY]) + "\n"),
        "included": 3,
        "skipped_unconfirmed": 0,
        "skipped_no_doi": 1,
        "skipped_own_work": 1,
    }


def test_bibtex_of_nothing_is_the_header_alone():
    assert bibtex.records_to_bibtex([]) == {
        "bibtex": BIB_HEADER + "\n",
        "included": 0,
        "skipped_unconfirmed": 0,
        "skipped_no_doi": 0,
        "skipped_own_work": 0,
    }
    # Positive control: one record makes one entry after the same header.
    one = Record(doi="10.1/a", authors=["Zhang, Wei"], year=2021, confirmed=True)
    assert bibtex.records_to_bibtex([one])["bibtex"] == (
        BIB_HEADER + "\n@article{zhang2021,\n  author = {Zhang, Wei},\n"
        "  year = {2021},\n  doi = {10.1/a}\n}\n"
    )


# Was a strict xfail until the fix landed: bibtex.cite_key's 28th same-surname/same-year key is
# 'wang2020{', which breaks the .bib
def test_cite_keys_stay_bibtex_keys_past_26_collisions():
    """`cite_key` disambiguates with chr(ord('a') + n), so after `z` come `{`,
    `|` and `}`. The key uses the surname alone, so 28 works first-authored by
    any Wang in 2020 -- ordinary in a whole-store `figcite bib` -- reach it, and
    a key holding `{` or `}` unbalances the entry for every BibTeX reader."""
    recs = [
        Record(doi=f"10.5555/w{i}", authors=["Wang, Li"], year=2020, confirmed=True)
        for i in range(29)
    ]
    keys = re.findall(r"^@article\{(.*),$", bibtex.records_to_bibtex(recs)["bibtex"], re.M)
    # Positive control: the first 27 keys are the documented a-to-z scheme.
    assert keys[:27] == ["wang2020"] + [f"wang2020{c}" for c in "abcdefghijklmnopqrstuvwxyz"]
    assert len(keys) == len(set(keys)) == 29
    bad = [k for k in keys if not re.fullmatch(r"[a-z0-9]+", k)]
    assert bad == [], bad


# ------------------------------------------------------- Record text renderers


def test_display_and_context_line_golden_table():
    capture = {
        "clipboard_capture": {
            "process": "firefox.exe",
            "title": "  Figure 3 – Nature  ",
            "captured_local": "2026-03-04T05:06:07-05:00",
        },
        "url": "https://www.nature.com/articles/x",
        "pdf": "/papers/x.pdf",
    }
    context = (
        'captured from firefox.exe — window: "Figure 3 – Nature" — '
        "https://www.nature.com/articles/x — pdf: /papers/x.pdf — 2026-03-04 05:06:07"
    )
    table = [
        (
            Record(doi="10.1/x", citation="Smith (2020). T.", confirmed=True),
            "Smith (2020). T. https://doi.org/10.1/x",
        ),
        (
            Record(
                doi="10.1/x",
                citation="Smith (2020). T. https://doi.org/10.1/x",
                adapted_from="10.2/y",
                retracted=True,
            ),
            "RETRACTED — Smith (2020). T. https://doi.org/10.1/x "
            "[figure adapted from https://doi.org/10.2/y]  [UNCONFIRMED]",
        ),
        (Record(url="https://example.org/fig", confirmed=True), "https://example.org/fig"),
        (Record(short_cite="Ito 2001", confirmed=True), "Ito 2001"),
        (
            Record(source_kind="clipboard", source_detail=capture),
            f"no citation resolved ({context})  [UNCONFIRMED]",
        ),
    ]
    for rec, want in table:
        assert rec.display() == want, rec
    assert Record(source_detail=capture).context_line() == context
    # The window title is cut at 70 characters and a URL at 90.
    long = Record(
        source_detail={"clipboard_capture": {"title": "W" * 80}, "url": "https://e.org/" + "u" * 90}
    )
    assert long.context_line() == f'window: "{"W" * 70}" — https://e.org/{"u" * 76}'


# -------------------------------------------------------------- XMP packet


def test_xmp_packet_golden():
    rec = Record(
        doi="10.1/a<b>",
        citation="Smith & Jones (2020). <Title> “quoted”.",
        title="Über & <x>",
        license_url="https://creativecommons.org/licenses/by/4.0/",
    )
    packet = _xmp_packet(rec)
    assert packet == (
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:xmpRights="http://ns.adobe.com/xap/1.0/rights/">'
        "<dc:source>https://doi.org/10.1/a&lt;b&gt;</dc:source>"
        "<dc:rights><rdf:Alt><rdf:li xml:lang='x-default'>"
        "Smith &amp; Jones (2020). &lt;Title&gt; “quoted”.</rdf:li></rdf:Alt></dc:rights>"
        "<dc:title><rdf:Alt><rdf:li xml:lang='x-default'>Über &amp; &lt;x&gt;"
        "</rdf:li></rdf:Alt></dc:title>"
        "<xmpRights:WebStatement>https://creativecommons.org/licenses/by/4.0/"
        "</xmpRights:WebStatement>"
        '</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>'
    )
    # And it is XML that says what it was given.
    dom = xml.dom.minidom.parseString(packet.encode("utf-8"))
    li = dom.getElementsByTagName("rdf:li")
    assert [n.firstChild.data for n in li] == [
        "Smith & Jones (2020). <Title> “quoted”.",
        "Über & <x>",
    ]


@pytest.mark.xfail(
    strict=True,
    reason="provenance._xmp_packet writes C0 controls raw, so a pasted citation makes the XMP not XML",
)
def test_xmp_packet_with_a_pasted_line_break_is_still_xml():
    """Office copies a soft line break as a vertical tab (U+000B), which XML
    1.0 cannot hold escaped or not. `deck._xml_text` already reads such
    characters as a space on the way into a deck; `_xmp_packet` escapes only
    `&`, `<` and `>`, so every XMP reader rejects the whole packet, DOI and
    licence included."""
    ok = _xmp_packet(Record(doi="10.1/x", citation="Smith, J. Jones, K. (2020).", title="T"))
    # Positive control: the same citation on one line parses.
    xml.dom.minidom.parseString(ok.encode("utf-8"))
    pasted = _xmp_packet(Record(doi="10.1/x", citation="Smith, J.\x0bJones, K. (2020).", title="T"))
    dom = xml.dom.minidom.parseString(pasted.encode("utf-8"))
    assert dom.getElementsByTagName("dc:source")[0].firstChild.data == "https://doi.org/10.1/x"


# ---------------------------------------------------------------- .pptx apply

RA = dict(
    doi="10.5555/fig.a",
    citation="Moreau, L. & Tanaka, H. (2022). Stomatal density. New Phytol. 235: 44-59.",
    short_cite="Moreau & Tanaka 2022",
    license_url="https://creativecommons.org/licenses/by/4.0/",
    reuse="reuse-ok-attribution-required",
    source_kind="pdf-crop",
    captured_local="2026-01-02T03:04:05-05:00",
    confirmed=True,
)
RA_DISPLAY = (
    "Moreau, L. & Tanaka, H. (2022). Stomatal density. New Phytol. 235: 44-59. "
    "https://doi.org/10.5555/fig.a"
)
RA_LICENSE = "https://creativecommons.org/licenses/by/4.0/ (reuse-ok-attribution-required)"
RB = dict(
    doi="10.5555/fig.b",
    citation="Okafor, C. (2019). Leaves. Ann. Bot.",
    short_cite="Okafor 2019",
    source_kind="clipboard",
    confirmed=False,
)
RC = dict(citation="This work", short_cite="This work", source_kind="generated", confirmed=True)


def _figures(tmp_path):
    """A (tagged PNG), U (unsourced), B (manifest, unconfirmed), C (own work), D (decorative)."""
    a = embed(_noise_png(tmp_path / "a-src.png", 1), tmp_path / "a.png", Record(**RA))
    assert a.sha256  # embed hashed what it wrote
    figs = {
        "A": tmp_path / "a.png",
        "U": _noise_png(tmp_path / "u.png", 2),
        "B": _noise_png(tmp_path / "b.png", 3),
        "C": _noise_png(tmp_path / "c.png", 4),
        "D": _noise_png(tmp_path / "d.png", 5),
    }
    _filed(figs["B"], Record(**RB))
    _filed(figs["C"], Record(**RC))
    return figs


def _shapes(prs):
    """Every slide as a list of what it says: a picture's name, alt text and
    alt title; a text box's name and text."""
    out = []
    for slide in prs.slides:
        rows = []
        for sh in slide.shapes:
            if sh.shape_type == 13:  # PICTURE
                c = sh._element.nvPicPr.cNvPr
                rows.append(("pic", sh.name, c.get("descr") or "", c.get("title") or ""))
            else:
                rows.append(("text", sh.name, sh.text_frame.text))
        out.append(rows)
    return out


def test_pptx_apply_golden(home, tmp_path):
    figs = _figures(tmp_path)
    prs = Presentation()
    blank = prs.slide_layouts[6]
    plan = [
        # Two unsourced pictures on one slide: the note counts pictures and
        # lists slides, so the two numbers differ.
        [("A", "fig A", 3), ("U", "fig U", 2), ("U", "fig U2", 2)],
        [("B", "fig B", 3), ("D", "icon D", 0.5)],
        [("A", "fig A again", 3), ("C", "fig C", 3)],
    ]
    for slide_plan in plan:
        slide = prs.slides.add_slide(blank)
        for key, name, inches in slide_plan:
            pic = slide.shapes.add_picture(
                str(figs[key]), Inches(1), Inches(1), Inches(inches), Inches(inches)
            )
            pic.name = name
    src = tmp_path / "talk.pptx"
    prs.save(src)

    rep = deck.apply(src, tmp_path / "talk.cited.pptx", manifest_path=tmp_path / "talk.cited.pptx")

    credit_1 = f"[1] {RA_DISPLAY}  License: {RA_LICENSE}  (2 figures)"
    credit_2 = (
        "[2] SOURCE UNCONFIRMED — resolve with `figcite pending` before this deck leaves your hands"
    )
    missing = "⚠ 2 image(s) on slide(s) 1 have no recorded source."
    assert rep["entries"] == [credit_1, credit_2, "[3] This work"]
    assert (rep["pictures"], rep["cited"], rep["unsourced"]) == (7, 3, 2)
    assert rep["removed_prior_figcite_shapes"] == 0

    alt_a = f"{RA_DISPLAY} License: {RA_LICENSE}"
    alt_b = "Okafor, C. (2019). Leaves. Ann. Bot. https://doi.org/10.5555/fig.b  [UNCONFIRMED]"
    unsourced = "Source not recorded (figcite found no provenance for this image)."
    assert _shapes(Presentation(tmp_path / "talk.cited.pptx")) == [
        [
            ("pic", "fig A", alt_a, "figcite [1]"),
            ("pic", "fig U", unsourced, "figcite: unsourced"),
            ("pic", "fig U2", unsourced, "figcite: unsourced"),
            ("text", "figcite-caption-1", "[1] Moreau & Tanaka 2022 · doi:10.5555/fig.a"),
        ],
        [
            ("pic", "fig B", alt_b, "figcite [2]"),
            # Decorative and unsourced: left as python-pptx named it (its file name).
            ("pic", "icon D", "d.png", ""),
            ("text", "figcite-caption-2", "[2] source unconfirmed"),
        ],
        [
            ("pic", "fig A again", alt_a, "figcite [1]"),
            ("pic", "fig C", "This work", "figcite [3]"),
            ("text", "figcite-caption-1", "[1] Moreau & Tanaka 2022 · doi:10.5555/fig.a"),
        ],
        [
            ("text", "figcite-credits-marker-0", "Image credits"),
            (
                "text",
                "figcite-credits-marker-body-0",
                "\n".join([credit_1, credit_2, "[3] This work", missing]),
            ),
        ],
    ]

    # The manifest beside it, every cell.
    assert rep["manifest"] == {
        "csv": str(tmp_path / "talk.cited.csv"),
        "json": str(tmp_path / "talk.cited.json"),
    }
    with open(tmp_path / "talk.cited.csv", newline="", encoding="utf-8") as fh:
        got = list(csv.reader(fh))
    sha = {k: _sha(p) for k, p in figs.items()}
    a_row = [
        "embedded-metadata",
        "True",
        "10.5555/fig.a",
        "Moreau & Tanaka 2022",
        RA["citation"],
        RA["license_url"],
        "reuse-ok-attribution-required",
        "False",
        "",
        "pdf-crop",
        sha["A"],
        "2026-01-02T03:04:05-05:00",
    ]
    nothing = ["no match"] + [""] * 11
    assert got == [
        "n slide shape matched_by confirmed doi short_cite citation license_url reuse "
        "retracted adapted_from source_kind sha256 captured_local".split(),
        ["1", "1", "fig A", *a_row],
        ["", "1", "fig U", *nothing],
        ["", "1", "fig U2", *nothing],
        [
            "2",
            "2",
            "fig B",
            "manifest-sha256",
            "False",
            "10.5555/fig.b",
            "Okafor 2019",
            RB["citation"],
            "",
            "unknown",
            "False",
            "",
            "clipboard",
            sha["B"],
            "",
        ],
        ["", "2", "icon D", *nothing],
        ["1", "3", "fig A again", *a_row],
        [
            "3",
            "3",
            "fig C",
            "manifest-sha256",
            "True",
            "",
            "This work",
            "This work",
            "",
            "unknown",
            "False",
            "",
            "generated",
            sha["C"],
            "",
        ],
    ]

    # Applying to its own output replaces the old captions and credits slide
    # rather than adding a second set: 3 captions and 1 credits slide removed.
    again = deck.apply(tmp_path / "talk.cited.pptx", tmp_path / "twice.pptx")
    assert again["removed_prior_figcite_shapes"] == 4
    assert again["entries"] == rep["entries"]
    assert len(Presentation(tmp_path / "twice.pptx").slides) == 4


# ----------------------------------------------------------------- PDF apply


def _pdf(path: Path, pages: list[list[tuple[Path, float]]]) -> Path:
    """A letter-size PDF with each image at (72, 72), `inches` wide and tall."""
    doc = pymupdf.open()
    for images in pages:
        page = doc.new_page(width=612, height=792)
        y = 72
        for img, inches in images:
            side = inches * 72
            page.insert_image(pymupdf.Rect(72, y, 72 + side, y + side), filename=str(img))
            y += side + 40
    doc.save(str(path))
    doc.close()
    return path


def _drawn(pdf: Path, page_no: int) -> str:
    """The text on one page, its line wrapping undone."""
    doc = pymupdf.open(str(pdf))
    try:
        return " ".join(doc[page_no - 1].get_text().split())
    finally:
        doc.close()


def test_pdf_apply_golden(home, tmp_path):
    figs = _figures(tmp_path)
    # A PDF export strips the PNG's embedded record, so the store is the only
    # layer left for A: file it under the tagged file's hashes.
    _filed(figs["A"], Record(**RA))
    src = _pdf(
        tmp_path / "talk.pdf",
        [[(figs["A"], 3), (figs["U"], 2)], [(figs["B"], 3), (figs["D"], 0.5)], [(figs["A"], 3)]],
    )

    rep = pdfdeck.apply(src, tmp_path / "talk.cited.pdf", manifest_path=tmp_path / "out.csv")

    assert rep["entries"] == [
        f"[1] {RA_DISPLAY}  License: {RA_LICENSE}  (2 figures)",
        "[2] SOURCE UNCONFIRMED — resolve with `figcite pending`",
    ]
    assert (rep["pictures"], rep["cited"], rep["unsourced"]) == (5, 2, 1)
    assert [(r["page"], r["matched_by"], r["n"]) for r in rep["rows"]] == [
        (1, "manifest-dhash(d=0)", 1),
        (1, "no match", None),
        (2, "manifest-dhash(d=0)", 2),
        (2, "no match", None),
        (3, "manifest-dhash(d=0)", 1),
    ]
    # Captions under each credited image; the credits page is the 4th.
    assert _drawn(tmp_path / "talk.cited.pdf", 1) == (
        "[1] Moreau & Tanaka 2022 · doi:10.5555/fig.a"
    )
    assert _drawn(tmp_path / "talk.cited.pdf", 2) == "[2] source unconfirmed"
    doc = pymupdf.open(str(tmp_path / "talk.cited.pdf"))
    assert doc.page_count == 4
    doc.close()

    with open(tmp_path / "out.csv", newline="", encoding="utf-8") as fh:
        got = list(csv.reader(fh))
    a_row = [
        "manifest-dhash(d=0)",
        "True",
        "10.5555/fig.a",
        "Moreau & Tanaka 2022",
        RA["citation"],
        RA["license_url"],
        "reuse-ok-attribution-required",
        "pdf-crop",
        "2026-01-02T03:04:05-05:00",
        "2026-01-02 03:04:05",
    ]
    nothing = ["no match"] + [""] * 9
    assert got == [
        "n page matched_by confirmed doi short_cite citation license_url reuse "
        "source_kind captured_local context".split(),
        ["1", "1", *a_row],
        ["", "1", *nothing],
        [
            "2",
            "2",
            "manifest-dhash(d=0)",
            "False",
            "10.5555/fig.b",
            "Okafor 2019",
            RB["citation"],
            "",
            "unknown",
            "clipboard",
            "",
            "",
        ],
        ["", "2", *nothing],
        ["1", "3", *a_row],
    ]
    rows = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert [(r["page"], r["n"], (r["record"] or {}).get("doi")) for r in rows] == [
        (1, 1, "10.5555/fig.a"),
        (1, None, None),
        (2, 2, "10.5555/fig.b"),
        (2, None, None),
        (3, 1, "10.5555/fig.a"),
    ]


# Was a strict xfail until the fix landed (PR #121): pdfdeck draws credits in base-14 Helvetica, so
# '—' and any non-Latin-1 letter print as '?'
def test_pdf_credits_page_draws_the_text_it_was_given(tmp_path):
    """`_fit_textbox` draws with fontname "helv", a base-14 font PyMuPDF
    encodes as Latin-1, so every other character is drawn as `?`: figcite's
    own em dash in "RETRACTED — " and "SOURCE UNCONFIRMED — resolve ...", an
    en dash in a page range, a Greek letter in a title, a Polish or Czech
    name. The credits page then reads "RETRACTED ? Wójcik ...". `entries`
    (and the CLI's echo of them) are right; only the page is wrong."""
    ascii_lines = [
        "[1] Moreau, L. (2022). Stomatal density. New Phytol. https://doi.org/10.5555/a",
        "[2] Müller, Anna (2020). Écologie des figures. Nature. https://doi.org/10.1/aaa",
    ]
    doc = pymupdf.open()
    doc.new_page(width=612, height=792)
    pdfdeck._credits_pages(doc, ascii_lines, "1 image(s) on page(s) 1 have no recorded source.")
    doc.save(str(tmp_path / "latin1.pdf"))
    doc.close()
    # Positive control: Latin-1 text, accents included, is drawn as given.
    assert _drawn(tmp_path / "latin1.pdf", 2) == " ".join(
        ["Image credits", *ascii_lines, "! 1 image(s) on page(s) 1 have no recorded source."]
    )

    wider = [
        "[1] RETRACTED — Wójcik, Łukasz (2021). β-catenin signalling. Dev. Cell 56: 1–12. "
        "https://doi.org/10.5555/b",
        "[2] SOURCE UNCONFIRMED — resolve with `figcite pending`",
    ]
    doc = pymupdf.open()
    doc.new_page(width=612, height=792)
    pdfdeck._credits_pages(doc, wider, "")
    doc.save(str(tmp_path / "wider.pdf"))
    doc.close()
    assert _drawn(tmp_path / "wider.pdf", 2) == " ".join(["Image credits", *wider])


# ----------------------------------------- a tagged JPEG placed in a document


def _tagged_jpeg(tmp_path: Path) -> tuple[Path, Record]:
    """`figcite tag fig.jpg --doi ...` as `_actions.finalize` files it."""
    from figcite import _actions

    rng = random.Random(7)
    im = Image.new("RGB", (96, 72))
    im.putdata(
        [(rng.randrange(256), rng.randrange(256), rng.randrange(256)) for _ in range(96 * 72)]
    )
    im.save(tmp_path / "fig.jpg", "JPEG", quality=95)
    dest = _actions.finalize(tmp_path / "fig.jpg", Record(**RA), None)
    return dest, store.get(_sha(dest))


@pytest.mark.xfail(
    strict=True,
    reason="deck.match_picture prefers a JPEG's thin EXIF record (unconfirmed) over its confirmed sha256 match",
)
def test_a_tagged_jpeg_in_a_deck_is_credited_as_confirmed(home, tmp_path):
    """`figcite tag` embeds a JPEG's citation in EXIF and files the full,
    confirmed record under the file's sha256. Placed in a deck unchanged,
    `match_picture` reads the EXIF first, which `read_embedded` returns as a
    citation-only record with `confirmed=False`, and stops there; so the deck
    credits a figure the user confirmed as "SOURCE UNCONFIRMED -- resolve with
    `figcite pending`", where it is not listed. A PNG takes the same path and
    is credited, because its chunk carries the whole record."""
    jpeg, filed = _tagged_jpeg(tmp_path)
    assert filed is not None and filed.confirmed and filed.doi == "10.5555/fig.a"
    png = embed(_noise_png(tmp_path / "p-src.png", 8), tmp_path / "p.png", Record(**RA))
    assert png.confirmed

    def deck_of(img: Path, name: str) -> Path:
        prs = Presentation()
        prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_picture(
            str(img), Inches(1), Inches(1), Inches(3)
        )
        prs.save(tmp_path / name)
        return tmp_path / name

    credit = f"[1] {RA_DISPLAY}  License: {RA_LICENSE}"
    # Positive control: the same record on a PNG.
    rep = deck.apply(deck_of(tmp_path / "p.png", "png.pptx"), tmp_path / "png.cited.pptx")
    assert rep["entries"] == [credit]

    rep = deck.apply(deck_of(jpeg, "jpg.pptx"), tmp_path / "jpg.cited.pptx")
    assert rep["entries"] == [credit], rep["entries"]


@pytest.mark.xfail(
    strict=True,
    reason="pdfdeck.match_image prefers a JPEG's thin EXIF record (unconfirmed) over its confirmed sha256 match",
)
def test_a_tagged_jpeg_in_a_pdf_is_credited_as_confirmed(home, tmp_path):
    """The PDF route has the same order: PyMuPDF keeps a JPEG's bytes, EXIF
    and all, and `match_image` returns the EXIF-only record before it looks
    the sha256 up in the manifest."""
    jpeg, filed = _tagged_jpeg(tmp_path)
    assert filed is not None and filed.confirmed
    src = _pdf(tmp_path / "jpg.pdf", [[(jpeg, 3)]])
    # Positive control: the image PyMuPDF hands back IS the filed file.
    doc = pymupdf.open(str(src))
    blob = doc.extract_image(doc[0].get_images(full=True)[0][0])["image"]
    doc.close()
    assert hashlib.sha256(blob).hexdigest() == filed.sha256

    rep = pdfdeck.audit(src)
    row = rep["rows"][0]
    assert (row["matched_by"], row["record"].confirmed, row["record"].doi) == (
        "manifest-sha256",
        True,
        "10.5555/fig.a",
    ), (row["matched_by"], row["record"])


# Was a strict xfail until the fix landed: cli.cmd_audit labels a .pptx record with no short cite
# and no DOI as the word 'None'
def test_deck_audit_of_an_exif_only_jpeg_does_not_print_none(home, tmp_path, capsys):
    """A JPEG carrying only figcite's EXIF citation (tagged on another machine,
    or after the store was lost) matches as `embedded-metadata` with a citation
    and no short cite or DOI. The PDF route of `figcite audit` falls back to the
    capture context and then "(context only)"; the .pptx route prints
    `rec.short_cite or rec.doi`, which is `None`."""
    rng = random.Random(9)
    im = Image.new("RGB", (96, 72))
    im.putdata(
        [(rng.randrange(256), rng.randrange(256), rng.randrange(256)) for _ in range(96 * 72)]
    )
    im.save(tmp_path / "src.jpg", "JPEG")
    embed(tmp_path / "src.jpg", tmp_path / "fig.jpg", Record(**RA))  # not put in the store
    prs = Presentation()
    pic = prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_picture(
        str(tmp_path / "fig.jpg"), Inches(1), Inches(1), Inches(3)
    )
    pic.name = "fig J"
    prs.save(tmp_path / "j.pptx")
    _pdf(tmp_path / "j.pdf", [[(tmp_path / "fig.jpg", 3)]])

    # Positive control: the PDF route prints a label for the same record.
    assert cli.main(["audit", str(tmp_path / "j.pdf")]) == 0
    assert capsys.readouterr().out == (
        f"{tmp_path / 'j.pdf'}: 1 image(s), 1 with provenance, 1 unconfirmed, "
        "0 substantive but unsourced\n"
        "  page   1  UNC (context only)  [embedded-metadata]\n"
    )

    assert cli.main(["audit", str(tmp_path / "j.pptx")]) == 0
    out = capsys.readouterr().out
    head, line = out.splitlines()
    assert head == (
        f"{tmp_path / 'j.pptx'}: 1 picture(s), 1 with provenance, 1 unconfirmed, "
        "0 substantive but unsourced"
    )
    assert line.startswith(f"  slide   1  {'fig J':28} UNC "), line
    assert line != f"  slide   1  {'fig J':28} UNC None [embedded-metadata]", line


# ---------------------------------------------------------------- CLI reports


def test_cli_tag_prints_the_filed_record(home, tmp_path, crossref_net, capsys):
    crossref_net["works"]["10.5555/fig.t"] = dict(
        NUMPY,
        DOI="10.5555/fig.t",
        license=[{"URL": "http://creativecommons.org/licenses/by/4.0/"}],
    )
    img = _noise_png(tmp_path / "fig.png", 11)

    assert cli.main(["tag", str(img), "--doi", "https://doi.org/10.5555/fig.t"]) == 0
    dest = store.LIBRARY / "10.5555-fig.t--20260304T050607.png"
    sha = _sha(dest)
    out, err = capsys.readouterr()
    assert out == (
        f"tagged -> {dest}\n"
        "  Harris, Charles R. et al. (2020). Array programming with NumPy. "
        "Nature 585: 357-362. https://doi.org/10.5555/fig.t\n"
        "  license: http://creativecommons.org/licenses/by/4.0/  "
        "(reuse-ok-attribution-required)\n"
        f"  sha256: {sha[:16]}...  (insert THIS file into your deck)\n"
    )
    assert err == ""
    assert crossref_net["asked"] == [("https://api.crossref.org/works/10.5555/fig.t", None)]
    filed = store.get(sha)
    assert (filed.doi, filed.short_cite, filed.confirmed, filed.source_kind) == (
        "10.5555/fig.t",
        "Harris et al. 2020",
        True,
        "download",
    )


def test_cli_resolve_prints_citation_licence_and_retraction(crossref_net, home, capsys):
    crossref_net["works"]["10.5555/gone"] = {
        "author": [{"family": "Ito", "given": "K."}],
        "issued": {"date-parts": [[2011]]},
        "title": ["Withdrawn result"],
        "container-title": ["Cell"],
        "update-to": [{"type": "retraction", "DOI": "10.5555/notice"}],
    }
    crossref_net["works"]["10.5555/fine"] = {
        "author": [{"family": "Ito", "given": "K."}],
        "issued": {"date-parts": [[2012]]},
        "title": ["Sound result"],
        "license": [{"URL": "https://creativecommons.org/licenses/by-nc/4.0/"}],
    }
    # Positive control: a sound work with a licence.
    assert cli.main(["resolve", "10.5555/fine"]) == 0
    assert capsys.readouterr() == (
        "Ito, K. (2012). Sound result.\n"
        "  short: Ito 2012\n"
        "  license: https://creativecommons.org/licenses/by-nc/4.0/  -> noncommercial-only\n",
        "",
    )
    assert cli.main(["resolve", "doi:10.5555/gone"]) == 0
    assert capsys.readouterr() == (
        "Ito, K. (2011). Withdrawn result. Cell.\n"
        "  short: Ito 2011\n"
        "  license: (none stated)  -> unknown-ask-publisher\n"
        "  ** FLAGGED AS RETRACTED IN CROSSREF **\n",
        "",
    )


def test_cli_search_prints_each_candidate(crossref_net, capsys):
    long_title = "Stomatal patterning " + "x" * 90
    crossref_net["search"].extend(
        [
            {
                "DOI": "10.5555/s1",
                "score": 41.2349,
                "title": [long_title],
                "container-title": ["Plant Cell"],
                "issued": {"date-parts": [[2018]]},
                "type": "journal-article",
            },
            {
                "DOI": "10.5555/s2",
                "score": 7,
                "title": ["Review of it"],
                "created": {"date-parts": [[2019, 5, 1]]},
                "type": "review",
            },
        ]
    )
    assert cli.main(["search", "stomatal patterning", "--rows", "2"]) == 0
    assert crossref_net["asked"] == [
        (
            "https://api.crossref.org/works",
            {"query.bibliographic": "stomatal patterning", "rows": 2},
        )
    ]
    assert capsys.readouterr() == (
        "[0] score   41.2  10.5555/s1\n"
        f"     {long_title[:90]}\n"
        "     Plant Cell 2018 [journal-article]\n"
        "[1] score    7.0  10.5555/s2\n"
        "     Review of it\n"
        "      2019 [review]\n"
        "\nnote: CrossRef title search ranks reviews/commentaries above the paper "
        "itself surprisingly often -- read the type field before picking.\n",
        "",
    )


def test_cli_pending_golden(home, tmp_path, capsys):
    store.put(
        Record(
            sha256="aa" * 32,
            source_kind="clipboard",
            source_detail={
                "clipboard_capture": {
                    "process": "firefox.exe",
                    "title": "Fig 2 | eLife",
                    "width": 640,
                    "height": 480,
                },
                "doi_evidence": "window title matched 2 works",
                "candidates": [
                    {
                        "doi": "10.7554/eLife.1",
                        "source": "crossref",
                        "title": "Root hairs",
                        "container": "eLife",
                        "year": 2021,
                    }
                ],
            },
            captured_local="2026-03-04T05:06:07-05:00",
            note="window title matched 2 works",
        )
    )
    store.put(
        Record(
            sha256="bb" * 32,
            source_kind="clipboard",
            source_detail={"clipboard_capture": {"process": "SnippingTool.exe"}},
            captured_local="2026-03-05T01:02:03-05:00",
            dismissed="blank region",
        )
    )
    # Not pending: confirmed, or not a clipboard capture.
    store.put(Record(sha256="cc" * 32, source_kind="clipboard", confirmed=True, citation="X"))
    store.put(Record(sha256="dd" * 32, source_kind="download", citation="Y"))

    staging = tmp_path / "clip-staging"
    staging.mkdir()
    for name, cap, inf in [
        (
            "clip-0001.png",
            {"process": "AcroRd32.exe", "title": "paper.pdf", "when": "2026-03-04 09:00"},
            {"doi": "10.1/abc", "doi_evidence": "pdf XMP", "grounded": True},
        ),
        (
            "clip-0002.png",
            {"process": "chrome.exe", "width": 800, "height": 600},
            {
                "doi_evidence": "title search",
                "candidates": [
                    {
                        "score": 41.2,
                        "doi": "10.2/x",
                        "title": "Venation",
                        "container": "New Phytol.",
                        "year": 2020,
                        "type": "journal-article",
                    }
                ],
            },
        ),
        ("clip-0003.png", {}, {"error": "CrossRef request failed: timed out"}),
    ]:
        png = _noise_png(staging / name, len(name))
        (staging / f"{name}.pending.json").write_text(
            json.dumps({"png": str(png), "capture": {**cap}, "inference": inf}), encoding="utf-8"
        )

    assert cli.main(["pending"]) == 0
    out, err = capsys.readouterr()
    assert out == (
        "1 filed capture(s) with context but no citation:\n"
        '[m0] captured from firefox.exe — window: "Fig 2 | eLife" — 2026-03-04 05:06:07\n'
        "      why: window title matched 2 works\n"
        "      cand 0: 10.7554/eLife.1  [crossref]\n"
        "               Root hairs (eLife 2021)\n"
        "      resolve: figcite confirm m0 --pick N\n"
        "\n"
        "[0] clip-0001.png  ?x?\n"
        "     window: AcroRd32.exe - paper.pdf - 2026-03-04 09:00\n"
        "     DOI: 10.1/abc   (from pdf XMP)\n"
        "     confirm: figcite confirm 0\n"
        "[1] clip-0002.png  800x600\n"
        "     window: chrome.exe\n"
        "     cand 0: score  41.2  10.2/x\n"
        "               Venation (New Phytol. 2020) [journal-article]\n"
        "     confirm: figcite confirm 1 --pick <n>   (or --doi 10.x/y)\n"
        "[2] clip-0003.png  ?x?\n"
        "     LOOKUP FAILED: CrossRef request failed: timed out\n"
        "\n"
        "1 dismissed as not attributable (`figcite dismiss --undo dN` restores one):\n"
        "[d0] captured from SnippingTool.exe — 2026-03-05 01:02:03\n"
        "      reason: blank region\n"
    )
    assert err == ""


def test_cli_pending_with_nothing_pending(home, capsys):
    assert cli.main(["pending"]) == 0
    assert capsys.readouterr() == (
        "nothing pending (run `figcite watch`, then snip something)\n",
        "",
    )


def test_cli_bib_golden(home, capsys):
    numpy, _same, guessed, _none, own, no_doi, retracted = _bib_records()
    for i, rec in enumerate([numpy, guessed, own, no_doi, retracted]):
        rec.sha256 = f"{i:064x}"
        store.put(rec)

    assert cli.main(["bib"]) == 0
    out, err = capsys.readouterr()
    assert out == BIB_HEADER + "\n" + NUMPY_ENTRY + "\n\n" + RETRACTED_ENTRY + "\n\n"
    assert err == (
        "  2 entr(ies) written\n"
        "  1 skipped as UNCONFIRMED -- a machine guessed which paper those figures "
        "came from. ghostcite cannot catch that error (the byline would match the "
        "DOI perfectly), so resolve them with `figcite pending` or pass "
        "--include-unconfirmed.\n"
        "  1 skipped with no DOI (context only)\n"
        "  1 skipped as your own work\n"
    )
