"""Numerics audit: units, rounding, sentinels and integer ranges, value by value.

Each test asserts exact numbers and carries its own positive control: the
ordinary input, computed the same way, comes out right in the same test, so a
failure names the edge case and not a broken fixture.

Strict xfails are bugs found by this audit and left unfixed on purpose (other
open PRs own every source module). Each one fails today for the reason in its
`reason=`; the day it passes, strict mode turns it red so the marker comes off.

    deck.audit / deck.apply   a picture inside a scaled group is measured and
                              captioned in the group's CHILD units, not slide EMU
    deck._add_caption         a picture overhanging the slide's foot gets a
                              caption below the slide; a rotated picture gets a
                              caption across itself
    pdfdeck._caption          on a /Rotate page the caption is placed in the
                              unrotated frame: sideways, beside the image
    match.by_dhash            the 999 "cannot compare" sentinel becomes a margin
    crossref.throttled_get    `Retry-After: nan` survives the [1, 15] s clamp
    bibtex.cite_key           the 27th collision suffix is chr(ord('a') + 26) = '{'
    zotero._year              only 19xx/20xx is a year, so an 1899 paper has none
    service.confirm           JSON `"pick": true` is candidate 1 (bool is an int)

Nothing here reaches the network: CrossRef's `requests` and clock are stand-ins,
and `record_for` is replaced wherever a DOI would be looked up.
"""

from __future__ import annotations

import io
import json
import math
import random
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pymupdf as fitz
import pytest
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Emu, Inches

from figcite import bibtex, browser, crossref, deck, match, pdfdeck, pdfgrab, service, store, web
from figcite import zotero
from figcite.provenance import Record, dhash_bytes, embed, hamming

EMU_PER_IN = 914400
GAP = Emu(int(0.04 * EMU_PER_IN))  # deck._add_caption's gap under a picture
CAP_H = Emu(int(0.26 * EMU_PER_IN))  # and its caption height


