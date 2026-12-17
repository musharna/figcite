"""Audit: what figcite does when an optional package, an external program or a
file it expects is not there.

The rule under test is the one `match.py` states for itself: "could not look"
must never read as "looked and found nothing", and a missing piece must
surface as an error that names it, not as a failure somewhere deep inside.

Absence is produced for real wherever the code reaches for the thing itself:
an import blocker in a fresh interpreter for a Python package, an empty PATH
or a path that does not exist for a program, a file that is not on disk. A
stand-in program is used only where the test needs one that IS present (the
positive controls); each is a real executable the code under test runs.

The tests marked `xfail(strict=True)` reproduce defects found by this audit.
Each passes the moment its defect is fixed, and strict mode then fails the
suite so the marker is removed with the fix. Each also names, in `raises=`,
the one exception its defect check raises (`Reproduced`, or what the code
under test leaks), so a positive control or setup step that breaks is a
FAILED test, not one more "xfailed" credited to the defect.
"""

from __future__ import annotations

import io
import json
import os
import random
import sqlite3
import stat
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from figcite import autostart, bibtex, cli, corpus, match, zotero
from figcite.provenance import Record, dhash_bytes

REPO = Path(__file__).resolve().parents[1]


class Reproduced(Exception):
    """Raised only by the check that pins a defect, never by a control.

    Deliberately not an AssertionError: the positive controls in the same
    tests fail with AssertionError, and `xfail(raises=Reproduced)` must not
    count one of those as the defect.
    """


def _reproduces(fixed: bool, observed: str) -> None:
    """The defect check: passes once fixed, raises `Reproduced` while not."""
    if not fixed:
        raise Reproduced(observed)


# Run `figcite` in a fresh interpreter in which the top-level modules named in
# argv[1] (comma-separated, may be empty) cannot be imported, exactly as if
# they were not installed: the import fails with ModuleNotFoundError naming
# the module, which is what Python raises for one that is absent. The fresh
# interpreter matters: this test session has long since imported cv2 and
# PyMuPDF, so blocking them here would test nothing.
#
# The Windows interop path is pointed at a file that does not exist, so on a
# WSL workstation the run cannot shell out to powershell.exe and read the
# real Firefox session (which would put the person's open tabs into the
# output). Off WSL that is already the state of the machine.
HARNESS = r"""
import os, sys

class _Absent:
    def __init__(self, names):
        self.names = {n for n in names if n}
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in self.names:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None

_absent = _Absent(sys.argv[1].split(","))
sys.meta_path.insert(0, _absent)
try:
    import figcite.clipboard as _clipboard
    _clipboard.PS_EXE = os.path.join(os.environ["FIGCITE_HOME"], "absent-ps.exe")
except ImportError as e:
    # Only a module this run made absent (clipboard imports pdfgrab, so
    # blocking PyMuPDF lands here). Any other import failure is a broken
    # harness and must say so. With clipboard unimportable, nothing can reach
    # the Windows shell: every route to it (browser, autostart) imports
    # clipboard. (The harness text never names that program: conftest refuses
    # to run any argv that does, and this whole string is one.)
    if (e.name or "").split(".")[0] not in _absent.names:
        raise

from figcite import cli
sys.exit(cli.main(sys.argv[2:]))
"""


