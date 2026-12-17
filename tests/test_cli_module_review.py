"""Defects found reading `figcite/cli.py` whole, each pinned where it was seen.

Every test here was run against the code before its fix and failed for the
reason its docstring names; each carries the positive control that the
legitimate path still works in the same test.

1. A pending label is a number `figcite pending` printed. `cmd_confirm` and
   `cmd_dismiss` read it with `int()` and indexed a list with the result, and
   a list index reads a negative from the end: `figcite dismiss -1` (or
   `m-1`, or `confirm -1`) acted on the LAST capture, one no label names, and
   reported success. `int()` also reads "+1", " 1", "1_0" and other scripts'
   digits, so several spellings named a capture `pending` never printed.
2. `confirm --pick -1` reached the service, which indexes the candidate list
   with it, so it filed the LAST candidate as a confirmed citation.
3. `grab --rect` with a value that is not a number exited 1 with Python's
   "could not convert string to float", where a rect with the wrong count of
   numbers exits 2 with "--rect wants x0,y0,x1,y1": the same malformed flag,
   two answers, and `main` documents exit 1 as "figcite ran and something
   broke".
4. `audit` on a .pptx labelled a record with no short cite and no DOI (a
   clipboard capture filed with context only) `None`; the PDF route already
   fell back to the capture's context and then "(context only)".
5. `corpus build` handed `corpus.build` the same DOI once per Zotero item
   that carries it. A library with a paper saved twice (Zotero permits it,
   and the live library this was written against has 17 such titles) had
   the paper's figures downloaded twice, counted twice in the tally and
   against `--limit`, and "N DOI(s) in your library" over-counted.
"""

from __future__ import annotations

import dataclasses
import hashlib
import http
import json
import random
from typing import Any

import pymupdf
import pytest
import requests
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Emu, Inches
from requests.adapters import HTTPAdapter

from figcite import cli, corpus, crossref, pdfgrab, service, store, zotero
from figcite.provenance import Record, now_stamps, sha256_bytes


def _run(capsys, *argv):
    rc = cli.main(list(argv))
    got = capsys.readouterr()
    return rc, got.out, got.err


# ------------------------------------------------------------- shared fixtures


@pytest.fixture
def staging(tmp_path, monkeypatch):
    """An empty staging folder of this test's own (the documented override)."""
    folder = tmp_path / "staging"
    folder.mkdir()
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(folder))
    return folder


def _stage(folder, name, candidates):
    png = folder / f"{name}.png"
    Image.new("RGB", (40, 40), (10, 90, 140)).save(png)
    (folder / f"{name}.pending.json").write_text(
        json.dumps(
            {
                "png": str(png),
                "capture": {"process": "firefox", "title": "A paper"},
                "inference": {"kind": "browser", "candidates": candidates},
            }
        ),
        encoding="utf-8",
    )
    return png


def _file_capture(sha_char, title, candidates=()):
    """A clipboard capture already in the library, with context but no source."""
    u, loc = now_stamps()
    rec = Record(
        sha256=sha_char * 64,
        dhash="2" * 16,
        source_kind="clipboard",
        confirmed=False,
        captured_utc=u,
        captured_local=loc,
        source_detail={
            "clipboard_capture": {"process": "firefox", "title": title},
            "candidates": list(candidates),
        },
    )
    store.put(rec)
    return rec


def _crossref_serves_any_doi(monkeypatch, tmp_path):
    """Answer every CrossRef work request at requests' transport adapter, and
    record each URL asked, so a test can tell which DOI a command looked up."""
    asked: list[str] = []

    def send(adapter, request, **_kw: Any) -> requests.Response:
        asked.append(request.url)
        doi = request.url.split("/works/", 1)[1]
        work = {
            "DOI": doi,
            "type": "journal-article",
            "title": [f"Work {doi}"],
            "author": [{"given": "Ada", "family": "Okafor"}],
            "issued": {"date-parts": [[2019]]},
            "container-title": ["Annals"],
        }
        response = requests.Response()
        response.status_code = 200
        response.reason = http.HTTPStatus(200).phrase
        response._content = json.dumps({"status": "ok", "message": work}).encode()
        response.encoding = "utf-8"
        response.url = request.url
        response.request = request
        return response

    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "crossref-cache")
    monkeypatch.setattr(crossref, "_MIN_INTERVAL", 0.0)
    return asked