@pytest.fixture(autouse=True)
def _own_store(tmp_path, monkeypatch):
    """A private manifest and library, so records filed here touch nothing else."""
    monkeypatch.setattr(store, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(store, "MANIFEST", tmp_path / "data" / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", tmp_path / "data" / "staging")
    monkeypatch.setattr(store, "LIBRARY", tmp_path / "data" / "library")


def _figure(path: Path, seed: int, size=(420, 300)) -> Path:
    """Structured enough that its dhash is neither all zeros nor all ones."""
    rng = random.Random(seed)
    im = Image.new("RGB", size, (250, 250, 248))
    d = ImageDraw.Draw(im)
    for _ in range(30):
        x, y = rng.randrange(size[0] - 60), rng.randrange(size[1] - 60)
        box = [x, y, x + rng.randrange(15, 60), y + rng.randrange(15, 55)]
        d.rectangle(box, fill=(rng.randrange(256), rng.randrange(256), rng.randrange(256)))
    im.save(path)
    return path


def _tagged(tmp_path: Path, seed: int = 1, doi: str = "10.1234/audit.a") -> Path:
    """A figure whose provenance is in the manifest, so apply() captions it."""
    rec = Record(
        doi=doi,
        citation=f"Citation for {doi}",
        short_cite="Smith 2020",
        confirmed=True,
        source_kind="pdf-crop",
    )
    out = tmp_path / f"tagged-{seed}.png"
    store.put(embed(_figure(tmp_path / f"raw-{seed}.png", seed), out, rec))
    return out


# ------------------------------------------------------- provenance: dhash bits


def _grid(rows: list[list[int]]) -> bytes:
    """A 9x8 greyscale PNG. dhash resizes to 9x8, which for this size is a copy,
    so every bit of the hash is set by hand here."""
    im = Image.new("L", (9, 8))
    im.putdata([v for row in rows for v in row])
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


RISING = [10 * c for c in range(9)]  # left < right everywhere: every bit 0
FALLING = RISING[::-1]  # left > right everywhere: every bit 1


def test_dhash_is_sixteen_hex_digits_and_keeps_its_leading_zeros():
    """`f"{int(bits, 2):0{size * size // 4}x}"`: the width is what keeps a hash
    whose first bits are 0 comparable with one whose first bits are 1 --
    `hamming` refuses hashes of unequal length."""
    assert dhash_bytes(_grid([RISING] * 8)) == "0" * 16
    assert dhash_bytes(_grid([FALLING] * 8)) == "f" * 16
    last_bit = [RISING] * 7 + [RISING[:7] + [RISING[8], RISING[7]]]
    assert dhash_bytes(_grid(last_bit)) == "0000000000000001"
    first_bit = [[RISING[1], RISING[0]] + RISING[2:]] + [RISING] * 7
    assert dhash_bytes(_grid(first_bit)) == "8000000000000000"

    assert hamming("0" * 16, "f" * 16) == 64
    assert hamming("0000000000000001", "8000000000000000") == 2
    assert hamming("ABCDEF0123456789", "abcdef0123456789") == 0
    # The sentinel for "cannot compare" is outside the 0..64 range on purpose.
    assert hamming("0000000000000001", "00000000000000001") == 999


# ----------------------------------------------------------- match: the margin


def _row(dh: str, doi: str) -> SimpleNamespace:
    return SimpleNamespace(doi=doi, pmcid="PMC1", label="Figure 1", dhash=dh)


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="match.by_dhash: a runner-up row whose dhash cannot be compared scores "
    "hamming's 999 sentinel, and the Match reports margin 999.0 (above the 64-bit maximum)",
)
def test_the_dhash_margin_never_exceeds_the_width_of_the_hash(tmp_path):
    query = _figure(tmp_path / "q.png", 3).read_bytes()
    dh = dhash_bytes(query)

    # Positive control: a lone corpus figure reports 64, "as far as a dhash can be".
    lone = match.by_dhash(query, [_row(dh, "10.1/hit")])
    assert isinstance(lone, match.Match)
    assert (lone.doi, lone.score, lone.margin) == ("10.1/hit", 0.0, 64.0)

    # A second row with a 17-digit hash (hand-edited, or from another hash
    # size) is not comparable; hamming says so with 999, and that 999 is
    # then subtracted as if it were a distance.
    v = match.by_dhash(query, [_row(dh, "10.1/hit"), _row("0" + dh, "10.1/other")])
    assert isinstance(v, match.Match)
    assert v.doi == "10.1/hit"
    assert v.margin == 64.0, f"margin {v.margin} is not a hamming distance"


# --------------------------------------------- browser: seconds <-> microseconds


def _places(path: Path, visits: list[tuple[str, int]]) -> Path:
    """A Firefox history holding one place per (url, visit time in microseconds)."""
    con = sqlite3.connect(path)
    con.executescript(
        "create table moz_places (id integer primary key, url text, title text,"
        " last_visit_date integer);"
        "create table moz_historyvisits (id integer primary key, place_id integer,"
        " visit_date integer);"
    )
    for i, (url, us) in enumerate(visits, start=1):
        con.execute("insert into moz_places values (?, ?, ?, ?)", (i, url, url, us))
        con.execute("insert into moz_historyvisits values (?, ?, ?)", (i, i, us))
    con.commit()
    con.close()
    return path


def test_nearest_visit_window_is_inclusive_and_in_microseconds(tmp_path):
    """Firefox stores PRTime (microseconds since the epoch). The window is
    +/-180 s around the capture, ends included, and a capture time with a
    fractional second must survive the conversion: 1765800000.5 s is exactly
    1765800000500000 us, inside float's 2**53."""
    t = 1765800000.5
    us = int(t * 1_000_000)
    assert us == 1765800000500000
    db = _places(
        tmp_path / "places.sqlite",
        [
            ("https://edge.example/at-minus-180s", us - 180_000_000),
            ("https://late.example/at-plus-181s", us + 181_000_000),
            ("https://near.example/at-minus-100s", us - 100_000_000),
        ],
    )
    hit = browser.lookup_by_time(db, t)
    assert hit is not None
    assert hit["url"] == "https://near.example/at-minus-100s"

    # Without the nearer visit, the one exactly on the window's edge is found
    # and the one a second past the other edge is still not.
    db2 = _places(
        tmp_path / "places2.sqlite",
        [
            ("https://edge.example/at-minus-180s", us - 180_000_000),
            ("https://late.example/at-plus-181s", us + 181_000_000),
        ],
    )
    edge = browser.lookup_by_time(db2, t)
    assert edge is not None
    assert edge["url"] == "https://edge.example/at-minus-180s"
    assert browser.lookup_by_time(db2, t, window_s=179) is None


# ---------------------------------------------------- pdfgrab: points and pixels


def _rotated_page_pdf(path: Path) -> Path:
    """A 600x800 pt page shown rotated 90 degrees (so 800x600 on screen), with
    the UNROTATED top-left quarter painted red. On screen that is the
    top-RIGHT quarter."""
    doc = fitz.open()
    pg = doc.new_page(width=600, height=800)
    pg.draw_rect(fitz.Rect(0, 0, 300, 400), color=(1, 0, 0), fill=(1, 0, 0))
    pg.set_rotation(90)
    doc.save(str(path))
    doc.close()
    return path


def test_a_fractional_crop_is_taken_from_the_page_as_displayed(tmp_path):
    """`--frac` is "the top-right quarter as I see it". On a rotated page the
    visible box is 800x600 pt, and at 72 dpi one point is one pixel."""
    pdf = _rotated_page_pdf(tmp_path / "rot.pdf")
    out = tmp_path / "crop.png"

    red = pdfgrab.crop(pdf, 1, out, rect=(0.5, 0.0, 1.0, 0.5), frac=True, dpi=72)
    assert red["rect_points"] == [400.0, 0.0, 800.0, 300.0]
    assert red["pixels"] == [400, 300]
    im = Image.open(out).convert("RGB")
    assert im.getpixel((200, 150)) == (255, 0, 0)

    # Positive control: the visible top-LEFT quarter is the blank one.
    pdfgrab.crop(pdf, 1, out, rect=(0.0, 0.0, 0.5, 0.5), frac=True, dpi=72)
    assert Image.open(out).convert("RGB").getpixel((200, 150)) == (255, 255, 255)

    # dpi scales pixels linearly: 144 dpi is two pixels per point.
    big = pdfgrab.crop(pdf, 1, out, rect=(0.5, 0.0, 1.0, 0.5), frac=True, dpi=144)
    assert big["pixels"] == [800, 600]


def test_pdf_picture_size_is_points_over_72(tmp_path):
    """400 x 300 pt is 5.5555... x 4.1666... in, reported to two places."""
    doc = fitz.open()
    pg = doc.new_page(width=612, height=792)
    pg.insert_image(
        fitz.Rect(100, 100, 500, 400),
        filename=str(_figure(tmp_path / "f.png", 2)),
        keep_proportion=False,
    )
    small = fitz.Rect(20, 700, 20 + 71, 700 + 71)  # 71 pt: just under an inch
    pg.insert_image(small, filename=str(_figure(tmp_path / "g.png", 4)), keep_proportion=False)
    doc.save(str(tmp_path / "sized.pdf"))
    doc.close()

    rows = sorted(pdfdeck.audit(tmp_path / "sized.pdf")["rows"], key=lambda r: -r["size_in"][0])
    assert [r["size_in"] for r in rows] == [[5.56, 4.17], [0.99, 0.99]]
    assert [r["decorative"] for r in rows] == [False, True]


# ----------------------------------------------------- deck: EMU and groups


def _scaled_group_deck(path: Path, img: Path, *, grouped: bool) -> Path:
    """A picture drawn 4 x 4 in at (1 in, 1 in) on the slide.

    Grouped, it is 0.5 x 0.5 in in the group's child space, and the group maps
    that child box (chOff 0,0 / chExt 0.5 in) onto 4 in on the slide -- what a
    group keeps after it is resized: ext changes, the children do not.
    """
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    if not grouped:
        slide.shapes.add_picture(str(img), Inches(1), Inches(1), Inches(4), Inches(4))
    else:
        grp = slide.shapes.add_group_shape()
        grp.shapes.add_picture(str(img), 0, 0, Inches(0.5), Inches(0.5))
        xfrm = grp._element.grpSpPr.get_or_add_xfrm()
        xfrm.off.x, xfrm.off.y = Inches(1), Inches(1)
        xfrm.ext.cx, xfrm.ext.cy = Inches(4), Inches(4)
        xfrm.chOff.x, xfrm.chOff.y = 0, 0
        xfrm.chExt.cx, xfrm.chExt.cy = Inches(0.5), Inches(0.5)
    prs.save(str(path))
    return path


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="deck.audit: a picture in a resized group is measured in the group's child "
    "units, so a 4-inch figure reads 0.5 in, 'decorative', and is not counted as unsourced",
)
def test_a_picture_in_a_scaled_group_is_measured_as_drawn(tmp_path):
    img = _figure(tmp_path / "untagged.png", 7)

    # Positive control: the same picture, ungrouped, at the same drawn size.
    flat = deck.audit(_scaled_group_deck(tmp_path / "flat.pptx", img, grouped=False))
    assert [(r["size_in"], r["decorative"]) for r in flat["rows"]] == [([4.0, 4.0], False)]
    assert flat["untagged_substantive"] == 1

    grouped = deck.audit(_scaled_group_deck(tmp_path / "grp.pptx", img, grouped=True))
    assert [(r["size_in"], r["decorative"]) for r in grouped["rows"]] == [([4.0, 4.0], False)]
    assert grouped["untagged_substantive"] == 1


