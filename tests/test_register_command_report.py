"""`figcite register`, asserted whole: the record it files, what it prints, the git it asks.

Issue #19 (the nightly mutation run) counted 70 of `cmd_register`'s mutants
alive; mutmut 3.8.1 run on the function alone, before this file, left 62 of
its 101. The command has three routes -- your own figure (`--this-work`), a
DOI, and a typed citation or URL -- and the suite drove only the first past
the "no such image" check. Those tests checked the exit code and
`source_detail["git_commit"]` and little else, and their git stand-ins
ignored the command line they were handed. So the record could lose its
citation, its capture time or its `confirmed` flag, git could be asked about
the wrong directory, the report could print `None`, and the DOI and citation
routes could do anything at all, without a test noticing.

So every test here compares the whole manifest line the command appends, its
whole stdout and stderr, and the exit code, and every stand-in records what
it was handed so that is compared too. What is replaced is what would leave
this process or depend on the hour: CrossRef's HTTP answer, the clock, and,
in all but one test, git. The rest runs for real -- the hashing, the
manifest, `record_for`, `record_from_doi` reading the answer -- and one test
drives the real `git` binary in real repositories, since a stand-in for git
can only agree with what the test already believes about it.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import random
import shutil
import subprocess
from dataclasses import asdict
from pathlib import Path

import pytest
from PIL import Image

from figcite import _actions, cli, crossref, store
from figcite.provenance import Record, dhash_bytes

# One fixed moment, handed to every module that stamps a record.
UTC = "2026-12-09T15:04:05+00:00"
LOCAL = "2026-12-09T10:04:05-05:00"

COMMIT = "0123456789abcdef0123456789abcdef01234567"

# A CrossRef work in the shape `fetch_work` reads from `/works/{doi}`.
# Two authors, a volume and pages, and a CC BY licence, so every part of
# `format_citation` and `classify_reuse` contributes to what is filed.
DOI = "10.5555/figcite-register"
WORK = {
    "DOI": DOI,
    "type": "journal-article",
    "title": ["Figures that keep their sources"],
    "author": [{"given": "Ada", "family": "Okafor"}, {"given": "Lin", "family": "Moreau"}],
    "issued": {"date-parts": [[2024, 5, 2]]},
    "container-title": ["Journal of Provenance"],
    "volume": "12",
    "page": "34-56",
    "license": [{"URL": "http://creativecommons.org/licenses/by/4.0/"}],
}
CITATION = (
    "Okafor, Ada & Moreau, Lin (2024). Figures that keep their sources. "
    "Journal of Provenance 12: 34-56."
)


def _figure(path: Path, seed: int) -> bytes:
    """A small PNG of seeded noise, so its dhash is not the all-zero hash
    a flat or gradient image gets. Returns its bytes."""
    rnd = random.Random(seed)
    im = Image.new("RGB", (36, 24))
    im.putdata(
        [(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(36 * 24)]
    )
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(buf.getvalue())
    return buf.getvalue()


def _fixed_clock(monkeypatch) -> None:
    """Each route stamps its record through its own module's `now_stamps`."""
    for module in (cli, _actions, crossref):
        monkeypatch.setattr(module, "now_stamps", lambda: (UTC, LOCAL))


def _filed() -> list[dict]:
    """Every manifest line written so far, as written, in order."""
    if not store.MANIFEST.exists():
        return []
    lines = store.MANIFEST.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def _line(blob: bytes, **fields) -> dict:
    """A manifest line for `blob`: Record's defaults, the hashes of these
    bytes, the fixed clock, and `fields` on top."""
    line = asdict(Record())
    line.update(
        sha256=hashlib.sha256(blob).hexdigest(),
        dhash=dhash_bytes(blob),
        captured_utc=UTC,
        captured_local=LOCAL,
    )
    line.update(fields)
    return line


def _report(shown: str, display: str, blob: bytes) -> str:
    """The three lines `register` prints on success."""
    return (
        f"registered (file unmodified): {shown}\n"
        f"  {display}\n"
        f"  sha256 {hashlib.sha256(blob).hexdigest()[:16]}  dhash {dhash_bytes(blob)}\n"
    )


def _git_answers(monkeypatch, *outcomes):
    """Replace `subprocess.run` with a git that answers `outcomes` in turn: a
    (returncode, stdout) pair, or an exception to raise. Returns the list of
    (args, kwargs) it was called with."""
    calls = []
    queue = list(outcomes)

    def fake_run(*args, **kwargs):
        calls.append((args, kwargs))
        outcome = queue.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        returncode, stdout = outcome
        argv = args[0] if args else kwargs.get("args")
        return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    return calls


