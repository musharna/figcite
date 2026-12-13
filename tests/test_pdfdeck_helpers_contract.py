"""`figcite.pdfdeck`'s smaller functions, each result compared whole.

The whole-module mutation sweep for issue #19 left survivors in seven of
pdfdeck's functions after the earlier contract files. Each was a value no test
read: an image after a soft mask or after one PyMuPDF could not extract, the
rects of an image whose placement could not be read, the exact label for bytes
that cannot be hashed, the perceptual cut-off a caller relies on by default,
the default size below which an image is decorative, the second decimal of a
size, the 60-character cut of a caption, the credit line for a capture with no
context, the font resource the default name writes, and the font-size steps
`_fit_textbox` takes.

Each test compares the function's whole result (the list of yielded dicts, the
(record, label) pair, the audit row, the string, the list of sizes tried)
against a literal. PyMuPDF and the record store are real unless a test says
why a stand-in is needed: a stand-in is used only to produce a state PyMuPDF
will not write (an image it cannot extract, a promoted soft mask) or to see
the font sizes `_fit_textbox` tries. Nothing touches the network.
"""

from __future__ import annotations

import io
import random
from dataclasses import asdict

import fitz
import pytest
from PIL import Image, ImageDraw

from figcite import pdfdeck, store
from figcite.provenance import Record, dhash_bytes, hamming

# ------------------------------------------------------------ iter_pdf_images

FIGURE = (5, 6, 120, 90, 8, "DeviceRGB", "", "Im0", "FlateDecode", 0)
MASK = (6, 0, 120, 90, 8, "DeviceGray", "", "Im1", "FlateDecode", 0)


def _blob(xref: int) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + bytes([xref]) * 8


class _Page:
    """A page whose image table and placements are stated, not produced."""

    def __init__(self, infos, rects=None, unreadable_rects=()):
        self.infos = infos
        self.rects = rects or {}
        self.unreadable_rects = set(unreadable_rects)

    def get_images(self, full=True):
        return list(self.infos)

    def get_image_rects(self, xref):
        if xref in self.unreadable_rects:
            raise RuntimeError(f"cannot resolve the placement of xref {xref}")
        return self.rects.get(xref, [])


class _Doc:
    def __init__(self, pages, unextractable=()):
        self.pages = pages
        self.page_count = len(pages)
        self.unextractable = set(unextractable)

    def __getitem__(self, i):
        return self.pages[i]

    def extract_image(self, xref):
        if xref in self.unextractable:
            raise RuntimeError(f"xref {xref} is not an image PyMuPDF can decode")
        return {"image": _blob(xref)}


def _yielded(doc):
    return [{**im, "rects": [tuple(r) for r in im["rects"]]} for im in pdfdeck.iter_pdf_images(doc)]


def test_an_image_after_a_skipped_one_is_still_yielded():
    """`continue` survived `break` twice (mutants 16 and 22): every page the
    tests built listed its figures before any mask, repeat or image PyMuPDF
    could not extract, so stopping at the first skip lost nothing.

    Ghostscript writes a promoted soft mask wherever it likes in the table;
    here it comes first, then a repeat of the figure, then an image that
    cannot be extracted, then two more figures. Skipping must skip one entry,
    not the rest of the page, and the next page is read either way.
    """
    page1 = _Page(
        [
            MASK,
            FIGURE,
            FIGURE,
            (9, 0, 40, 30, 8, "DeviceRGB", "", "Im2", "JBIG2Decode", 0),
            (11, 0, 64, 48, 8, "DeviceRGB", "", "Im3", "DCTDecode", 0),
        ],
        rects={5: [(72, 72, 288, 216)], 11: [(72, 300, 200, 400), (300, 300, 428, 400)]},
    )
    page2 = _Page(
        [(21, 0, 50, 50, 8, "DeviceRGB", "", "Im0", "DCTDecode", 0)],
        rects={21: [(10, 20, 30, 40)]},
    )

    got = _yielded(_Doc([page1, page2], unextractable={9}))

    assert got == [
        {"page": 1, "xref": 5, "blob": _blob(5), "rects": [(72.0, 72.0, 288.0, 216.0)]},
        {
            "page": 1,
            "xref": 11,
            "blob": _blob(11),
            "rects": [(72.0, 300.0, 200.0, 400.0), (300.0, 300.0, 428.0, 400.0)],
        },
        {"page": 2, "xref": 21, "blob": _blob(21), "rects": [(10.0, 20.0, 30.0, 40.0)]},
    ]