def _caption(path: Path):
    prs = Presentation(str(path))
    caps = [sh for sh in prs.slides[0].shapes if (sh.name or "").startswith(deck.CAPTION_PREFIX)]
    assert len(caps) == 1, f"expected one caption, found {[c.name for c in caps]}"
    return caps[0], prs


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="deck._add_caption: a grouped picture is captioned at its child-space "
    "coordinates, so the caption lands at the slide's top-left, not under the figure",
)
def test_a_caption_goes_under_a_grouped_picture_where_it_is_drawn(tmp_path):
    img = _tagged(tmp_path)

    # Positive control: ungrouped, the caption is GAP below the 5-inch bottom edge.
    flat = _scaled_group_deck(tmp_path / "flat.pptx", img, grouped=False)
    deck.apply(flat, tmp_path / "flat.out.pptx", credits=False)
    cap, _ = _caption(tmp_path / "flat.out.pptx")
    assert (cap.left, cap.top, cap.width) == (Inches(1), Inches(5) + GAP, Inches(4))

    grp = _scaled_group_deck(tmp_path / "grp.pptx", img, grouped=True)
    deck.apply(grp, tmp_path / "grp.out.pptx", credits=False)
    cap, _ = _caption(tmp_path / "grp.out.pptx")
    assert (cap.left, cap.top, cap.width) == (Inches(1), Inches(5) + GAP, Inches(4))


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="deck._add_caption: a picture that overhangs the slide's foot gets "
    "top = pic bottom - cap_h, still below the slide, so the caption is never shown",
)
def test_a_caption_stays_on_the_slide_when_the_picture_overhangs_it(tmp_path):
    img = _tagged(tmp_path)
    prs = Presentation()
    slide_h = prs.slide_height
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    # Positive control on the same slide's geometry: a picture with room below.
    slide.shapes.add_picture(str(img), Inches(1), Inches(1), Inches(3), Inches(2))
    prs.save(str(tmp_path / "room.pptx"))
    deck.apply(tmp_path / "room.pptx", tmp_path / "room.out.pptx", credits=False)
    cap, _ = _caption(tmp_path / "room.out.pptx")
    assert cap.top == Inches(3) + GAP

    # A full-bleed figure: its lower inch hangs off the slide.
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(str(img), Inches(1), slide_h - Inches(1), Inches(3), Inches(2))
    prs.save(str(tmp_path / "bleed.pptx"))
    deck.apply(tmp_path / "bleed.pptx", tmp_path / "bleed.out.pptx", credits=False)
    cap, prs2 = _caption(tmp_path / "bleed.out.pptx")
    assert cap.top >= 0
    assert cap.top + cap.height <= prs2.slide_height, (
        f"caption spans {cap.top}..{cap.top + cap.height} EMU on a {prs2.slide_height} EMU slide"
    )


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="deck._add_caption: placement ignores pic.rotation, so a 6x2 in picture "
    "turned 90 degrees (drawn 2x6 in) gets its caption across the middle of the image",
)
def test_a_caption_goes_under_a_rotated_picture_as_drawn(tmp_path):
    img = _tagged(tmp_path)

    def captioned(rotation: float):
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        pic = slide.shapes.add_picture(str(img), Inches(2), Inches(2), Inches(6), Inches(2))
        pic.rotation = rotation
        name = f"rot{int(rotation)}"
        prs.save(str(tmp_path / f"{name}.pptx"))
        deck.apply(tmp_path / f"{name}.pptx", tmp_path / f"{name}.out.pptx", credits=False)
        return _caption(tmp_path / f"{name}.out.pptx")[0]

    # Positive control: unrotated, the picture's bottom edge is at 4 in.
    assert captioned(0.0).top == Inches(4) + GAP

    # Turned 90 degrees about its centre (5 in, 3 in) it is drawn from y=0 to
    # y=6 in. Room remains below it on a 7.5 in slide.
    cap = captioned(90.0)
    assert cap.top >= Inches(6), (
        f"caption top {cap.top / EMU_PER_IN:.2f} in lies on the image (drawn to 6.00 in)"
    )


