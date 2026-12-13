"""`figcite.mplhook`, read whole: every value it sends out and files.

mutmut on the module left 139 of its 293 mutants alive (issue #19). The tests
in `test_mplhook.py` count manifest rows; they never read what a row, a
sidecar, the PNG metadata or the `git` command line holds. And they need
matplotlib, which is the caller's dependency rather than figcite's: an
environment built from uv.lock (the nightly mutation job's) has none, so that
whole file is skipped there and every mutant in this module goes unobserved.

So these tests do not import matplotlib. `install()` is driven against a
stand-in `matplotlib.figure` module whose `Figure.savefig` writes a real PNG,
and `savefig()` against a stand-in figure. The real matplotlib is driven once,
at the end, where it is installed. `git` is driven for real in a throwaway
repository: it is the one other process this module talks to.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from figcite import mplhook, store
from figcite.provenance import Record, dhash_bytes, sha256_bytes

# --------------------------------------------------------------------- helpers

_GIT_ENV = {
    # A private, predictable git: no user or system config (a global hooks
    # path, signing or an `init.defaultBranch` on the host must not leak in),
    # and an identity that is a placeholder, not anyone's.
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "figcite-test",
    "GIT_AUTHOR_EMAIL": "figcite-test@example.invalid",
    "GIT_COMMITTER_NAME": "figcite-test",
    "GIT_COMMITTER_EMAIL": "figcite-test@example.invalid",
}


def _git(repo: Path, *args: str) -> str:
    env = {**os.environ, **_GIT_ENV}
    out = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env=env,
        timeout=60,
    )
    return out.stdout.strip()


@pytest.fixture
def repo(tmp_path) -> tuple[Path, str]:
    """A real git repository with one commit, and that commit's full id."""
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q")
    _git(r, "commit", "-q", "--allow-empty", "-m", "one")
    head = _git(r, "rev-parse", "HEAD")
    assert len(head) == 40, head
    return r, head


def _png() -> bytes:
    """A small PNG with structure in it, so its dhash is not all zeros."""
    im = Image.new("RGB", (32, 24))
    im.putdata(
        [((x * 8) % 256, (y * 10) % 256, ((x + y) * 5) % 256) for y in range(24) for x in range(32)]
    )
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def mpl(monkeypatch):
    """A stand-in `matplotlib.figure` whose `Figure.savefig` writes a real PNG.

    It records every call it receives and returns a value of its own, so what
    the patch passes through and hands back can be compared exactly. The
    module's patch state is restored afterwards whatever a test did to it.
    """
    calls: list = []

    class Figure:
        def savefig(self, fname, *args, **kwargs):
            calls.append((self, fname, args, kwargs))
            data = _png()
            if isinstance(fname, (str, os.PathLike)):
                Path(fname).write_bytes(data)
            else:
                fname.write(data)
            return f"returned-{len(calls)}"

    fig_mod = types.ModuleType("matplotlib.figure")
    fig_mod.Figure = Figure  # type: ignore[attr-defined]
    mpl_mod = types.ModuleType("matplotlib")
    mpl_mod.figure = fig_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "matplotlib", mpl_mod)
    monkeypatch.setitem(sys.modules, "matplotlib.figure", fig_mod)
    monkeypatch.setattr(mplhook, "_ORIGINAL", None)
    monkeypatch.setattr(mplhook, "_DEFAULTS", {})
    return SimpleNamespace(Figure=Figure, original=Figure.savefig, calls=calls)


