"""Properties of `figcite.pdfdeck`, checked over generated input.

Each is an invariant the module's callers rely on:

- text drawn on a PDF reads back as written, for every character a citation
  is likely to hold that figcite has a font for, and keeps the built-in font
  when it is within Latin-1;
- every word of every credit lands on a credits page, in order, inside the
  page, whatever the page size or the length of a credit;
- `_split_to_fit` cuts at the last word that fits, and loses no word;
- `_placement` sizes an image by its largest placement and calls it
  decorative only if every placement is small;
- `apply` gives every matched figure a credit that says what its caption
  says, and counts each credit's figures.

Deterministic like `test_property_fuzz.py`: derandomized, no example
database, bounded examples. The PDFs and the record store are real, under a
temporary directory; nothing reaches the network or opens an application.
"""

from __future__ import annotations

import io
import re
import tempfile
from pathlib import Path

import pymupdf as fitz
import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from PIL import Image, ImageDraw

from figcite import pdfdeck, store
from figcite.provenance import Record, dhash_bytes, sha256_bytes


def _fast(n: int):
    return settings(
        max_examples=n,
        derandomize=True,
        database=None,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
    )


# Characters a citation holds that figcite has a glyph for: printable Latin-1
# (no soft hyphen, which extractors drop), Greek, Cyrillic, the typographic
# dashes, quotes and ellipsis, and a block of CJK ideographs.
_CHARS = (
    [chr(c) for c in range(0x21, 0x7F)]
    + [chr(c) for c in range(0xA1, 0x100) if c != 0xAD]
    + [chr(c) for c in range(0x391, 0x3CA) if c != 0x3A2]
    + [chr(c) for c in range(0x410, 0x450)]
    + list("–—‘’“”…")
    + [chr(c) for c in range(0x4E00, 0x4E40)]
)
# Words short enough that none is wider than a line, so no word is broken
# across lines (an extractor reads a broken word as two).
word = st.text(st.sampled_from(_CHARS), min_size=1, max_size=12)
entry = st.lists(word, min_size=1, max_size=30).map(" ".join)
latin1_word = st.text(st.sampled_from(_CHARS[: 0x7F - 0x21 + 0xFF - 0xA1]), min_size=1, max_size=12)


def _words(page) -> list[str]:
    return _mu(page.get_text()).split()


def _mu(text: str) -> str:
    """The one substitution `_font_for` makes: text drawn with the CJK
    fallback carries a micro sign as Greek mu, its compatibility form."""
    return text.replace("\u00b5", "\u03bc")


@_fast(40)
@given(st.lists(word, min_size=1, max_size=20))
def test_drawn_text_reads_back_as_written(words):
    text = " ".join(words)
    doc = fitz.open()
    page = doc.new_page()

    pdfdeck._fit_textbox(page, fitz.Rect(48, 48, 564, 400), text, 9)

    assert _words(page) == _mu(text).split()
    builtin = all(ord(c) <= 0xFF for c in text)
    assert ([f[4] for f in page.get_fonts()] == ["helv"]) is builtin


@_fast(20)
@given(st.lists(latin1_word, min_size=1, max_size=20))
def test_latin_1_text_never_embeds_a_font(words):
    doc = fitz.open()
    page = doc.new_page()
    pdfdeck._fit_textbox(page, fitz.Rect(48, 48, 564, 400), " ".join(words), 9)
    assert [(f[1], f[4]) for f in page.get_fonts()] == [("n/a", "helv")]


SIZES = [(720, 405), (960, 540), (612, 792), (300, 300), (842, 595)]


@_fast(30)
# Drawn in the CJK fallback, whose Latin is wider than Helvetica's: measured
# in Helvetica it was stepped down to 8.5pt (review of PR #121).
@example(SIZES[0], ["[1] 王 " + " ".join(["Author,"] * 19)], 0, "")
@given(
    st.sampled_from(SIZES),
    st.lists(entry, max_size=8),
    st.integers(min_value=0, max_value=3),
    st.lists(word, max_size=6).map(" ".join),
)
def test_every_word_of_every_credit_is_on_a_credits_page_in_order(size, entries, giants, note):
    # Some credits far taller than any page, so splitting is exercised.
    entries = entries + [" ".join(f"Author{i:03d}," for i in range(120 * g)) for g in range(giants)]
    entries = [e for e in entries if e.split()]
    doc = fitz.open()
    doc.new_page(width=size[0], height=size[1])

    pages = pdfdeck._credits_pages(doc, entries, note)

    assert doc.page_count == 1 + pages
    body: list[str] = []
    for n in range(1, doc.page_count):
        page = doc[n]
        heading = ["Image", "credits"] + (["(cont.", f"{n})"] if n > 1 else [])
        words = _words(page)
        assert words[: len(heading)] == heading
        body += words[len(heading) :]
        # Nothing drawn below the page: everything on it is what is extracted.
        everything = page.get_text("words", clip=fitz.INFINITE_RECT())
        assert len(everything) == len(words)
        # Measured in the font that draws it, so no credit is stepped down.
        sizes = {
            round(span["size"], 1)
            for block in page.get_text("dict")["blocks"]
            for line in block.get("lines", [])
            for span in line["spans"]
            if "Bold" not in span["font"]  # the heading
        }
        assert sizes <= {pdfdeck.CREDITS_BODY_PT}, sizes
    expected = [w for e in entries for w in _mu(e).split()]
    if note.split():
        expected += ["!"] + _mu(note).split()
    assert body == expected


