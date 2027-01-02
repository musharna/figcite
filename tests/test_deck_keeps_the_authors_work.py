"""`figcite apply` adds to a deck: no slide and no alt text of the author's is lost.

Every deck here is written, credited and read back through python-pptx, and
the saved file's own part names are counted.
"""

from __future__ import annotations

import random
import zipfile
from collections import Counter

import pytest
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from figcite import deck, store
from figcite.provenance import Record

CITATION = "Moreau, L. (2022). Stomata. New Phytol."
SOURCE = f"{CITATION} https://doi.org/10.5555/a"
CREDIT = f"Source (figcite): {SOURCE}"
NO_SOURCE = "Source not recorded (figcite found no provenance for this image)."


@pytest.fixture(autouse=True)
def own_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA_DIR", tmp_path / "home")
    monkeypatch.setattr(store, "MANIFEST", tmp_path / "home" / "manifest.jsonl")
    monkeypatch.setattr(store, "LIBRARY", tmp_path / "home" / "library")


def _figure(path, seed):
    rng = random.Random(seed)
    im = Image.new("RGB", (12, 12))
    im.putdata([tuple(rng.randrange(256) for _ in range(3)) for _ in range(144)])
    im.resize((240, 240), Image.Resampling.NEAREST).save(path)
    return path


def _filed(path, seed, **kw):
    rec = Record(**{"citation": CITATION, "doi": "10.5555/a", "confirmed": True, **kw})
    store.register_existing(_figure(path, seed), rec)
    return path


def _deck(path, *pictures):
    """One titled slide per picture."""
    prs = Presentation()
    for i, picture in enumerate(pictures, 1):
        slide = prs.slides.add_slide(prs.slide_layouts[5])
        slide.shapes.title.text = f"Slide {i}"
        slide.shapes.add_picture(str(picture), Inches(1), Inches(2), Inches(4))
    prs.save(str(path))
    return path


def _titles(path):
    return [
        next(s.text_frame.text for s in slide.shapes if s.has_text_frame and s.text_frame.text)
        for slide in Presentation(str(path)).slides
    ]


def _repeated_parts(path):
    with zipfile.ZipFile(path) as z:
        return [name for name, n in Counter(z.namelist()).items() if n > 1]


# ------------------------------------------------------------------ slides


@pytest.mark.parametrize("position", [0, 1, 3], ids=["first", "second", "last"])
@pytest.mark.parametrize("linked", [False, True], ids=["plain", "linked"])
def test_a_second_run_loses_no_slide_wherever_the_credits_were_moved(tmp_path, position, linked):
    """With a closing slide after the credits, the second run wrote two slides
    under one name, and one of them was gone when the deck was reopened."""
    fig = _filed(tmp_path / "a.png", 1)
    once = tmp_path / "once.pptx"
    deck.apply(_deck(tmp_path / "deck.pptx", fig, fig, fig), once)
    assert _titles(once) == ["Slide 1", "Slide 2", "Slide 3", "Image credits"]

    prs = Presentation(str(once))
    slides = list(prs.slides)
    if linked:  # a "see credits" link keeps the old slide's part in the file
        slides[0].shapes.title.click_action.target_slide = slides[3]
    ids = prs.slides._sldIdLst
    moved = ids[3]
    ids.remove(moved)
    ids.insert(position, moved)
    prs.save(str(once))

    for n in (2, 3):  # and the deck it writes can be credited again
        again = tmp_path / f"run{n}.pptx"
        deck.apply(once, again)
        assert _titles(again) == ["Slide 1", "Slide 2", "Slide 3", "Image credits"]
        assert _repeated_parts(again) == []
        once = again


# ---------------------------------------------------------------- alt text


def _alt(path):
    """(description, title) of the first picture."""
    (pic, _) = next(iter(deck.iter_pictures(Presentation(str(path)).slides[0])))
    c = deck._cnvpr(pic)
    return c.get("descr"), c.get("title")


