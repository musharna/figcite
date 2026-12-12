"""`figcite bib` on each kind of source, through the real `_records_for_bib`.

Issue #19 (the nightly mutation run) counted 5 of `_records_for_bib`'s
mutants alive, and mutmut 3.8.1 run on `figcite.cli`, before this file, left
the same 5 of its 38. No test handed `figcite bib` a PDF, so the PDF route
could be skipped (a PDF read as a .pptx) or asked about `None`, and the one
test of a missing source checked only that something was raised, so its
message could be `None`.

Here a real PDF export, whose figure's record is in this test's own store,
goes through the real `pdfdeck.audit` and matcher, and the .bib written is
compared whole with what the renderer makes of that record. A missing source
is compared whole too, beside the same command on a source that exists.
"""

from __future__ import annotations

import dataclasses
import random
from pathlib import Path

import pymupdf
import pytest
from PIL import Image, ImageDraw

from figcite import bibtex, cli, store
from figcite.provenance import Record, embed

FIGURE = Record(
    doi="10.5555/figcite.bib.pdf",
    citation="Moreau, Lin (2022). Stomatal density. New Phytologist 235: 44-59.",
    short_cite="Moreau 2022",
    authors=["Moreau, Lin"],
    year=2022,
    title="Stomatal density",
    container="New Phytologist",
    source_kind="pdf-crop",
    confirmed=True,
)


def _figure(path: Path) -> Path:
    """Structured, so its dhash is not the degenerate one a flat fill gets."""
    rng = random.Random(5)
    im = Image.new("RGB", (240, 180), (250, 250, 248))
    d = ImageDraw.Draw(im)
    for _ in range(20):
        x0, y0 = rng.randrange(200), rng.randrange(140)
        col = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        d.rectangle([x0, y0, x0 + rng.randrange(10, 60), y0 + rng.randrange(10, 50)], fill=col)
    im.save(path)
    return path


@pytest.fixture
def work(tmp_path, monkeypatch):
    d = tmp_path / "work"
    d.mkdir()
    monkeypatch.chdir(d)
    return d


def test_a_pdf_export_yields_the_records_of_its_figures(tmp_path, work, capsys):
    tagged = tmp_path / "tagged.png"
    filed = embed(_figure(tmp_path / "raw.png"), tagged, dataclasses.replace(FIGURE))
    store.put(filed)
    # A second record in the store that is in no figure of this PDF: the
    # whole store is what `bib` prints when it is given no source at all.
    store.put(dataclasses.replace(FIGURE, doi="10.5555/elsewhere", sha256="0" * 64))
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_image(pymupdf.Rect(40, 40, 256, 202), filename=str(tagged))
    doc.new_page(width=612, height=792)
    doc.save(str(work / "talk.pdf"))
    doc.close()

    rc = cli.main(["bib", "talk.pdf"])
    out, err = capsys.readouterr()

    assert (rc, out, err) == (0, "wrote talk.bib\n", "  1 entr(ies) written\n")
    assert (work / "talk.bib").read_text(encoding="utf-8") == (
        bibtex.records_to_bibtex([FIGURE])["bibtex"]
    )


def test_a_missing_source_is_named_and_an_existing_one_is_read(work, capsys):
    rc = cli.main(["bib", "nowhere/talk.pptx"])
    out, err = capsys.readouterr()

    assert (rc, out) == (1, ""), out
    assert err == (
        "error: no such file: nowhere/talk.pptx\n  (FIGCITE_TRACEBACK=1 for the full traceback)\n"
    )
    assert list(work.iterdir()) == []

    # Positive control: an apply-manifest that is there is read.
    (work / "applied.json").write_text(
        '[{"record": ' + Record(**{**dataclasses.asdict(FIGURE)}).to_json() + "}]",
        encoding="utf-8",
    )
    rc = cli.main(["bib", "applied.json"])
    out, err = capsys.readouterr()
    assert (rc, err) == (0, "  1 entr(ies) written\n"), err
    assert out == bibtex.records_to_bibtex([FIGURE])["bibtex"] + "\n"
