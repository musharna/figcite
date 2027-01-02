"""`deck.apply`: the summary it returns and the deck it writes, compared whole.

`apply` reads a .pptx, matches every picture to a record, and writes the cited
copy: alt text on every picture, a numbered caption under each credited one,
an "Image credits" slide listing each source once, and a note naming the
slides whose pictures have no source. It returns a summary that `figcite
apply` prints and (through `service.apply`) `/api/apply` returns.

mutmut run on the function alone left 42 of its 216 mutants alive; issue #19
lists the nightly run's survivors. The tests before these mostly read the
deck's text by substring, or a few keys of the summary. So nothing saw:

- the default `min_inches` replaced, or a picture exactly 1 inch on one side;
- a picture with no size read as one EMU instead of zero;
- an unsourced picture's alt-text title, or its description in another case;
- a scan that stopped at a slide's first unsourced picture;
- two records sharing a DOI, a citation, or only a short cite. Which one the
  credit is keyed on decides whether they share an entry;
- the number given to a second source, or the caption of a record with no
  short cite and a citation over 60 characters;
- the reuse verdict printed with no licence, or a credit's number in its
  caption's shape name;
- how many figures share an entry once two entries' counts differ;
- the missing-source note naming more than one slide, or the note printed
  when nothing is missing;
- an output folder two levels deep that does not exist yet;
- `manifest` when none was asked for;
- the manifest `apply` read, as against the one each match was handed.

So each test here compares complete values: the returned dict, every picture's
alt text and title, and every text shape on every slide. One deck holds a
case for each of those. The store is this test's private one, and every match
runs through the real matcher, so a picture is credited only if its bytes are
filed or carry a record. The cwd is `tmp_path`, so a stray write lands there.
"""

from __future__ import annotations

import dataclasses
import json
import random

from PIL import Image
from pptx import Presentation
from pptx.util import Emu, Inches

from figcite import deck, store
from figcite.provenance import Record, dhash_bytes, embed, sha256_bytes

DA = "10.5555/figcite.deck.apply.a"
CA = (
    "Moreau, L. & Tanaka, H. (2022). Stomatal density across an aridity gradient "
    "in wild tomato. New Phytol. 235: 44-59."
)
# The same paper, cited in another style: the credit is keyed on the DOI, so it
# shares an entry with CA's figure.
CA2 = "Moreau L, Tanaka H. Stomatal density across an aridity gradient. New Phytol 2022;235:44."
LA = "https://creativecommons.org/licenses/by/4.0/"
RA = "reuse-ok-attribution-required"
# No DOI and no short cite, so its caption is the citation's first 60 characters.
CB = (
    "Field notes of the Okavango survey team, plate 12: root architecture under "
    "seasonal flooding. Unpublished, 2019."
)
RB = "publisher"
DD = "10.5555/figcite.deck.apply.d"
CD = "Lindqvist, E. (2018). Guard cell turgor in drought. J. Exp. Bot. 69: 12-20."
LD = "https://creativecommons.org/licenses/by-nc/4.0/"
RD = "reuse-ok-noncommercial"

A = Record(
    doi=DA,
    citation=CA,
    short_cite="Moreau & Tanaka 2022",
    license_url=LA,
    reuse=RA,
    source_kind="pdf-crop",
    confirmed=True,
)
A2 = Record(
    doi=DA,
    citation=CA2,
    short_cite="Moreau and Tanaka (2022)",
    license_url=LA,
    reuse=RA,
    source_kind="download",
    confirmed=True,
)
B = Record(citation=CB, reuse=RB, source_kind="manual", confirmed=True)
# Own work: no DOI, no citation, only a short cite. Three figures, three images.
C = Record(short_cite="This work", source_kind="generated", confirmed=True)
D = Record(
    doi=DD,
    citation=CD,
    short_cite="Lindqvist 2018",
    license_url=LD,
    reuse=RD,
    source_kind="clipboard",
    confirmed=False,
)

UNSOURCED = (
    "Source not recorded (figcite found no provenance for this image).",
    "figcite: unsourced",
)
CAPTION_A = f"[1] Moreau & Tanaka 2022 · doi:{DA}"
WITHHELD = "SOURCE UNCONFIRMED — resolve with `figcite pending` before this deck leaves your hands"


SRC = "Source (figcite): "
WITHHELD_ALT = "unconfirmed, see `figcite pending`"


