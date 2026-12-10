"""`figcite apply`: the files it leaves beside the input and the report it prints.

The manifest `apply` writes is documented as `deck.cited.csv` / `.json` (the
README's "What `apply` writes"), named after the cited copy it describes. From
0.1.0 it was written to `deck.csv` / `deck.json` instead, over whatever the user
already kept under those names, and the run exited 0. `cmd_apply` worked out a
stem itself, `str(Path(out).with_suffix(""))`, and handed it to
`_write_manifest`, which treats what it is given as a path and replaces its
suffix: the stem's `.cited` was taken for that suffix and dropped. A deck kept
beside its data (`results.pptx` and `results.csv`) lost the data.

Nothing could notice, because no test ran `figcite apply` and looked at where
the files went. Issue #19's nightly mutation run left the default's two mutants
alive (the stem replaced by `None`), which is how it came up. So these tests run
the real command on a real deck and a real PDF, each with the user's own
`.csv` / `.json` already beside it, and compare the directory listing, those
files' bytes and the whole of stdout and stderr.

Reading stdout whole turned up the second defect. On a PDF the report named
the manifest's CSV and never its JSON, the half `figcite bib` reads, so the
JSON was written (over the user's `board.json`, before the fix above) without a
word. The deck branch has named both since 0.1.0; the PDF branch, added a day
later, printed only the first line. The mutants that replace that line's
values survived for the same reason the rest did: no test read the line.
"""

from __future__ import annotations

import json
import random

import fitz  # imported here, not first inside a test: its deprecation notice goes to stderr
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches

from figcite import cli, store
from figcite.provenance import Record, embed

DOI = "10.5555/figcite.apply.1"
CITE = "Okafor, N. & Lindqvist, B. (2021). Leaf venation under drought. Plant Cell 33: 101-118."
LICENSE = "https://creativecommons.org/licenses/by/4.0/"
REUSE = "reuse-ok-attribution-required"
CREDIT = f"[1] {CITE} https://doi.org/{DOI}  License: {LICENSE} ({REUSE})"

# What the user already keeps beside the deck. Neither is figcite's.
USER_CSV = b"sample,leaf_area_mm2\nA1,412.5\n"
USER_JSON = b'{"notes": "the user\'s own file"}\n'


def _figure(path, seed):
    """A structured picture: a flat one has a degenerate dhash and matches anything."""
    rng = random.Random(seed)
    im = Image.new("RGB", (520, 360), (250, 250, 248))
    d = ImageDraw.Draw(im)
    for _ in range(28):
        x0, y0 = rng.randrange(460), rng.randrange(300)
        w, h = rng.randrange(20, 90), rng.randrange(15, 70)
        col = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        shape = d.rectangle if rng.random() < 0.5 else d.ellipse
        shape([x0, y0, x0 + w, y0 + h], fill=col)
    im.save(path)
    return path


def _pictures(tmp_path):
    """One figure filed with a confirmed record, one figcite knows nothing about.

    They live in a folder of their own, so the folder the deck is in holds only
    what the test put there and what `apply` wrote.
    """
    figs = tmp_path / "figures"
    figs.mkdir()
    rec = Record(
        doi=DOI,
        citation=CITE,
        short_cite="Okafor & Lindqvist 2021",
        license_url=LICENSE,
        reuse=REUSE,
        source_kind="pdf-crop",
        confirmed=True,
    )
    filed = figs / "filed.png"
    store.put(embed(_figure(figs / "raw.png", 1), filed, rec))
    return filed, _figure(figs / "unsourced.png", 2)


def _beside_user_files(tmp_path, name):
    work = tmp_path / "work"
    work.mkdir()
    (work / f"{name}.csv").write_bytes(USER_CSV)
    (work / f"{name}.json").write_bytes(USER_JSON)
    return work


def _empty_cwd(tmp_path, monkeypatch):
    """Run from an empty folder, so a file written relative to it shows."""
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    return cwd


def _manifest_rows(path, where):
    """The run's own rows: (slide or page, credit number, DOI), in order."""
    rows = json.loads(path.read_text(encoding="utf-8"))
    return [(r[where], r["n"], r["record"] and r["record"]["doi"]) for r in rows]


def test_a_deck_gets_its_manifest_under_the_cited_copys_name(tmp_path, monkeypatch, capsys):
    filed, unsourced = _pictures(tmp_path)
    work = _beside_user_files(tmp_path, "talk")
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    for i, pic in enumerate((filed, unsourced)):
        slide.shapes.add_picture(str(pic), Inches(0.5), Inches(0.5 + 2.6 * i), width=Inches(3))
    prs.save(str(work / "talk.pptx"))
    cwd = _empty_cwd(tmp_path, monkeypatch)

    assert cli.main(["apply", str(work / "talk.pptx")]) == 0

    assert capsys.readouterr() == (
        f"wrote {work / 'talk.cited.pptx'}\n"
        "  2 picture(s), 1 credited, 1 unsourced\n"
        f"  manifest: {work / 'talk.cited.csv'}\n"
        f"            {work / 'talk.cited.json'}\n"
        f"  {CREDIT}\n"
        "  ⚠ 1 image(s) had no recorded source; the credits slide says so "
        "explicitly rather than hiding it\n",
        "",
    )
    assert sorted(p.name for p in work.iterdir()) == [
        "talk.cited.csv",
        "talk.cited.json",
        "talk.cited.pptx",
        "talk.csv",
        "talk.json",
        "talk.pptx",
    ]
    assert list(cwd.iterdir()) == []
    # The user's files are as they were; the manifest is this run's.
    assert (work / "talk.csv").read_bytes() == USER_CSV
    assert (work / "talk.json").read_bytes() == USER_JSON
    assert _manifest_rows(work / "talk.cited.json", "slide") == [(1, 1, DOI), (1, None, None)]


def test_a_pdf_gets_its_manifest_under_the_cited_copys_name(tmp_path, monkeypatch, capsys):
    """The README's own PDF example, `-o board.cited.pdf`, wrote board.csv and
    board.json; with no `-o` the default output name did the same."""
    filed, unsourced = _pictures(tmp_path)
    work = _beside_user_files(tmp_path, "board")
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    for i, pic in enumerate((filed, unsourced)):
        page.insert_image(fitz.Rect(60, 60 + 330 * i, 400, 290 + 330 * i), filename=str(pic))
    doc.save(str(work / "board.pdf"))
    doc.close()
    cwd = _empty_cwd(tmp_path, monkeypatch)

    assert cli.main(["apply", str(work / "board.pdf")]) == 0

    assert capsys.readouterr() == (
        f"wrote {work / 'board.cited.pdf'}\n"
        "  2 image(s), 1 credited, 1 unsourced\n"
        f"  manifest: {work / 'board.cited.csv'}\n"
        f"            {work / 'board.cited.json'}\n"
        f"  {CREDIT}\n",
        "",
    )
    assert sorted(p.name for p in work.iterdir()) == [
        "board.cited.csv",
        "board.cited.json",
        "board.cited.pdf",
        "board.csv",
        "board.json",
        "board.pdf",
    ]
    assert list(cwd.iterdir()) == []
    assert (work / "board.csv").read_bytes() == USER_CSV
    assert (work / "board.json").read_bytes() == USER_JSON
    assert _manifest_rows(work / "board.cited.json", "page") == [(1, 1, DOI), (1, None, None)]
