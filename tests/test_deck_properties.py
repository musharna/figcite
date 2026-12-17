"""Property-based tests for `figcite/deck.py`'s main invariants.

Each property is one the module's own text promises:

  * `_xml_text`: every string from a record reaches the deck as XML can hold
    it, one character for one, and alt text written through it reads back
    from the saved file as written.
  * `_slide_box`: a group's transform is affine -- moving a group moves its
    picture's box by the same amount, and scaling the group scales it --
    and the identity transform changes nothing.
  * `apply`: the credits slide is about SOURCES, so which sources are cited,
    which withheld, and how many figures each covers do not depend on slide
    order; entries are numbered in order of first appearance; and applying
    to a cited deck gives the same credits again (the README's idempotency).
  * `_write_manifest`: both files read back to the rows they were given.

Examples are bounded (`max_examples`) and everything stays on local disk.
"""

from __future__ import annotations

import csv
import json
import tempfile
from dataclasses import asdict
from pathlib import Path

from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from PIL import Image, PngImagePlugin
from pptx import Presentation
from pptx.util import Emu, Inches

from figcite import deck
from figcite.provenance import TEXT_KEY, Record

_SETTINGS = settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)

# Every code point, including the ones XML forbids and lone surrogates. Mixed
# in as whole pieces: as one alphabet of `one_of` characters, Hypothesis drew
# a forbidden one in about 1 string in 25 and a surrogate in 1 in 300.
_FORBIDDEN = st.sampled_from(
    ["\x00", "\x0b", "\x0c", "\x1f", "\ud800", "\udfff", "\ufffe", "\uffff"]
)
_ANY_TEXT = st.lists(
    st.one_of(
        st.text(
            st.characters(min_codepoint=0, max_codepoint=0x10FFFF, exclude_categories=()),
            max_size=6,
        ),
        _FORBIDDEN,
    ),
    max_size=8,
).map("".join)


def _allowed_in_xml(c: str) -> bool:
    o = ord(c)
    return (
        o in (0x9, 0xA, 0xD)
        or 0x20 <= o <= 0xD7FF
        or 0xE000 <= o <= 0xFFFD
        or 0x10000 <= o <= 0x10FFFF
    )


# ------------------------------------------------------------- _xml_text


@_SETTINGS
@given(_ANY_TEXT)
def test_xml_text_keeps_every_allowed_character_and_spaces_the_rest(s):
    out = deck._xml_text(s)

    assert len(out) == len(s)
    for before, after in zip(s, out):
        assert after == (before if _allowed_in_xml(before) else " ")
    assert deck._xml_text(out) == out


_PNG = None


def _png() -> str:
    global _PNG
    if _PNG is None:
        _PNG = str(Path(tempfile.mkdtemp(prefix="figcite-prop-")) / "fig.png")
        Image.new("RGB", (60, 40), (30, 90, 160)).save(_PNG)
    return _PNG


@_SETTINGS
@given(descr=_ANY_TEXT, title=_ANY_TEXT)
def test_alt_text_reads_back_from_the_file_as_it_was_written(descr, title):
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    pic = slide.shapes.add_picture(_png(), Inches(1), Inches(1), width=Inches(2))

    assert deck.set_alt_text(pic, descr, title) is True

    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "alt.pptx"
        prs.save(str(path))
        (back,) = Presentation(str(path)).slides[0].shapes
    assert deck.get_alt_text(back) == deck._xml_text(descr)
    c = deck._cnvpr(back)
    assert c.get("title") == (deck._xml_text(title) if title else None)


# ------------------------------------------------------------- _slide_box

_COORD = st.integers(min_value=-(10**7), max_value=10**7)
_EXT = st.integers(min_value=1, max_value=10**7)


def _grouped_pic(off, ext, ch_off, ch_ext, pic_box):
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    group = slide.shapes.add_group_shape()
    pic = group.shapes.add_picture(_png(), *(Emu(v) for v in pic_box))
    x = group._element.grpSpPr.get_or_add_xfrm()
    x.off.x, x.off.y = off
    x.ext.cx, x.ext.cy = ext
    x.chOff.x, x.chOff.y = ch_off
    x.chExt.cx, x.chExt.cy = ch_ext
    return pic, x