def _git_call(directory: str):
    """The one call `register --this-work` makes, exactly."""
    return (
        (["git", "-C", directory, "rev-parse", "HEAD"],),
        {"capture_output": True, "text": True, "timeout": 10},
    )


# ------------------------------------------------- the image must exist


def test_a_missing_image_is_refused_and_an_existing_one_is_registered(
    tmp_path, monkeypatch, capsys
):
    """The refusal is one line on stderr, nothing on stdout, exit 2, and no
    manifest line. The same invocation on a file that IS there files it, so
    the refusal is about the missing file and not about the command."""
    monkeypatch.chdir(tmp_path)
    _fixed_clock(monkeypatch)

    rc = cli.main(["register", "figs/missing.png", "--cite", "Example Org, 2026"])
    out, err = capsys.readouterr()

    assert (rc, out, err) == (2, "", "no such image: figs/missing.png\n")
    assert _filed() == []

    blob = _figure(tmp_path / "figs" / "present.png", seed=1)
    rc = cli.main(["register", "figs/present.png", "--cite", "Example Org, 2026"])
    out, err = capsys.readouterr()

    assert (rc, err) == (0, "")
    assert out == _report("figs/present.png", "Example Org, 2026", blob)
    assert _filed() == [
        _line(
            blob,
            citation="Example Org, 2026",
            short_cite="Example Org, 2026",
            source_kind="download",
            source_detail={"original_file": str((tmp_path / "figs" / "present.png").resolve())},
            confirmed=True,
        )
    ]


# ------------------------------------------------- --this-work


def test_own_work_files_this_work_with_the_commit_of_the_figures_directory(
    tmp_path, monkeypatch, capsys
):
    """The whole record for a figure of your own, and the exact git call.

    git is asked about the directory the FIGURE is in, as given on the
    command line, with its output captured as text and a 10 s limit: a stand-
    in that ignored its arguments let `git` become `GIT`, `HEAD` become
    `head`, the directory become `None` and the limit go, all unseen.
    The file itself must be byte-for-byte what it was: "file unmodified" is
    the command's promise.
    """
    monkeypatch.chdir(tmp_path)
    _fixed_clock(monkeypatch)
    blob = _figure(tmp_path / "figs" / "plot.png", seed=2)
    calls = _git_answers(monkeypatch, (0, f"{COMMIT}\n"))

    rc = cli.main(["register", "figs/plot.png", "--this-work"])
    out, err = capsys.readouterr()

    assert calls == [_git_call("figs")]
    assert (rc, err) == (0, "")
    assert out == _report("figs/plot.png", "This work", blob)
    assert _filed() == [
        _line(
            blob,
            citation="This work",
            short_cite="This work",
            source_kind="generated",
            source_detail={
                "original_file": str((tmp_path / "figs" / "plot.png").resolve()),
                "git_commit": COMMIT,
            },
            confirmed=True,
        )
    ]
    assert (tmp_path / "figs" / "plot.png").read_bytes() == blob


def test_own_work_keeps_a_typed_citation_and_note(tmp_path, monkeypatch, capsys):
    """`--cite` replaces "This work" in both citation fields, and `--note` is
    filed as given. Without these two flags `a.cite or "This work"` and
    `a.note or ""` read the same under `and` as under `or`."""
    monkeypatch.chdir(tmp_path)
    _fixed_clock(monkeypatch)
    blob = _figure(tmp_path / "plot.png", seed=3)
    calls = _git_answers(monkeypatch, (0, f"{COMMIT}\n"))

    rc = cli.main(
        [
            "register",
            "plot.png",
            "--this-work",
            "--cite",
            "Lab notebook 7, fig. 2",
            "--note",
            "drawn from run 14",
        ]
    )
    out, err = capsys.readouterr()

    assert calls == [_git_call(".")]
    assert (rc, err) == (0, "")
    assert out == _report("plot.png", "Lab notebook 7, fig. 2", blob)
    assert _filed() == [
        _line(
            blob,
            citation="Lab notebook 7, fig. 2",
            short_cite="Lab notebook 7, fig. 2",
            source_kind="generated",
            source_detail={
                "original_file": str((tmp_path / "plot.png").resolve()),
                "git_commit": COMMIT,
            },
            confirmed=True,
            note="drawn from run 14",
        )
    ]