# ------------------------------------------------------- pdfdeck: rotated pages


def _visual(rect, page) -> fitz.Rect:
    """`rect` (unrotated page space, as PyMuPDF reports text and images) as shown."""
    return fitz.Rect(rect) * page.rotation_matrix


def _captioned_pdf(tmp_path: Path, img: Path, rotation: int):
    doc = fitz.open()
    pg = doc.new_page(width=600, height=800)
    pg.insert_image(fitz.Rect(100, 100, 500, 400), filename=str(img), keep_proportion=False)
    pg.set_rotation(rotation)
    src = tmp_path / f"r{rotation}.pdf"
    doc.save(str(src))
    doc.close()
    out = tmp_path / f"r{rotation}.out.pdf"
    pdfdeck.apply(src, out, credits=False)
    d = fitz.open(str(out))
    page = d[0]
    blocks = [b for b in page.get_text("dict")["blocks"] if b["type"] == 0]
    assert len(blocks) == 1, f"expected one caption block, found {len(blocks)}"
    image = _visual(page.get_image_rects(page.get_images()[0][0])[0], page)
    cap = _visual(blocks[0]["bbox"], page)
    d.close()
    return image, cap


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="pdfdeck._caption: on a /Rotate 90 page the caption box is laid out in "
    "unrotated coordinates, so it is drawn sideways along the image's side, not under it",
)
def test_a_pdf_caption_sits_under_the_image_on_a_rotated_page(tmp_path):
    img = _tagged(tmp_path)

    # Positive control: on an unrotated page the caption is a horizontal line
    # of text just under the image.
    image, cap = _captioned_pdf(tmp_path, img, 0)
    assert image == fitz.Rect(100, 100, 500, 400)
    assert cap.width > cap.height
    assert image.y1 <= cap.y0 <= image.y1 + 2

    image, cap = _captioned_pdf(tmp_path, img, 90)
    assert image == fitz.Rect(400, 100, 700, 500)  # as shown on the 800x600 page
    assert cap.width > cap.height, f"the caption runs vertically: {cap}"
    assert image.y1 <= cap.y0 <= image.y1 + 2, f"caption {cap} is not under image {image}"