@pytest.fixture
def manifest(tmp_path, monkeypatch) -> Path:
    """A manifest of this test's own, so every row in it is this test's."""
    home = tmp_path / "home"
    monkeypatch.setattr(store, "DATA_DIR", home)
    monkeypatch.setattr(store, "MANIFEST", home / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", home / "staging")
    monkeypatch.setattr(store, "LIBRARY", home / "library")
    return home / "manifest.jsonl"


def _rows(manifest: Path) -> list[dict]:
    if not manifest.exists():
        return []
    return [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()]


HEAD = "0123456789abcdef0123456789abcdef01234567"
UTC, LOCAL = "2026-03-04T05:06:07+00:00", "2026-03-04T06:06:07+01:00"


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    """Fixed build context: cwd, commit, clock and the running script.

    `_git_head` is replaced by a recorder (the real one is pinned above), so
    which directory each caller asks about is observed rather than assumed.
    """
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    asked: list = []

    def fake_head(cwd):
        asked.append(cwd)
        return HEAD

    monkeypatch.setattr(mplhook, "_git_head", fake_head)
    monkeypatch.setattr(mplhook, "now_stamps", lambda: (UTC, LOCAL))
    main = types.ModuleType("__main__")
    main.__file__ = os.path.join("scripts", "plot_panels.py")  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "__main__", main)
    return SimpleNamespace(
        work=work,
        asked=asked,
        main=main,
        script=str(work / "scripts" / "plot_panels.py"),
    )


def _record(**over) -> dict:
    """A manifest row as JSON: Record's defaults, with these fields set."""
    return {**json.loads(Record().to_json()), **over}


# ------------------------------------------------------------------ _git_head


def test_git_head_reads_the_commit_of_the_directory_it_is_given(repo, tmp_path, monkeypatch):
    """The real `git`, asked about a repository that is NOT the process's cwd.

    The process sits in a second repository with a different commit, so a
    command that dropped `-C <cwd>` (or spelled it `-c`) would answer for the
    wrong tree or not at all, and one that captured nothing would crash on
    `None.strip()` and read as "no commit".
    """
    r, head = repo
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    _git(other, "commit", "-q", "--allow-empty", "-m", "two")
    other_head = _git(other, "rev-parse", "HEAD")
    assert other_head != head
    monkeypatch.chdir(other)

    assert mplhook._git_head(str(r)) == head
    assert mplhook._git_head(str(other)) == other_head

    # Refusal in the same test: a directory that is not a repository has no
    # commit, and git saying so is not an exception.
    plain = tmp_path / "plain"
    plain.mkdir()
    assert mplhook._git_head(str(plain)) is None


def test_git_head_sends_one_exact_command(monkeypatch, tmp_path):
    """What is handed to `subprocess.run`, compared whole.

    The timeout is the part no real repository can show: without it a git
    stuck on a lock or a network filesystem hangs the user's plotting script
    in `savefig`, forever, for the sake of a provenance field.
    """
    calls = []

    def fake_run(*args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args[0], 0, stdout="  abc123\n", stderr="")

    monkeypatch.setattr(mplhook.subprocess, "run", fake_run)
    assert mplhook._git_head(str(tmp_path)) == "abc123"
    assert calls == [
        (
            (["git", "-C", str(tmp_path), "rev-parse", "HEAD"],),
            {"capture_output": True, "text": True, "timeout": 10},
        )
    ]


def test_git_head_that_times_out_is_no_commit(monkeypatch, tmp_path):
    """A git that outlives its timeout is "no commit", never a crash in savefig."""
    answers = iter(
        [
            subprocess.TimeoutExpired(["git"], 10),
            subprocess.CompletedProcess(["git"], 0, stdout="def456\n", stderr=""),
        ]
    )

    def fake_run(*_a, **_kw):
        a = next(answers)
        if isinstance(a, BaseException):
            raise a
        return a

    monkeypatch.setattr(mplhook.subprocess, "run", fake_run)
    assert mplhook._git_head(str(tmp_path)) is None
    # Positive control: the same stand-in's next answer is a commit, and is used.
    assert mplhook._git_head(str(tmp_path)) == "def456"


# ------------------------------------------------------- _busy and _handling