_PIC_BOX = st.tuples(_COORD, _COORD, _EXT, _EXT)


@_SETTINGS
@given(off=st.tuples(_COORD, _COORD), ext=st.tuples(_EXT, _EXT), pic_box=_PIC_BOX)
def test_an_identity_group_leaves_the_box_as_the_picture_s_own(off, ext, pic_box):
    pic, _ = _grouped_pic(off, ext, off, ext, pic_box)

    assert deck._slide_box(pic) == pic_box


@_SETTINGS
@given(
    off=st.tuples(_COORD, _COORD),
    ext=st.tuples(_EXT, _EXT),
    ch_off=st.tuples(_COORD, _COORD),
    ch_ext=st.tuples(_EXT, _EXT),
    pic_box=_PIC_BOX,
    move=st.tuples(_COORD, _COORD),
)
def test_moving_a_group_moves_its_picture_s_box_by_the_same_amount(
    off, ext, ch_off, ch_ext, pic_box, move
):
    pic, x = _grouped_pic(off, ext, ch_off, ch_ext, pic_box)
    before = deck._slide_box(pic)

    x.off.x, x.off.y = off[0] + move[0], off[1] + move[1]
    after = deck._slide_box(pic)

    assert after[2:] == before[2:]
    # One EMU of rounding each way: the unmoved box was rounded once too.
    assert abs(after[0] - before[0] - move[0]) <= 1
    assert abs(after[1] - before[1] - move[1]) <= 1


@_SETTINGS
@given(
    off=st.tuples(_COORD, _COORD),
    ch_ext=st.tuples(_EXT, _EXT),
    pic_box=_PIC_BOX,
    k=st.integers(min_value=1, max_value=8),
)
def test_scaling_a_group_by_k_scales_its_picture_s_size_by_k(off, ch_ext, pic_box, k):
    pic, x = _grouped_pic(off, ch_ext, off, ch_ext, pic_box)

    x.ext.cx, x.ext.cy = ch_ext[0] * k, ch_ext[1] * k
    left, top, w, h = deck._slide_box(pic)

    assert (w, h) == (pic_box[2] * k, pic_box[3] * k)
    # Scaled about the group's own origin, which with chOff == off is `off`.
    assert (left, top) == (off[0] + (pic_box[0] - off[0]) * k, off[1] + (pic_box[1] - off[1]) * k)


# ------------------------------------------------------------- apply

_FIGURE = st.tuples(
    st.sampled_from(["10.1/AB", "10.2/cd", "10.3/Ef"]),  # the source
    st.booleans(),  # this copy's DOI spelled in upper case
    st.booleans(),  # confirmed
)