def _figcite(tmp_path: Path, absent: list[str], *argv: str) -> tuple[int, str, str]:
    home = tmp_path / "home"
    env = {
        **os.environ,
        "FIGCITE_HOME": str(home),
        "FIGCITE_STAGING_WIN": str(tmp_path / "staging"),
    }
    env.pop("FIGCITE_TRACEBACK", None)  # the one-line error, as a user sees it
    run = subprocess.run(
        [sys.executable, "-c", HARNESS, ",".join(absent), *argv],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return run.returncode, run.stdout, run.stderr


def _textured(seed: int, size=(320, 320)) -> Image.Image:
    """A figure with enough corners for ORB (tests/test_match_orb.py's recipe)."""
    rnd = random.Random(seed)
    im = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(im)
    for _ in range(90):
        x, y = rnd.randrange(size[0] - 40), rnd.randrange(size[1] - 40)
        w, h = rnd.randrange(8, 38), rnd.randrange(8, 38)
        col = (rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
        (d.rectangle if rnd.random() < 0.5 else d.ellipse)([x, y, x + w, y + h], fill=col)
    return im


def _png_bytes(img: Image.Image) -> bytes:
    b = io.BytesIO()
    img.save(b, "PNG")
    return b.getvalue()


def _executable(path: Path, source: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


# ------------------------------------------------------------ opencv (extra)


@pytest.mark.skipif(not match.opencv_available(), reason="the positive control needs opencv")
def test_whereis_without_opencv_says_a_crop_could_not_be_matched_and_names_the_extra(tmp_path):
    """`opencv` is the `figcite[match]` extra. Without it, a cropped figure
    that IS in the corpus must come back as "could not decide", naming the
    extra -- never "not in your corpus", which is a claim about the corpus
    that no search made."""
    home = tmp_path / "home"
    images = home / "corpus" / "images"
    images.mkdir(parents=True)
    figure = _textured(11)
    figure.save(images / "fig1.png")
    conn = sqlite3.connect(home / "corpus" / "figures.sqlite")
    conn.executescript(corpus.SCHEMA)
    corpus.upsert(
        conn,
        corpus.FigureRow(
            pmcid="PMC1",
            doi="10.1/right",
            label="Figure 1",
            caption="the figure the crop was cut from",
            licence="cc-by",
            source_url="",
            dhash=dhash_bytes(_png_bytes(figure)),
            width=320,
            height=320,
            image_path="fig1.png",
        ),
    )
    conn.close()
    crop = tmp_path / "crop.png"
    figure.crop((0, 0, 176, 176)).save(crop)

    rc, out, err = _figcite(tmp_path, ["cv2"], "whereis", str(crop))

    assert (rc, err) == (0, ""), err
    assert out == (
        "  could not decide: no perceptual-hash hit; dhash cannot see a crop, so "
        "this is not evidence the figure is absent; opencv is not installed, so a "
        "cropped figure cannot be matched; install figcite[match] to enable it\n"
    )

    # Positive control: the same corpus, the same crop, with opencv importable,
    # is found -- so the verdict above was opencv's absence and nothing else.
    rc, out, err = _figcite(tmp_path, [], "whereis", str(crop))
    assert (rc, err) == (0, ""), err
    lines = out.splitlines()
    assert lines[0] == "  found in your corpus", out
    assert lines[1].startswith("  [0] 10.1/right  [orb] "), out
    assert lines[1].endswith(" inliers"), out


def test_descriptors_are_not_cached_without_opencv_and_are_with_it(tmp_path, monkeypatch):
    """`corpus.write_descriptors` returns False and writes nothing when cv2
    cannot be imported. Driven through the real `opencv_available`, with the
    import itself failing, not a stand-in for the check."""
    monkeypatch.setattr(corpus, "DESCRIPTOR_DIR", tmp_path / "descriptors")
    blob = _png_bytes(_textured(5))

    with monkeypatch.context() as m:
        m.setitem(sys.modules, "cv2", None)  # `import cv2` -> ImportError
        assert match.opencv_available() is False
        assert corpus.write_descriptors("a.png", blob) is False
    assert not (tmp_path / "descriptors").exists()

    if not match.opencv_available():
        pytest.skip("the positive control needs opencv")
    assert corpus.write_descriptors("a.png", blob) is True
    assert sorted(p.name for p in (tmp_path / "descriptors").iterdir()) == ["a.png.npz"]


# ---------------------------------------------------- matplotlib and git


def test_mplhook_without_matplotlib_or_git(tmp_path, monkeypatch):
    """matplotlib is the caller's package, not a figcite dependency, and git
    may not be installed. `install()` without matplotlib must raise the import
    error naming it and leave nothing half-installed; `savefig` needs neither
    and records `git_commit: None` (not recorded) when there is no git."""
    from figcite import mplhook

    with monkeypatch.context() as m:
        m.setitem(sys.modules, "matplotlib", None)
        m.setitem(sys.modules, "matplotlib.figure", None)
        with pytest.raises(ModuleNotFoundError) as e:
            mplhook.install(cite="Mine")
        assert e.value.name == "matplotlib.figure"
        assert mplhook.installed() is False

    class Fig:
        """Anything with matplotlib's `savefig(path, metadata=..., **kw)`."""

        def savefig(self, path, metadata=None, **kw):
            Image.new("RGB", (8, 8), (10, 20, 30)).save(path)

    no_git = tmp_path / "empty-bin"
    no_git.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)

    with monkeypatch.context() as m:
        m.setenv("PATH", str(no_git))
        rec = mplhook.savefig(Fig(), str(repo / "a.png"), cite="Mine", register=False)
    assert rec.source_detail["git_commit"] is None
    assert rec.citation == "Mine"
    assert (repo / "a.png").exists()

    # Positive control: with git on PATH, in a repository with a commit, the
    # same call records that commit.
    for k, v in {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }.items():
        monkeypatch.setenv(k, v)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    rec = mplhook.savefig(Fig(), str(repo / "b.png"), cite="Mine", register=False)
    assert rec.source_detail["git_commit"] == head
    assert len(head) == 40


# ------------------------------------------------------------- powershell.exe


def test_autostart_status_off_windows_is_an_error_not_a_report_of_nothing_running(
    tmp_path, monkeypatch, capsys
):
    """With no powershell.exe (any machine that is not WSL), `autostart
    status` cannot observe anything. It must fail naming the program, and must
    not print "NOT installed" / "NOT WATCHING", which would be claims about a
    machine it never looked at."""
    # conftest refuses, in a non-live test, any subprocess whose argv contains
    # the word "powershell" -- and the process probes' script text does
    # (`Name='powershell.exe'`). Left alone, the refusal is what this test
    # would observe, not the absent program. So the real `_ps` runs, launching
    # the real (absent, then stand-in) program, with that word spelled out of
    # the script it passes; nothing reads the script but Windows.
    real_ps = autostart._ps

    def ps(script: str, timeout: int = 120):
        return real_ps(script.replace("powershell.exe", "PS.EXE"), timeout)

    monkeypatch.setattr(autostart, "_ps", ps)
    exe = tmp_path / "ps-stand-in.exe"
    monkeypatch.setattr(autostart, "PS_EXE", str(exe))
    monkeypatch.setattr(autostart, "_log_path", lambda: tmp_path / "watch.log")
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(tmp_path / "staging"))

    rc = cli.main(["autostart", "status"])
    out, err = capsys.readouterr()

    assert (rc, out) == (1, ""), out
    assert "non-live test" not in err, err  # the guard's refusal, not the absence
    assert str(exe) in err.splitlines()[0], err
    assert err.splitlines()[1] == "  (FIGCITE_TRACEBACK=1 for the full traceback)"

    # Positive control: a powershell.exe that answers every probe, and sees no
    # process, gives the report.
    _executable(exe, f"#!{sys.executable}\nprint('PROBE_OK')\n")
    rc = cli.main(["autostart", "status"])
    out, err = capsys.readouterr()
    assert (rc, err) == (1, ""), err
    assert out.splitlines()[:2] == [
        "autostart: NOT installed  (figcite autostart install)",
        "NOT WATCHING — no clipboard watcher process is running",
    ]


# ------------------------------------------------------------------ ghostcite

BIB_RECORD = Record(
    doi="10.1/aaa",
    citation="Müller, Anna (2020). Écologie des figures. Nature.",
    short_cite="Müller 2020",
    authors=["Müller, Anna"],
    year=2020,
    title="Écologie des figures",
    container="Nature",
    source_kind="download",
    confirmed=True,
)

CLEAN = {"summary": {"total": 1, "with_doi": 1, "findings": 0}, "findings": []}


@pytest.fixture
def bib_source(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    p = work / "applied.json"
    p.write_text(json.dumps([{"record": asdict(BIB_RECORD)}]), encoding="utf-8")
    return p


def test_bib_check_without_ghostcite_fails_naming_it_and_still_writes_the_bib(
    tmp_path, bib_source, monkeypatch, capsys
):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))  # nothing on it

    rc = cli.main(["bib", str(bib_source), "-o", "refs.bib", "--check"])
    out, err = capsys.readouterr()

    assert (rc, out) == (1, "wrote refs.bib\n")
    assert err == (
        "  1 entr(ies) written\n"
        "error: ghostcite is not on PATH; install it with `pipx install ghostcite` "
        "(a missing checker is not a clean bibliography)\n"
        "  (FIGCITE_TRACEBACK=1 for the full traceback)\n"
    )
    assert (
        Path("refs.bib").read_text(encoding="utf-8")
        == (bibtex.records_to_bibtex([BIB_RECORD])["bibtex"])
    )

    # Positive control: a ghostcite on the same PATH, answering clean, passes.
    _executable(
        bin_dir / "ghostcite", f"#!{sys.executable}\nprint({json.dumps(json.dumps(CLEAN))})\n"
    )
    rc = cli.main(["bib", str(bib_source), "-o", "refs.bib", "--check"])
    out, err = capsys.readouterr()
    assert (rc, err) == (0, "  1 entr(ies) written\n"), err
    assert out == "wrote refs.bib\n\nghostcite: 1 entr(ies), 1 with a DOI, 0 finding(s)\n"


