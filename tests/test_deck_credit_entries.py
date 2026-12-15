"""What a credits entry says depends on the source, not on which slide came first.

`apply` numbers one credits entry per source (keyed on the DOI, else the
citation). It wrote the entry's text from the FIRST picture of that source
it met. When a deck shows two figures from one paper, one confirmed and one
only matched perceptually (a recompressed copy is always reported
unconfirmed), the entry depended on slide order:

    confirmed first:   [1] Cite 10.1/c  (2 figures)
    unconfirmed first: [1] SOURCE UNCONFIRMED -- resolve with `figcite pending` ...

The second withholds a citation the user HAS confirmed, while the confirmed
figure's own caption beside it prints `[1] ... doi:10.1/c`: the slide and the
credits slide disagree about the same number. `figcite bib` already counts a
work once it is confirmed for any figure. The entry is now the same in
either order; each figure's own caption still says what is known of IT.
"""

from __future__ import annotations

import random

import pytest
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches

from figcite import deck, store
from figcite.provenance import Record, embed

UNCONFIRMED_ENTRY = (
    "[1] SOURCE UNCONFIRMED — resolve with `figcite pending` before this deck leaves your hands"
)


@pytest.fixture(autouse=True)
def _own_manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "MANIFEST", tmp_path / "manifest.jsonl")
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)


def _tagged(tmp_path, seed, doi, confirmed):
    raw = tmp_path / f"raw-{seed}.png"
    rng = random.Random(seed)
    im = Image.new("RGB", (420, 300), (250, 250, 248))
    d = ImageDraw.Draw(im)
    for _ in range(30):
        x, y = rng.randrange(360), rng.randrange(240)
        d.ellipse([x, y, x + 50, y + 40], fill=(rng.randrange(256), rng.randrange(256), 70))
    im.save(raw)
    out = tmp_path / f"fig-{seed}.png"
    store.put(
        embed(
            raw,
            out,
            Record(
                doi=doi,
                citation=f"Cite {doi}",
                short_cite=f"S{seed}",
                confirmed=confirmed,
                source_kind="pdf-crop",
            ),
        )
    )
    return out


def _deck(tmp_path, images, name):
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    top = Inches(0.3)
    for img in images:
        slide.shapes.add_picture(str(img), Inches(0.5), top, width=Inches(3))
        top += Inches(2.4)
    p = tmp_path / name
    prs.save(str(p))
    return p


def _captions(path):
    return [
        sh.text_frame.text
        for sh in Presentation(str(path)).slides[0].shapes
        if sh.name.startswith(deck.CAPTION_PREFIX)
    ]


@pytest.mark.parametrize("order", ["confirmed-first", "unconfirmed-first"])
def test_a_source_confirmed_for_one_figure_is_credited_in_either_order(tmp_path, order):
    unc = _tagged(tmp_path, 3, "10.1/c", confirmed=False)
    ok = _tagged(tmp_path, 4, "10.1/c", confirmed=True)
    images = [ok, unc] if order == "confirmed-first" else [unc, ok]
    src = _deck(tmp_path, images, f"{order}.pptx")
    out = tmp_path / f"{order}.out.pptx"

    report = deck.apply(src, out)

    assert report["entries"] == ["[1] Cite 10.1/c  (2 figures)"]
    # Each figure's caption still says what is known of that figure.
    want = {ok: "[1] S4 · doi:10.1/c", unc: "[1] source unconfirmed"}
    assert _captions(out) == [want[i] for i in images]


def test_a_source_confirmed_for_no_figure_is_still_withheld(tmp_path):
    """Negative control: two unconfirmed figures of one source print no citation."""
    a = _tagged(tmp_path, 5, "10.1/u", confirmed=False)
    b = _tagged(tmp_path, 6, "10.1/u", confirmed=False)
    src = _deck(tmp_path, [a, b], "unc.pptx")

    report = deck.apply(src, tmp_path / "unc.out.pptx")

    assert report["entries"] == [UNCONFIRMED_ENTRY + "  (2 figures)"]


def test_allow_unconfirmed_prints_the_first_figure_s_record(tmp_path):
    """Under `allow_unconfirmed` every record is printable; the first one met is used."""
    a = _tagged(tmp_path, 7, "10.1/u", confirmed=False)
    b = _tagged(tmp_path, 8, "10.1/u", confirmed=False)
    src = _deck(tmp_path, [a, b], "allow.pptx")

    report = deck.apply(src, tmp_path / "allow.out.pptx", allow_unconfirmed=True)

    assert report["entries"] == ["[1] Cite 10.1/u  [UNCONFIRMED]  (2 figures)"]


@pytest.mark.parametrize("order", ["confirmed-first", "unconfirmed-first"])
def test_allow_unconfirmed_still_prefers_the_confirmed_figure_s_record(tmp_path, order):
    """Under the override too, a confirmed record is not printed as [UNCONFIRMED]."""
    unc = _tagged(tmp_path, 9, "10.1/m", confirmed=False)
    ok = _tagged(tmp_path, 10, "10.1/m", confirmed=True)
    images = [ok, unc] if order == "confirmed-first" else [unc, ok]
    src = _deck(tmp_path, images, f"m-{order}.pptx")

    report = deck.apply(src, tmp_path / f"m-{order}.out.pptx", allow_unconfirmed=True)

    assert report["entries"] == ["[1] Cite 10.1/m  (2 figures)"]