def test_busy_is_false_not_merely_falsy_on_a_thread_that_never_claimed_it():
    """`_busy() -> bool`. A thread that never claimed the flag has no
    `in_hook` attribute at all, so the answer there is the getattr default;
    `None` would pass every `if _busy():` and still break the annotation the
    function promises (and `_handling` would then restore `None`)."""
    import threading

    seen = []

    def probe():
        seen.append(mplhook._busy())
        with mplhook._handling():
            seen.append(mplhook._busy())
            with mplhook._handling():
                seen.append(mplhook._busy())
            seen.append(mplhook._busy())
        seen.append(mplhook._busy())
        seen.append(getattr(mplhook._state, "in_hook", "absent"))

    t = threading.Thread(target=probe)
    t.start()
    t.join()
    assert seen == [False, True, True, True, False, False]
    assert [type(v) for v in seen] == [bool] * 6


# ------------------------------------------- install, uninstall, installed


def test_install_patches_figure_savefig_once_and_uninstall_restores_it(mpl):
    Figure = mpl.Figure
    assert mplhook.installed() is False

    mplhook.install()
    assert Figure.savefig is mplhook._wrapped
    assert mplhook._ORIGINAL is mpl.original
    assert mplhook.installed() is True

    # Idempotent: a second install keeps the real function as the original,
    # so uninstall cannot restore a wrapper.
    mplhook.install(cite="Again")
    assert mplhook._ORIGINAL is mpl.original

    mplhook.uninstall()
    assert Figure.savefig is mpl.original
    assert mplhook._ORIGINAL is None
    assert mplhook.installed() is False

    # Uninstalling when nothing is installed leaves matplotlib alone.
    mplhook.uninstall()
    assert Figure.savefig is mpl.original


def test_install_defaults_are_this_work_no_dataset_no_note_strict(mpl):
    """What a bare `install()` files under, and that it fails loudly.

    "This work" is the citation bibtex and the deck writers key own work on;
    strict is the promise that a provenance failure is never silent.
    """
    mplhook.install()
    assert mplhook._DEFAULTS == {"cite": "This work", "dataset": None, "note": "", "strict": True}


def test_install_keeps_what_it_was_given_and_a_reinstall_replaces_it(mpl):
    mplhook.install(cite="Smith 2020", dataset="rnaseq_v3", note="panel A", strict=False)
    assert mplhook._DEFAULTS == {
        "cite": "Smith 2020",
        "dataset": "rnaseq_v3",
        "note": "panel A",
        "strict": False,
    }
    mplhook.install(cite="Jones 2021")
    assert mplhook._DEFAULTS == {"cite": "Jones 2021", "dataset": None, "note": "", "strict": True}


def test_a_bare_install_files_this_work_and_fails_loudly(mpl, manifest, ctx, tmp_path, monkeypatch):
    """The defaults above, observed where they matter: in the row filed and in
    what a failure does."""
    mplhook.install()
    fig = mpl.Figure()
    out = tmp_path / "a.png"
    fig.savefig(str(out))
    [row] = _rows(manifest)
    assert (row["citation"], row["short_cite"], row["note"]) == ("This work", "This work", "")
    assert row["source_detail"]["dataset"] is None

    def boom(*_a, **_kw):
        raise OSError("disk full")

    monkeypatch.setattr(store, "register_existing", boom)
    with pytest.raises(mplhook.RegistrationError):
        fig.savefig(str(tmp_path / "b.png"))


# ---------------------------------------------------------------- _target_path


def test_target_path_is_the_path_for_a_name_and_none_for_a_stream(tmp_path):
    assert mplhook._target_path("x/y.png") == "x/y.png"
    assert mplhook._target_path(tmp_path / "z.png") == str(tmp_path / "z.png")
    assert mplhook._target_path(io.BytesIO()) is None


# -------------------------------------------------------------------- _wrapped


def _disk_full(*_a, **_kw):
    raise OSError("disk full")


def test_wrapped_passes_every_argument_through_and_returns_what_savefig_returned(
    mpl, manifest, ctx, tmp_path
):
    """ "Never changes what savefig returns", and never what it is given."""
    mplhook.install()
    fig = mpl.Figure()
    out = tmp_path / "a.png"
    got = fig.savefig(out, "positional", dpi=72, transparent=True)
    assert got == "returned-1"
    assert mpl.calls == [(fig, out, ("positional",), {"dpi": 72, "transparent": True})]
    assert len(_rows(manifest)) == 1