def _set_alt(path, descr, title=None):
    prs = Presentation(str(path))
    (pic, _) = next(iter(deck.iter_pictures(prs.slides[0])))
    c = deck._cnvpr(pic)
    c.set("descr", descr)
    if title is not None:
        c.set("title", title)
    prs.save(str(path))
    return path


OWN = "Bar chart: roots are longer in the mutant than in the wild type."


def test_the_authors_description_is_kept_before_the_credit(tmp_path):
    """It was replaced by the citation: a blind reader lost what the figure shows."""
    src = _deck(tmp_path / "deck.pptx", _filed(tmp_path / "a.png", 1))
    out = tmp_path / "out.pptx"

    # python-pptx, like PowerPoint, fills in the file's name; nobody wrote it.
    assert _alt(src) == ("a.png", None)
    deck.apply(src, out)
    assert _alt(out) == (CREDIT, "figcite [1]")

    deck.apply(_set_alt(src, OWN), out)
    assert _alt(out) == (f"{OWN} — {CREDIT}", "figcite [1]")
    deck.apply(out, tmp_path / "again.pptx")
    assert _alt(tmp_path / "again.pptx") == (f"{OWN} — {CREDIT}", "figcite [1]")

    deck.apply(_set_alt(src, OWN, "Figure 2"), out)
    assert _alt(out) == (f"{OWN} — {CREDIT}", "Figure 2")


def test_a_described_picture_with_no_source_keeps_its_words_alone(tmp_path):
    src = _deck(tmp_path / "deck.pptx", _figure(tmp_path / "u.png", 2))
    out = tmp_path / "out.pptx"
    deck.apply(src, out)
    assert _alt(out) == (NO_SOURCE, "figcite: unsourced")
    deck.apply(out, tmp_path / "again.pptx")
    assert _alt(tmp_path / "again.pptx") == (NO_SOURCE, "figcite: unsourced")

    deck.apply(_set_alt(src, OWN), out)
    assert _alt(out) == (OWN, None)


@pytest.mark.parametrize(
    "record",
    [
        {},
        {"license_url": "https://creativecommons.org/licenses/by/4.0/", "reuse": "reuse-ok"},
        {"doi": None},
        {"adapted_from": "10.5555/first"},
        {"citation": "This work", "doi": None, "source_kind": "generated"},
    ],
    ids=["doi", "license", "citation-only", "adapted", "own-work"],
)
def test_what_an_older_figcite_wrote_is_replaced_not_taken_for_the_authors(tmp_path, record):
    """A deck credited by figcite 0.2.2 or older holds the bare source there."""
    src = _deck(tmp_path / "deck.pptx", _filed(tmp_path / "a.png", 1, **record))
    (rec,) = store.all_records().values()
    source = rec.display()
    if rec.license_url:
        source += f" License: {rec.license_url} ({rec.reuse})"
    out = tmp_path / "out.pptx"

    for old in (
        source,
        NO_SOURCE,
        "Old, A. (1999). Wrong guess. https://doi.org/10.5555/w  [UNCONFIRMED]",
    ):
        deck.apply(_set_alt(src, old, "figcite [4]"), out)
        assert _alt(out) == (f"Source (figcite): {source}", "figcite [1]"), old

    # Typed over the credit since: the title is figcite's, the words are not.
    deck.apply(_set_alt(src, OWN, "figcite [4]"), out)
    assert _alt(out) == (f"{OWN} — Source (figcite): {source}", "figcite [1]")


def test_the_alt_text_of_a_guess_names_no_paper_unless_asked(tmp_path):
    """Captions and credits withheld a guess; the alt text named it."""
    src = _deck(tmp_path / "deck.pptx", _filed(tmp_path / "a.png", 1, confirmed=False))
    out = tmp_path / "out.pptx"

    deck.apply(src, out)
    assert _alt(out)[0] == "Source (figcite): unconfirmed, see `figcite pending`"
    deck.apply(src, out, allow_unconfirmed=True)
    assert _alt(out)[0] == f"{CREDIT}  [UNCONFIRMED]"
