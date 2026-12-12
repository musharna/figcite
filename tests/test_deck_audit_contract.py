"""`deck.audit`: the report on a .pptx, compared whole.

`audit` opens a deck, matches every picture on every slide (inside groups too)
to a record, and returns a report: one row per picture and four tallies.
`figcite audit` prints it, `figcite bib` reads the records out of its rows, and
`service.audit` reshapes it into what `/api/audit` returns and the deck screen
draws.

mutmut run on the function alone left 18 of its 85 mutants alive; issue #19
lists the nightly run's survivors. The tests before these read a tally or one
field of one row, over decks of one slide, so nothing saw:

- the default `min_inches` replaced (1.0 -> 2.0);
- a picture with no size read as one EMU instead of zero;
- `size_in` rounded to three places, or to none, or under another key;
- `alt_text` under another key;
- each match handed no manifest, so the matcher re-reads the store once per
  picture instead of once per deck.

So each test here compares complete values: the returned dict, and every call
`audit` makes to the matcher. The store is this test's private one, and every
match runs through the real matcher, so a picture is credited only if its
bytes are filed or carry a record.
"""

from __future__ import annotations

import dataclasses
import random

from PIL import Image
from pptx import Presentation
from pptx.util import Emu, Inches

from figcite import deck, store
from figcite.provenance import Record, dhash_bytes, embed, sha256_bytes

# Confirmed, filed: matched by its sha256.
FILED = Record(
    doi="10.5555/figcite.deck.audit.filed",
    citation="Moreau, L. & Tanaka, H. (2022). Stomatal density. New Phytol. 235: 44-59.",
    short_cite="Moreau & Tanaka 2022",
    source_kind="pdf-crop",
    confirmed=True,
)
# Unconfirmed, filed: a machine's guess.
GUESSED = Record(
    doi="10.5555/figcite.deck.audit.guessed",
    citation="Lindqvist, E. (2018). Guard cell turgor in drought. J. Exp. Bot. 69: 12-20.",
    short_cite="Lindqvist 2018",
    source_kind="clipboard",
    confirmed=False,
)
# Unconfirmed, carried in the image's own bytes and never filed.
CARRIED = Record(
    doi="10.5555/figcite.deck.audit.carried",
    citation="Okafor, N. (2019). Root architecture under flooding. Plant Cell 31: 88-97.",
    short_cite="Okafor 2019",
    source_kind="download",
    confirmed=False,
)


def _png(path, seed, size=(64, 48)):
    """Random noise: every seed gives different bytes, a different sha256 and dhash."""
    rng = random.Random(seed)
    im = Image.new("RGB", size)
    im.putdata([tuple(rng.randrange(256) for _ in range(3)) for _ in range(size[0] * size[1])])
    im.save(path)
    return path


def _filed(tmp_path, name, seed, rec):
    path = _png(tmp_path / name, seed)
    filed = dataclasses.replace(rec, sha256=sha256_bytes(path.read_bytes()))
    store.put(filed)
    return path, filed


def _embedded(tmp_path, name, seed, rec):
    out = tmp_path / name
    embed(_png(tmp_path / f"raw-{name}", seed), out, rec)
    data = out.read_bytes()
    return out, dataclasses.replace(rec, sha256=sha256_bytes(data), dhash=dhash_bytes(data))


def _deck(tmp_path, slides, name="deck.pptx"):
    """slides: one list per slide of (shape name, image, w, h), each in EMU."""
    prs = Presentation()
    for pics in slides:
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        for i, (shape_name, img, w, h) in enumerate(pics):
            pic = slide.shapes.add_picture(str(img), Inches(0.2 + i), Inches(0.2), Emu(w), Emu(h))
            pic.name = shape_name
    path = tmp_path / name
    prs.save(str(path))
    return path


def _row(slide, shape, size_in, decorative, how, rec, alt):
    return {
        "slide": slide,
        "shape": shape,
        "size_in": size_in,
        "decorative": decorative,
        "matched_by": how,
        "record": rec,
        "alt_text": alt,
    }


INCH = 914400