# ------------------------------------------------- 1. pending labels, strictly


@pytest.mark.parametrize("label", ["-1", "m-1", "-2", "m-2", "+1", "m+1", " 1", "1_0", "١"])
def test_dismiss_refuses_a_label_pending_never_printed(staging, capsys, label):
    """Unfixed, "-1" and "m-1" dismissed m1 (the last of two) and "+1"/" 1"
    and Arabic-Indic one dismissed m1 under a label `pending` never prints."""
    first = _file_capture("a", "first capture")
    last = _file_capture("b", "second capture")
    assert [i.cli_ref for i in service.pending_items()] == ["m0", "m1"]

    assert _run(capsys, "dismiss", label, "--reason", "blank region") == (
        2,
        "",
        f"no pending item {label} (have 2)\n",
    )
    assert store.get(first.sha256).dismissed == ""
    assert store.get(last.sha256).dismissed == ""

    # Positive control: the label pending did print acts on exactly that one.
    rc, out, err = _run(capsys, "dismiss", "m1", "--reason", "blank region")
    assert (rc, err) == (0, ""), err
    assert out.splitlines()[0] == "dismissed m1: blank region"
    assert store.get(last.sha256).dismissed == "blank region"
    assert store.get(first.sha256).dismissed == ""


@pytest.mark.parametrize("label", ["d-1", "-1", "d+0"])
def test_undo_refuses_a_label_pending_never_printed(staging, capsys, label):
    first = _file_capture("a", "first capture")
    last = _file_capture("b", "second capture")
    for rec in (first, last):
        service.dismiss(f"filed:{rec.sha256}", reason="blank")
    assert [i.ref for i in service.dismissed_items()] == [
        f"filed:{first.sha256}",
        f"filed:{last.sha256}",
    ]

    assert _run(capsys, "dismiss", "--undo", label) == (
        2,
        "",
        f"no dismissed item {label} (have 2)\n",
    )
    assert (store.get(first.sha256).dismissed, store.get(last.sha256).dismissed) == (
        "blank",
        "blank",
    )

    # Positive control: d1 restores the second, and only it.
    assert _run(capsys, "dismiss", "--undo", "d1") == (
        0,
        "restored d1 to the pending queue\n",
        "",
    )
    assert (store.get(first.sha256).dismissed, store.get(last.sha256).dismissed) == (
        "blank",
        "",
    )


@pytest.mark.parametrize("label", ["-1", "m-1", "+0", "m 0"])
def test_confirm_refuses_a_label_pending_never_printed(staging, capsys, label):
    """Unfixed, "-1" filed the last staged capture and "m-1" resolved the last
    filed one, each with a citation the user typed for another."""
    _stage(staging, "clip-1", [])
    last_staged = _stage(staging, "clip-2", [])
    first = _file_capture("a", "first capture")
    last = _file_capture("b", "second capture")
    pool = 2

    assert _run(capsys, "confirm", label, "--cite", "Band et al. 2014") == (
        2,
        "",
        f"no pending item {label} (have {pool})\n",
    )
    assert last_staged.exists()
    assert (store.get(first.sha256).confirmed, store.get(last.sha256).confirmed) == (False, False)

    # Positive control: the printed labels still resolve their own captures.
    rc, out, err = _run(capsys, "confirm", "m1", "--cite", "Band et al. 2014")
    assert (rc, err) == (0, ""), err
    assert out.splitlines()[0] == "resolved m1: Band et al. 2014"
    assert (store.get(first.sha256).confirmed, store.get(last.sha256).confirmed) == (False, True)
    rc, out, err = _run(capsys, "confirm", "1", "--cite", "Band et al. 2014")
    assert (rc, err) == (0, ""), err
    assert not last_staged.exists()