def test_wrapped_inside_a_figcite_call_passes_through_and_files_nothing(
    mpl, manifest, ctx, tmp_path
):
    """While figcite is already handling a save (the explicit helper), the
    patch only forwards: same arguments, same return value, no second row."""
    mplhook.install()
    fig = mpl.Figure()
    out = tmp_path / "a.png"
    with mplhook._handling():
        got = fig.savefig(out, "positional", dpi=72, transparent=True)
    assert got == "returned-1"
    assert mpl.calls == [(fig, out, ("positional",), {"dpi": 72, "transparent": True})]
    assert _rows(manifest) == []

    # Positive control: the same call outside the helper is filed.
    assert fig.savefig(out) == "returned-2"
    assert len(_rows(manifest)) == 1


@pytest.mark.parametrize(
    "name, filed",
    [
        ("a.png", True),
        ("a.PNG", True),
        ("a.jpeg", True),
        ("a.TIFF", True),
        ("a.webp", True),
        ("a.pdf", False),
        ("a.svg", False),
    ],
)
def test_wrapped_files_raster_outputs_only(mpl, manifest, ctx, tmp_path, name, filed):
    mplhook.install()
    out = tmp_path / name
    assert mpl.Figure().savefig(str(out)) == "returned-1"
    assert out.exists()
    assert len(_rows(manifest)) == (1 if filed else 0)


def test_wrapped_passes_a_stream_through_unfiled(mpl, manifest, ctx):
    mplhook.install()
    buf = io.BytesIO()
    assert mpl.Figure().savefig(buf, format="png") == "returned-1"
    assert buf.getvalue() == _png()
    assert _rows(manifest) == []


def test_strict_registration_failure_names_the_file_and_the_error(
    mpl, manifest, ctx, tmp_path, monkeypatch
):
    mplhook.install(strict=True)
    fig = mpl.Figure()
    real = store.register_existing
    err = OSError("disk full")

    def boom(*_a, **_kw):
        raise err

    monkeypatch.setattr(store, "register_existing", boom)
    out = tmp_path / "i.png"
    with pytest.raises(mplhook.RegistrationError) as ei:
        fig.savefig(str(out))
    assert str(ei.value) == (
        f"figcite: wrote {out} but could NOT record its provenance: OSError: disk full"
    )
    assert ei.value.__cause__ is err
    assert out.read_bytes() == _png(), "the figure is written before registration is tried"

    # Positive control: with the store working again, the same call files a row.
    monkeypatch.setattr(store, "register_existing", real)
    assert fig.savefig(str(out)) == "returned-2"
    assert len(_rows(manifest)) == 1


def test_non_strict_failure_warns_at_the_callers_line_and_returns(
    mpl, manifest, ctx, tmp_path, monkeypatch
):
    """`stacklevel=2` is what makes the warning name the user's own
    `fig.savefig(...)` line rather than a line inside figcite. Compared as an
    argument because mutmut runs every function through a trampoline, which
    is one more frame, so a real warning's location differs there; the
    location itself is read in the next test."""
    import warnings

    mplhook.install(strict=False)
    monkeypatch.setattr(store, "register_existing", _disk_full)
    said = []
    monkeypatch.setattr(warnings, "warn", lambda *a, **kw: said.append((a, kw)))
    out = tmp_path / "j.png"
    assert mpl.Figure().savefig(str(out)) == "returned-1"
    assert said == [
        (
            (f"figcite: wrote {out} but could NOT record its provenance: OSError: disk full",),
            {"stacklevel": 2},
        )
    ]
    assert out.exists()
    assert _rows(manifest) == []