@_fast(60)
@given(entry, st.floats(min_value=0, max_value=400), st.sampled_from([120.0, 300.0, 516.0]))
def test_split_to_fit_cuts_at_the_last_word_that_fits(text, room, width):
    head, rest = pdfdeck._split_to_fit(text, width, 9, room)

    assert head.split() + rest.split() == text.split()
    if head:
        assert pdfdeck._measure(head, width, 9) <= room
    if rest:
        longer = " ".join(head.split() + rest.split()[:1])
        assert pdfdeck._measure(longer, width, 9) > room


rect = st.builds(
    lambda x, y, w, h: fitz.Rect(x, y, x + w, y + h),
    st.floats(0, 600),
    st.floats(0, 600),
    st.floats(0, 500),
    st.floats(0, 500),
)


@_fast(80)
@given(st.lists(rect, max_size=5), st.sampled_from([0.5, 1.0, 2.0]))
def test_placement_is_the_largest_and_decorative_only_if_every_one_is_small(rects, min_in):
    r, w_in, h_in, decorative = pdfdeck._placement(rects, min_in)

    if not rects:
        assert (r, w_in, h_in, decorative) == (None, 0.0, 0.0, False)
        return
    assert r in rects
    assert r.width * r.height == max(x.width * x.height for x in rects)
    assert (w_in, h_in) == (r.width / 72, r.height / 72)
    assert decorative == all(x.width < 72 * min_in and x.height < 72 * min_in for x in rects)


def _png(seed: int) -> bytes:
    im = Image.new("RGB", (64, 48), (255, 255, 255))
    d = ImageDraw.Draw(im)
    for i in range(8):
        x, y = (seed * 7 + i * 11) % 56, (seed * 5 + i * 13) % 40
        d.rectangle([x, y, x + 6, y + 6], fill=((seed * 40) % 256, 0, 0))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


figure = st.tuples(st.booleans(), st.sampled_from(["10.1/a", "10.1/b", "10.1/c"]))


@_fast(20)
@given(st.lists(figure, min_size=1, max_size=5))
def test_every_caption_agrees_with_the_credit_it_points_to(figures):
    with tempfile.TemporaryDirectory() as d, pytest.MonkeyPatch.context() as mp:
        tmp = Path(d)
        mp.setattr(store, "MANIFEST", tmp / "manifest.jsonl")
        doc = fitz.open()
        for i, _ in enumerate(figures):
            doc.new_page().insert_image(fitz.Rect(72, 72, 288, 216), stream=_png(i + 1))
        doc.save(str(tmp / "in.pdf"))
        doc.close()
        with fitz.open(str(tmp / "in.pdf")) as doc:
            for im, (confirmed, doi) in zip(pdfdeck.iter_pdf_images(doc), figures, strict=True):
                store.put(
                    Record(
                        sha256=sha256_bytes(im["blob"]),
                        dhash=dhash_bytes(im["blob"]),
                        doi=doi,
                        citation=f"Cite {doi}.",
                        short_cite=f"S {doi}",
                        confirmed=confirmed,
                    )
                )

        rep = pdfdeck.apply(tmp / "in.pdf", tmp / "out.pdf")

        assert len(rep["entries"]) == len(set(figures))
        assert [r["page"] for r in rep["rows"]] == list(range(1, len(figures) + 1))
        with fitz.open(rep["out"]) as out:
            captions = [" ".join(out[i].get_text().split()) for i in range(len(figures))]
        for row, (confirmed, doi), caption in zip(rep["rows"], figures, captions, strict=True):
            n = row["n"]
            line = rep["entries"][n - 1]
            assert line.startswith(f"[{n}] ")
            assert ("SOURCE UNCONFIRMED" in line) is (not confirmed)
            assert caption == (
                f"[{n}] S {doi} · doi:{doi}" if confirmed else f"[{n}] source unconfirmed"
            )
            count = sum(r["n"] == n for r in rep["rows"])
            m = re.search(r"\((\d+) figures\)$", line)
            assert (int(m.group(1)) if m else 1) == count