def test_a_deck_of_three_slides_compared_whole(tmp_path):
    """Slide numbers from 1, a size with a third decimal, every kind of match.

    Tallies are asymmetric (5 pictures, 3 tagged, 2 unconfirmed, 1 substantive
    and unsourced), so no tally can be read from the wrong list or the
    complement of the right one and come out the same.
    """
    pf, filed = _filed(tmp_path, "filed.png", 1, FILED)
    pg, guessed = _filed(tmp_path, "guessed.png", 2, GUESSED)
    pc, carried = _embedded(tmp_path, "carried.png", 3, CARRIED)
    u0 = _png(tmp_path / "u0.png", 100)
    u1 = _png(tmp_path / "u1.png", 101)
    path = _deck(
        tmp_path,
        [
            # 1239000 EMU is 1.354987... inches: 1.35 to two places, 1.355 to
            # three, 1 to none. A width and a height of it, so each rounding is seen.
            [("Filed", pf, 1239000, 2 * INCH), ("Bare", u0, 3 * INCH // 2, INCH // 2)],
            [],
            [
                ("Guessed", pg, 3 * INCH, 1239000),
                ("Carried", pc, 2 * INCH, 3 * INCH),
                ("Icon", u1, INCH // 2, INCH // 4),
            ],
        ],
    )

    rep = deck.audit(path, min_inches=1.0)

    assert rep == {
        "pptx": str(path),
        "pictures": 5,
        "tagged": 3,
        "unconfirmed": 2,
        "untagged_substantive": 1,
        "rows": [
            _row(1, "Filed", [1.35, 2.0], False, "manifest-sha256", filed, "filed.png"),
            _row(1, "Bare", [1.5, 0.5], False, "no match", None, "u0.png"),
            _row(3, "Guessed", [3.0, 1.35], False, "manifest-sha256", guessed, "guessed.png"),
            _row(3, "Carried", [2.0, 3.0], False, "embedded-metadata", carried, "carried.png"),
            _row(3, "Icon", [0.5, 0.25], True, "no match", None, "u1.png"),
        ],
    }


def test_the_default_threshold_is_one_inch(tmp_path):
    """Called with no `min_inches`, as `figcite bib` calls it.

    1.5 inches both ways is over the default and under 2; 0.99 is under 1. A
    second call with `min_inches=2.0` is the control that the argument is read
    at all.
    """
    u0 = _png(tmp_path / "u0.png", 100)
    u1 = _png(tmp_path / "u1.png", 101)
    path = _deck(
        tmp_path, [[("Mid", u0, 3 * INCH // 2, 3 * INCH // 2), ("Small", u1, 905256, 905256)]]
    )

    default = deck.audit(path)
    two = deck.audit(path, min_inches=2.0)

    assert default == {
        "pptx": str(path),
        "pictures": 2,
        "tagged": 0,
        "unconfirmed": 0,
        "untagged_substantive": 1,
        "rows": [
            _row(1, "Mid", [1.5, 1.5], False, "no match", None, "u0.png"),
            _row(1, "Small", [0.99, 0.99], True, "no match", None, "u1.png"),
        ],
    }
    assert two == {
        **default,
        "untagged_substantive": 0,
        "rows": [
            _row(1, "Mid", [1.5, 1.5], True, "no match", None, "u0.png"),
            _row(1, "Small", [0.99, 0.99], True, "no match", None, "u1.png"),
        ],
    }


def test_a_picture_with_no_size_counts_as_zero_inches(tmp_path):
    """`min_inches` a millionth of an inch: under it only a picture of no size at all.

    A picture can carry no `a:xfrm`, and python-pptx then reports its width and
    height as None. One EMU is 1/914400 of an inch, just over the threshold.
    """
    u0 = _png(tmp_path / "u0.png", 100)
    u1 = _png(tmp_path / "u1.png", 101)
    path = _deck(tmp_path, [[("sizeless", u0, INCH, INCH), ("one-emu", u1, INCH, INCH)]])
    prs = Presentation(str(path))
    sizeless, one_emu = prs.slides[0].shapes
    sizeless._element.spPr.remove(sizeless._element.spPr.xfrm)
    one_emu.width = one_emu.height = Emu(1)
    prs.save(str(path))
    assert [(p.width, p.height) for p in Presentation(str(path)).slides[0].shapes] == [
        (None, None),
        (1, 1),
    ]

    rep = deck.audit(path, min_inches=1e-6)

    assert rep == {
        "pptx": str(path),
        "pictures": 2,
        "tagged": 0,
        "unconfirmed": 0,
        "untagged_substantive": 1,
        "rows": [
            _row(1, "sizeless", [0.0, 0.0], True, "no match", None, "u0.png"),
            _row(1, "one-emu", [0.0, 0.0], False, "no match", None, "u1.png"),
        ],
    }


def test_every_match_is_handed_the_one_manifest_read_at_the_start(tmp_path, monkeypatch):
    """One snapshot of the store for the whole deck, not a re-read per picture."""
    pf, filed = _filed(tmp_path, "filed.png", 1, FILED)
    pg, guessed = _filed(tmp_path, "guessed.png", 2, GUESSED)
    u0 = _png(tmp_path / "u0.png", 100)
    path = _deck(
        tmp_path,
        [[("Filed", pf, INCH, INCH)], [("Guessed", pg, INCH, INCH), ("Bare", u0, INCH, INCH)]],
    )
    reads: list[dict] = []
    real_all_records = store.all_records

    def all_records():
        got = real_all_records()
        reads.append(got)
        return got

    handed: list[tuple] = []
    real_match = deck.match_picture

    def match_picture(shape, manifest=None, fuzzy_distance=6):
        handed.append((shape.name, manifest, fuzzy_distance))
        return real_match(shape, manifest, fuzzy_distance)

    monkeypatch.setattr(store, "all_records", all_records)
    monkeypatch.setattr(deck, "match_picture", match_picture)

    rep = deck.audit(path)

    # The fuzzy search an unmatched picture falls back to reads the store
    # itself, so only the first read is `audit`'s.
    assert reads[0] == {filed.sha256: filed, guessed.sha256: guessed}
    assert [(name, m is reads[0], fd) for name, m, fd in handed] == [
        ("Filed", True, 6),
        ("Guessed", True, 6),
        ("Bare", True, 6),
    ]
    assert [(r["slide"], r["shape"], r["matched_by"], r["record"]) for r in rep["rows"]] == [
        (1, "Filed", "manifest-sha256", filed),
        (2, "Guessed", "manifest-sha256", guessed),
        (2, "Bare", "no match", None),
    ]
