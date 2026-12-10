"""`figcite apply`: the call it makes, the files it leaves and the report it
prints, each asserted whole.

`cmd_apply` turns its command line into one call of `deck.apply` or
`pdfdeck.apply`, decides where the cited copy and its manifest go, and prints
what was written. Issue #19's nightly mutation run left 49 of its 127 mutants
alive. Its only tests (`test_cli_negated_flags.py`) checked the polarity of
three settings through a stand-in that ignored the paths it was handed and
answered with an empty report. So nothing could see a PDF sent to the deck
code, an input or output path replaced by `None`, a default output named
`None.cited.pdf`, `caption_own_work`, `allow_unconfirmed` or `min_inches`
replaced by `None` or not passed at all, or a printed line replaced by `None`.
Here the call is compared whole (which `apply`, its arguments, every keyword),
so are stdout and stderr, and two tests run the real command on a real deck
and a real PDF and compare the folder it leaves.

Two of the survivors were defects, fixed alongside this file.

The manifest `apply` writes is documented as `deck.cited.csv` / `.json` (the
README's "What `apply` writes"), named after the cited copy it describes. From
0.1.0 it was written to `deck.csv` / `deck.json` instead, over whatever the user
already kept under those names, and the run exited 0. `cmd_apply` worked out a
stem itself, `str(Path(out).with_suffix(""))`, and handed it to
`_write_manifest`, which treats what it is given as a path and replaces its
suffix: the stem's `.cited` was taken for that suffix and dropped. A deck kept
beside its data (`results.pptx` and `results.csv`) lost the data. The two
mutants that replaced that stem with `None` lived because no test looked at
where the files went; the real runs below do, with the user's own `.csv` /
`.json` already beside the input.

On a PDF the report named the manifest's CSV and never its JSON, the half
`figcite bib` reads, so the JSON was written (over the user's `board.json`,
before the fix above) without a word. The deck branch has named both since
0.1.0; the PDF branch, added the next day, printed only the first line. The
mutants that blank or rename that line's values lived for the same reason as
the rest: no test read the line.
"""

from __future__ import annotations

import json
import random

import fitz  # here, not first inside a test: importing it prints a notice on stdout
import pytest
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches

from figcite import cli, deck, pdfdeck, store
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


# --- the call: which `apply`, and everything it is handed --------------------

# What `figcite apply <file>` asks for when it is given no options.
DEFAULTS = {
    "captions": True,
    "credits": True,
    "caption_own_work": False,
    "allow_unconfirmed": False,
    "min_inches": 1.0,
}
EMPTY = {"pictures": 0, "cited": 0, "unsourced": 0, "manifest": None, "entries": []}
FORMATS = pytest.mark.parametrize(
    "src, impl, out",
    [("talk.pptx", "deck", "talk.cited.pptx"), ("board.pdf", "pdfdeck", "board.cited.pdf")],
    ids=["pptx", "pdf"],
)


@pytest.fixture
def answer(monkeypatch):
    """Replace both `apply`s with one that records its whole call and answers
    with the report it is given, `out` set to the output path it was handed,
    as the real ones set it.

    Patched on the modules, because `cmd_apply` imports each inside the
    function. The report holds only the keys `cmd_apply` reads; the real runs
    above check those keys against what the real `apply`s return.
    """
    calls = []

    def _answer(report):
        def _recorder(impl):
            def _apply(*args, **kwargs):
                calls.append((impl, args, kwargs))
                return {**report, "out": str(args[1])}

            return _apply

        monkeypatch.setattr(deck, "apply", _recorder("deck"))
        monkeypatch.setattr(pdfdeck, "apply", _recorder("pdfdeck"))
        return calls

    return _answer


@FORMATS
def test_each_format_reaches_its_own_apply_with_every_default(answer, src, impl, out):
    """A deck goes to `deck.apply` and a PDF to `pdfdeck.apply`, each handed
    the input, the cited copy's path beside it, the manifest named after that
    copy and every setting at its default. Compared whole: the stand-in this
    file replaces read three keywords and neither path."""
    calls = answer(EMPTY)
    assert cli.main(["apply", src]) == 0
    assert calls == [(impl, (src, out), {**DEFAULTS, "manifest_path": out})]


