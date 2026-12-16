"""Audit of figcite's command line: exit codes, stdout vs stderr, `--help`
accuracy, and what a mistyped argument does.

Test-only: no source module is changed here. Each bug found is reproduced by
a `strict=True` xfail whose reason names it; the test turns XPASS (and so
red) the day the bug is fixed, which is the cue to drop the marker. Every
test, xfail or not, first drives the legitimate path through the same command
and asserts it whole, so a refusal can never pass because the command
refuses everything.

No network: the conftest guard blocks every non-loopback socket in-process,
the CrossRef/Europe PMC lookups a test would reach are replaced, and the
subprocess tests point every proxy variable at a closed loopback port, so a
lookup nobody planned fails instead of going out. No GUI, no Windows: nothing
here starts PowerPoint, the clipboard watcher or PowerShell.
"""

from __future__ import annotations

import inspect
import os
import re
import subprocess
import sys
from pathlib import Path

import pymupdf
import pytest
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from figcite import cli, pmc, service, store
from figcite.provenance import Record

REPO = Path(__file__).resolve().parents[1]
A = "a" * 64
B = "b" * 64
TRACEBACK_HINT = "  (FIGCITE_TRACEBACK=1 for the full traceback)\n"
FILED_HINT = "  (the image file itself is unchanged; the manifest now carries the citation)\n"
UNDO_HINT = "  (no citation was written; `figcite dismiss --undo` puts it back)\n"


def _run(capsys, *argv):
    rc = cli.main(list(argv))
    got = capsys.readouterr()
    return rc, got.out, got.err


def _png(path: Path, colour=(200, 30, 30), size=(64, 48)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, colour).save(path)
    return path


def _deck_with_one_picture(path: Path) -> Path:
    """A one-slide .pptx holding one 3 x 2 inch picture nothing has sourced."""
    pic = _png(path.parent / "fig.png", size=(300, 200))
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(str(pic), Inches(1), Inches(1), Inches(3), Inches(2))
    prs.save(str(path))
    return path


def _capture(sha: str, utc: str, title: str, candidates=()) -> Record:
    return Record(
        sha256=sha,
        dhash="0" * 16,
        source_kind="clipboard",
        confirmed=False,
        captured_utc=utc,
        captured_local=utc,
        source_detail={
            "clipboard_capture": {"process": "firefox", "title": title},
            "candidates": list(candidates),
        },
    )


CANDIDATES = [
    {"doi": "10.5555/first", "title": "First candidate", "source": "open-tab"},
    {"doi": "10.5555/second", "title": "Second candidate", "source": "open-tab"},
]


@pytest.fixture
def queue(tmp_path, monkeypatch):
    """Two unconfirmed filed captures, m0 = A and m1 = B, both offering the
    same two candidates; an empty staging folder of the test's own."""
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(staging))
    store.put(_capture(A, "2026-12-01T09:00:00+00:00", "First page", CANDIDATES))
    store.put(_capture(B, "2026-12-02T09:00:00+00:00", "Second page", CANDIDATES))
    assert [i.cli_ref for i in service.pending_items()] == ["m0", "m1"]
    assert [i.ref for i in service.pending_items()] == [f"filed:{A}", f"filed:{B}"]


@pytest.fixture
def crossref(monkeypatch):
    """`record_for` without CrossRef: a DOI resolves to a fixed citation.
    Bound to the real signature so a call it would not accept fails here."""
    from figcite import _actions

    sig = inspect.signature(_actions.record_for)
    asked: list[str] = []

    def record_for(*args, **kwargs):
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        doi = bound.arguments["doi"]
        asked.append(doi)
        return Record(
            doi=doi,
            citation=f"Cited {doi}",
            short_cite=f"Cited {doi}",
            source_kind=bound.arguments["kind"],
            source_detail=bound.arguments["detail"],
            confirmed=bound.arguments["confirmed"],
        )

    monkeypatch.setattr(service, "record_for", record_for)
    monkeypatch.setattr(cli, "_record_for", record_for)
    return asked


def _states() -> dict[str, tuple]:
    return {
        sha[:1]: (r.confirmed, r.doi, r.citation, r.dismissed)
        for sha, r in store.all_records().items()
    }


# ------------------------------------------- negative indices wrap around