@pytest.mark.parametrize(
    "failure",
    [
        # What real git 2.43 prints on stdout for `rev-parse HEAD` in each case.
        (128, ""),
        (128, "HEAD\n"),
        (-15, ""),
        FileNotFoundError(2, "No such file or directory", "git"),
        subprocess.TimeoutExpired(["git"], 10),
    ],
    ids=["not-a-repository", "no-commits-yet", "killed", "no-git-installed", "timed-out"],
)
def test_own_work_files_no_commit_when_git_cannot_answer(failure, tmp_path, monkeypatch, capsys):
    """`git_commit: None` is "not recorded". Each way git can fail to answer
    -- outside a repository, in one with no commits (where `rev-parse` echoes
    "HEAD" and exits 128), killed, not installed, past the time limit -- files
    the figure with None, and the next figure, whose git DOES answer, gets
    its commit: the failure is about that call, not a command that stopped
    asking."""
    monkeypatch.chdir(tmp_path)
    _fixed_clock(monkeypatch)
    first = _figure(tmp_path / "first.png", seed=4)
    second = _figure(tmp_path / "second.png", seed=5)
    calls = _git_answers(monkeypatch, failure, (0, f"{COMMIT}\n"))

    assert cli.main(["register", "first.png", "--this-work"]) == 0
    assert cli.main(["register", "second.png", "--this-work"]) == 0
    out, err = capsys.readouterr()

    assert calls == [_git_call("."), _git_call(".")]
    assert err == ""
    assert out == _report("first.png", "This work", first) + _report(
        "second.png", "This work", second
    )
    own = dict(
        citation="This work", short_cite="This work", source_kind="generated", confirmed=True
    )
    assert _filed() == [
        _line(
            first,
            source_detail={
                "original_file": str((tmp_path / "first.png").resolve()),
                "git_commit": None,
            },
            **own,
        ),
        _line(
            second,
            source_detail={
                "original_file": str((tmp_path / "second.png").resolve()),
                "git_commit": COMMIT,
            },
            **own,
        ),
    ]


# Variables that make git look somewhere other than the directory it is run
# in. Whatever runs this suite from inside git can export them: the
# pre-commit hook gets GIT_INDEX_FILE, as a relative path. They are not what
# the real-git test is about.
_GIT_LOCATION_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
    "GIT_DISCOVERY_ACROSS_FILESYSTEM",
)


def _git(cwd: Path, *args: str) -> str:
    """Run real git for the test's own fixtures, isolated from the caller's
    configuration, with a placeholder identity for the commit."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME="figcite test",
        GIT_AUTHOR_EMAIL="test@example.invalid",
        GIT_COMMITTER_NAME="figcite test",
        GIT_COMMITTER_EMAIL="test@example.invalid",
    )
    done = subprocess.run(
        ["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=60, check=True
    )
    return done.stdout.strip()


def _repository(path: Path, content: str) -> str:
    """A repository at `path` with one commit. Returns that commit's id."""
    path.mkdir(parents=True)
    _git(path, "init", "-q")
    (path / "data.txt").write_text(content, encoding="utf-8")
    _git(path, "add", "data.txt")
    _git(path, "commit", "-q", "-m", content)
    return _git(path, "log", "-1", "--format=%H")


def test_own_work_records_the_real_head_of_the_repository_holding_the_figure(
    tmp_path, monkeypatch, capsys
):
    """No stand-in: the real git binary, in real repositories.

    The figure sits in one repository while the command runs from inside
    another, so recording the commit of the working directory instead of the
    figure's would show. The commit is read back with `git log`, not the
    `rev-parse` under test. A figure outside any repository is filed with
    None, and a figure inside one, in the same test, with that repository's
    HEAD: git's failure is not mistaken for a command that never asks.
    """
    assert shutil.which("git"), "this test drives the real git binary, and none is on PATH"
    for var in _GIT_LOCATION_VARS:
        monkeypatch.delenv(var, raising=False)
    # git must not find a repository above tmp_path (a checkout that holds
    # the pytest temp directory, say) for the figure that is in none.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.resolve()))
    _fixed_clock(monkeypatch)

    figure_head = _repository(tmp_path / "analysis", "the analysis")
    elsewhere_head = _repository(tmp_path / "elsewhere", "somewhere else")
    assert figure_head != elsewhere_head
    monkeypatch.chdir(tmp_path / "elsewhere")

    inside = tmp_path / "analysis" / "out" / "plot.png"
    outside = tmp_path / "loose" / "plot.png"
    inside_blob = _figure(inside, seed=6)
    outside_blob = _figure(outside, seed=7)

    assert cli.main(["register", str(inside), "--this-work"]) == 0
    assert cli.main(["register", str(outside), "--this-work"]) == 0
    out, err = capsys.readouterr()

    assert err == ""
    assert out == _report(str(inside), "This work", inside_blob) + _report(
        str(outside), "This work", outside_blob
    )
    own = dict(
        citation="This work", short_cite="This work", source_kind="generated", confirmed=True
    )
    assert _filed() == [
        _line(
            inside_blob,
            source_detail={"original_file": str(inside.resolve()), "git_commit": figure_head},
            **own,
        ),
        _line(
            outside_blob,
            source_detail={"original_file": str(outside.resolve()), "git_commit": None},
            **own,
        ),
    ]