# --------------------------------------------- crossref: the Retry-After clamp


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0
        self.naps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        # What the real time.sleep does with these; a stand-in that accepted
        # them would hide the failure this test is about.
        if math.isnan(seconds):
            raise ValueError("Invalid value NaN (not a number)")
        if seconds < 0:
            raise ValueError("sleep length must be non-negative")
        self.naps.append(seconds)
        self.now += seconds


def _after_one_429(monkeypatch, retry_after: str) -> tuple[int, list[float], int]:
    """(final status, naps, requests sent) for a 429 carrying `retry_after`, then a 200."""
    clock = _Clock()
    replies = [
        SimpleNamespace(status_code=429, headers={"retry-after": retry_after}),
        SimpleNamespace(status_code=200, headers={}),
    ]
    sent: list[str] = []

    def get(url, **kw):
        sent.append(url)
        return replies.pop(0)

    monkeypatch.setattr(crossref, "time", clock)
    monkeypatch.setattr(crossref, "requests", SimpleNamespace(get=get))
    monkeypatch.setattr(crossref, "_last_call", -math.inf)  # no throttle wait first
    r = crossref.throttled_get("https://api.crossref.org/works/10.1/x")
    return r.status_code, clock.naps, len(sent)


@pytest.mark.xfail(
    strict=True,
    raises=ValueError,
    reason="crossref.throttled_get: float('nan') parses, min(max(nan, 1.0), 15.0) is "
    "nan, and time.sleep(nan) raises; fetch_work reports a failed lookup instead of retrying",
)
def test_retry_after_is_clamped_to_one_to_fifteen_seconds_whatever_it_says(monkeypatch):
    # Positive controls: in range, above, below, and not a number of seconds at all.
    assert _after_one_429(monkeypatch, "3") == (200, [3.0], 2)
    assert _after_one_429(monkeypatch, "100") == (200, [15.0], 2)
    assert _after_one_429(monkeypatch, "0") == (200, [1.0], 2)
    assert _after_one_429(monkeypatch, "-inf") == (200, [1.0], 2)
    assert _after_one_429(monkeypatch, "inf") == (200, [15.0], 2)
    assert _after_one_429(monkeypatch, "Wed, 21 Oct 2015 07:28:00 GMT") == (200, [2.0], 2)

    status, naps, sent = _after_one_429(monkeypatch, "nan")
    assert (status, sent) == (200, 2)
    assert len(naps) == 1 and 1.0 <= naps[0] <= 15.0