def _png(path, seed):
    """Random noise: every seed gives different bytes, so a different sha256."""
    rng = random.Random(seed)
    im = Image.new("RGB", (64, 48))
    im.putdata([tuple(rng.randrange(256) for _ in range(3)) for _ in range(64 * 48)])
    im.save(path)
    return path


def _filed(tmp_path, name, seed, rec):
    """An image whose bytes the store knows: it matches by sha256."""
    path = _png(tmp_path / name, seed)
    data = path.read_bytes()
    filed = dataclasses.replace(rec, sha256=sha256_bytes(data))
    store.put(filed)
    return path, filed


def _embedded(tmp_path, name, seed, rec):
    """An image carrying its own record and NOT filed: it matches by its metadata."""
    out = tmp_path / name
    embed(_png(tmp_path / f"raw-{name}", seed), out, rec)
    data = out.read_bytes()
    return out, dataclasses.replace(rec, sha256=sha256_bytes(data), dhash=dhash_bytes(data))


def _deck(tmp_path, slides, name="deck.pptx"):
    """slides: one list per slide of (shape name, image, left, top, w, h), inches."""
    prs = Presentation()
    for pics in slides:
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        for shape_name, img, left, top, w, h in pics:
            pic = slide.shapes.add_picture(
                str(img), Inches(left), Inches(top), width=Inches(w), height=Inches(h)
            )
            pic.name = shape_name
    path = tmp_path / name
    prs.save(str(path))
    return path


def _snapshot(path):
    """Every shape on every slide: a picture's alt text and title, a text box's text."""
    out = []
    for slide in Presentation(str(path)).slides:
        shapes = []
        for sh in slide.shapes:
            if deck._tag(sh) == "pic":
                c = sh._element.nvPicPr.cNvPr
                shapes.append(("pic", sh.name, c.get("descr"), c.get("title")))
            else:
                shapes.append(("text", sh.name, sh.text_frame.text))
        out.append(shapes)
    return out


def _row(slide, shape, how, n, rec):
    return {"slide": slide, "shape": shape, "matched_by": how, "n": n, "record": rec}


def _mixed_deck(tmp_path):
    """Three slides, a case for each thing `apply` decides. Returns (deck, records)."""
    p2, a = _embedded(tmp_path, "a.png", 1, A)
    p3, a2 = _filed(tmp_path, "a2.png", 2, A2)
    p4, b = _filed(tmp_path, "b.png", 3, B)
    p5, b2 = _filed(tmp_path, "b2.png", 4, B)
    p9, c = _filed(tmp_path, "c.png", 5, C)
    p10, c2 = _filed(tmp_path, "c2.png", 6, C)
    p11, c3 = _filed(tmp_path, "c3.png", 7, C)
    p12, d = _filed(tmp_path, "d.png", 8, D)
    u = [_png(tmp_path / f"u{i}.png", 100 + i) for i in range(6)]
    path = _deck(
        tmp_path,
        [
            [
                # Unsourced and FIRST on its slide, so the credited picture after
                # it is reached only if the scan goes on. Wide and short: substantive.
                ("P1", u[0], 0.5, 0.5, 3.0, 0.5),
                ("P2", p2, 0.5, 1.5, 3.0, 2.0),
            ],
            [
                ("P3", p3, 0.5, 0.5, 3.0, 2.0),
                ("P4", p4, 5.0, 0.5, 3.0, 2.0),
                ("P5", p5, 0.5, 3.5, 3.0, 2.0),
                ("P6", u[1], 5.0, 3.5, 0.5, 3.0),  # narrow and tall: substantive
                ("P7", u[2], 6.0, 3.5, 0.5, 0.5),  # under an inch both ways: decorative
                ("P8", u[3], 7.0, 3.5, 1.5, 1.5),  # under 2 inches, over the default 1
            ],
            [
                ("P9", p9, 0.5, 0.5, 2.0, 2.0),
                ("P10", p10, 3.0, 0.5, 2.0, 2.0),
                ("P11", p11, 5.5, 0.5, 2.0, 2.0),
                ("P12", p12, 0.5, 3.5, 2.0, 2.0),
                ("P13", u[4], 3.0, 3.5, 1.0, 0.5),  # exactly an inch wide: substantive
                ("P14", u[5], 5.0, 3.5, 0.5, 1.0),  # exactly an inch tall: substantive
            ],
        ],
    )
    return path, (a, a2, b, b2, c, c2, c3, d)


