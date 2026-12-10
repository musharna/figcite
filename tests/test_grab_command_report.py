"""`figcite grab`, asserted whole: the crop it files, what it prints, the files it leaves.

Issue #19 (the nightly mutation run) counted 59 of `cmd_grab`'s mutants
alive, and mutmut 3.8.1 run on the function alone, before this file, left
the same 59 of its 111. Five non-live tests reached `grab` -- four in
`test_cli_grab_cleanup.py`, one in `test_fuzz_crashes_issue11.py` -- and all
five replaced `_record_for` with a stand-in that ignored what it was handed.
None read what `grab` printed, what it filed, or which part of the page it
cropped. So the record could lose its DOI, its `confirmed` flag, its kind,
its note or the crop's geometry; `--frac`, `--image-index`, `--doi` and
`--out`'s new directories could be ignored; and every message could print
`None`, or go to the wrong stream, without a test noticing.

So every test here compares the whole of what the command produces: the
exit code, stdout and stderr, the manifest line it appends, the record
embedded in the PNG and in its sidecar, every file under the store and next
to `--out`, the pixels of the crop, and the CrossRef URLs asked for. Only
CrossRef's HTTP answer and the clock are replaced. The PDFs are real, MuPDF
renders them, and `record_for`, `record_from_doi`, the embedding and the
store run as they do for a user.

The test PDF is painted in flat colours (a red block, a blue and a green
embedded image) so that a crop's pixels say which part of the page it is.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path

import fitz
import pytest
from PIL import Image

from figcite import _actions, cli, crossref, store
from figcite.provenance import Record, dhash_bytes, read_embedded

# One fixed moment, handed to every module that stamps a record.
UTC = "2026-12-09T15:04:05+00:00"
LOCAL = "2026-12-09T10:04:05-05:00"
STAMP = "20261209T100405"  # LOCAL as `library_dest` writes it into a file name

RED, BLUE, GREEN, WHITE = (255, 0, 0), (0, 0, 255), (0, 160, 0), (255, 255, 255)

DOI = "10.5555/figcite-grab"  # printed in the test PDF's text
OTHER_DOI = "10.5555/figcite-grab-other"  # in no PDF; only ever typed
CC_BY = "http://creativecommons.org/licenses/by/4.0/"

# CrossRef works in the shape `fetch_work` reads from `/works/{doi}`.
WORKS = {
    DOI: {
        "DOI": DOI,
        "type": "journal-article",
        "title": ["Figures cropped with their sources"],
        "author": [{"given": "Ada", "family": "Okafor"}, {"given": "Lin", "family": "Moreau"}],
        "issued": {"date-parts": [[2024, 5, 2]]},
        "container-title": ["Journal of Provenance"],
        "volume": "12",
        "page": "34-56",
        "license": [{"URL": CC_BY}],
    },
    OTHER_DOI: {
        "DOI": OTHER_DOI,
        "type": "journal-article",
        "title": ["A paper the PDF does not name"],
        "author": [{"given": "Chidi", "family": "Iwu"}],
        "issued": {"date-parts": [[2021]]},
        "container-title": ["Annals of Elsewhere"],
    },
}

# What `record_from_doi` files for each work.
CITED = {
    DOI: dict(
        doi=DOI,
        url=f"https://doi.org/{DOI}",
        citation=(
            "Okafor, Ada & Moreau, Lin (2024). Figures cropped with their sources. "
            "Journal of Provenance 12: 34-56."
        ),
        short_cite="Okafor & Moreau 2024",
        authors=["Okafor, Ada", "Moreau, Lin"],
        year=2024,
        title="Figures cropped with their sources",
        container="Journal of Provenance",
        license_url=CC_BY,
        reuse="reuse-ok-attribution-required",
    ),
    OTHER_DOI: dict(
        doi=OTHER_DOI,
        url=f"https://doi.org/{OTHER_DOI}",
        citation="Iwu, Chidi (2021). A paper the PDF does not name. Annals of Elsewhere.",
        short_cite="Iwu 2021",
        authors=["Iwu, Chidi"],
        year=2021,
        title="A paper the PDF does not name",
        container="Annals of Elsewhere",
        license_url=None,
        reuse="unknown-ask-publisher",
    ),
}

# The report's second and third lines for each work.
DISPLAY = {doi: f"{CITED[doi]['citation']} https://doi.org/{doi}" for doi in CITED}
LICENCE = {
    DOI: f"{CC_BY}  (reuse-ok-attribution-required)",
    OTHER_DOI: "not stated by publisher (unknown-ask-publisher)",
}

NO_DOI_IN_PDF = "no DOI in metadata, XMP, or the first 2 pages of text"


# ------------------------------------------------------------------ helpers


@pytest.fixture(autouse=True)
def _here_and_now(tmp_path, monkeypatch):
    """Each test runs in its own directory, at one fixed moment, and an
    error prints as a user sees it, without the traceback a developer's
    environment can turn on."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(cli.TRACEBACK_ENV, raising=False)
    for module in (cli, _actions, crossref):
        monkeypatch.setattr(module, "now_stamps", lambda: (UTC, LOCAL))