@FORMATS
def test_every_option_reaches_apply_as_given(answer, src, impl, out):
    """Every setting at its other value. With the test above, each is seen at
    both, so neither a constant nor a keyword left out of the call can pass:
    left out, it falls back to the callee's default, which is the CLI's too,
    so a real run would look the same."""
    calls = answer(EMPTY)
    argv = ["apply", src, "-o", f"handout/{out}", "--no-captions", "--no-credits"]
    argv += ["--caption-own-work", "--manifest", "handout/credits", "--allow-unconfirmed"]
    argv += ["--min-inches", "2.5"]

    assert cli.main(argv) == 0
    assert calls == [
        (
            impl,
            (src, f"handout/{out}"),
            {
                "captions": False,
                "credits": False,
                "caption_own_work": True,
                "manifest_path": "handout/credits",
                "allow_unconfirmed": True,
                "min_inches": 2.5,
            },
        )
    ]


@FORMATS
def test_the_manifest_follows_the_output_unless_named_or_refused(answer, src, impl, out):
    """Named after `-o` when that is given, as given by `--manifest`, and None
    for `--no-manifest`: the "none" in the same test as the two that ask for
    one, so a manifest that is never asked for cannot pass."""
    calls = answer(EMPTY)
    assert cli.main(["apply", src, "-o", f"handout/v2.{out}"]) == 0
    assert cli.main(["apply", src, "--manifest", "handout/credits"]) == 0
    assert cli.main(["apply", src, "--no-manifest"]) == 0
    assert calls == [
        (impl, (src, f"handout/v2.{out}"), {**DEFAULTS, "manifest_path": f"handout/v2.{out}"}),
        (impl, (src, out), {**DEFAULTS, "manifest_path": "handout/credits"}),
        (impl, (src, out), {**DEFAULTS, "manifest_path": None}),
    ]


# --- the report: each line, from the report it describes ---------------------

# Every count different, so a line that printed one in another's place shows,
# and two credits, so a loop that printed one of them would too.
FULL = {
    "pictures": 5,
    "cited": 2,
    "unsourced": 3,
    "manifest": {"csv": "handout/credits.csv", "json": "handout/credits.json"},
    "entries": ["[1] first credit", "[2] second credit  (2 figures)"],
}


@pytest.mark.parametrize(
    "src, full, empty",
    [
        (
            "talk.pptx",
            "wrote talk.cited.pptx\n"
            "  5 picture(s), 2 credited, 3 unsourced\n"
            "  manifest: handout/credits.csv\n"
            "            handout/credits.json\n"
            "  [1] first credit\n"
            "  [2] second credit  (2 figures)\n"
            "  ⚠ 3 image(s) had no recorded source; the credits slide says so "
            "explicitly rather than hiding it\n",
            "wrote talk.cited.pptx\n  0 picture(s), 0 credited, 0 unsourced\n",
        ),
        (
            "board.pdf",
            "wrote board.cited.pdf\n"
            "  5 image(s), 2 credited, 3 unsourced\n"
            "  manifest: handout/credits.csv\n"
            "            handout/credits.json\n"
            "  [1] first credit\n"
            "  [2] second credit  (2 figures)\n",
            "wrote board.cited.pdf\n  0 image(s), 0 credited, 0 unsourced\n",
        ),
    ],
    ids=["pptx", "pdf"],
)
def test_the_report_names_what_apply_answered_and_nothing_else(answer, capsys, src, full, empty):
    """Each count, both manifest paths, every credit and, for a deck, the
    unsourced warning, read off what `apply` answered. Then the same command
    with nothing to name: the lines that name things are absent, not printed
    empty, and nothing reaches stderr either time."""
    answer(FULL)
    assert cli.main(["apply", src]) == 0
    assert capsys.readouterr() == (full, "")

    answer(EMPTY)
    assert cli.main(["apply", src, "--no-manifest"]) == 0
    assert capsys.readouterr() == (empty, "")