@pytest.mark.xfail(
    strict=True,
    reason="bibtex.run_ghostcite: a ghostcite whose interpreter is gone (a pipx shim "
    "after a Python upgrade) escapes as FileNotFoundError saying the existing "
    "ghostcite file does not exist",
    raises=Reproduced,
)
def test_a_ghostcite_that_cannot_start_is_an_error_naming_it(tmp_path, monkeypatch):
    """`run_ghostcite` answers every way the checker fails to give a verdict
    with a RuntimeError naming ghostcite (not on PATH; output not JSON). A
    ghostcite that is on PATH but cannot be started is the third way."""
    bin_dir = tmp_path / "bin"
    exe = _executable(bin_dir / "ghostcite", f"#!{tmp_path / 'gone' / 'python3'}\n")
    monkeypatch.setenv("PATH", str(bin_dir))
    bib = tmp_path / "refs.bib"
    bib.write_text("", encoding="utf-8")

    # Positive control: the same file with an interpreter that exists runs,
    # and its answer comes back.
    _executable(exe, f"#!{sys.executable}\nprint({json.dumps(json.dumps(CLEAN))})\n")
    assert bibtex.run_ghostcite(bib) == CLEAN
    _executable(exe, f"#!{tmp_path / 'gone' / 'python3'}\n")
    assert bibtex.ghostcite_available() == str(exe)

    # The defect: FileNotFoundError(2, ..., '<bin>/ghostcite'), i.e. "No such
    # file or directory" for a file `ls` shows is there. Only that exception,
    # from only this call, is the defect; anything else fails the test.
    with pytest.raises(RuntimeError) as e:
        try:
            bibtex.run_ghostcite(bib)
        except FileNotFoundError as leaked:
            _reproduces(False, f"FileNotFoundError: {leaked}")
    assert str(exe) in str(e.value)