class _Answer:
    """CrossRef's reply to `/works/{doi}`: the work, or a 404 for a DOI it lacks."""

    def __init__(self, work):
        self.status_code = 200 if work else 404
        self._work = work

    def raise_for_status(self):
        return None

    def json(self):
        return {"status": "ok", "message-type": "work", "message": copy.deepcopy(self._work)}


@pytest.fixture
def crossref_asked(tmp_path, monkeypatch) -> list[str]:
    """CrossRef with an empty cache, answering WORKS. Yields the URLs asked
    for, in order.

    The cache is moved into this test's directory: conftest keeps one per
    process, and a hit there would answer before the network is reached.
    """
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "crossref-cache")
    asked: list[str] = []

    def fake_get(url, **kw):
        asked.append(url)
        return _Answer(WORKS.get(url.rpartition("/works/")[2]))

    monkeypatch.setattr(crossref, "throttled_get", fake_get)
    return asked


def _png(colour, size) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, colour).save(buf, format="PNG")
    return buf.getvalue()


def _paper(path: Path, doi: str | None = DOI) -> Path:
    """A one-page PDF, 200 x 100 pt: `https://doi.org/<doi>` in its text
    (none when `doi` is None), a red block at (40, 20)-(160, 90), and two
    embedded images, #0 blue at (5, 30)-(35, 60) and #1 green at
    (165, 40)-(195, 70)."""
    doc = fitz.open()
    page = doc.new_page(width=200, height=100)
    if doi:
        page.insert_text((10, 12), f"https://doi.org/{doi}", fontsize=6)
    page.draw_rect(fitz.Rect(40, 20, 160, 90), color=(1, 0, 0), fill=(1, 0, 0), width=0)
    page.insert_image(fitz.Rect(5, 30, 35, 60), stream=_png(BLUE, (30, 30)))
    page.insert_image(fitz.Rect(165, 40, 195, 70), stream=_png(GREEN, (30, 30)))
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    doc.close()
    return path


def _files(root: Path) -> list[str]:
    """Every file under `root`, relative to it, sorted."""
    if not root.exists():
        return []
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def _pixels(path: Path) -> tuple[tuple[int, int], list]:
    """(width, height) and every (count, colour) in the image, sorted."""
    with Image.open(path) as im:
        rgb = im.convert("RGB")
        return rgb.size, sorted(rgb.getcolors(rgb.width * rgb.height))


def _filed() -> list[dict]:
    """Every manifest line written so far, as written, in order."""
    if not store.MANIFEST.exists():
        return []
    lines = store.MANIFEST.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def _library(doi: str) -> Path:
    """Where a crop filed under `doi` lands when no `--out` is given."""
    return store.LIBRARY / f"{doi.replace('/', '-')}--{STAMP}.png"


def _in_library(dest: Path) -> list[str]:
    """The store's files once one crop is filed in the library at `dest`:
    the crop, its sidecar and the manifest, and no scratch crop."""
    return [f"library/{dest.name}", f"library/{dest.name}.figcite.json", "manifest.jsonl"]


def _detail(pdf: Path, *, rect, dpi, pixels, image_index=None, evidence="text of page 1"):
    """The `source_detail` a crop of page 1 of `pdf` is filed with."""
    return {
        "pdf": str(pdf),
        "page": 1,
        "rect_points": rect,
        "dpi": dpi,
        "pixels": pixels,
        "image_index": image_index,
        "doi_evidence": evidence,
    }


def _line(blob: bytes, doi: str, detail: dict, **fields) -> dict:
    """The manifest line for a crop whose final bytes are `blob`: Record's
    defaults, CrossRef's work for `doi`, confirmed, of kind `pdf-crop`, at
    the fixed clock, with `fields` on top."""
    line = asdict(Record())
    line.update(
        sha256=hashlib.sha256(blob).hexdigest(),
        dhash=dhash_bytes(blob),
        captured_utc=UTC,
        captured_local=LOCAL,
        source_kind="pdf-crop",
        source_detail=detail,
        confirmed=True,
        **CITED[doi],
    )
    line.update(fields)
    return line


def _report(doi: str, where: str, dest, blob: bytes, display: str | None = None) -> str:
    """Everything `grab` prints when it files a crop under `doi`."""
    return (
        f"DOI {doi}  (found in {where})\n"
        f"tagged -> {dest}\n"
        f"  {display or DISPLAY[doi]}\n"
        f"  license: {LICENCE[doi]}\n"
        f"  sha256: {hashlib.sha256(blob).hexdigest()[:16]}...  (insert THIS file into your deck)\n"
    )


