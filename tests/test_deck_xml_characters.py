"""A citation holding a character XML cannot carry still reaches the deck.

PowerPoint and Word put a vertical tab (U+000B) in copied text for a soft
line break (Shift+Enter), and text taken out of a PDF can carry a form feed.
A citation pasted with one, via `figcite tag --cite` or a PNG chunk written by
another program, made `figcite apply deck.pptx` fail with lxml's

    ValueError: All strings must be XML compatible: Unicode or ASCII, no NULL
    bytes or control characters

because `set_alt_text` writes the record's text into the picture's `descr`
attribute as it is, and XML 1.0 has no way to write those characters at all.
python-pptx escapes the C0 controls in a run's text, but not U+FFFE or
U+FFFF, so a caption or a credit with one of those failed the same way. Found
by the Hypothesis pass in `tests/test_property_fuzz.py`.
"""

from __future__ import annotations

import random

from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches

from figcite import deck, store
from figcite.provenance import Record, embed

# A soft line break, a form feed, NUL, an escape sequence, a noncharacter.
HOSTILE = "Smith J.\x0b(2020).\x0cA title.\x00 Nature\x1b[0m 1: 2.￾"
CLEAN = "Smith J. (2020). A title.  Nature [0m 1: 2. "
PLAIN = "Moreau, L. & Tanaka, H. (2022). Stomatal density. New Phytol. 235: 44-59."


def _figure(path, seed):
    rng = random.Random(seed)
    im = Image.new("RGB", (520, 360), (250, 250, 248))
    d = ImageDraw.Draw(im)
    for _ in range(28):
        x0, y0 = rng.randrange(460), rng.randrange(300)
        col = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        d.rectangle([x0, y0, x0 + rng.randrange(20, 90), y0 + rng.randrange(15, 70)], fill=col)
    im.save(path)
    return path


def _deck_with(tmp_path, monkeypatch, citation):
    monkeypatch.setattr(store, "MANIFEST", tmp_path / "manifest.jsonl")
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)
    rec = embed(
        _figure(tmp_path / "raw.png", seed=3),
        tmp_path / "fig.png",
        Record(doi="10.1234/x", citation=citation, short_cite=citation[:20], confirmed=True),
    )
    store.put(rec)
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(str(tmp_path / "fig.png"), Inches(1), Inches(1), Inches(4), Inches(3))
    path = tmp_path / "talk.pptx"
    prs.save(str(path))
    return path, rec


def _written(out):
    """(alt text, caption, credits body) as the saved deck holds them."""
    prs = Presentation(str(out))
    figure_slide, credits_slide = prs.slides
    (pic,) = [sh for sh in figure_slide.shapes if sh.shape_type == 13]
    (caption,) = [sh.text_frame.text for sh in figure_slide.shapes if sh.has_text_frame]
    body = [sh for sh in credits_slide.shapes if sh.name.startswith(f"{deck.CREDITS_MARKER}-body")]
    return deck.get_alt_text(pic), caption, body[0].text_frame.text


def test_a_citation_with_control_characters_reaches_every_surface(tmp_path, monkeypatch):
    path, rec = _deck_with(tmp_path, monkeypatch, HOSTILE)
    out = tmp_path / "talk.cited.pptx"

    report = deck.apply(path, out)

    assert report["cited"] == 1
    alt, caption, credits = _written(out)
    # Each character XML cannot hold reads as a space; nothing else changes.
    assert alt == f"Source (figcite): {CLEAN} https://doi.org/10.1234/x"
    assert caption == f"[1] {CLEAN[:20]} · doi:10.1234/x"
    assert credits == f"[1] {CLEAN} https://doi.org/10.1234/x"


def test_set_alt_text_writes_what_xml_can_hold_and_keeps_the_rest(tmp_path, monkeypatch):
    path, _ = _deck_with(tmp_path, monkeypatch, PLAIN)
    pic = next(sh for sh in Presentation(str(path)).slides[0].shapes if sh.shape_type == 13)

    assert deck.set_alt_text(pic, "a\x0bb\x00c￾d", "t\x0ce") is True
    assert deck.get_alt_text(pic) == "a b c d"
    assert deck._cnvpr(pic).get("title") == "t e"
    # Tabs, line feeds and carriage returns ARE XML characters, and stay.
    assert deck.set_alt_text(pic, "a\tb\nc\rd") is True
    assert deck.get_alt_text(pic) == "a\tb\nc\rd"


def test_an_ordinary_citation_is_written_as_it_was(tmp_path, monkeypatch):
    """Positive control: the path that always worked writes the same text."""
    path, rec = _deck_with(tmp_path, monkeypatch, PLAIN)
    out = tmp_path / "talk.cited.pptx"

    deck.apply(path, out)

    alt, caption, credits = _written(out)
    assert alt == f"Source (figcite): {rec.display()}"
    assert caption == f"[1] {PLAIN[:20]} · doi:10.1234/x"
    assert credits == f"[1] {rec.display()}"
