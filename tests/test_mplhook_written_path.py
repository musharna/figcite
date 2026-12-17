"""`mplhook` files the file matplotlib wrote, judged by the format it wrote.

matplotlib decides what `savefig(fname)` writes in this order
(`FigureCanvasBase.print_figure`): an explicit `format=` wins over the name; a
name with a suffix gives the format; a name WITHOUT one gets the canvas's
default format (`rcParams["savefig.format"]`, "png" out of the box) and that
format is APPENDED to the name, so `fig.savefig("panel_a")` writes
`panel_a.png`.

`mplhook` judged both questions from the suffix of the name it was given:

* `install()`: `fig.savefig("panel_a")` wrote a PNG that was never filed, with
  no error and no warning -- the silent registration gap this module exists to
  close. `fig.savefig("raw", format="png")` likewise.
* `install()`: `fig.savefig("v.png", format="pdf")` wrote a PDF and then raised
  RegistrationError trying to perceptually hash it, on a save that was correct.
* `savefig()` helper: `fc.savefig(fig, "out")` wrote `out.png`, then opened
  `out` and raised FileNotFoundError, after the figure was on disk.

The real matplotlib is the authority here and is driven where it is installed.
The stand-in below copies its rule so the same questions run where it is not
(the CI environment built from uv.lock has no matplotlib); the real-matplotlib
tests are what pin the stand-in's belief.
"""

from __future__ import annotations

import gc
import io
import json
import os
import sys
import types
import warnings
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from figcite import mplhook, store
from figcite.provenance import sha256_bytes


def _png() -> bytes:
    im = Image.new("RGB", (32, 24))
    im.putdata(
        [((x * 8) % 256, (y * 10) % 256, ((x + y) * 5) % 256) for y in range(24) for x in range(32)]
    )
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


_PDF = b"%PDF-1.4\n%stand-in\n"


class _Canvas:
    def __init__(self, default: str = "png"):
        self.default = default

    def get_default_filetype(self) -> str:
        return self.default


def _mpl_name_rule(fname, fmt, default):
    """matplotlib 3.11 `print_figure`, the naming half, transcribed."""
    if fmt is None:
        if isinstance(fname, os.PathLike):
            fname = os.fspath(fname)
        if isinstance(fname, str):
            fmt = os.path.splitext(fname)[1][1:]
        if fmt is None or fmt == "":
            fmt = default
            if isinstance(fname, str):
                fname = fname.rstrip(".") + "." + fmt
    return fname, fmt.lower()


@pytest.fixture
def mpl(monkeypatch):
    """A stand-in `matplotlib.figure` that names and formats files the way
    matplotlib does: PNG bytes for a raster format, PDF bytes for "pdf"."""
    calls: list = []

    class Figure:
        def __init__(self, default: str = "png"):
            self.canvas = _Canvas(default)

        def savefig(self, fname, *, format=None, **kwargs):  # noqa: A002 - matplotlib's name
            calls.append((fname, format, kwargs))
            name, fmt = _mpl_name_rule(fname, format, self.canvas.get_default_filetype())
            Path(name).write_bytes(_PDF if fmt == "pdf" else _png())
            return f"returned-{len(calls)}"

    fig_mod = types.ModuleType("matplotlib.figure")
    fig_mod.Figure = Figure  # type: ignore[attr-defined]
    mpl_mod = types.ModuleType("matplotlib")
    mpl_mod.figure = fig_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "matplotlib", mpl_mod)
    monkeypatch.setitem(sys.modules, "matplotlib.figure", fig_mod)
    monkeypatch.setattr(mplhook, "_ORIGINAL", None)
    monkeypatch.setattr(mplhook, "_DEFAULTS", {})
    yield SimpleNamespace(Figure=Figure, calls=calls)
    mplhook.uninstall()