def _assert_filed(dest: Path, line: dict) -> None:
    """The manifest holds `line` and nothing else, and the image at `dest`
    carries the same record, in its PNG chunk and in its sidecar."""
    assert _filed() == [line]
    assert asdict(read_embedded(dest.read_bytes())) == line
    assert json.loads(Path(f"{dest}.figcite.json").read_text(encoding="utf-8")) == line


# ------------------------------------------------------ what grab refuses


def test_a_missing_pdf_is_refused_and_one_that_exists_is_grabbed(tmp_path, crossref_asked, capsys):
    """The refusal is one line on stderr naming the path as typed, nothing on
    stdout, exit 2, and nothing written: no scratch crop, no manifest line,
    no CrossRef request. The same command on a PDF that IS there files it, so
    the refusal is about the missing file and not about the command."""
    argv = ["--page", "1", "--rect", "50,30,110,66", "--dpi", "72"]

    rc = cli.main(["grab", "papers/missing.pdf", *argv])
    out, err = capsys.readouterr()

    assert (rc, out, err) == (2, "", "no such pdf: papers/missing.pdf\n")
    assert _files(tmp_path) == []
    assert crossref_asked == []

    pdf = _paper(tmp_path / "papers" / "paper.pdf")
    rc = cli.main(["grab", "papers/paper.pdf", *argv])
    out, err = capsys.readouterr()

    dest = _library(DOI)
    assert (rc, err) == (0, ""), out
    assert _files(store.DATA_DIR) == _in_library(dest)
    blob = dest.read_bytes()
    assert out == _report(DOI, "text of page 1", dest, blob)
    _assert_filed(
        dest,
        _line(blob, DOI, _detail(pdf, rect=[50.0, 30.0, 110.0, 66.0], dpi=72, pixels=[60, 36])),
    )
    assert crossref_asked == [f"https://api.crossref.org/works/{DOI}"]


@pytest.mark.parametrize(
    "rect",
    ["50,30,110", "50,30,110,66,1", "50 30 110 66"],
    ids=["three-numbers", "five-numbers", "spaces-for-commas"],
)
def test_a_rect_that_is_not_four_numbers_is_refused_and_four_are_cropped(
    rect, tmp_path, crossref_asked, capsys
):
    """Three numbers, five, or four with spaces where the commas go: each is
    refused with the one line that says what `--rect` wants, on stderr, with
    exit 2 and nothing cropped or filed. Spaces are dropped before the split,
    so "50 30 110 66" reads as the ONE number 503011066 -- a wrong count, not
    four numbers or an unreadable one.

    Four numbers with a space after each comma, as people type them, are the
    rect cropped: (50, 30)-(110, 66) is inside the red block, so the crop is
    60 x 36 pixels of red at 72 dpi and nothing else."""
    pdf = _paper(tmp_path / "paper.pdf")

    rc = cli.main(["grab", "paper.pdf", "--page", "1", "--rect", rect, "--dpi", "72"])
    out, err = capsys.readouterr()

    assert (rc, out, err) == (2, "", "--rect wants x0,y0,x1,y1\n")
    assert _files(tmp_path) == ["paper.pdf"]
    assert crossref_asked == []

    rc = cli.main(["grab", "paper.pdf", "--page", "1", "--rect", "50, 30, 110, 66", "--dpi", "72"])
    out, err = capsys.readouterr()

    dest = _library(DOI)
    assert (rc, err) == (0, ""), out
    assert _files(store.DATA_DIR) == _in_library(dest)
    blob = dest.read_bytes()
    assert out == _report(DOI, "text of page 1", dest, blob)
    _assert_filed(
        dest,
        _line(blob, DOI, _detail(pdf, rect=[50.0, 30.0, 110.0, 66.0], dpi=72, pixels=[60, 36])),
    )
    assert _pixels(dest) == ((60, 36), [(60 * 36, RED)])


# --------------------------------------------------- what grab crops and files


def test_a_doi_in_the_pdf_files_crossrefs_work_confirmed_as_a_pdf_crop(
    tmp_path, crossref_asked, capsys
):
    """The default route: the DOI read out of the PDF's text, CrossRef's work
    for it, filed `confirmed` (the DOI is the document's own) as a
    `pdf-crop`, with the crop's geometry and where the DOI was found, and no
    note. The crop goes to the library under the DOI and the capture time;
    the scratch crop it was made in is gone. Default resolution is 300 dpi."""
    pdf = _paper(tmp_path / "paper.pdf")

    rc = cli.main(["grab", "paper.pdf", "--page", "1", "--rect", "50,30,110,66"])
    out, err = capsys.readouterr()

    dest = _library(DOI)
    assert (rc, err) == (0, ""), out
    assert _files(store.DATA_DIR) == _in_library(dest)
    blob = dest.read_bytes()
    size, colours = _pixels(dest)
    assert out == _report(DOI, "text of page 1", dest, blob)
    _assert_filed(
        dest,
        _line(blob, DOI, _detail(pdf, rect=[50.0, 30.0, 110.0, 66.0], dpi=300, pixels=list(size))),
    )
    assert colours == [(size[0] * size[1], RED)]
    assert crossref_asked == [f"https://api.crossref.org/works/{DOI}"]