# ------------------------------------------------- --doi, --cite, --url


class _CrossRefAnswer:
    """Whatever `fetch_work` reads from a `requests` response, and no more."""

    status_code = 200

    def raise_for_status(self):
        return None

    def json(self):
        return {"status": "ok", "message-type": "work", "message": copy.deepcopy(WORK)}


def _crossref(monkeypatch, tmp_path) -> list[str]:
    """CrossRef with an empty cache and one recorded work. Returns the URLs
    asked for, in order.

    The cache is moved into this test's directory: conftest keeps one per
    process, and a hit there would answer before the network is reached.
    """
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "crossref-cache")
    asked: list[str] = []

    def fake_get(url, **kw):
        asked.append(url)
        return _CrossRefAnswer()

    monkeypatch.setattr(crossref, "throttled_get", fake_get)
    return asked


def test_a_doi_is_filed_confirmed_with_crossrefs_citation(tmp_path, monkeypatch, capsys):
    """The README's own example, `register existing.png --doi ...`, had no
    test at all. The record is CrossRef's work for the normalised DOI,
    `confirmed` because a person typed it, of the kind `--source-kind` names,
    with the adapted-from DOI normalised and the note as given."""
    monkeypatch.chdir(tmp_path)
    _fixed_clock(monkeypatch)
    asked = _crossref(monkeypatch, tmp_path)
    blob = _figure(tmp_path / "figs" / "panel.png", seed=8)

    rc = cli.main(
        [
            "register",
            "figs/panel.png",
            "--doi",
            f"https://doi.org/{DOI}",
            "--adapted-from",
            "doi:10.5555/original-figure",
            "--source-kind",
            "manual",
            "--note",
            "re-plotted in greyscale",
        ]
    )
    out, err = capsys.readouterr()

    assert asked == [f"https://api.crossref.org/works/{DOI}"]
    assert (rc, err) == (0, "")
    assert out == _report(
        "figs/panel.png",
        f"{CITATION} https://doi.org/{DOI} "
        "[figure adapted from https://doi.org/10.5555/original-figure]",
        blob,
    )
    assert _filed() == [
        _line(
            blob,
            doi=DOI,
            url=f"https://doi.org/{DOI}",
            citation=CITATION,
            short_cite="Okafor & Moreau 2024",
            authors=["Okafor, Ada", "Moreau, Lin"],
            year=2024,
            title="Figures that keep their sources",
            container="Journal of Provenance",
            license_url="http://creativecommons.org/licenses/by/4.0/",
            reuse="reuse-ok-attribution-required",
            adapted_from="10.5555/original-figure",
            source_kind="manual",
            source_detail={"original_file": str((tmp_path / "figs" / "panel.png").resolve())},
            confirmed=True,
            note="re-plotted in greyscale",
        )
    ]


def test_a_typed_citation_and_url_are_filed_without_asking_crossref(tmp_path, monkeypatch, capsys):
    """With no DOI there is nothing to look up: the citation and URL are
    filed as typed, under the default kind, with no note. A DOI registered
    afterwards in the same test IS looked up, so "CrossRef was not asked" is
    about the route, not a stand-in that records nothing."""
    monkeypatch.chdir(tmp_path)
    _fixed_clock(monkeypatch)
    asked = _crossref(monkeypatch, tmp_path)
    blob = _figure(tmp_path / "shot.png", seed=9)

    rc = cli.main(
        ["register", "shot.png", "--cite", "Example Org, 2026", "--url", "https://example.org/page"]
    )
    out, err = capsys.readouterr()

    assert asked == []
    assert (rc, err) == (0, "")
    assert out == _report("shot.png", "Example Org, 2026", blob)
    assert _filed() == [
        _line(
            blob,
            citation="Example Org, 2026",
            short_cite="Example Org, 2026",
            url="https://example.org/page",
            source_kind="download",
            source_detail={"original_file": str((tmp_path / "shot.png").resolve())},
            confirmed=True,
        )
    ]

    _figure(tmp_path / "other.png", seed=10)
    assert cli.main(["register", "other.png", "--doi", DOI]) == 0
    assert asked == [f"https://api.crossref.org/works/{DOI}"]
