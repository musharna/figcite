"""Property-based tests for `figcite.mplhook`'s invariants.

1. The file `_written_target` names is the file matplotlib writes, in the
   format matplotlib writes it -- against the real matplotlib, over generated
   names, `format=` values and `savefig.format` defaults.
2. Under `install()`, a run of saves files exactly the raster ones, each under
   the bytes on disk, and the patch never changes what savefig returns.
3. `_handling()` restores the flag it found, however deeply nested and however
   the body exits.

Deterministic like `test_property_fuzz.py`: `derandomize=True`, no example
database, bounded `max_examples`; nothing reaches the network.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import types
from contextlib import contextmanager
from pathlib import Path

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from PIL import Image

from figcite import mplhook, store
from figcite.provenance import sha256_bytes

_SETTINGS = dict(
    derandomize=True,
    database=None,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)

_RASTER = ["png", "jpg", "jpeg", "tif", "tiff", "webp"]
_VECTOR = ["pdf", "svg", "eps", "ps"]
_MAGIC = {
    "png": b"\x89PNG",
    "jpg": b"\xff\xd8",
    "jpeg": b"\xff\xd8",
    "tif": (b"II*\x00", b"MM\x00*"),
    "tiff": (b"II*\x00", b"MM\x00*"),
    "webp": b"RIFF",
    "pdf": b"%PDF",
    "svg": b"<?xml",
    "eps": b"%!PS",
    "ps": b"%!PS",
}

# A file name stem: letters, digits, '-', '_', '.', non-ASCII letters, and
# spaces, never a path separator, never starting with '-' (a test dir is used).
_stem = st.text(
    alphabet=st.sampled_from(list("abcXYZ019-_ .é图")),
    min_size=1,
    max_size=12,
).filter(lambda s: s.strip(". ") != "" and not s.startswith("-"))
_suffix = st.one_of(
    st.just(""),
    st.just("."),
    st.sampled_from(_RASTER + _VECTOR).map(lambda f: "." + f),
    st.sampled_from(_RASTER + _VECTOR).map(lambda f: "." + f.upper()),
)
_format = st.one_of(st.none(), st.sampled_from(_RASTER + _VECTOR + ["PNG", "Pdf"]))


@contextmanager
def _private_store():
    """A manifest and cwd of this example's own."""
    saved = (store.DATA_DIR, store.MANIFEST, store.STAGING, store.LIBRARY, os.getcwd())
    saved_head = mplhook._git_head
    with tempfile.TemporaryDirectory() as d:
        home = Path(d) / "home"
        work = Path(d) / "work"
        work.mkdir()
        store.DATA_DIR, store.MANIFEST = home, home / "manifest.jsonl"
        store.STAGING, store.LIBRARY = home / "staging", home / "library"
        mplhook._git_head = lambda cwd: None  # type: ignore[assignment]
        os.chdir(work)
        try:
            yield work, home / "manifest.jsonl"
        finally:
            os.chdir(saved[4])
            store.DATA_DIR, store.MANIFEST, store.STAGING, store.LIBRARY = saved[:4]
            mplhook._git_head = saved_head  # type: ignore[assignment]


def _rows(manifest: Path) -> list[dict]:
    if not manifest.exists():
        return []
    return [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()]


def _ext_ok(name: str) -> bool:
    """A suffix matplotlib can save, or none at all (it then uses the default)."""
    ext = os.path.splitext(name)[1][1:].lower()
    return ext == "" or ext in _RASTER + _VECTOR


# ------------------------------------------------------ 1. against real matplotlib


@pytest.fixture(scope="module")
def real_fig():
    pytest.importorskip("matplotlib")
    from matplotlib.figure import Figure

    fig = Figure(figsize=(0.6, 0.4), dpi=20)
    fig.subplots().plot([0, 1], [1, 0])
    return fig


@settings(max_examples=60, **_SETTINGS)
@given(stem=_stem, suffix=_suffix, fmt=_format, default=st.sampled_from(["png", "jpg", "pdf"]))
@example(stem="panel_a", suffix="", fmt=None, default="png")
@example(stem="v", suffix=".png", fmt="pdf", default="png")
@example(stem="raw", suffix="", fmt="png", default="pdf")
@example(stem="x", suffix=".", fmt=None, default="jpg")
def test_written_target_is_the_file_and_format_real_matplotlib_writes(
    real_fig, stem, suffix, fmt, default
):
    import matplotlib

    name = stem + suffix
    if fmt is None and not _ext_ok(name):
        return  # matplotlib itself refuses an unknown suffix
    with tempfile.TemporaryDirectory() as d, matplotlib.rc_context({"savefig.format": default}):
        target = os.path.join(d, name)
        kw = {} if fmt is None else {"format": fmt}
        real_fig.savefig(target, **kw)
        got = mplhook._written_target(real_fig, target, fmt)
        assert got is not None
        path, wrote = got
        assert os.listdir(d) == [os.path.basename(path)], (name, fmt, default)
        assert Path(path).read_bytes().startswith(_MAGIC[wrote]), (name, fmt, wrote)
        assert wrote == wrote.lower()


# ------------------------------------------------------- 2. the hook over many saves