def test_frac_reads_the_rect_as_fractions_of_the_page(tmp_path, crossref_asked, capsys):
    """0.25,0.25,0.5,0.75 of a 200 x 100 pt page is (50, 25)-(100, 75), and
    that is the rect filed and the region cropped: 100 x 100 red pixels at
    144 dpi. Read as points instead, it would be a sliver of the page's
    top-left corner."""
    pdf = _paper(tmp_path / "paper.pdf")

    rc = cli.main(
        [
            "grab",
            "paper.pdf",
            "--page",
            "1",
            "--rect",
            "0.25,0.25,0.5,0.75",
            "--frac",
            "--dpi",
            "144",
        ]
    )
    out, err = capsys.readouterr()

    dest = _library(DOI)
    assert (rc, err) == (0, ""), out
    assert _files(store.DATA_DIR) == _in_library(dest)
    blob = dest.read_bytes()
    assert out == _report(DOI, "text of page 1", dest, blob)
    _assert_filed(
        dest,
        _line(blob, DOI, _detail(pdf, rect=[50.0, 25.0, 100.0, 75.0], dpi=144, pixels=[100, 100])),
    )
    assert _pixels(dest) == ((100, 100), [(100 * 100, RED)])


def test_with_neither_rect_nor_image_index_the_whole_page_is_cropped(
    tmp_path, crossref_asked, capsys
):
    """No `--rect` and no `--image-index` crops the whole 200 x 100 pt page:
    100 x 50 pixels at 36 dpi, holding the white page, the red block and
    both embedded images."""
    pdf = _paper(tmp_path / "paper.pdf")

    rc = cli.main(["grab", "paper.pdf", "--page", "1", "--dpi", "36"])
    out, err = capsys.readouterr()

    dest = _library(DOI)
    assert (rc, err) == (0, ""), out
    assert _files(store.DATA_DIR) == _in_library(dest)
    blob = dest.read_bytes()
    size, colours = _pixels(dest)
    assert out == _report(DOI, "text of page 1", dest, blob)
    _assert_filed(
        dest,
        _line(blob, DOI, _detail(pdf, rect=[0.0, 0.0, 200.0, 100.0], dpi=36, pixels=[100, 50])),
    )
    assert size == (100, 50)
    assert {WHITE, RED, BLUE, GREEN} <= {colour for _count, colour in colours}


def test_image_index_crops_that_embedded_image_and_no_other(tmp_path, crossref_asked, capsys):
    """`--image-index 1` crops embedded image #1 -- the green one at
    (165, 40)-(195, 70) -- and files its index: 60 x 60 green pixels at
    144 dpi."""
    pdf = _paper(tmp_path / "paper.pdf")

    rc = cli.main(["grab", "paper.pdf", "--page", "1", "--image-index", "1", "--dpi", "144"])
    out, err = capsys.readouterr()

    dest = _library(DOI)
    assert (rc, err) == (0, ""), out
    assert _files(store.DATA_DIR) == _in_library(dest)
    blob = dest.read_bytes()
    assert out == _report(DOI, "text of page 1", dest, blob)
    detail = _detail(pdf, rect=[165.0, 40.0, 195.0, 70.0], dpi=144, pixels=[60, 60], image_index=1)
    _assert_filed(dest, _line(blob, DOI, detail))
    assert _pixels(dest) == ((60, 60), [(60 * 60, GREEN)])


def test_a_doi_on_the_command_line_is_used_instead_of_the_pdfs_own(
    tmp_path, crossref_asked, capsys
):
    """`--doi` overrides what the PDF says: only the typed DOI is looked up,
    its work is filed, and the evidence is "given on the command line", in
    the report and in the record."""
    pdf = _paper(tmp_path / "paper.pdf")

    rc = cli.main(
        [
            "grab",
            "paper.pdf",
            "--page",
            "1",
            "--rect",
            "50,30,110,66",
            "--dpi",
            "72",
            "--doi",
            OTHER_DOI,
        ]
    )
    out, err = capsys.readouterr()

    dest = _library(OTHER_DOI)
    assert (rc, err) == (0, ""), out
    assert crossref_asked == [f"https://api.crossref.org/works/{OTHER_DOI}"]
    assert _files(store.DATA_DIR) == _in_library(dest)
    blob = dest.read_bytes()
    assert out == _report(OTHER_DOI, "given on the command line", dest, blob)
    detail = _detail(
        pdf,
        rect=[50.0, 30.0, 110.0, 66.0],
        dpi=72,
        pixels=[60, 36],
        evidence="given on the command line",
    )
    _assert_filed(dest, _line(blob, OTHER_DOI, detail))