# ------------------------------------------------------- the Zotero config file


def _zotero_at(tmp_path, monkeypatch) -> Path:
    cfg = tmp_path / "zotero.json"
    monkeypatch.setattr(zotero, "CONFIG_FILE", cfg)
    monkeypatch.setattr(zotero, "CACHE_DIR", tmp_path / "zotero-cache")
    return cfg


def test_zotero_status_with_no_config_file_is_not_configured_and_with_one_is(
    tmp_path, monkeypatch, capsys
):
    """The control for the xfail below: an ABSENT file is "NOT CONFIGURED",
    and a valid one reports the library from its snapshot."""
    cfg = _zotero_at(tmp_path, monkeypatch)

    assert cli.main(["zotero", "status"]) == 1
    assert capsys.readouterr() == (
        "Zotero: NOT CONFIGURED\n"
        "  set FIGCITE_ZOTERO_API_KEY, FIGCITE_ZOTERO_LIBRARY_ID and\n"
        "  FIGCITE_ZOTERO_LIBRARY_TYPE (user|group) to enable library-first resolution\n",
        "",
    )

    zotero.save_credentials("key", "123", "user")
    snap = tmp_path / "zotero-cache" / "user-123.json"
    snap.parent.mkdir()
    snap.write_text(
        json.dumps({"items": [{"doi": "10.1/a", "title": "A title", "doi_source": "doi-field"}]}),
        encoding="utf-8",
    )
    assert cfg.stat().st_mode & 0o777 == 0o600
    assert cli.main(["zotero", "status"]) == 0
    assert capsys.readouterr() == (
        "Zotero: configured  -> users/123\n"
        "  1 item(s) cached, 1 resolvable to a DOI\n"
        "    from the DOI field: 1\n"
        "    from a doi.org URL: 0\n"
        "  1 unambiguous title(s)\n",
        "",
    )