def _stand_in(monkeypatch):
    """A stand-in matplotlib whose Figure names files by matplotlib's rule
    (pinned against the real one by the property above)."""

    class _Canvas:
        def get_default_filetype(self):
            return "png"

    class Figure:
        canvas = _Canvas()

        def savefig(self, fname, *, format=None, **kwargs):  # noqa: A002 - matplotlib's name
            if hasattr(fname, "write"):
                fname.write(b"stream")
                return ("stream", format)
            got = mplhook._written_target(self, fname, format)
            assert got is not None
            path, fmt = got
            if fmt in _RASTER:
                im = Image.new("RGB", (9, 8))
                im.putdata(
                    [((x * 29) % 256, (y * 31) % 256, 7) for y in range(8) for x in range(9)]
                )
                buf = io.BytesIO()
                im.save(buf, format="PNG")
                Path(path).write_bytes(buf.getvalue())
            else:
                Path(path).write_bytes(b"%PDF-1.4\n")
            return (os.fspath(fname), format, tuple(sorted(kwargs.items())))

    fig_mod = types.ModuleType("matplotlib.figure")
    fig_mod.Figure = Figure  # type: ignore[attr-defined]
    mpl_mod = types.ModuleType("matplotlib")
    mpl_mod.figure = fig_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "matplotlib", mpl_mod)
    monkeypatch.setitem(sys.modules, "matplotlib.figure", fig_mod)
    monkeypatch.setattr(mplhook, "_ORIGINAL", None)
    monkeypatch.setattr(mplhook, "_DEFAULTS", {})
    return Figure


_save = st.tuples(
    st.one_of(st.just(None), _stem),  # None: a stream
    _suffix,
    _format,
    st.dictionaries(st.sampled_from(["dpi", "transparent"]), st.integers(1, 300), max_size=2),
)


@settings(max_examples=40, **_SETTINGS)
@given(saves=st.lists(_save, min_size=1, max_size=6))
def test_the_hook_files_exactly_the_raster_saves_and_returns_what_savefig_did(monkeypatch, saves):
    Figure = _stand_in(monkeypatch)
    raw = Figure.savefig
    with _private_store() as (work, manifest):
        mplhook.install()
        try:
            want: list[tuple[str, str]] = []
            for i, (stem, suffix, fmt, kw) in enumerate(saves):
                if stem is None:
                    buf = io.BytesIO()
                    assert Figure().savefig(buf, format=fmt, **kw) == ("stream", fmt)
                    continue
                name = f"{i}_{stem}{suffix}"  # unique per save
                if fmt is None and not _ext_ok(name):
                    continue
                got = Figure().savefig(name, format=fmt, **kw)
                assert got == (name, fmt, tuple(sorted(kw.items()))), (
                    "the return value is savefig's"
                )
                path, wrote = mplhook._written_target(Figure(), name, fmt)  # type: ignore[misc]
                if "." + wrote in mplhook.RASTER_SUFFIXES:
                    want.append((str(work / path), sha256_bytes(Path(path).read_bytes())))
            assert [(r["source_detail"]["path"], r["sha256"]) for r in _rows(manifest)] == want
        finally:
            mplhook.uninstall()
    assert Figure.savefig is raw


# ------------------------------------------------------- 3. _handling restores


@settings(max_examples=60, **_SETTINGS)
@given(plan=st.lists(st.booleans(), max_size=8))
def test_handling_restores_the_flag_it_found_whatever_the_exit(plan):
    """`plan[i]` says whether the body at depth i raises. Every level must
    see the flag set inside and restore its outer value on the way out."""

    class Boom(Exception):
        pass

    def enter(depth: int) -> None:
        if depth == len(plan):
            return
        outer = mplhook._busy()
        try:
            with mplhook._handling():
                assert mplhook._busy() is True
                enter(depth + 1)
                if plan[depth]:
                    raise Boom(depth)
        except Boom as e:
            assert e.args == (depth,)
        assert mplhook._busy() is outer

    assert mplhook._busy() is False
    enter(0)
    assert mplhook._busy() is False


# ------------------------------------------- table: what cannot be resolved is None


class _NoDefault:
    """A canvas whose default format is unusable: empty, or not a string."""

    def __init__(self, value):
        self.canvas = types.SimpleNamespace(get_default_filetype=lambda: value)


@pytest.mark.parametrize(
    "fig, fname, fmt, want",
    [
        (object(), io.BytesIO(), None, None),  # a stream has no path
        (object(), "a", None, None),  # no canvas: default unknown
        (_NoDefault(""), "a", None, None),  # empty default
        (_NoDefault(None), "a", None, None),  # non-string default
        (object(), "a.png", 5, None),  # a format that is not a string
        # Positive controls in the same table:
        (object(), "a.png", None, ("a.png", "png")),
        (_NoDefault("TIFF"), "a.", None, ("a.TIFF", "tiff")),
        (object(), Path("d") / "a", "JPG", (os.path.join("d", "a"), "jpg")),
    ],
)
def test_written_target_answers_none_only_when_it_cannot_know(fig, fname, fmt, want):
    assert mplhook._written_target(fig, fname, fmt) == want


def test_helper_without_a_resolvable_target_reads_the_name_it_was_given(tmp_path, monkeypatch):
    """A figure with no canvas and a name with no suffix: nothing tells the
    helper what matplotlib appended, so it reads the name as given (the old
    behaviour) rather than guessing."""
    with _private_store() as (work, manifest):

        def png_writer(path, **kw):
            im = Image.new("RGB", (9, 8), (1, 2, 3))
            im.putpixel((0, 0), (250, 250, 250))
            im.save(path, format="PNG")

        rec = mplhook.savefig(types.SimpleNamespace(savefig=png_writer), "bare")
        assert sorted(os.listdir(work)) == ["bare", "bare.figcite.json"]
        assert rec.sha256 == sha256_bytes((work / "bare").read_bytes())
        assert [r["sha256"] for r in _rows(manifest)] == [rec.sha256]