def test_a_mixed_deck_under_the_defaults(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    src, (a, a2, b, b2, c, c2, c3, d) = _mixed_deck(tmp_path)
    out = tmp_path / "deck.cited.pptx"

    summary = deck.apply(src, out)

    entries = [
        f"[1] {CA} https://doi.org/{DA}  License: {LA} ({RA})  (2 figures)",
        f"[2] {CB}  Reuse: {RB}  (2 figures)",
        "[3] This work  (3 figures)",
        f"[4] {WITHHELD}",
    ]
    assert summary == {
        "out": str(out),
        "pictures": 14,
        "cited": 4,
        "unsourced": 5,
        "removed_prior_figcite_shapes": 0,
        "manifest": None,
        "entries": entries,
        "rows": [
            _row(1, "P1", "no match", None, None),
            _row(1, "P2", "embedded-metadata", 1, a),
            _row(2, "P3", "manifest-sha256", 1, a2),
            _row(2, "P4", "manifest-sha256", 2, b),
            _row(2, "P5", "manifest-sha256", 2, b2),
            _row(2, "P6", "no match", None, None),
            _row(2, "P7", "no match", None, None),
            _row(2, "P8", "no match", None, None),
            _row(3, "P9", "manifest-sha256", 3, c),
            _row(3, "P10", "manifest-sha256", 3, c2),
            _row(3, "P11", "manifest-sha256", 3, c3),
            _row(3, "P12", "manifest-sha256", 4, d),
            _row(3, "P13", "no match", None, None),
            _row(3, "P14", "no match", None, None),
        ],
    }
    note = "⚠ 5 image(s) on slide(s) 1, 2, 3 have no recorded source."
    lic_a = f" License: {LA} ({RA})"
    assert (
        _snapshot(out)
        == [
            [
                ("pic", "P1", *UNSOURCED),
                ("pic", "P2", f"{SRC}{CA} https://doi.org/{DA}{lic_a}", "figcite [1]"),
                ("text", "figcite-caption-1", CAPTION_A),
            ],
            [
                # The caption is the picture's own record; the entry is the first's.
                ("pic", "P3", f"{SRC}{CA2} https://doi.org/{DA}{lic_a}", "figcite [1]"),
                ("pic", "P4", SRC + CB, "figcite [2]"),
                ("pic", "P5", SRC + CB, "figcite [2]"),
                ("pic", "P6", *UNSOURCED),
                ("pic", "P7", "u2.png", None),  # decorative: left as python-pptx wrote it
                ("pic", "P8", *UNSOURCED),
                ("text", "figcite-caption-1", f"[1] Moreau and Tanaka (2022) · doi:{DA}"),
                ("text", "figcite-caption-2", f"[2] {CB[:60]}"),
                ("text", "figcite-caption-2", f"[2] {CB[:60]}"),
            ],
            [
                ("pic", "P9", SRC + "This work", "figcite [3]"),
                ("pic", "P10", SRC + "This work", "figcite [3]"),
                ("pic", "P11", SRC + "This work", "figcite [3]"),
                ("pic", "P12", SRC + WITHHELD_ALT, "figcite [4]"),
                ("pic", "P13", *UNSOURCED),
                ("pic", "P14", *UNSOURCED),
                # Own work gets no caption by default; the unconfirmed guess is withheld.
                ("text", "figcite-caption-4", "[4] source unconfirmed"),
            ],
            [
                ("text", "figcite-credits-marker-0", "Image credits"),
                ("text", "figcite-credits-marker-body-0", "\n".join([*entries, note])),
            ],
        ]
    )
    # The cited copy went where it was asked to, and nowhere else.
    assert sorted(p.name for p in tmp_path.iterdir() if p.suffix == ".pptx") == [
        "deck.cited.pptx",
        "deck.pptx",
    ]
    assert not (tmp_path / "None").exists()


def _small_deck(tmp_path):
    pa, a = _filed(tmp_path, "a.png", 1, A)
    pc, c = _filed(tmp_path, "c.png", 5, C)
    pd, d = _filed(tmp_path, "d.png", 8, D)
    u0 = _png(tmp_path / "u0.png", 100)
    u1 = _png(tmp_path / "u1.png", 101)
    path = _deck(
        tmp_path,
        [
            [
                ("A", pa, 0.5, 0.5, 3.0, 2.0),
                ("C", pc, 4.0, 0.5, 2.0, 2.0),
                ("D", pd, 0.5, 3.5, 2.0, 2.0),
                ("U-half", u0, 4.0, 3.5, 0.5, 0.5),  # over a quarter inch both ways
                ("U-fifth", u1, 5.0, 3.5, 0.2, 0.2),  # under it both ways
            ]
        ],
    )
    return path, (a, c, d)


SMALL_ALT = [
    ("pic", "A", f"{SRC}{CA} https://doi.org/{DA} License: {LA} ({RA})", "figcite [1]"),
    ("pic", "C", SRC + "This work", "figcite [2]"),
    ("pic", "D", SRC + WITHHELD_ALT, "figcite [3]"),
]
# The guess in full, which only `--allow-unconfirmed` writes.
GUESS_ALT = f"{SRC}{CD} https://doi.org/{DD}  [UNCONFIRMED] License: {LD} ({RD})"


def test_every_setting_turned_the_other_way(tmp_path, monkeypatch):
    """Own work captioned, the guess printed, a quarter inch, a manifest, a new folder."""
    monkeypatch.chdir(tmp_path)
    src, (a, c, d) = _small_deck(tmp_path)
    out = tmp_path / "new" / "nested" / "deck.cited.pptx"  # neither folder exists yet

    summary = deck.apply(
        src,
        out,
        captions=True,
        credits=True,
        caption_own_work=True,
        manifest_path=out,
        allow_unconfirmed=True,
        min_inches=0.25,
    )

    entries = [
        f"[1] {CA} https://doi.org/{DA}  License: {LA} ({RA})",
        "[2] This work",
        f"[3] {CD} https://doi.org/{DD}  [UNCONFIRMED]  License: {LD} ({RD})",
    ]
    rows = [
        _row(1, "A", "manifest-sha256", 1, a),
        _row(1, "C", "manifest-sha256", 2, c),
        _row(1, "D", "manifest-sha256", 3, d),
        _row(1, "U-half", "no match", None, None),
        _row(1, "U-fifth", "no match", None, None),
    ]
    stem = tmp_path / "new" / "nested" / "deck.cited"
    assert summary == {
        "out": str(out),
        "pictures": 5,
        "cited": 3,
        "unsourced": 1,
        "removed_prior_figcite_shapes": 0,
        "manifest": {"csv": f"{stem}.csv", "json": f"{stem}.json"},
        "entries": entries,
        "rows": rows,
    }
    assert _snapshot(out) == [
        [
            *SMALL_ALT[:2],
            ("pic", "D", GUESS_ALT, "figcite [3]"),
            ("pic", "U-half", *UNSOURCED),
            ("pic", "U-fifth", "u1.png", None),
            ("text", "figcite-caption-1", CAPTION_A),
            ("text", "figcite-caption-2", "[2] This work"),
            ("text", "figcite-caption-3", f"[3] Lindqvist 2018 · doi:{DD}"),
        ],
        [
            ("text", "figcite-credits-marker-0", "Image credits"),
            (
                "text",
                "figcite-credits-marker-body-0",
                "\n".join([*entries, "⚠ 1 image(s) on slide(s) 1 have no recorded source."]),
            ),
        ],
    ]
    # The manifest holds the rows `apply` returned, record and all.
    written = json.loads((stem.parent / "deck.cited.json").read_text(encoding="utf-8"))
    assert written == [
        {**r, "record": dataclasses.asdict(r["record"]) if r["record"] else None} for r in rows
    ]


def test_no_captions_and_no_credits_still_write_the_alt_text(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    src, (a, c, d) = _small_deck(tmp_path)
    out = tmp_path / "deck.cited.pptx"

    summary = deck.apply(src, out, captions=False, credits=False)

    assert summary == {
        "out": str(out),
        "pictures": 5,
        "cited": 3,
        "unsourced": 0,
        "removed_prior_figcite_shapes": 0,
        "manifest": None,
        "entries": [
            f"[1] {CA} https://doi.org/{DA}  License: {LA} ({RA})",
            "[2] This work",
            f"[3] {WITHHELD}",
        ],
        "rows": [
            _row(1, "A", "manifest-sha256", 1, a),
            _row(1, "C", "manifest-sha256", 2, c),
            _row(1, "D", "manifest-sha256", 3, d),
            _row(1, "U-half", "no match", None, None),
            _row(1, "U-fifth", "no match", None, None),
        ],
    }
    # No caption on any picture, own work or not, and no credits slide.
    assert _snapshot(out) == [
        [
            *SMALL_ALT,
            ("pic", "U-half", "u0.png", None),
            ("pic", "U-fifth", "u1.png", None),
        ]
    ]


def test_applying_to_a_cited_copy_replaces_what_the_first_run_wrote(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    src, _ = _small_deck(tmp_path)
    once = tmp_path / "once.pptx"
    twice = tmp_path / "twice.pptx"

    first = deck.apply(src, once)
    second = deck.apply(once, twice)

    # Two captions (own work gets none) and one credits slide were taken out.
    assert (first["removed_prior_figcite_shapes"], second["removed_prior_figcite_shapes"]) == (0, 3)
    assert {
        k: v for k, v in second.items() if k not in ("out", "removed_prior_figcite_shapes")
    } == {k: v for k, v in first.items() if k not in ("out", "removed_prior_figcite_shapes")}
    # Nothing here is unsourced (both small pictures are decorative under the
    # default inch), so the credits slide carries no note at all.
    assert _snapshot(once) == [
        [
            *SMALL_ALT,
            ("pic", "U-half", "u0.png", None),
            ("pic", "U-fifth", "u1.png", None),
            ("text", "figcite-caption-1", CAPTION_A),
            ("text", "figcite-caption-3", "[3] source unconfirmed"),
        ],
        [
            ("text", "figcite-credits-marker-0", "Image credits"),
            ("text", "figcite-credits-marker-body-0", "\n".join(first["entries"])),
        ],
    ]
    assert first["entries"] == [
        f"[1] {CA} https://doi.org/{DA}  License: {LA} ({RA})",
        "[2] This work",
        f"[3] {WITHHELD}",
    ]
    assert _snapshot(twice) == _snapshot(once)


def test_every_match_is_handed_the_one_manifest_read_at_the_start(tmp_path, monkeypatch):
    """One snapshot of the store for the whole deck, not a re-read per picture."""
    monkeypatch.chdir(tmp_path)
    src, (a, c, d) = _small_deck(tmp_path)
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

    summary = deck.apply(src, tmp_path / "out.pptx")

    assert reads[0] == {a.sha256: a, c.sha256: c, d.sha256: d}
    assert [(name, m is reads[0], fd) for name, m, fd in handed] == [
        ("A", True, 6),
        ("C", True, 6),
        ("D", True, 6),
        ("U-half", True, 6),
        ("U-fifth", True, 6),
    ]
    assert [(r["shape"], r["n"], r["matched_by"]) for r in summary["rows"]] == [
        ("A", 1, "manifest-sha256"),
        ("C", 2, "manifest-sha256"),
        ("D", 3, "manifest-sha256"),
        ("U-half", None, "no match"),
        ("U-fifth", None, "no match"),
    ]


def test_a_picture_with_no_size_counts_as_zero_inches(tmp_path, monkeypatch):
    """`min_inches` a millionth of an inch: under it only a picture of no size at all.

    A picture can carry no `a:xfrm`, and python-pptx then reports its width and
    height as None. One EMU is 1/914400 of an inch, just over the threshold.
    """
    monkeypatch.chdir(tmp_path)
    u0 = _png(tmp_path / "u0.png", 100)
    u1 = _png(tmp_path / "u1.png", 101)
    src = _deck(tmp_path, [[("sizeless", u0, 0, 0, 1, 1), ("one-emu", u1, 1, 1, 1, 1)]])
    prs = Presentation(str(src))
    sizeless, one_emu = prs.slides[0].shapes
    sizeless._element.spPr.remove(sizeless._element.spPr.xfrm)
    one_emu.width = one_emu.height = Emu(1)
    prs.save(str(src))
    assert [(p.width, p.height) for p in Presentation(str(src)).slides[0].shapes] == [
        (None, None),
        (1, 1),
    ]
    out = tmp_path / "out.pptx"

    summary = deck.apply(src, out, credits=False, min_inches=1e-6)

    assert (summary["unsourced"], summary["rows"]) == (
        1,
        [
            _row(1, "sizeless", "no match", None, None),
            _row(1, "one-emu", "no match", None, None),
        ],
    )
    assert _snapshot(out) == [[("pic", "sizeless", "u0.png", None), ("pic", "one-emu", *UNSOURCED)]]