def test_adapted_from_and_note_are_filed_with_the_crop(tmp_path, crossref_asked, capsys):
    """`--adapted-from` is filed normalised and shown in the report;
    `--note` is filed as typed. (Without `--note` the note is "", which
    every other test here pins.)"""
    pdf = _paper(tmp_path / "paper.pdf")

    rc = cli.main(
        [
            "grab",
            "paper.pdf",
            "--page",
            "1",
            "--rect",
            "50,30,110,66",
            "--dpi",
            "72",
            "--adapted-from",
            "doi:10.5555/original-figure",
            "--note",
            "panel B only",
        ]
    )
    out, err = capsys.readouterr()

    dest = _library(DOI)
    assert (rc, err) == (0, ""), out
    assert _files(store.DATA_DIR) == _in_library(dest)
    blob = dest.read_bytes()
    display = f"{DISPLAY[DOI]} [figure adapted from https://doi.org/10.5555/original-figure]"
    assert out == _report(DOI, "text of page 1", dest, blob, display=display)
    line = _line(
        blob,
        DOI,
        _detail(pdf, rect=[50.0, 30.0, 110.0, 66.0], dpi=72, pixels=[60, 36]),
        adapted_from="10.5555/original-figure",
        note="panel B only",
    )
    _assert_filed(dest, line)


def test_out_puts_the_tagged_crop_where_asked_and_nothing_in_the_library(
    tmp_path, crossref_asked, capsys
):
    """`-o` into directories that do not exist yet: they are made, the
    tagged crop and its sidecar are the only files there, the report names
    that path as typed, and the store gains a manifest line and nothing else
    -- no library copy and no scratch crop."""
    pdf = _paper(tmp_path / "paper.pdf")

    rc = cli.main(
        [
            "grab",
            "paper.pdf",
            "--page",
            "1",
            "--rect",
            "50,30,110,66",
            "--dpi",
            "72",
            "-o",
            "figs/new/fig.png",
        ]
    )
    out, err = capsys.readouterr()

    dest = tmp_path / "figs" / "new" / "fig.png"
    assert (rc, err) == (0, ""), out
    assert _files(tmp_path / "figs") == ["new/fig.png", "new/fig.png.figcite.json"]
    assert _files(store.DATA_DIR) == ["manifest.jsonl"]
    blob = dest.read_bytes()
    assert out == _report(DOI, "text of page 1", "figs/new/fig.png", blob)
    _assert_filed(
        dest,
        _line(blob, DOI, _detail(pdf, rect=[50.0, 30.0, 110.0, 66.0], dpi=72, pixels=[60, 36])),
    )
    assert _pixels(dest) == ((60, 36), [(60 * 36, RED)])


# --------------------------------------------------- when the PDF names no DOI


def test_a_pdf_with_no_doi_leaves_the_crop_and_says_how_to_attach_one(
    tmp_path, crossref_asked, capsys
):
    """Nothing to cite is exit 1, not success and not a usage error: three
    lines on stdout saying why, where the crop was left, and what to do.
    Nothing is filed and CrossRef is not asked. The crop left behind is the
    crop, untagged, in a file of this run's own.

    Doing what the third line says -- the same command with `--doi` -- files
    it, so exit 1 was about the missing DOI and not about the crop. That run
    crops into a file of its own too, so the crop the first run left is
    still where it said."""
    pdf = _paper(tmp_path / "paper.pdf", doi=None)
    argv = ["grab", "paper.pdf", "--page", "1", "--rect", "50,30,110,66", "--dpi", "72"]

    rc = cli.main(argv)
    out, err = capsys.readouterr()

    assert (rc, err) == (1, ""), out
    files = _files(store.DATA_DIR)
    assert len(files) == 1 and re.fullmatch(r"tmp-crop-[0-9a-f]{32}\.png", files[0]), files
    [left] = files
    scratch = store.DATA_DIR / left
    assert out == (
        f"no DOI found: {NO_DOI_IN_PDF}\n"
        f"cropped image left at {scratch}\n"
        "re-run with --doi 10.xxxx/yyyy to attach a citation\n"
    )
    assert _pixels(scratch) == ((60, 36), [(60 * 36, RED)])
    assert read_embedded(scratch.read_bytes()) is None
    assert _filed() == []
    assert crossref_asked == []

    rc = cli.main([*argv, "--doi", DOI])
    out, err = capsys.readouterr()

    dest = _library(DOI)
    assert (rc, err) == (0, ""), out
    assert _files(store.DATA_DIR) == [*_in_library(dest), left]
    blob = dest.read_bytes()
    assert out == _report(DOI, "given on the command line", dest, blob)
    detail = _detail(
        pdf,
        rect=[50.0, 30.0, 110.0, 66.0],
        dpi=72,
        pixels=[60, 36],
        evidence="given on the command line",
    )
    _assert_filed(dest, _line(blob, DOI, detail))
    assert crossref_asked == [f"https://api.crossref.org/works/{DOI}"]
    assert _pixels(scratch) == ((60, 36), [(60 * 36, RED)])