def test_a_label_with_leading_zeros_still_names_its_capture(staging, capsys):
    """`m01` is the same number `pending` printed as `m1`: digits, not a
    spelling, are what the label is checked for."""
    _file_capture("a", "first capture")
    last = _file_capture("b", "second capture")
    rc, out, err = _run(capsys, "dismiss", "m01", "--reason", "blank")
    assert (rc, err) == (0, ""), err
    assert store.get(last.sha256).dismissed == "blank"


# ------------------------------------------------------- 2. --pick, strictly


CANDIDATES = [
    {"score": 88, "doi": "10.5555/figcite.cand0", "title": "Zero", "source": "crossref"},
    {"score": 70, "doi": "10.5555/figcite.cand1", "title": "One", "source": "crossref"},
]


def test_a_negative_pick_files_no_candidate_on_a_filed_capture(
    staging, tmp_path, monkeypatch, capsys
):
    """Unfixed, `--pick -1` looked up and filed cand 1 (the last), confirmed."""
    asked = _crossref_serves_any_doi(monkeypatch, tmp_path)
    rec = _file_capture("c", "a capture", CANDIDATES)

    assert _run(capsys, "confirm", "m0", "--pick", "-1") == (
        2,
        "",
        f"no candidate -1 on filed:{rec.sha256}\n",
    )
    assert asked == []
    assert store.get(rec.sha256).confirmed is False

    # Positive control: the number pending printed files that candidate.
    rc, out, err = _run(capsys, "confirm", "m0", "--pick", "1")
    assert (rc, err) == (0, ""), err
    assert asked == ["https://api.crossref.org/works/10.5555/figcite.cand1"]
    got = store.get(rec.sha256)
    assert (got.doi, got.confirmed) == ("10.5555/figcite.cand1", True)


def test_a_negative_pick_files_no_candidate_on_a_staged_capture(
    staging, tmp_path, monkeypatch, capsys
):
    asked = _crossref_serves_any_doi(monkeypatch, tmp_path)
    png = _stage(staging, "clip-1", CANDIDATES)
    dest = tmp_path / "fig.png"

    assert _run(capsys, "confirm", "0", "--pick", "-2", "-o", str(dest)) == (
        2,
        "",
        "no candidate -2 on staged:clip-1.png\n",
    )
    assert asked == []
    assert png.exists() and not dest.exists()

    # Positive control.
    rc, out, err = _run(capsys, "confirm", "0", "--pick", "0", "-o", str(dest))
    assert (rc, err) == (0, ""), err
    assert asked == ["https://api.crossref.org/works/10.5555/figcite.cand0"]
    sha = hashlib.sha256(dest.read_bytes()).hexdigest()
    assert store.all_records()[sha].doi == "10.5555/figcite.cand0"
    assert not png.exists()


# ------------------------------------------------------- 3. --rect, one answer


def _pdf(path):
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=200)
    page.draw_rect(pymupdf.Rect(20, 20, 180, 120), color=(0, 0, 1), fill=(0.2, 0.5, 0.8))
    doc.save(str(path))
    doc.close()
    return path


@pytest.mark.parametrize(
    "rect", ["1,2,3,x", "a,b,c,d", "1,,2,3", "1;2;3;4", "0x1,2,3,4", ",,,", "1,2,3,4e"]
)
def test_a_rect_that_is_not_numbers_is_refused_like_a_short_one(
    tmp_path, monkeypatch, capsys, rect
):
    """Unfixed: exit 1, "error: could not convert string to float: 'x'"."""
    pdf = _pdf(tmp_path / "paper.pdf")
    monkeypatch.setattr(cli.store, "DATA_DIR", tmp_path / "data")

    assert _run(capsys, "grab", str(pdf), "--page", "1", "--rect", rect) == (
        2,
        "",
        "--rect wants x0,y0,x1,y1\n",
    )
    assert _run(capsys, "grab", str(pdf), "--page", "1", "--rect", "1,2,3") == (
        2,
        "",
        "--rect wants x0,y0,x1,y1\n",
    )
    assert not (tmp_path / "data").exists() or not list((tmp_path / "data").iterdir())

    # Positive control: four numbers, spaced as a person types them, reach the
    # real crop, which writes the region and (no DOI in this PDF) leaves it.
    rc, out, err = _run(
        capsys, "grab", str(pdf), "--page", "1", "--rect", " 0.1, 0.1 ,0.9,0.6", "--frac"
    )
    assert (rc, err) == (1, ""), err
    assert out.splitlines()[0].startswith("no DOI found: "), out
    left = out.splitlines()[1].removeprefix("cropped image left at ")
    with Image.open(left) as im:
        # 0.8 x 0.5 of a 200-point page at 300 dpi, within MuPDF's rounding.
        assert abs(im.width - 0.8 * 200 * 300 / 72) <= 2, im.size
        assert abs(im.height - 0.5 * 200 * 300 / 72) <= 2, im.size