@pytest.mark.xfail(
    strict=True,
    reason="cli.cmd_zotero_status: zotero.configured() swallows NotConfigured, so a "
    "config file that is world-readable or unreadable is reported as NOT CONFIGURED "
    "with advice to set env vars, and the reason (e.g. 'chmod 600') is never shown",
    raises=Reproduced,
)
@pytest.mark.parametrize("problem", ["mode-644", "truncated-json"])
def test_zotero_status_says_why_an_existing_config_file_cannot_be_used(
    problem, tmp_path, monkeypatch, capsys
):
    cfg = _zotero_at(tmp_path, monkeypatch)
    zotero.save_credentials("key", "123", "user")
    if problem == "mode-644":
        cfg.chmod(0o644)
        reason = (
            f"{cfg} is mode 644 and holds a live API key; "
            f"refusing to read it. Fix with: chmod 600 {cfg}"
        )
    else:
        text = '{"api_key": "key", '
        cfg.write_text(text, encoding="utf-8")
        try:
            json.loads(text)
        except ValueError as e:
            reason = f"could not read {cfg}: {e}"

    # Positive control: the module does know exactly why.
    with pytest.raises(zotero.NotConfigured) as e:
        zotero.credentials()
    assert str(e.value) == reason

    rc = cli.main(["zotero", "status"])
    out, err = capsys.readouterr()

    assert rc == 1
    # The defect: out is the no-file text, telling the user to export env vars.
    _reproduces(reason in out + err, out + err)


# ------------------------------------------------------------- PyMuPDF absent

IMPORT_PDF_MODULES = r"""
import sys

class _Absent:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in {"pymupdf", "fitz"}:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None

sys.meta_path.insert(0, _Absent())
for mod in ("figcite.pdfgrab", "figcite.pdfdeck"):
    try:
        __import__(mod)
        print(mod, "imported")
    except ImportError as e:
        print(mod, type(e).__name__, e.name)
"""


@pytest.mark.xfail(
    strict=True,
    reason="pdfgrab/pdfdeck: with PyMuPDF absent, the `import fitz` fallback reports "
    "\"No module named 'fitz'\" for every command, and `pip install fitz` is an "
    "unrelated package",
    raises=Reproduced,
)
def test_without_pymupdf_the_error_names_pymupdf_not_its_fitz_alias(tmp_path):
    pdf = tmp_path / "paper.pdf"
    import pymupdf

    doc = pymupdf.open()
    doc.new_page()
    doc.save(str(pdf))
    doc.close()

    # Positive control: with PyMuPDF importable the same command reads the PDF.
    rc, out, err = _figcite(tmp_path, [], "images", str(pdf), "--page", "1")
    assert (rc, out, err) == (0, "", "")

    rc, out, err = _figcite(tmp_path, ["pymupdf", "fitz"], "images", str(pdf), "--page", "1")
    assert (rc, out) == (1, "")
    first = err.splitlines()[0]
    # The defect: "error: No module named 'fitz'".
    _reproduces("'fitz'" not in first and "pymupdf" in first.lower(), first)

    run = subprocess.run(
        [sys.executable, "-c", IMPORT_PDF_MODULES],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=60,
    )
    _reproduces(
        run.stdout.splitlines()
        == [
            "figcite.pdfgrab ModuleNotFoundError pymupdf",
            "figcite.pdfdeck ModuleNotFoundError pymupdf",
        ],
        run.stdout + run.stderr,
    )


# ---------------------------------------------------- an image that is not there


@pytest.mark.xfail(
    strict=True,
    reason="cli.cmd_whereis/service.whereis: a path that does not exist is "
    "reported as `error: \"unrecognized ref 'x.png'\"` (a KeyError repr), never "
    "as a missing file",
    raises=Reproduced,
)
def test_whereis_on_an_image_that_does_not_exist_says_so(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    # Positive control: the commands beside it say so, and exit 2.
    assert cli.main(["tag", "missing.png", "--doi", "10.1/x"]) == 2
    assert capsys.readouterr() == ("", "no such image: missing.png\n")
    assert cli.main(["register", "missing.png"]) == 2
    assert capsys.readouterr() == ("", "no such image: missing.png\n")

    rc = cli.main(["whereis", "missing.png"])
    out, err = capsys.readouterr()
    assert out == ""
    # The defect: `error: "unrecognized ref 'missing.png'"`.
    _reproduces(
        err.splitlines()[0]
        in {
            "no such image: missing.png",
            "error: no such image: missing.png",
            "error: no such file: missing.png",
            "error: no such file: 'missing.png'",
        },
        err,
    )
    assert rc in (1, 2)