@pytest.mark.skipif(
    "MUTANT_UNDER_TEST" in os.environ,
    reason="mutmut's trampoline adds a frame; the argument is compared in the test above",
)
def test_non_strict_warning_points_at_the_line_that_called_savefig(
    mpl, manifest, ctx, tmp_path, monkeypatch
):
    import inspect
    import warnings

    mplhook.install(strict=False)
    monkeypatch.setattr(store, "register_existing", _disk_full)
    fig = mpl.Figure()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        line = inspect.currentframe().f_lineno + 1  # type: ignore[union-attr]
        fig.savefig(str(tmp_path / "k.png"))
    assert [(w.category, w.filename, w.lineno) for w in caught] == [(UserWarning, __file__, line)]


# ----------------------------------------------------- _register_written_file


def _auto_row(ctx, out: Path, *, cite="This work", dataset=None, note="", generated_by=None):
    blob = out.read_bytes()
    return _record(
        sha256=sha256_bytes(blob),
        dhash=dhash_bytes(blob),
        citation=cite,
        short_cite=cite,
        source_kind="generated",
        source_detail={
            "generated_by": generated_by or ctx.script,
            "cwd": str(ctx.work),
            "git_commit": HEAD,
            "dataset": dataset,
            "auto_registered": True,
            "path": str(out),
        },
        captured_utc=UTC,
        captured_local=LOCAL,
        confirmed=True,
        note=note,
    )


def test_an_auto_registered_row_is_compared_whole(mpl, manifest, ctx):
    """Every field of the row filed for a plain `fig.savefig(...)`.

    The path is given relative, so the row's absolute one is observed; the
    running script is given relative too, for the same reason.
    """
    mplhook.install(cite="Smith 2020", dataset="rnaseq_v3", note="panel A")
    (ctx.work / "figs").mkdir()
    mpl.Figure().savefig(os.path.join("figs", "a.png"))
    out = ctx.work / "figs" / "a.png"
    assert _rows(manifest) == [
        _auto_row(ctx, out, cite="Smith 2020", dataset="rnaseq_v3", note="panel A")
    ]
    assert ctx.asked == [str(ctx.work)], "the commit is the one of the directory plotted in"
    assert os.listdir(ctx.work / "figs") == ["a.png"], "nothing is written beside the figure"
    assert out.read_bytes() == _png(), "the figure is hashed as written, not rewritten"


def test_an_empty_cite_and_note_file_this_work_and_no_note(mpl, manifest, ctx):
    mplhook.install(cite="", note="")
    mpl.Figure().savefig("a.png")
    assert _rows(manifest) == [_auto_row(ctx, ctx.work / "a.png")]


@pytest.mark.parametrize("main_file", [None, ""], ids=["no __file__", "empty __file__"])
def test_a_figure_saved_interactively_is_generated_by_interactive(
    mpl, manifest, ctx, monkeypatch, main_file
):
    """A notebook or REPL has no script; the row says so rather than crashing
    or naming a file that does not exist."""
    if main_file is None:
        monkeypatch.delattr(ctx.main, "__file__")
    else:
        monkeypatch.setattr(ctx.main, "__file__", main_file)
    mplhook.install()
    mpl.Figure().savefig("a.png")
    assert _rows(manifest) == [
        _auto_row(ctx, ctx.work / "a.png", generated_by=str(ctx.work / "interactive"))
    ]


def test_register_written_file_returns_the_record_it_filed(mpl, manifest, ctx):
    mplhook.install(cite="Smith 2020", dataset="d", note="n")
    out = ctx.work / "a.png"
    out.write_bytes(_png())
    rec = mplhook._register_written_file(str(out))
    assert isinstance(rec, Record)
    assert _rows(manifest) == [json.loads(rec.to_json())]
    assert _rows(manifest) == [_auto_row(ctx, out, cite="Smith 2020", dataset="d", note="n")]


# --------------------------------------------------------------------- savefig


class _StubFig:
    """Anything with `savefig(path, **kw)`: what the helper asks of a figure.
    Records each call and whether figcite had claimed the save at the time."""

    def __init__(self):
        self.calls: list = []

    def savefig(self, path, **kwargs):
        self.calls.append((path, kwargs, mplhook._busy()))
        Path(path).write_bytes(_png())