@pytest.fixture
def manifest(tmp_path, monkeypatch) -> Path:
    home = tmp_path / "home"
    monkeypatch.setattr(store, "DATA_DIR", home)
    monkeypatch.setattr(store, "MANIFEST", home / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", home / "staging")
    monkeypatch.setattr(store, "LIBRARY", home / "library")
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setattr(mplhook, "_git_head", lambda cwd: None)
    return home / "manifest.jsonl"


def _rows(manifest: Path) -> list[dict]:
    if not manifest.exists():
        return []
    return [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()]


def _filed(manifest: Path) -> list[tuple[str, str]]:
    """(basename of the filed path, sha256) for every auto-registered row."""
    return [
        (os.path.basename(r["source_detail"]["path"]), r["sha256"])
        for r in _rows(manifest)
        if r["source_detail"].get("auto_registered")
    ]


def _sha(p) -> str:
    return sha256_bytes(Path(p).read_bytes())


# ------------------------------------------------------------- install(), stand-in


def test_a_name_without_a_suffix_is_filed_under_the_name_matplotlib_wrote(mpl, manifest):
    mplhook.install()
    fig = mpl.Figure()
    assert fig.savefig("panel_a") == "returned-1"
    assert os.listdir(".") == ["panel_a.png"]
    assert _filed(manifest) == [("panel_a.png", _sha("panel_a.png"))]

    # A trailing dot is stripped before the format is appended, as matplotlib does.
    assert fig.savefig("panel_b.") == "returned-2"
    # Positive control: a name with its suffix is filed as before.
    assert fig.savefig("panel_c.png") == "returned-3"
    assert _filed(manifest) == [
        ("panel_a.png", _sha("panel_a.png")),
        ("panel_b.png", _sha("panel_b.png")),
        ("panel_c.png", _sha("panel_c.png")),
    ]


def test_the_default_format_is_the_figures_not_always_png(mpl, manifest):
    mplhook.install()
    mpl.Figure(default="jpg").savefig("photo")
    mpl.Figure(default="pdf").savefig("vector")
    assert sorted(os.listdir(".")) == ["photo.jpg", "vector.pdf"]
    assert _filed(manifest) == [("photo.jpg", _sha("photo.jpg"))]


def test_an_explicit_format_decides_whether_the_file_is_filed(mpl, manifest):
    """`format=` beats the suffix in both directions."""
    mplhook.install()
    fig = mpl.Figure()
    # PNG bytes under a name with no suffix: written verbatim, and filed.
    fig.savefig("raw", format="PNG")
    # PDF bytes under a .png name: nothing to hash, so not filed, and no error.
    fig.savefig("vector.png", format="pdf")
    assert Path("vector.png").read_bytes() == _PDF
    assert _filed(manifest) == [("raw", _sha("raw"))]


def test_a_figure_with_no_canvas_and_no_suffix_passes_through(mpl, manifest, tmp_path):
    """Without a canvas there is no way to know the default format, so the
    save is passed through unfiled, as before, rather than guessed at."""
    mplhook.install()
    seen = []

    def original(self, fname, *a, **kw):
        seen.append(fname)
        Path(fname if os.path.splitext(fname)[1] else f"{fname}.png").write_bytes(_png())
        return "ok"

    mplhook._ORIGINAL = original
    assert mplhook._wrapped(object(), "bare") == "ok"
    assert os.listdir(".") == ["bare.png"]
    assert _rows(manifest) == []
    # Positive control: the same canvas-less figure with a suffix is filed.
    assert mplhook._wrapped(object(), "named.png") == "ok"
    assert seen == ["bare", "named.png"]
    assert _filed(manifest) == [("named.png", _sha("named.png"))]


# --------------------------------------------------------- savefig() helper, stand-in


def test_helper_with_a_name_without_a_suffix_files_and_sidecars_the_written_file(mpl, manifest):
    fig = mpl.Figure()
    rec = mplhook.savefig(fig, "out", cite="Smith 2020")
    assert sorted(os.listdir(".")) == ["out.png", "out.png.figcite.json"]
    assert rec.sha256 == _sha("out.png")
    assert json.loads(Path("out.png.figcite.json").read_text(encoding="utf-8"))["sha256"] == (
        rec.sha256
    )
    assert [r["sha256"] for r in _rows(manifest)] == [rec.sha256]

    # Positive control: an explicit suffix still goes where it always did.
    rec2 = mplhook.savefig(fig, "out2.png")
    assert rec2.sha256 == _sha("out2.png")
    assert Path("out2.png.figcite.json").exists()


def test_helper_with_format_and_no_suffix_reads_the_name_verbatim(mpl, manifest):
    rec = mplhook.savefig(mpl.Figure(), "raw", format="png")
    assert sorted(os.listdir(".")) == ["raw", "raw.figcite.json"]
    assert rec.sha256 == _sha("raw")
    assert mpl.calls[0][1] == "png", "format= is still handed to matplotlib"


def test_helper_closes_the_file_it_hashes(mpl, manifest):
    """`open(path, "rb").read()` left the handle to the garbage collector:
    a ResourceWarning on every helper call, and on a platform that locks open
    files, a figure the caller cannot move or delete until collection."""
    fig = mpl.Figure()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        rec = mplhook.savefig(fig, "closed.png")
        gc.collect()
    leaked = [str(w.message) for w in caught if issubclass(w.category, ResourceWarning)]
    assert leaked == []
    assert rec.sha256 == _sha("closed.png"), "and the bytes hashed are the bytes written"


# ------------------------------------------------------------------ real matplotlib


@pytest.fixture
def real_fig():
    pytest.importorskip("matplotlib")
    from matplotlib.figure import Figure

    pristine = Figure.savefig
    fig = Figure(figsize=(2, 1.5))
    fig.subplots().plot([1, 2, 3], [3, 1, 2])
    yield fig
    mplhook.uninstall()
    assert Figure.savefig is pristine


def test_real_matplotlib_appends_the_default_format_and_the_hook_files_it(real_fig, manifest):
    import matplotlib

    mplhook.install()
    real_fig.savefig("panel_a")
    real_fig.savefig("panel_b.png")
    with matplotlib.rc_context({"savefig.format": "jpg"}):
        real_fig.savefig("panel_c")
    with matplotlib.rc_context({"savefig.format": "svg"}):
        real_fig.savefig("panel_d")
    assert sorted(os.listdir(".")) == ["panel_a.png", "panel_b.png", "panel_c.jpg", "panel_d.svg"]
    assert _filed(manifest) == [
        ("panel_a.png", _sha("panel_a.png")),
        ("panel_b.png", _sha("panel_b.png")),
        ("panel_c.jpg", _sha("panel_c.jpg")),
    ]


def test_real_matplotlib_format_beats_the_suffix(real_fig, manifest):
    mplhook.install()
    real_fig.savefig("vector.png", format="pdf")  # raised RegistrationError
    real_fig.savefig("raw", format="png")  # was silently not filed
    assert Path("vector.png").read_bytes().startswith(b"%PDF")
    assert Path("raw").read_bytes().startswith(b"\x89PNG")
    assert _filed(manifest) == [("raw", _sha("raw"))]


def test_real_matplotlib_helper_without_a_suffix(real_fig, manifest):
    rec = mplhook.savefig(real_fig, "out", cite="Smith 2020")
    assert sorted(os.listdir(".")) == ["out.png", "out.png.figcite.json"]
    assert rec.sha256 == _sha("out.png")
    with Image.open("out.png") as im:
        assert im.text["Copyright"] == "Smith 2020"
    assert [r["sha256"] for r in _rows(manifest)] == [rec.sha256]