def test_a_numeric_rect_reaches_crop_as_four_floats(tmp_path, monkeypatch, capsys):
    """The parse itself, read at the call: exponent and sign forms are numbers."""
    asked: list = []

    def crop(pdf, page, out_path, *, rect=None, frac=False, dpi=300, image_index=None):
        asked.append(rect)
        raise ValueError("stop here")

    monkeypatch.setattr(pdfgrab, "crop", crop)
    monkeypatch.setattr(cli.store, "DATA_DIR", tmp_path / "data")
    pdf = _pdf(tmp_path / "paper.pdf")
    rc, _out, err = _run(capsys, "grab", str(pdf), "--page", "1", "--rect", "1e1,-2,+3.5, 4")
    assert rc == 1 and err.startswith("error: stop here\n"), err
    assert asked == [(10.0, -2.0, 3.5, 4.0)]


# ------------------------------------------------- 4. audit labels on a .pptx

INCH = 914400


def _figure(path, seed, size=(240, 180)):
    rng = random.Random(seed)
    im = Image.new("RGB", size, (250, 250, 248))
    d = ImageDraw.Draw(im)
    for _ in range(20):
        x0, y0 = rng.randrange(size[0] - 40), rng.randrange(size[1] - 40)
        w, h = rng.randrange(10, 60), rng.randrange(10, 50)
        col = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        d.rectangle([x0, y0, x0 + w, y0 + h], fill=col)
    im.save(path)
    return path


CONTEXT_ONLY = Record(
    source_kind="clipboard",
    source_detail={"clipboard_capture": {"process": "firefox", "title": "Figure 2 | Plant Phys"}},
    captured_local="2026-12-09T10:04:05-05:00",
    confirmed=False,
)
CONTEXT_LINE = 'captured from firefox — window: "Figure 2 | Plant Phys" — 2026-12-09 10:04:05'
BLANK = Record(source_kind="generated", confirmed=True)
CITED = Record(
    doi="10.5555/figcite.audit.cited",
    short_cite="Moreau & Tanaka 2022",
    source_kind="pdf-crop",
    confirmed=True,
)


def test_a_deck_audit_never_labels_a_record_none(tmp_path, capsys):
    """A real deck through the real auditor. Unfixed, the first two rows read
    `UNC None` and `ok  None`."""
    assert CONTEXT_ONLY.context_line() == CONTEXT_LINE and len(CONTEXT_LINE) > 60
    assert BLANK.context_line() == ""
    pics = []
    for seed, rec in ((11, CONTEXT_ONLY), (12, BLANK), (13, CITED)):
        path = _figure(tmp_path / f"f{seed}.png", seed)
        store.put(dataclasses.replace(rec, sha256=sha256_bytes(path.read_bytes())))
        pics.append(path)
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    for i, (name, img) in enumerate(zip(("Captured", "Mine", "Cited"), pics)):
        slide.shapes.add_picture(
            str(img), Inches(0.2 + 3 * i), Inches(0.2), Emu(2 * INCH), Emu(2 * INCH)
        )
        slide.shapes[-1].name = name
    deck_path = tmp_path / "talk.pptx"
    prs.save(str(deck_path))

    rc, out, err = _run(capsys, "audit", str(deck_path))

    assert out == (
        f"{deck_path}: 3 picture(s), 3 with provenance, 1 unconfirmed, "
        "0 substantive but unsourced\n"
        f"  slide   1  Captured                     UNC {CONTEXT_LINE[:60]} [manifest-sha256]\n"
        "  slide   1  Mine                         ok  (context only) [manifest-sha256]\n"
        # Positive control: a record with a short cite is labelled by it.
        "  slide   1  Cited                        ok  Moreau & Tanaka 2022 [manifest-sha256]\n"
    ), out
    assert (rc, err) == (0, "")