# ------------------------------------------------------- the scratch crop


@pytest.mark.parametrize(
    "second_doi", [None, OTHER_DOI], ids=["second-pdf-names-no-doi", "second-pdf-names-a-doi"]
)
def test_a_grab_started_while_another_waits_on_crossref_leaves_its_crop_alone(
    second_doi, tmp_path, crossref_asked, monkeypatch, capsys
):
    """Two grabs at once, neither with `-o`. The first crops the red block of
    a.pdf and asks CrossRef for its DOI; while it waits, a second grab crops
    the blue image of b.pdf and runs to the end. Each must file, or leave,
    its own pixels, and say where.

    Every grab without `-o` used to crop into one scratch file,
    `tmp-crop.png`. When b.pdf named no DOI, the second left its blue crop
    there, and the first filed THOSE pixels under a.pdf's DOI with exit 0,
    then deleted the crop the second had just said it left. When b.pdf named
    one, the second filed its crop and deleted the file, and the first
    failed with "No such file or directory". Two real processes did both;
    the next test runs them.

    The interleaving is made deterministic by running the second grab from
    inside the first one's CrossRef request, which is where a grab spends
    its time."""
    a = _paper(tmp_path / "a.pdf")
    b = _paper(tmp_path / "b.pdf", doi=second_doi)
    answer = crossref.throttled_get  # the fixture's CrossRef
    second: list[int] = []

    def while_the_first_waits(url, **kw):
        if url == f"https://api.crossref.org/works/{DOI}" and not second:
            argv = ["grab", "b.pdf", "--page", "1", "--image-index", "0", "--dpi", "72"]
            second.append(cli.main(argv))
        return answer(url, **kw)

    monkeypatch.setattr(crossref, "throttled_get", while_the_first_waits)

    first = cli.main(["grab", "a.pdf", "--page", "1", "--rect", "50,30,110,66", "--dpi", "72"])
    out, err = capsys.readouterr()

    assert (first, second, err) == (0, [0 if second_doi else 1], ""), out
    red = _library(DOI)
    assert _pixels(red) == ((60, 36), [(60 * 36, RED)]), "the first grab filed another's crop"

    red_line = _line(
        red.read_bytes(), DOI, _detail(a, rect=[50.0, 30.0, 110.0, 66.0], dpi=72, pixels=[60, 36])
    )
    red_report = _report(DOI, "text of page 1", red, red.read_bytes())
    if second_doi is None:
        files = [f for f in _files(store.DATA_DIR) if f.startswith("tmp-crop")]
        assert len(files) == 1 and re.fullmatch(r"tmp-crop-[0-9a-f]{32}\.png", files[0]), files
        [left] = files
        assert _pixels(store.DATA_DIR / left) == ((30, 30), [(30 * 30, BLUE)])
        assert out == (
            f"no DOI found: {NO_DOI_IN_PDF}\n"
            f"cropped image left at {store.DATA_DIR / left}\n"
            "re-run with --doi 10.xxxx/yyyy to attach a citation\n" + red_report
        )
        assert _files(store.DATA_DIR) == [*_in_library(red), left]
        _assert_filed(red, red_line)
        assert crossref_asked == [f"https://api.crossref.org/works/{DOI}"]
    else:
        blue = _library(OTHER_DOI)
        assert _pixels(blue) == ((30, 30), [(30 * 30, BLUE)])
        blue_line = _line(
            blue.read_bytes(),
            OTHER_DOI,
            _detail(b, rect=[5.0, 30.0, 35.0, 60.0], dpi=72, pixels=[30, 30], image_index=0),
        )
        assert out == _report(OTHER_DOI, "text of page 1", blue, blue.read_bytes()) + red_report
        assert _files(store.DATA_DIR) == sorted(
            [*_in_library(red), f"library/{blue.name}", f"library/{blue.name}.figcite.json"]
        )
        assert _filed() == [blue_line, red_line]
        assert asdict(read_embedded(red.read_bytes())) == red_line
        assert asdict(read_embedded(blue.read_bytes())) == blue_line
        # Recorded as answered: the second's request is answered inside the first's.
        assert crossref_asked == [
            f"https://api.crossref.org/works/{OTHER_DOI}",
            f"https://api.crossref.org/works/{DOI}",
        ]