def _helper_row(ctx, out: Path, **over) -> dict:
    blob = out.read_bytes()
    base = dict(
        sha256=sha256_bytes(blob),
        dhash=dhash_bytes(blob),
        citation="This work",
        short_cite="This work",
        source_kind="generated",
        source_detail={
            "generated_by": ctx.script,
            "cwd": str(ctx.work),
            "git_commit": HEAD,
            "dataset": None,
        },
        captured_utc=UTC,
        captured_local=LOCAL,
        confirmed=True,
    )
    return _record(**{**base, **over})


def test_savefig_stamps_files_and_sidecars_one_exact_record(manifest, ctx):
    fig = _StubFig()
    (ctx.work / "figs").mkdir()
    rec = mplhook.savefig(
        fig,
        os.path.join("figs", "out.png"),
        cite="Smith 2020",
        doi="10.1234/abc",
        dataset="rnaseq_v3",
        note="panel A",
    )
    assert fig.calls == [
        (
            os.path.join("figs", "out.png"),
            {
                "metadata": {
                    "Software": "figcite",
                    "Copyright": "Smith 2020",
                    "Comment": "panel A",
                    "Creation Time": LOCAL,
                    "Source": "https://doi.org/10.1234/abc",
                    "Title": "git:0123456789ab",
                },
                "dpi": 300,
                "bbox_inches": "tight",
            },
            True,
        )
    ]
    assert mplhook._busy() is False, "the claim on the save ends with it"
    assert ctx.asked == [str(ctx.work)]

    out = ctx.work / "figs" / "out.png"
    want = _helper_row(
        ctx,
        out,
        doi="10.1234/abc",
        citation="Smith 2020",
        short_cite="Smith 2020",
        source_detail={
            "generated_by": ctx.script,
            "cwd": str(ctx.work),
            "git_commit": HEAD,
            "dataset": "rnaseq_v3",
        },
        note="panel A",
    )
    assert isinstance(rec, Record)
    assert json.loads(rec.to_json()) == want
    assert _rows(manifest) == [want]
    sidecar = ctx.work / "figs" / "out.png.figcite.json"
    assert json.loads(sidecar.read_text(encoding="utf-8")) == want
    assert sorted(os.listdir(ctx.work / "figs")) == ["out.png", "out.png.figcite.json"]
    assert os.listdir(ctx.work) == ["figs"], "nothing is written anywhere else"


def test_savefig_defaults_with_no_doi_and_no_repository(manifest, ctx, monkeypatch):
    """No DOI and no commit: no Source or Title chunk at all (not an empty
    one), "This work" as the citation, and the row says there was no commit."""
    monkeypatch.setattr(mplhook, "_git_head", lambda cwd: ctx.asked.append(cwd))
    fig = _StubFig()
    rec = mplhook.savefig(fig, "out.png")
    assert fig.calls == [
        (
            "out.png",
            {
                "metadata": {
                    "Software": "figcite",
                    "Copyright": "This work",
                    "Comment": "",
                    "Creation Time": LOCAL,
                },
                "dpi": 300,
                "bbox_inches": "tight",
            },
            True,
        )
    ]
    want = _helper_row(
        ctx,
        ctx.work / "out.png",
        source_detail={
            "generated_by": ctx.script,
            "cwd": str(ctx.work),
            "git_commit": None,
            "dataset": None,
        },
    )
    assert json.loads(rec.to_json()) == want
    assert _rows(manifest) == [want]


def test_savefig_empty_cite_is_this_work_and_a_commit_titles_the_png(manifest, ctx):
    fig = _StubFig()
    rec = mplhook.savefig(fig, "out.png", cite="")
    assert fig.calls[0][1]["metadata"] == {
        "Software": "figcite",
        "Copyright": "This work",
        "Comment": "",
        "Creation Time": LOCAL,
        "Title": "git:0123456789ab",
    }
    assert json.loads(rec.to_json()) == _helper_row(ctx, ctx.work / "out.png")


