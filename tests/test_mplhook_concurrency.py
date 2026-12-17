"""`install()` / `uninstall()` against other threads.

The re-entrancy flag is thread-local because a plotting process can save from
several threads; the patch state itself (`_ORIGINAL`, `Figure.savefig`) is
process-wide and was read and written with no lock:

* Two `install()` calls interleaved between the "already installed?" check and
  the read of `Figure.savefig`: the second read the first one's wrapper and
  stored it as the original. Every later save then called the wrapper from
  inside itself until RecursionError, and `uninstall()` would have "restored"
  the wrapper.
* A save looked up while the patch was installed, then run after another thread
  called `uninstall()`, found `_ORIGINAL` gone and failed
  `assert _ORIGINAL is not None` (under `python -O`, `None(...)` raised
  TypeError): the figure was not written at all.

Both interleavings are forced with gates, not hoped for with timing. The one
timed wait (`join(timeout=...)` in the install test) can only make that test
PASS on the broken code on a very slow host, never fail on the fixed code.
"""

from __future__ import annotations

import io
import json
import os
import sys
import threading
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from figcite import mplhook, store


def _png() -> bytes:
    im = Image.new("RGB", (16, 12))
    im.putdata([((x * 16) % 256, (y * 20) % 256, 0) for y in range(12) for x in range(16)])
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def manifest(tmp_path, monkeypatch) -> Path:
    home = tmp_path / "home"
    monkeypatch.setattr(store, "DATA_DIR", home)
    monkeypatch.setattr(store, "MANIFEST", home / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", home / "staging")
    monkeypatch.setattr(store, "LIBRARY", home / "library")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mplhook, "_git_head", lambda cwd: None)
    return home / "manifest.jsonl"


def _rows(manifest: Path) -> list[dict]:
    if not manifest.exists():
        return []
    return [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def gated_mpl(monkeypatch):
    """A stand-in `matplotlib.figure` whose class attribute `savefig` can be
    made to block when one chosen thread reads it."""
    gate = SimpleNamespace(thread=None, reached=threading.Event(), go=threading.Event())

    class _Meta(type):
        def __getattribute__(cls, name):
            if name == "savefig" and threading.current_thread() is gate.thread:
                gate.reached.set()
                assert gate.go.wait(30), "the test never opened the gate"
            return super().__getattribute__(name)

    class Figure(metaclass=_Meta):
        def savefig(self, fname, *args, **kwargs):
            Path(fname).write_bytes(_png())
            return "saved"

    fig_mod = types.ModuleType("matplotlib.figure")
    fig_mod.Figure = Figure  # type: ignore[attr-defined]
    mpl_mod = types.ModuleType("matplotlib")
    mpl_mod.figure = fig_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "matplotlib", mpl_mod)
    monkeypatch.setitem(sys.modules, "matplotlib.figure", fig_mod)
    monkeypatch.setattr(mplhook, "_ORIGINAL", None)
    monkeypatch.setattr(mplhook, "_DEFAULTS", {})
    original = type.__getattribute__(Figure, "__dict__")["savefig"]
    yield SimpleNamespace(Figure=Figure, original=original, gate=gate)
    gate.go.set()
    mplhook.uninstall()


def test_two_installs_racing_never_store_the_wrapper_as_the_original(gated_mpl, manifest):
    """Thread B passes the "already installed?" check and is held at its read
    of `Figure.savefig`; thread A then installs. Unlocked, A completes and B
    reads A's wrapper as "the original"."""
    m = gated_mpl
    b = threading.Thread(target=mplhook.install)
    m.gate.thread = b
    b.start()
    assert m.gate.reached.wait(30), "B never reached its read of Figure.savefig"

    a = threading.Thread(target=mplhook.install)
    a.start()
    a.join(timeout=1)  # unlocked: A finishes here; locked: A waits for B
    m.gate.go.set()
    b.join(30)
    a.join(30)
    assert not a.is_alive() and not b.is_alive()

    assert mplhook._ORIGINAL is m.original, "the wrapper was stored as the original"
    assert m.Figure.savefig is mplhook._wrapped
    # And the patched save works: written once, filed once.
    assert m.Figure().savefig("a.png") == "saved"
    assert len(_rows(manifest)) == 1
    mplhook.uninstall()
    assert m.Figure.savefig is m.original


def test_a_save_in_flight_when_another_thread_uninstalls_still_writes(gated_mpl, manifest):
    """The save thread looks `savefig` up while the patch is installed (so the
    call is bound to the wrapper), and is held there; the main thread
    uninstalls; the save then runs. It must still write the figure and return
    what matplotlib returned. The patch is gone by then, so it is not filed."""
    m = gated_mpl
    mplhook.install()
    bound, go = threading.Event(), threading.Event()
    out, errors = [], []

    def save():
        call = m.Figure().savefig  # dispatched to the patch
        bound.set()
        assert go.wait(30)
        try:
            out.append(call("inflight.png"))
        except BaseException as e:  # noqa: BLE001 - reported below, whatever it is
            errors.append(e)

    t = threading.Thread(target=save)
    t.start()
    assert bound.wait(30)
    mplhook.uninstall()
    go.set()
    t.join(30)
    assert errors == []
    assert out == ["saved"]
    assert Path("inflight.png").read_bytes() == _png()
    assert m.Figure.savefig is m.original
    assert _rows(manifest) == []

    # Positive control: installed and not racing, a save is written and filed.
    mplhook.install()
    assert m.Figure().savefig("steady.png") == "saved"
    assert [os.path.basename(r["source_detail"]["path"]) for r in _rows(manifest)] == ["steady.png"]