# `figcite grab` in a process of its own, for the test below: argv is grab's.
# CrossRef answers from GRAB_TEST_WORKS, the clock reads GRAB_TEST_STAMPS, and
# every socket is refused, so a lookup that slipped past the stub fails loudly
# instead of reaching the network. With GRAB_TEST_HOLD, the CrossRef request
# says so by creating `waiting` in that directory and is answered only once
# `go` appears there.
_GRAB_PROCESS = """\
import json
import os
import socket
import sys
import time
from pathlib import Path


def refused(self, address, *a, **kw):
    raise RuntimeError(f"a grab test process tried the network: {address!r}")


socket.socket.connect = refused

from figcite import _actions, cli, crossref

stamps = tuple(json.loads(os.environ["GRAB_TEST_STAMPS"]))
for module in (cli, _actions, crossref):
    module.now_stamps = lambda: stamps
works = json.loads(os.environ["GRAB_TEST_WORKS"])
hold = os.environ.get("GRAB_TEST_HOLD")


class Answer:
    def __init__(self, work):
        self.status_code = 200 if work else 404
        self.work = work

    def raise_for_status(self):
        return None

    def json(self):
        return {"status": "ok", "message-type": "work", "message": self.work}


def answer(url, **kw):
    if hold:
        Path(hold, "waiting").touch()
        deadline = time.monotonic() + 60
        while not Path(hold, "go").exists():
            if time.monotonic() > deadline:
                sys.exit("this grab was held and never told to go on")
            time.sleep(0.01)
    return Answer(works.get(url.rpartition("/works/")[2]))


crossref.throttled_get = answer
sys.exit(cli.main(sys.argv[1:]))
"""