def test_an_image_whose_placement_cannot_be_read_has_no_rects():
    """`rects = []` survived `rects = None` (mutant 25): nothing made
    `get_image_rects` raise, so the fallback never ran. Under None the list
    comprehension over it raises TypeError, and one unreadable placement
    takes the whole audit down instead of reporting an image placed nowhere.

    Positive control in the same document: the next image's placement reads.
    """
    page = _Page(
        [FIGURE, (8, 0, 64, 48, 8, "DeviceRGB", "", "Im1", "DCTDecode", 0)],
        rects={8: [(0, 0, 144, 72)]},
        unreadable_rects={5},
    )

    assert _yielded(_Doc([page])) == [
        {"page": 1, "xref": 5, "blob": _blob(5), "rects": []},
        {"page": 1, "xref": 8, "blob": _blob(8), "rects": [(0.0, 0.0, 144.0, 72.0)]},
    ]


def _transparent_png(seed: int) -> bytes:
    rng = random.Random(seed)
    im = Image.new("RGBA", (120, 90), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for _ in range(12):
        x, y = rng.randrange(100), rng.randrange(70)
        col = (rng.randrange(256), rng.randrange(256), rng.randrange(256), 255)
        d.rectangle([x, y, x + 20, y + 20], fill=col)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def test_a_real_pdf_yields_each_figure_once_with_its_mask_left_out():
    """The same contract on a file PyMuPDF wrote: a transparent figure (a
    colour image plus its soft mask) placed twice on page 1, and an opaque one
    on page 2. Each figure is yielded once, with every place it was drawn, and
    the mask is not a figure."""
    with fitz.open() as made:
        png = _transparent_png(3)
        p1 = made.new_page(width=612, height=792)
        p1.insert_image(fitz.Rect(72, 72, 312, 252), stream=png)
        p1.insert_image(fitz.Rect(72, 400, 192, 490), stream=png)
        opaque = io.BytesIO()
        Image.new("RGB", (40, 30), (200, 10, 10)).save(opaque, "PNG")
        made.new_page(width=612, height=792).insert_image(
            fitz.Rect(100, 100, 260, 220), stream=opaque.getvalue()
        )
        pdf = made.tobytes()
    doc = fitz.open(stream=pdf, filetype="pdf")
    try:
        # Premise: page 1 lists the one figure twice (a resource name per
        # placement) with its soft mask, so both skips are exercised for real.
        [(fig1, mask1, *_), (again, _, *_)] = doc[0].get_images(full=True)
        [(fig2, *_)] = doc[1].get_images(full=True)
        assert mask1 and again == fig1, doc[0].get_images(full=True)

        got = [
            (
                im["page"],
                im["xref"],
                im["blob"] == doc.extract_image(im["xref"])["image"],
                im["rects"],
            )
            for im in pdfdeck.iter_pdf_images(doc)
        ]
    finally:
        doc.close()

    assert got == [
        (1, fig1, True, [fitz.Rect(72, 72, 312, 252), fitz.Rect(72, 400, 192, 490)]),
        (2, fig2, True, [fitz.Rect(100, 100, 260, 220)]),
    ]


# ---------------------------------------------------------------- match_image

PDF_NOTE = "PDF export re-encodes images so sha256 cannot match]"


def _figure_png(seed: int) -> bytes:
    """A structured opaque figure: its dhash carries signal (not all 0s or 1s)."""
    rng = random.Random(seed)
    im = Image.new("RGB", (260, 180), (250, 250, 248))
    d = ImageDraw.Draw(im)
    for _ in range(28):
        x0, y0 = rng.randrange(200), rng.randrange(120)
        col = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        d.rectangle([x0, y0, x0 + rng.randrange(20, 60), y0 + rng.randrange(15, 60)], fill=col)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _at_distance(dh: str, k: int) -> str:
    """`dh` with its k lowest bits flipped: exactly hamming distance k from it."""
    return f"{int(dh, 16) ^ ((1 << k) - 1):016x}"


def _filed_at(dh: str, k: int, name: str) -> Record:
    rec = Record(
        sha256=f"{k:064x}",
        dhash=_at_distance(dh, k),
        doi=f"10.5555/pdfdeck.{name}",
        citation=f"{name.title()}, A. (2024). A figure {k} bits away. J. Tests 1: {k}.",
        short_cite=f"{name.title()} 2024",
        source_kind="pdf-crop",
        confirmed=True,
        note="filed by hand",
    )
    store.put(rec)
    return rec


def test_the_default_perceptual_cut_off_is_six_bits():
    """`fuzzy_distance: int = 6` survived `7` (mutant 1): the tests matched
    re-encoded figures at distance 0 and unrelated ones far past the cut, so
    the boundary itself was never on either side.

    A record six bits from the image is its source; one seven bits away is a
    different figure (the same cut `store.find_similar` and the dhash matcher
    apply). With both filed, the default takes the six-bit one; with only the
    seven-bit one filed, the default finds nothing.
    """
    blob = _figure_png(41)
    dh = dhash_bytes(blob)
    far = _filed_at(dh, 7, "seven")

    assert hamming(dh, far.dhash) == 7
    assert pdfdeck.match_image(blob, {}) == (None, "no match")

    near = _filed_at(dh, 6, "six")
    rec, how = pdfdeck.match_image(blob, {})

    assert how == "manifest-dhash(d=6)"
    assert asdict(rec) == {
        **asdict(near),
        "note": f"filed by hand [matched perceptually, hamming=6; {PDF_NOTE}",
    }


def test_a_caller_s_cut_off_is_the_one_applied():
    """`store.find_similar(dh, max_distance=fuzzy_distance)` survived losing
    its argument (mutant 22), because every caller used the default, which is
    also `find_similar`'s own. A caller that asks for 3 bits must not be
    handed a figure 5 bits away; one that asks for 5 must."""
    blob = _figure_png(43)
    filed = _filed_at(dhash_bytes(blob), 5, "five")

    assert pdfdeck.match_image(blob, {}, fuzzy_distance=3) == (None, "no match")
    rec, how = pdfdeck.match_image(blob, {}, fuzzy_distance=5)

    assert how == "manifest-dhash(d=5)"
    assert asdict(rec) == {
        **asdict(filed),
        "note": f"filed by hand [matched perceptually, hamming=5; {PDF_NOTE}",
    }


def test_bytes_that_are_not_an_image_are_reported_as_unhashable():
    """The label survived case and padding mutants (16, 17): no test handed
    `match_image` bytes Pillow cannot open. A PDF can hold an image in a
    format PyMuPDF extracts and Pillow does not read (JBIG2, JPX on some
    builds), and the audit row must say why it was not matched rather than
    look like a figure nobody filed. Positive control: a real figure with
    nothing on file gets the plain "no match"."""
    assert pdfdeck.match_image(b"%JBIG2 not something Pillow reads", {}) == (
        None,
        "no match (image could not be hashed)",
    )
    assert pdfdeck.match_image(_figure_png(47), {}) == (None, "no match")


# ---------------------------------------------------------------------- audit


def test_audit_s_default_threshold_and_sizes_to_the_hundredth(tmp_path):
    """`min_inches: float = 1.0` survived `2.0` (mutant 1), and both
    `round(..., 2)` survived `3` (mutants 50, 55): the audit tests passed
    `min_inches` themselves or placed images at whole and half inches, where
    a third decimal is zero and nothing falls between one and two inches.

    An unsourced figure 1.5123 in x 1.4567 in is substantive by default (it
    is over an inch on both sides) and is reported as 1.51 x 1.46, the size
    the audit table shows. The same file audited with a 2-inch threshold
    calls it decorative, so the default is what decided it.
    """
    w_pt, h_pt = 1.5123 * 72, 1.4567 * 72
    with fitz.open() as made:
        made.new_page(width=612, height=792).insert_image(
            fitz.Rect(72, 72, 72 + w_pt, 72 + h_pt), stream=_figure_png(53), keep_proportion=False
        )
        made.save(str(tmp_path / "export.pdf"))
        xref = made[0].get_images(full=True)[0][0]

    def report(decorative):
        return {
            "file": str(tmp_path / "export.pdf"),
            "pictures": 1,
            "tagged": 0,
            "unconfirmed": 0,
            "untagged_substantive": 0 if decorative else 1,
            "rows": [
                {
                    "page": 1,
                    "xref": xref,
                    "size_in": [1.51, 1.46],
                    "decorative": decorative,
                    "matched_by": "no match",
                    "record": None,
                }
            ],
        }

    assert pdfdeck.audit(tmp_path / "export.pdf") == report(decorative=False)
    assert pdfdeck.audit(tmp_path / "export.pdf", min_inches=2.0) == report(decorative=True)


# ---------------------------------------------------------------- _caption_text

# 75 characters; the 60th is the "s" of "sorghum", the 61st the "o" after it.
LONG_CITATION = "Okonkwo, C. (2023). Leaf angle and canopy light in dryland sorghum. 4: 1-9."


def test_a_caption_with_no_short_cite_takes_the_citation_s_first_60_characters():
    """`rec.citation[:60]` survived `[:61]` (mutant 4): the captions under
    test all had a short cite, or a citation shorter than 60 characters.

    The cut falls inside a word, as a 60-character cut does: the caption
    ends "dryland s", and a cut one later ends "dryland so". Positive controls: a short cite is
    used whole, a record without a DOI has no DOI part, and an unconfirmed one
    is withheld unless asked for.
    """
    assert LONG_CITATION[59:61] == "so"
    rec = Record(citation=LONG_CITATION, doi="10.5555/sorghum.4", confirmed=True)

    assert (
        pdfdeck._caption_text(3, rec, False)
        == "[3] Okonkwo, C. (2023). Leaf angle and canopy light in dryland s · doi:10.5555/sorghum.4"
    )
    assert (
        pdfdeck._caption_text(3, Record(citation=LONG_CITATION, confirmed=True), False)
        == "[3] Okonkwo, C. (2023). Leaf angle and canopy light in dryland s"
    )
    assert (
        pdfdeck._caption_text(
            3, Record(citation=LONG_CITATION, short_cite="Okonkwo 2023", confirmed=True), False
        )
        == "[3] Okonkwo 2023"
    )
    unconfirmed = Record(citation=LONG_CITATION, doi="10.5555/sorghum.4")
    assert pdfdeck._caption_text(3, unconfirmed, False) == "[3] source unconfirmed"
    assert (
        pdfdeck._caption_text(3, unconfirmed, True)
        == "[3] Okonkwo, C. (2023). Leaf angle and canopy light in dryland s · doi:10.5555/sorghum.4"
    )


# ---------------------------------------------------------------- _credit_line


def test_an_unconfirmed_credit_names_its_context_only_when_it_has_one():
    """`(f" — {ctx}" if ctx else "")` survived `or True` and `else "XXXX"`
    (mutants 9, 10): every unconfirmed record under test had been captured
    from somewhere, so the branch for a capture with no context never ran.

    With no context the line is the withheld credit alone, with no dangling
    dash. Positive controls: a capture with context names it between the two
    dashes, and a confirmed record prints its citation and licence.
    """
    bare = Record(doi="10.5555/guess.1", citation="Guess, G. (2020). A candidate.")
    assert bare.context_line() == ""
    assert pdfdeck._credit_line(4, bare, False) == (
        "[4] SOURCE UNCONFIRMED — resolve with `figcite pending`"
    )

    seen = Record(
        doi="10.5555/guess.1",
        citation="Guess, G. (2020). A candidate.",
        source_detail={"app": "SumatraPDF", "pdf": "Guess 2020.pdf"},
        captured_local="2026-12-13T09:41:07",
    )
    assert pdfdeck._credit_line(4, seen, False) == (
        "[4] SOURCE UNCONFIRMED — captured from SumatraPDF — pdf: Guess 2020.pdf"
        " — 2026-12-13 09:41:07 — resolve with `figcite pending`"
    )

    licensed = Record(
        citation="Guess, G. (2020). A candidate.",
        license_url="https://creativecommons.org/licenses/by/4.0/",
        reuse="reuse-ok-attribution-required",
        confirmed=True,
    )
    assert pdfdeck._credit_line(4, licensed, False) == (
        "[4] Guess, G. (2020). A candidate."
        "  License: https://creativecommons.org/licenses/by/4.0/ (reuse-ok-attribution-required)"
    )


# ---------------------------------------------------------------- _fit_textbox


def test_the_default_font_is_written_as_helv():
    """`fontname: str = "helv"` survived `"HELV"` (mutant 2): every caller
    names the font, and PyMuPDF draws Helvetica for either spelling. But it
    writes the name it is given as the page's font resource, so the default
    is observable in the file: one `helv` resource, shared with every other
    text on the page that names Helvetica, not a second `HELV` one.
    """
    doc = fitz.open()
    try:
        page = doc.new_page(width=612, height=792)
        rect = fitz.Rect(72, 72, 300, 120)
        pdfdeck._fit_textbox(page, rect, "Image credits", 9)
        pdfdeck._fit_textbox(page, fitz.Rect(72, 200, 300, 248), "named", 9, "helv")
        fonts = [f[1:] for f in page.get_fonts()]
        text = page.get_text("text")
    finally:
        doc.close()

    assert fonts == [("n/a", "Type1", "Helvetica", "helv", "WinAnsiEncoding")]
    assert text == "Image credits\nnamed\n"


class _Box:
    """A page whose text fits only at the stated sizes; it records each size tried.

    It refuses a twentieth attempt, so a loop that never reaches its floor
    fails here instead of running until the harness kills it.
    """

    def __init__(self, fits_at=()):
        self.fits_at = set(fits_at)
        self.tried: list[float] = []

    def insert_textbox(self, rect, text, fontsize, fontname, color):
        self.tried.append(fontsize)
        assert len(self.tried) < 20, f"no floor reached: tried {self.tried}"
        return 3.0 if fontsize in self.fits_at else -1.0


def test_the_font_steps_down_half_a_point_at_a_time_to_the_floor():
    """`fs -= 0.5` was only ever seen to time out as `fs += 0.5` (mutant 21),
    which grows the font for ever when the text does not fit. Here the sizes
    tried are read: 7, 6.5, 6, 5.5 and the 5-point floor, then the refusal,
    whose message is compared whole. Positive control: text that fits at 6
    stops there and reports the room it used."""
    rect = fitz.Rect(40, 40, 300, 70)

    never = _Box()
    with pytest.raises(ValueError) as e:
        pdfdeck._fit_textbox(never, rect, "W" * 80, 7)
    assert str(e.value) == f"text does not fit in 30pt even at 5.0pt: {'W' * 60!r}"
    assert never.tried == [7, 6.5, 6.0, 5.5, 5.0]

    at_six = _Box(fits_at={6.0})
    assert pdfdeck._fit_textbox(at_six, rect, "fits", 7) == 27.0
    assert at_six.tried == [7, 6.5, 6.0]


# -------------------------------------------------------------- _credits_pages


class _IndexChecked:
    """A real PyMuPDF document that refuses an index outside its pages.

    PyMuPDF's own `doc[-1]` on a document with no pages does not raise: it
    adds the page count (0) to the index until it is not negative, which is
    never. So `if doc.page_count` turned into `or True` (mutant 3) hung the
    test of an empty document until the harness gave up, and was reported as
    a timeout rather than a kill. This makes the same read fail at once.
    """

    def __init__(self, doc):
        self.doc = doc

    @property
    def page_count(self):
        return self.doc.page_count

    def __getitem__(self, i):
        assert 0 <= i < self.doc.page_count, f"page {i} of a {self.doc.page_count}-page document"
        return self.doc[i]

    def new_page(self, **kwargs):
        return self.doc.new_page(**kwargs)


@pytest.mark.parametrize(
    "existing, size",
    [(None, (0.0, 0.0, 612.0, 792.0)), ((595, 842), (0.0, 0.0, 595.0, 842.0))],
    ids=["no pages: US Letter", "after an A4 page: A4"],
)
def test_the_credits_page_size_with_and_without_a_page_to_copy(existing, size):
    """An empty document gets a US Letter credits page without reading a page
    it does not have; one with pages copies its last page's size."""
    doc = fitz.open()
    try:
        if existing:
            doc.new_page(width=existing[0], height=existing[1])
        before = doc.page_count

        made = pdfdeck._credits_pages(_IndexChecked(doc), ["[1] This work"], "")

        credits = doc[before]
        got = (made, doc.page_count - before, tuple(credits.rect), credits.get_text())
    finally:
        doc.close()

    assert got == (1, 1, size, "Image credits\n[1] This work\n")