@pytest.mark.xfail(
    strict=True,
    reason="dismiss takes a negative index (`-1`, `m-1`) as a Python list index and "
    "dismisses the LAST pending capture instead of refusing it (cli.py:448-450)",
)
@pytest.mark.parametrize("index", ["-1", "m-1"])
def test_dismiss_refuses_a_negative_index(queue, capsys, index):
    # Positive control: an index `pending` printed dismisses that capture.
    assert _run(capsys, "dismiss", "m0", "--reason", "blank region") == (
        0,
        "dismissed m0: blank region\n" + UNDO_HINT,
        "",
    )
    assert _states() == {"a": (False, None, "", "blank region"), "b": (False, None, "", "")}

    # `pending` never prints a negative label; there is one capture left.
    got = _run(capsys, "dismiss", index, "--reason", "wrong one")
    assert _states() == {"a": (False, None, "", "blank region"), "b": (False, None, "", "")}, (
        "a negative index dismissed the last capture in the queue"
    )
    assert got == (2, "", f"no pending item {index} (have 1)\n")


@pytest.mark.xfail(
    strict=True,
    reason="confirm takes `m-1` as a Python list index and files a citation on the "
    "LAST pending capture instead of refusing it (cli.py:472-479)",
)
def test_confirm_refuses_a_negative_index(queue, capsys):
    assert _run(capsys, "confirm", "m0", "--cite", "Lab notebook 7") == (
        0,
        "resolved m0: Lab notebook 7\n" + FILED_HINT,
        "",
    )
    assert _states() == {"a": (True, None, "Lab notebook 7", ""), "b": (False, None, "", "")}

    got = _run(capsys, "confirm", "m-1", "--cite", "Somebody else")
    assert _states() == {"a": (True, None, "Lab notebook 7", ""), "b": (False, None, "", "")}, (
        "`confirm m-1` filed a citation on the last capture in the queue"
    )
    assert got == (2, "", "no pending item m-1 (have 1)\n")


@pytest.mark.xfail(
    strict=True,
    reason="confirm --pick -1 accepts the LAST candidate instead of refusing a "
    "candidate number `pending` never printed (service.py:391, reached via cli.py:487)",
)
def test_confirm_pick_refuses_a_negative_candidate(queue, crossref, capsys):
    # Positive control: candidate 1, as `pending` numbers them.
    assert _run(capsys, "confirm", "m0", "--pick", "1") == (
        0,
        "resolved m0: Cited 10.5555/second\n" + FILED_HINT,
        "",
    )
    assert crossref == ["10.5555/second"]

    got = _run(capsys, "confirm", "m0", "--pick", "-1")  # m0 is now B
    assert crossref == ["10.5555/second"], "a candidate was looked up for --pick -1"
    assert _states()["b"] == (False, None, "", ""), "--pick -1 filed the last candidate"
    assert got == (2, "", f"no candidate -1 on filed:{B}\n")


# ------------------------------------------------- grab --rect


@pytest.fixture
def pdf(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=100)
    page.draw_rect(pymupdf.Rect(40, 20, 160, 90), color=(1, 0, 0), fill=(1, 0, 0), width=0)
    doc.save("paper.pdf")
    doc.close()
    return tmp_path / "paper.pdf"


@pytest.mark.xfail(
    strict=True,
    reason="grab --rect with a non-number (`a,b,c,d`, a trailing comma) exits 1 with "
    'Python\'s "could not convert string to float" instead of the exit-2 usage line '
    "a wrong count gets (cli.py:109)",
)
@pytest.mark.parametrize("rect", ["a,b,c,d", "50,30,110,66,", "50;30;110;66"])
def test_grab_refuses_a_rect_that_is_not_numbers_like_one_of_the_wrong_length(
    pdf, crossref, capsys, rect
):
    # Positive control: four numbers crop and file.
    rc, out, err = _run(
        capsys,
        "grab",
        "paper.pdf",
        "--page",
        "1",
        "--rect",
        "50,30,110,66",
        "--dpi",
        "72",
        "--doi",
        "10.5555/grab",
    )
    assert (rc, err) == (0, "")
    assert out.splitlines()[0] == "DOI 10.5555/grab  (found in given on the command line)"
    assert out.splitlines()[1].startswith(f"tagged -> {store.LIBRARY}{os.sep}")
    # The refusal the command already gives a --rect of the wrong length.
    assert _run(capsys, "grab", "paper.pdf", "--page", "1", "--rect", "50,30,110") == (
        2,
        "",
        "--rect wants x0,y0,x1,y1\n",
    )

    assert _run(capsys, "grab", "paper.pdf", "--page", "1", "--rect", rect) == (
        2,
        "",
        "--rect wants x0,y0,x1,y1\n",
    )


# ------------------------------------------------- whereis on a missing file