@pytest.mark.parametrize(
    "second_doi", [None, OTHER_DOI], ids=["second-pdf-names-no-doi", "second-pdf-names-a-doi"]
)
def test_two_grab_processes_at_once_each_file_or_keep_their_own_crop(second_doi, tmp_path):
    """The test above, between two real processes sharing one FIGCITE_HOME,
    as two terminals would run them: each a `python` of its own, finding the
    store through the environment. The first is held inside its CrossRef
    request until the second has exited. The test waits for that state; it
    does not sleep for it."""
    home, hold = tmp_path / "home", tmp_path / "hold"
    hold.mkdir()
    a = _paper(tmp_path / "a.pdf")
    b = _paper(tmp_path / "b.pdf", doi=second_doi)
    script = tmp_path / "grab_process.py"
    script.write_text(_GRAB_PROCESS, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("FIGCITE_LIBRARY", cli.TRACEBACK_ENV)}
    env.update(
        FIGCITE_HOME=str(home),
        FIGCITE_CACHE=str(tmp_path / "crossref-cache"),
        # The figcite this test imported: under mutmut, the mutated copy.
        PYTHONPATH=str(Path(cli.__file__).resolve().parents[1]),
        # PyMuPDF prints its `fitz` deprecation notice on stdout. It is not
        # figcite's output, so it goes to a file of its own.
        PYMUPDF_MESSAGE=f"path:{tmp_path / 'pymupdf-messages.txt'}",
        GRAB_TEST_WORKS=json.dumps(WORKS),
        GRAB_TEST_STAMPS=json.dumps([UTC, LOCAL]),
    )
    # Under mutmut the children run the mutant it is testing, as this process
    # does. Its other modes are for this process alone: in "stats" a child
    # would record the call through mutmut's config, which it cannot find from
    # its own directory, and fail -- failing mutmut's stats run for everyone.
    mutant = env.pop("MUTANT_UNDER_TEST", "")
    if "__mutmut_" in mutant:
        env["MUTANT_UNDER_TEST"] = mutant
    grab = [sys.executable, str(script), "grab"]

    first = subprocess.Popen(
        [*grab, "a.pdf", "--page", "1", "--rect", "50,30,110,66", "--dpi", "72"],
        cwd=tmp_path,
        env={**env, "GRAB_TEST_HOLD": str(hold)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 60
        while not (hold / "waiting").exists():
            assert first.poll() is None, ("the first grab exited early", first.communicate())
            assert time.monotonic() < deadline, "the first grab never asked CrossRef"
            time.sleep(0.01)
        second = subprocess.run(
            [*grab, "b.pdf", "--page", "1", "--image-index", "0", "--dpi", "72"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        (hold / "go").touch()
        out, err = first.communicate(timeout=60)
    finally:
        if first.poll() is None:
            first.kill()
            first.communicate()

    assert (first.returncode, err, second.returncode, second.stderr) == (
        0,
        "",
        0 if second_doi else 1,
        "",
    ), (out, second.stdout)
    red = home / "library" / _library(DOI).name
    assert _pixels(red) == ((60, 36), [(60 * 36, RED)]), "the first grab filed another's crop"
    red_line = _line(
        red.read_bytes(), DOI, _detail(a, rect=[50.0, 30.0, 110.0, 66.0], dpi=72, pixels=[60, 36])
    )
    assert out == _report(DOI, "text of page 1", red, red.read_bytes())
    filed = {red: red_line}
    if second_doi is None:
        files = [f for f in _files(home) if f.startswith("tmp-crop")]
        assert len(files) == 1 and re.fullmatch(r"tmp-crop-[0-9a-f]{32}\.png", files[0]), files
        [left] = files
        assert _pixels(home / left) == ((30, 30), [(30 * 30, BLUE)])
        assert second.stdout == (
            f"no DOI found: {NO_DOI_IN_PDF}\n"
            f"cropped image left at {home / left}\n"
            "re-run with --doi 10.xxxx/yyyy to attach a citation\n"
        )
        assert _files(home) == [*_in_library(red), left]
    else:
        blue = home / "library" / _library(OTHER_DOI).name
        assert _pixels(blue) == ((30, 30), [(30 * 30, BLUE)])
        blue_line = _line(
            blue.read_bytes(),
            OTHER_DOI,
            _detail(b, rect=[5.0, 30.0, 35.0, 60.0], dpi=72, pixels=[30, 30], image_index=0),
        )
        assert second.stdout == _report(OTHER_DOI, "text of page 1", blue, blue.read_bytes())
        assert _files(home) == sorted(
            [*_in_library(red), f"library/{blue.name}", f"library/{blue.name}.figcite.json"]
        )
        filed = {blue: blue_line, **filed}  # the second grab filed first
    manifest = (home / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line) for line in manifest] == list(filed.values())
    for dest, line in filed.items():
        assert asdict(read_embedded(dest.read_bytes())) == line
        assert json.loads(Path(f"{dest}.figcite.json").read_text(encoding="utf-8")) == line


def test_a_grab_that_fails_after_cropping_removes_its_scratch_crop(
    tmp_path, crossref_asked, capsys
):
    """CrossRef has no record of the DOI the PDF names, so there is nothing
    to file: exit 1 with CrossRef's answer on stderr, no manifest line, and
    no scratch crop left behind. The crop is in a file of this run's own,
    which no later run will reuse or delete, so this run deletes it.

    The same crop with a DOI CrossRef knows is filed, so the failure is
    about the lookup and not about the crop."""
    pdf = _paper(tmp_path / "paper.pdf", doi="10.5555/not-in-crossref")
    argv = ["grab", "paper.pdf", "--page", "1", "--rect", "50,30,110,66", "--dpi", "72"]

    rc = cli.main(argv)
    out, err = capsys.readouterr()

    assert (rc, out, err) == (
        1,
        "",
        "error: DOI not found in CrossRef: 10.5555/not-in-crossref\n"
        "  (FIGCITE_TRACEBACK=1 for the full traceback)\n",
    )
    assert _files(store.DATA_DIR) == []
    assert crossref_asked == ["https://api.crossref.org/works/10.5555/not-in-crossref"]

    rc = cli.main([*argv, "--doi", DOI])
    out, err = capsys.readouterr()

    dest = _library(DOI)
    assert (rc, err) == (0, ""), out
    assert _files(store.DATA_DIR) == _in_library(dest)
    blob = dest.read_bytes()
    assert out == _report(DOI, "given on the command line", dest, blob)
    detail = _detail(
        pdf,
        rect=[50.0, 30.0, 110.0, 66.0],
        dpi=72,
        pixels=[60, 36],
        evidence="given on the command line",
    )
    _assert_filed(dest, _line(blob, DOI, detail))


def test_a_page_the_pdf_does_not_have_is_reported_and_leaves_nothing(
    tmp_path, crossref_asked, capsys
):
    """A crop that fails before anything is written: the error is crop()'s
    own page check, and cleaning up a scratch file that was never made does
    not replace it with an error of its own. Page 1 of the same PDF is
    filed."""
    pdf = _paper(tmp_path / "paper.pdf")

    rc = cli.main(["grab", "paper.pdf", "--page", "2", "--rect", "50,30,110,66", "--dpi", "72"])
    out, err = capsys.readouterr()

    assert (rc, out, err) == (
        1,
        "",
        "error: page 2 out of range (pdf has 1)\n  (FIGCITE_TRACEBACK=1 for the full traceback)\n",
    )
    assert _files(store.DATA_DIR) == []
    assert crossref_asked == []

    rc = cli.main(["grab", "paper.pdf", "--page", "1", "--rect", "50,30,110,66", "--dpi", "72"])
    out, err = capsys.readouterr()

    dest = _library(DOI)
    assert (rc, err) == (0, ""), out
    assert _files(store.DATA_DIR) == _in_library(dest)
    blob = dest.read_bytes()
    assert out == _report(DOI, "text of page 1", dest, blob)
    _assert_filed(
        dest,
        _line(blob, DOI, _detail(pdf, rect=[50.0, 30.0, 110.0, 66.0], dpi=72, pixels=[60, 36])),
    )