# ----------------------------------------------- bibtex: the collision suffix


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="bibtex.cite_key: suffixes are chr(ord('a') + n) with no carry, so the 28th "
    "record with one author-year gets key 'smith2020{', which breaks the .bib",
)
def test_cite_keys_stay_unique_and_brace_free_past_twenty_six_collisions():
    taken: set[str] = set()
    keys = [bibtex.cite_key(Record(authors=["Smith, J."], year=2020), taken) for _ in range(30)]

    # Positive control: the first 27 are the base and then a..z.
    assert keys[:27] == ["smith2020"] + [f"smith2020{c}" for c in "abcdefghijklmnopqrstuvwxyz"]
    assert len(set(keys)) == 30
    bad = [k for k in keys if not re.fullmatch(r"[A-Za-z0-9]+", k)]
    assert bad == [], f"keys BibTeX cannot hold: {bad}"


# ------------------------------------------------------- zotero: the year range


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="zotero._year matches (19|20)\\d{2} only, so an item dated 1899 has year "
    "None and its short cite loses the year",
)
def test_a_zotero_date_before_1900_is_still_a_year():
    # Positive controls: the forms Zotero's `date` field holds.
    assert zotero._year({"date": "2019-05-23"}) == 2019
    assert zotero._year({"date": "May 1987"}) == 1987
    assert zotero._year({"date": "11/20/1998"}) == 1998
    assert zotero._year({"date": ""}) is None
    assert zotero._short_cite({"creators": ["Golgi"], "date": "1906"}) == "Golgi 1906"

    assert zotero._year({"date": "1899"}) == 1899
    assert zotero._short_cite({"creators": ["Ramón y Cajal"], "date": "1899"}) == (
        "Ramón y Cajal 1899"
    )


# ------------------------------------------------- service: a bool is an int


SHA = "7e" * 32  # the capture a JSON `true` is sent for
CONTROL_SHA = "6d" * 32  # a twin, confirmed by number first as the positive control
CANDIDATES = [{"doi": "10.1/first"}, {"doi": "10.1/second"}]


@pytest.fixture
def filed(monkeypatch):
    for sha in (SHA, CONTROL_SHA):
        store.put(
            Record(
                sha256=sha,
                dhash="5a" * 8,
                source_kind="clipboard",
                confirmed=False,
                captured_utc="2026-12-01T09:15:00Z",
                captured_local="2026-12-01 10:15:00",
                source_detail={"candidates": CANDIDATES},
            )
        )

    def record_for(doi, cite, url, **kw):  # no CrossRef: the record the DOI names
        return Record(
            doi=doi,
            citation=cite or "",
            confirmed=kw["confirmed"],
            source_kind=kw["kind"],
            source_detail=kw["detail"],
            note=kw["note"],
        )

    monkeypatch.setattr(service, "record_for", record_for)


def _confirm_from_wire(body: str):
    """What /api/confirm does with a request body, minus the socket."""
    fields = web._fields(json.loads(body), web.CONFIRM_FIELDS)
    return service.confirm(fields.pop("ref"), **fields)


def test_a_json_true_is_not_a_candidate_number(filed):
    """JSON `"pick": true` once indexed candidates[True], i.e. candidates[1],
    and filed a confirmed citation nobody picked."""
    # Positive control: the number 1 picks the second candidate and files it.
    res = _confirm_from_wire(json.dumps({"ref": f"filed:{CONTROL_SHA}", "pick": 1}))
    assert (res.record.doi, res.record.confirmed) == ("10.1/second", True)
    assert store.get(CONTROL_SHA).doi == "10.1/second"

    try:
        outcome = _confirm_from_wire(json.dumps({"ref": f"filed:{SHA}", "pick": True}))
        took = f"confirmed {outcome.record.doi}"
    except KeyError:
        took = "refused"  # service.confirm has no such candidate
    except ValueError as exc:
        # web._fields checks each field's JSON type (`_WIRE_TYPES`) and the
        # route answers 400. Only a refusal that names `pick` counts here.
        if "'pick'" not in str(exc):
            raise
        took = "refused"
    assert took == "refused", f'`"pick": true` was read as a candidate number and {took}'
    assert store.get(SHA).confirmed is False
