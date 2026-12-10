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
    """Each test runs in its own directory, at one fixed moment."""
    monkeypatch.chdir(tmp_path)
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
    crop, untagged.

    Doing what the third line says -- the same command with `--doi` -- files
    it, so exit 1 was about the missing DOI and not about the crop."""
    pdf = _paper(tmp_path / "paper.pdf", doi=None)
    argv = ["grab", "paper.pdf", "--page", "1", "--rect", "50,30,110,66", "--dpi", "72"]

    rc = cli.main(argv)
    out, err = capsys.readouterr()

    scratch = store.DATA_DIR / "tmp-crop.png"
    assert (rc, err) == (1, ""), out
    assert out == (
        f"no DOI found: {NO_DOI_IN_PDF}\n"
        f"cropped image left at {scratch}\n"
        "re-run with --doi 10.xxxx/yyyy to attach a citation\n"
    )
    assert _files(store.DATA_DIR) == ["tmp-crop.png"]
    assert _pixels(scratch) == ((60, 36), [(60 * 36, RED)])
    assert read_embedded(scratch.read_bytes()) is None
    assert _filed() == []
    assert crossref_asked == []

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
    assert crossref_asked == [f"https://api.crossref.org/works/{DOI}"]