def test_savefig_keeps_the_callers_savefig_options(manifest, ctx):
    fig = _StubFig()
    mplhook.savefig(fig, "out.png", dpi=72, bbox_inches=None, transparent=True)
    [(_path, kwargs, _busy)] = fig.calls
    assert {k: v for k, v in kwargs.items() if k != "metadata"} == {
        "dpi": 72,
        "bbox_inches": None,
        "transparent": True,
    }


def test_savefig_names_the_script_it_is_given_and_can_skip_the_manifest(manifest, ctx):
    """`script=` is recorded as given; `register=False` still stamps, sidecars
    and returns the record, and only the manifest is left alone."""
    fig = _StubFig()
    rec = mplhook.savefig(fig, "out.png", script="analysis/run.py", register=False)
    want = _helper_row(
        ctx,
        ctx.work / "out.png",
        source_detail={
            "generated_by": "analysis/run.py",
            "cwd": str(ctx.work),
            "git_commit": HEAD,
            "dataset": None,
        },
    )
    assert json.loads(rec.to_json()) == want
    assert json.loads((ctx.work / "out.png.figcite.json").read_text(encoding="utf-8")) == want
    assert _rows(manifest) == []
    # Positive control: the same call with the default files the row.
    mplhook.savefig(fig, "out.png", script="analysis/run.py")
    assert _rows(manifest) == [want]


@pytest.mark.parametrize("main_file", [None, ""], ids=["no __file__", "empty __file__"])
def test_savefig_in_an_interactive_session_is_generated_by_interactive(
    manifest, ctx, monkeypatch, main_file
):
    if main_file is None:
        monkeypatch.delattr(ctx.main, "__file__")
    else:
        monkeypatch.setattr(ctx.main, "__file__", main_file)
    rec = mplhook.savefig(_StubFig(), "out.png")
    assert rec.source_detail["generated_by"] == str(ctx.work / "interactive")
    assert _rows(manifest) == [
        _helper_row(
            ctx,
            ctx.work / "out.png",
            source_detail={
                "generated_by": str(ctx.work / "interactive"),
                "cwd": str(ctx.work),
                "git_commit": HEAD,
                "dataset": None,
            },
        )
    ]


# ------------------------------------------------------- the real matplotlib


def test_real_matplotlib_writes_exactly_the_stamped_chunks(manifest, ctx):
    """The stand-ins above encode a belief about matplotlib; this reads back
    what matplotlib actually writes into the PNG for that metadata."""
    pytest.importorskip("matplotlib")
    from matplotlib.figure import Figure

    fig = Figure(figsize=(2, 1.5))
    fig.subplots().plot([1, 2, 3], [3, 1, 2])
    rec = mplhook.savefig(fig, "out.png", cite="Smith 2020", doi="10.1234/abc", note="panel A")
    with Image.open(ctx.work / "out.png") as im:
        assert im.text == {
            "Software": "figcite",
            "Copyright": "Smith 2020",
            "Comment": "panel A",
            "Creation Time": LOCAL,
            "Source": "https://doi.org/10.1234/abc",
            "Title": "git:0123456789ab",
        }
        assert [round(v) for v in im.info["dpi"]] == [300, 300]
    assert _rows(manifest) == [json.loads(rec.to_json())]
    assert rec.sha256 == sha256_bytes((ctx.work / "out.png").read_bytes())


def test_real_matplotlib_figure_savefig_files_one_whole_row(manifest, ctx):
    pytest.importorskip("matplotlib")
    from matplotlib.figure import Figure

    pristine = Figure.savefig
    mplhook.install(cite="Smith 2020", dataset="d", note="n")
    try:
        fig = Figure(figsize=(2, 1.5))
        fig.subplots().plot([1, 2, 3], [3, 1, 2])
        assert fig.savefig("a.png") is None
    finally:
        mplhook.uninstall()
    assert Figure.savefig is pristine
    assert _rows(manifest) == [
        _auto_row(ctx, ctx.work / "a.png", cite="Smith 2020", dataset="d", note="n")
    ]