def _figures_deck(d: Path, figures, name: str) -> Path:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    for i, (doi, upper, confirmed) in enumerate(figures):
        spelled = doi.upper() if upper else doi.lower()
        chunk = {"doi": spelled, "citation": f"Cite {doi}", "confirmed": confirmed}
        meta = PngImagePlugin.PngInfo()
        meta.add_text(TEXT_KEY, json.dumps(chunk))
        img = d / f"{name}-{i}.png"
        Image.new("RGB", (60, 40), (i * 40 % 256, 90, 160)).save(img, pnginfo=meta)
        left, top = Inches(0.2 + 3.2 * (i % 3)), Inches(0.2 + 2.4 * (i // 3))
        slide.shapes.add_picture(str(img), left, top, width=Inches(3))
    path = d / f"{name}.pptx"
    prs.save(str(path))
    return path


def _by_source(report) -> dict:
    """source -> (entry withheld?, number of figures), read off the report."""
    rows = [r for r in report["rows"] if r["n"] is not None]
    out = {}
    for r in rows:
        entry = report["entries"][r["n"] - 1]
        withheld = entry.startswith(f"[{r['n']}] SOURCE UNCONFIRMED")
        out[r["record"].doi.lower()] = (withheld, sum(1 for o in rows if o["n"] == r["n"]))
    return out


@settings(max_examples=30, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(figures=st.lists(_FIGURE, min_size=1, max_size=6), data=st.data())
def test_the_credits_do_not_depend_on_slide_order(figures, data):
    shuffled = data.draw(st.permutations(figures))
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        a = deck.apply(_figures_deck(d, figures, "a"), d / "a.out.pptx", credits=False)
        b = deck.apply(_figures_deck(d, shuffled, "b"), d / "b.out.pptx", credits=False)

    sources = {doi.lower() for doi, _, _ in figures}
    assert _by_source(a) == _by_source(b)
    assert set(_by_source(a)) == sources
    assert len(a["entries"]) == len(sources)
    # Withheld exactly when no figure of that source is confirmed, and the
    # figure count is printed exactly when there is more than one.
    n_of = {r["record"].doi.lower(): r["n"] for r in a["rows"]}
    for src, (withheld, count) in _by_source(a).items():
        assert withheld == (not any(c for doi, _, c in figures if doi.lower() == src))
        assert count == sum(1 for doi, _, _ in figures if doi.lower() == src)
        entry = a["entries"][n_of[src] - 1]
        assert entry.endswith(f"  ({count} figures)") == (count > 1)
    # Numbered in order of first appearance.
    firsts = list(dict.fromkeys(r["n"] for r in a["rows"]))
    assert firsts == list(range(1, len(sources) + 1))


@settings(max_examples=20, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(figures=st.lists(_FIGURE, min_size=0, max_size=5))
def test_applying_to_a_cited_deck_gives_the_same_credits_again(figures):
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        once = deck.apply(_figures_deck(d, figures, "x"), d / "once.pptx")
        twice = deck.apply(d / "once.pptx", d / "twice.pptx")
        slides = [len(Presentation(str(d / p)).slides) for p in ("once.pptx", "twice.pptx")]

    captions = sum(1 for r in once["rows"] if r["n"] is not None)
    credit_slides = slides[0] - 1
    assert twice["entries"] == once["entries"]
    assert [r["n"] for r in twice["rows"]] == [r["n"] for r in once["rows"]]
    assert twice["removed_prior_figcite_shapes"] == captions + credit_slides
    assert slides[0] == slides[1]


# ------------------------------------------------------------- _write_manifest

# Low surrogates only: the range `os.fsdecode` produces, and one that never
# pairs with a neighbour into a different character when read back. Mixed in
# as whole pieces, for the reason given at `_ANY_TEXT`.
_TEXT = st.lists(
    st.one_of(
        st.text(max_size=6),
        st.characters(min_codepoint=0xDC80, max_codepoint=0xDCFF, exclude_categories=()),
    ),
    max_size=5,
).map("".join)


@_SETTINGS
@given(
    st.lists(
        st.one_of(
            st.none(),
            st.builds(
                Record,
                doi=_TEXT,
                citation=_TEXT,
                short_cite=_TEXT,
                source_detail=st.dictionaries(st.sampled_from(["pdf", "url"]), _TEXT, max_size=2),
                confirmed=st.booleans(),
            ),
        ),
        max_size=5,
    ),
    _TEXT,
)
@example([Record(citation="Cite \udcff", source_detail={"pdf": "\udc80.pdf"})], "\udcfe")
def test_the_manifest_reads_back_to_the_rows_it_was_given(records, shape):
    rows = [
        {"slide": i + 1, "shape": shape, "matched_by": "x", "n": i + 1 if r else None, "record": r}
        for i, r in enumerate(records)
    ]
    with tempfile.TemporaryDirectory() as tmp:
        written = deck._write_manifest(Path(tmp) / "m.pptx", rows)
        with open(written["json"], encoding="utf-8") as fh:
            back = json.load(fh)
        with open(written["csv"], encoding="utf-8", newline="") as fh:
            table = list(csv.DictReader(fh))

    assert back == [
        {
            **{k: v for k, v in r.items() if k != "record"},
            "record": asdict(r["record"]) if r["record"] else None,
        }
        for r in rows
    ]

    def shown(s):  # what the CSV, which has no escape of its own, holds
        return s.encode("utf-8", "backslashreplace").decode("utf-8")

    assert len(table) == len(rows)
    for got, r in zip(table, rows):
        rec = r["record"]
        assert got["shape"] == shown(shape)
        assert got["n"] == ("" if r["n"] is None else str(r["n"]))
        assert got["citation"] == (shown(rec.citation or "") if rec else "")
        assert got["doi"] == (shown(rec.doi or "") if rec else "")