# ------------------------------------------- 5. one DOI, one corpus outcome


def test_corpus_build_asks_about_each_paper_once(capsys, monkeypatch):
    """Zotero is answered at requests' transport adapter, so the snapshot is
    written and read by the real code; only `corpus.build` (Europe PMC) is a
    recorder. Unfixed, build was asked for 10.1111/dup.1 three times."""
    raw_items = [
        {"key": "A", "data": {"key": "A", "title": "One", "DOI": "10.1111/Dup.1"}},
        {"key": "B", "data": {"key": "B", "title": "Two", "DOI": "10.1111/other.2"}},
        # The same paper saved again, its DOI written in lower case.
        {"key": "C", "data": {"key": "C", "title": "One", "DOI": "10.1111/dup.1"}},
        # ...and a third time, only as a doi.org url.
        {"key": "D", "data": {"key": "D", "title": "One", "url": "https://doi.org/10.1111/DUP.1"}},
        {"key": "E", "data": {"key": "E", "title": "No DOI", "url": "https://example.org/"}},
    ]

    def zotero_api(adapter, request, **kw):
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(raw_items).encode()
        response.url = request.url or ""
        response.request = request
        return response

    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "not-a-real-key")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", "7070707")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_TYPE", "user")
    monkeypatch.setattr(HTTPAdapter, "send", zotero_api)
    zotero.sync()
    assert [i["doi"] for i in zotero.library()] == [
        "10.1111/Dup.1",
        "10.1111/other.2",
        "10.1111/dup.1",
        "10.1111/DUP.1",
        "",
    ]

    asked: list[list[str]] = []

    def build(dois, limit=None):
        asked.append(list(dois))
        return [corpus.BuildOutcome(d, "", "no-pmc-copy") for d in dois]

    monkeypatch.setattr(corpus, "build", build)
    assert cli.main(["corpus", "build"]) == 0
    out = capsys.readouterr().out

    # DOIs are case-insensitive; the first spelling the library holds is kept.
    # Positive control: the distinct paper and the order are untouched.
    assert asked == [["10.1111/Dup.1", "10.1111/other.2"]]
    assert out == (
        "2 DOI(s) in your library; indexing the open-access ones...\n\n  no-pmc-copy          2\n"
    ), out


# ------------------------------------------------------- the module as a script


def test_running_the_module_exits_with_mains_code(staging, monkeypatch, capsys):
    """`python -m figcite.cli` passes main()'s return to sys.exit.

    tests/test_cli_command_output.py drives this in a subprocess, which
    coverage does not follow; run here in-process so the line is measured,
    with a command whose code is neither 0 nor argparse's own.
    """
    import runpy
    import sys
    import warnings

    monkeypatch.setattr(sys, "argv", ["figcite", "dismiss", "--undo", "d5"])
    with warnings.catch_warnings():
        # runpy notes that figcite.cli is already imported; it is, by this file.
        warnings.simplefilter("ignore", RuntimeWarning)
        with pytest.raises(SystemExit) as stop:
            runpy.run_module("figcite.cli", run_name="__main__")
    assert stop.value.code == 2
    assert capsys.readouterr() == ("", "no dismissed item d5 (have 0)\n")

    # Positive control: a label that names an item exits 0 the same way.
    rec = _file_capture("e", "a capture")
    service.dismiss(f"filed:{rec.sha256}", reason="blank")
    monkeypatch.setattr(sys, "argv", ["figcite", "dismiss", "--undo", "d0"])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        with pytest.raises(SystemExit) as stop:
            runpy.run_module("figcite.cli", run_name="__main__")
    assert stop.value.code == 0
    assert capsys.readouterr() == ("restored d0 to the pending queue\n", "")