@pytest.mark.xfail(
    strict=True,
    reason="whereis on a path that does not exist prints the KeyError repr "
    "`error: \"unrecognized ref 'nope.png'\"` instead of saying the image is "
    "missing (cli.py:226 -> service.py:701-702)",
)
def test_whereis_names_a_missing_image_as_missing(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _png(tmp_path / "fig.png")

    # Positive control: an image that exists, against the (empty) corpus.
    reason = service.whereis("fig.png")["reason"]
    assert _run(capsys, "whereis", "fig.png") == (0, f"  could not decide: {reason}\n", "")

    got = _run(capsys, "whereis", "nope.png")
    # Either of the two ways figcite already reports a missing input: `tag`'s
    # exit-2 refusal, or `bib`'s "no such file" through the top-level handler.
    assert got in {
        (2, "", "no such image: nope.png\n"),
        (1, "", "error: no such file: nope.png\n" + TRACEBACK_HINT),
    }, got


# ------------------------------------------------- apply --manifest


def _manifest_help() -> str:
    apply = cli.build_parser()._subparsers._group_actions[0].choices["apply"]
    return next(a.help for a in apply._actions if "--manifest" in a.option_strings)


@pytest.mark.xfail(
    strict=True,
    reason="apply --manifest is documented as a 'path stem', but a stem with a dot "
    "loses its last part: `--manifest talk.cited` writes (over) talk.csv/talk.json "
    "(cli.py:1073, deck.py:412)",
)
def test_apply_manifest_is_the_stem_its_help_says(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _deck_with_one_picture(tmp_path / "talk.pptx")
    assert _manifest_help() == "path stem for the .csv/.json manifest"

    # Positive control: a stem with no dot in it names the manifest.
    rc, out, err = _run(capsys, "apply", "talk.pptx", "-o", "one.pptx", "--manifest", "run1")
    assert (rc, err) == (0, "")
    assert out.splitlines()[:4] == [
        "wrote one.pptx",
        "  1 picture(s), 0 credited, 1 unsourced",
        "  manifest: run1.csv",
        "            run1.json",
    ]

    # The user's own talk.json, beside the deck.
    (tmp_path / "talk.json").write_text('{"mine": true}\n', encoding="utf-8")
    rc, out, err = _run(capsys, "apply", "talk.pptx", "-o", "two.pptx", "--manifest", "talk.cited")
    assert (rc, err) == (0, "")
    assert (tmp_path / "talk.json").read_text(encoding="utf-8") == '{"mine": true}\n', (
        "--manifest talk.cited overwrote the user's talk.json"
    )
    assert out.splitlines()[2:4] == ["  manifest: talk.cited.csv", "            talk.cited.json"]


# ------------------------------------------------- bib -o's default


def _bib_out_help() -> str:
    bib = cli.build_parser()._subparsers._group_actions[0].choices["bib"]
    return next(a.help for a in bib._actions if "--out" in a.option_strings)


@pytest.mark.xfail(
    strict=True,
    reason="bib --help says -o defaults to <source>.bib, but for an apply-manifest "
    ".json source (one of the three sources its help lists) nothing is written and "
    "the BibTeX goes to stdout (cli.py:1044 vs cli.py:701)",
)
def test_bib_out_help_matches_where_a_manifest_source_goes(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    prs = Presentation()
    prs.slides.add_slide(prs.slide_layouts[6])
    prs.save("talk.pptx")
    (tmp_path / "talk.cited.json").write_text("[]", encoding="utf-8")

    # Positive control: a deck source gets the documented default.
    assert _run(capsys, "bib", "talk.pptx") == (
        0,
        "wrote talk.bib\n",
        "  0 entr(ies) written\n",
    )
    assert (tmp_path / "talk.bib").exists()

    promises_derived_default = _bib_out_help() == "write here (default: <source>.bib)"
    rc, out, err = _run(capsys, "bib", "talk.cited.json")
    assert (rc, err) == (0, "  0 entr(ies) written\n")
    assert not promises_derived_default or (tmp_path / "talk.cited.bib").exists(), (
        f"--help promises <source>.bib, but a .json source printed {out!r} and wrote nothing"
    )


# ------------------------------------------------- apply on a cp1252 stdout


def _offline_env(home: Path, **extra) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("FIGCITE_")}
    dead = "http://127.0.0.1:9"
    env.update(
        FIGCITE_HOME=str(home),
        FIGCITE_STAGING_WIN=str(home / "staging"),
        FIGCITE_ZOTERO_CONFIG=str(home / "zotero-config.json"),
        FIGCITE_ZOTERO_CACHE=str(home / "zotero-cache"),
        FIGCITE_CACHE=str(home / "crossref-cache"),
        HTTP_PROXY=dead,
        HTTPS_PROXY=dead,
        http_proxy=dead,
        https_proxy=dead,
        NO_PROXY="",
        no_proxy="",
        PYTHONPATH=str(REPO),
        **extra,
    )
    return env


def _figcite(cwd: Path, *argv, **env) -> subprocess.CompletedProcess:
    """The real `python -m figcite`, in its own process, offline."""
    return subprocess.run(
        [sys.executable, "-m", "figcite", *argv],
        cwd=str(cwd),
        env=_offline_env(cwd / "home", **env),
        capture_output=True,
        timeout=120,
    )


@pytest.mark.xfail(
    strict=True,
    reason="apply prints U+26A0 for an unsourced picture; on a cp1252 stdout (Windows "
    "with output redirected) that raises UnicodeEncodeError after the deck is written, "
    "so the command exits 1 and the rest of its report is lost (cli.py:866)",
)
def test_apply_reports_on_a_windows_code_page_stdout(tmp_path):
    _deck_with_one_picture(tmp_path / "talk.pptx")

    # Positive control: the same deck, a UTF-8 stdout.
    r = _figcite(
        tmp_path, "apply", "talk.pptx", "-o", "a.pptx", "--no-manifest", PYTHONIOENCODING="utf-8"
    )
    assert (r.returncode, r.stderr) == (0, b"")
    assert r.stdout.decode("utf-8").splitlines() == [
        "wrote a.pptx",
        "  1 picture(s), 0 credited, 1 unsourced",
        "  ⚠ 1 image(s) had no recorded source; the credits slide says so explicitly "
        "rather than hiding it",
    ]

    r = _figcite(
        tmp_path, "apply", "talk.pptx", "-o", "b.pptx", "--no-manifest", PYTHONIOENCODING="cp1252"
    )
    assert (tmp_path / "b.pptx").exists()
    assert (r.returncode, r.stderr.decode("cp1252")) == (0, ""), (
        "the deck was written but the command reported failure"
    )
    assert r.stdout.decode("cp1252").splitlines()[:2] == [
        "wrote b.pptx",
        "  1 picture(s), 0 credited, 1 unsourced",
    ]


# ------------------------------------------------- register --this-work


@pytest.mark.xfail(
    strict=True,
    reason="register --this-work drops --adapted-from without a word, so the "
    "'[figure adapted from ...]' credit never reaches the slides (cli.py:547-556)",
)
def test_register_this_work_keeps_adapted_from(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        cli.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, 128, stdout="", stderr=""),
    )
    _png(tmp_path / "theirs.png", colour=(10, 120, 10))
    _png(tmp_path / "mine.png", colour=(10, 10, 200))

    # Positive control: the same flag on a cited figure is kept.
    rc, _out, err = _run(
        capsys,
        "register",
        "theirs.png",
        "--cite",
        "Smith 2020",
        "--adapted-from",
        "https://doi.org/10.5555/Original",
    )
    assert (rc, err) == (0, "")
    theirs = [r for r in store.all_records().values() if r.citation == "Smith 2020"]
    assert [r.adapted_from for r in theirs] == ["10.5555/Original"]

    rc, _out, err = _run(
        capsys,
        "register",
        "mine.png",
        "--this-work",
        "--adapted-from",
        "https://doi.org/10.5555/Original",
    )
    assert (rc, err) == (0, "")
    mine = [r for r in store.all_records().values() if r.citation == "This work"]
    assert [r.adapted_from for r in mine] == ["10.5555/Original"]


# ------------------------------------------------- corpus build --limit


def _europe_pmc(monkeypatch, dois):
    """Europe PMC without the network: every DOI is an open-access paper with
    no figures, so indexing one downloads nothing."""
    records = [
        pmc.PmcRecord(doi=d, pmcid=f"PMC{n}", title=f"Paper {n}", year="2024", is_open_access=True)
        for n, d in enumerate(dois, start=1)
    ]
    monkeypatch.setattr(pmc, "lookup_dois", lambda ds, batch=8: pmc.Lookup(records, {}))
    monkeypatch.setattr(pmc, "figures_of", lambda pmcid: [])
    monkeypatch.setattr(pmc, "image_urls", lambda pmcid: {})
    monkeypatch.setattr(pmc, "licence_of", lambda pmcid: "cc-by")
    monkeypatch.setattr(cli, "_corpus_dois", lambda: list(dois))


def _tally(out: str) -> dict[str, int]:
    return {m[1]: int(m[2]) for m in re.finditer(r"^  (\S+) +(\d+)$", out, re.M)}


@pytest.mark.xfail(
    strict=True,
    reason="corpus build --limit N stops at the Nth paper with `break`, so the DOIs "
    "after it get no outcome and the printed tally no longer adds up to the DOI "
    "count it announced (corpus.py:145-146)",
)
def test_corpus_build_limit_accounts_for_every_doi(monkeypatch, capsys):
    dois = ["10.5555/one", "10.5555/two", "10.5555/three"]
    _europe_pmc(monkeypatch, dois)

    # Positive control: without a limit every DOI is indexed and counted.
    rc, out, err = _run(capsys, "corpus", "build")
    assert (rc, err) == (0, "")
    assert out == (
        f"3 DOI(s) in your library; indexing the open-access ones...\n\n  {'indexed':20} 3\n"
    )

    rc, out, err = _run(capsys, "corpus", "build", "--limit", "1")
    assert (rc, err) == (0, "")
    assert out.splitlines()[0] == "3 DOI(s) in your library; indexing the open-access ones..."
    assert _tally(out)["indexed"] == 1
    assert sum(_tally(out).values()) == 3, f"3 DOIs announced, tally {_tally(out)}"


# ------------------------------------------------- the real process


def test_a_real_process_keeps_refusals_and_reports_on_their_own_streams(tmp_path):
    """`python -m figcite`, run for real: a refusal is exit 2 on stderr with
    nothing on stdout; the same command given what it needs is exit 0 on
    stdout with nothing on stderr."""
    _png(tmp_path / "fig.png")

    r = _figcite(tmp_path, "tag", "missing.png", "--cite", "Smith 2020")
    assert (r.returncode, r.stdout, r.stderr) == (2, b"", b"no such image: missing.png\n")

    r = _figcite(tmp_path, "tag", "fig.png")
    assert (r.returncode, r.stdout, r.stderr) == (
        2,
        b"",
        b"need at least one of --doi, --cite, --url\n",
    )

    # Positive control: the same image, cited.
    r = _figcite(tmp_path, "tag", "fig.png", "--cite", "Smith 2020", PYTHONIOENCODING="utf-8")
    assert (r.returncode, r.stderr) == (0, b"")
    lines = r.stdout.decode("utf-8").splitlines()
    assert lines[0].startswith(f"tagged -> {tmp_path / 'home' / 'library'}{os.sep}")
    assert lines[1:3] == ["  Smith 2020", "  license: not stated by publisher (unknown)"]


def test_a_real_process_turns_a_bad_flag_into_usage_on_stderr(tmp_path):
    r = _figcite(tmp_path, "tag", "fig.png", "--bogus")
    assert (r.returncode, r.stdout) == (2, b"")
    assert r.stderr.decode().splitlines()[-1] == "figcite: error: unrecognized arguments: --bogus"
    assert r.stderr.decode().startswith("usage: figcite ")

    r = _figcite(tmp_path)
    assert (r.returncode, r.stdout) == (2, b"")
    assert (
        r.stderr.decode()
        .splitlines()[-1]
        .startswith("figcite: error: the following arguments are required: cmd")
    )

    # Positive control: --version is an answer, on stdout, exit 0.
    r = _figcite(tmp_path, "--version")
    assert (r.returncode, r.stderr) == (0, b"")
    assert re.fullmatch(rb"figcite \S+\n", r.stdout), r.stdout


def test_a_real_process_reports_a_failure_in_one_line_and_the_traceback_on_request(tmp_path):
    r = _figcite(tmp_path, "bib", "nowhere.pptx")
    assert (r.returncode, r.stdout, r.stderr.decode()) == (
        1,
        b"",
        "error: no such file: nowhere.pptx\n" + TRACEBACK_HINT,
    )

    r = _figcite(tmp_path, "bib", "nowhere.pptx", FIGCITE_TRACEBACK="1")
    err = r.stderr.decode()
    assert (r.returncode, r.stdout) == (1, b"")
    assert err.startswith("error: no such file: nowhere.pptx\nTraceback (most recent call last):\n")
    assert err.endswith("FileNotFoundError: no such file: nowhere.pptx\n")
    assert TRACEBACK_HINT not in err

    # Positive control: a source that exists is turned into BibTeX.
    prs = Presentation()
    prs.slides.add_slide(prs.slide_layouts[6])
    prs.save(str(tmp_path / "talk.pptx"))
    r = _figcite(tmp_path, "bib", "talk.pptx")
    assert (r.returncode, r.stdout, r.stderr) == (
        0,
        b"wrote talk.bib\n",
        b"  0 entr(ies) written\n",
    )
