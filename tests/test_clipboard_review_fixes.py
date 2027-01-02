"""Regressions found by the correctness review of `figcite/clipboard.py`.

Each test here was run against the code before its fix and seen to fail for
the reason its docstring gives, and each pairs the bad input with the
legitimate path still working beside it.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import time
from pathlib import Path

import pytest
from PIL import Image

from figcite import clipboard, service, store

needs_find = pytest.mark.skipif(shutil.which("find") is None, reason="no find binary")


# ------------------------------------------------- find_pdfs_on_disk


@needs_find
def test_a_pdf_named_with_square_brackets_is_found_on_disk(tmp_path, monkeypatch):
    """`find -iname` reads its argument as a glob, so "[2019]" in a file name
    was a character class matching ONE of 2, 0, 1 or 9, and never the five
    characters on disk. The exact-name check after it then refused every hit,
    so a PDF whose name holds brackets -- a year, a version, a journal tag --
    was reported as not on disk and its DOI never read."""
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: None)
    root = tmp_path / "Downloads"
    (root / "sub").mkdir(parents=True)
    literal = root / "sub" / "Smith [2019] review.pdf"
    literal.write_bytes(b"%PDF-1.4")
    # What the glob matched instead: one character where the brackets were.
    (root / "Smith 2 review.pdf").write_bytes(b"%PDF-1.4")

    assert clipboard.find_pdfs_on_disk("Smith [2019] review.pdf", roots=[root]) == [str(literal)]
    # A name that is itself a glob never matches some other file.
    assert clipboard.find_pdfs_on_disk("Smith [0-9] review.pdf", roots=[root]) == []

    # Positive control: the plain name beside it is found, case-blind.
    assert clipboard.find_pdfs_on_disk("smith 2 REVIEW.pdf", roots=[root]) == [
        str(root / "Smith 2 review.pdf")
    ]


def _name(value):
    """A test name without a backslash (tests/test_mutmut_copy.py says why)."""
    return ascii(value).replace("\\", "/")


@needs_find
@pytest.mark.parametrize("sep", ["\u2028", "\u2029", "\x85", "\x1c"], ids=_name)
def test_a_pdf_named_with_a_unicode_line_break_is_found_on_disk(tmp_path, monkeypatch, sep):
    """`find` ends each path with "\\n" and nothing else, but its output was
    split with `str.splitlines()`, which also breaks at U+2028, U+2029, U+0085
    and the C0 separators. A file name holding one (a title pasted into a
    "Save as" box keeps them) was cut in two, neither half was the name asked
    for, and the PDF was reported as not on disk."""
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: None)
    root = tmp_path / "Downloads"
    root.mkdir()
    name = f"Line one{sep}line two.pdf"
    (root / name).write_bytes(b"%PDF-1.4")
    (root / "plain.pdf").write_bytes(b"%PDF-1.4")

    assert clipboard.find_pdfs_on_disk(name, roots=[root]) == [str(root / name)]
    # Positive control.
    assert clipboard.find_pdfs_on_disk("plain.pdf", roots=[root]) == [str(root / "plain.pdf")]


# ------------------------------------------------- clean_browser_title


def _best_of(fn, arg, reps=3):
    best = math.inf
    for _ in range(reps):
        t0 = time.perf_counter()
        fn(arg)
        best = min(best, time.perf_counter() - t0)
    return best


@pytest.mark.parametrize("blank", [" ", "\t", "\u00a0", "\u3000"], ids=_name)
def test_a_long_blank_title_costs_one_pass_not_n_squared(blank):
    """Each strip pattern opened with an unanchored `\\s+` or `\\s*`, so on a
    run of blanks with no browser name after it every offset re-scanned the
    rest of the run: 20,000 no-break spaces took ~4 s on every browser snip,
    the cost issue #11 removed from `pdf_name_from_title`. A browser collapses
    ASCII blanks in a page title, but not U+00A0 or U+3000.

    Not a wall-clock budget: the cost is measured against one linear regex pass
    over the same title on the same host (the issue #11 test's method). Four
    patterns, each backing off once over the run, read ~40-75 passes; the
    quadratic code read 46,000-156,000 at this length. 1,000 sits far from
    both."""
    title = "Paper" + blank * 20_000 + "x"
    one_pass = _best_of(lambda t: re.findall(r"\s+", t), title)
    cost = _best_of(clipboard.clean_browser_title, title)
    assert clipboard.clean_browser_title(title) == title
    assert cost < 1_000 * one_pass, (
        f"clean_browser_title took {cost:.4f}s, {cost / one_pass:.0f}x one linear pass"
    )

    # Positive control: the same long run before a real browser suffix is
    # still stripped, with the run.
    assert clipboard.clean_browser_title("Paper" + blank * 20_000 + "- Google Chrome") == "Paper"
    assert clipboard.clean_browser_title("(3) Paper | PubMed - Mozilla Firefox") == "Paper"


# ------------------------------------------------- _filed_copy_of

MD5 = "3142010B5699303E1DF75FDF4E27CCCB"


def _sidecar(library: Path, name: str, detail) -> Path:
    library.mkdir(parents=True, exist_ok=True)
    img = library / name
    Image.new("RGB", (40, 30), (9, 9, 9)).save(img)
    (library / f"{name}.figcite.json").write_text(
        json.dumps({"source_detail": detail}), encoding="utf-8"
    )
    return img


def _capture(staged_as: str) -> dict:
    return {"png": rf"C:\Users\Jane\.figcite\staging\{staged_as}", "width": 40, "height": 30}


@pytest.mark.parametrize("bad", [None, 1, "clip.png", ["clip.png"]], ids=repr)
def test_one_sidecar_with_no_capture_object_does_not_hide_the_filed_copy(
    tmp_path, monkeypatch, bad
):
    """A sidecar's `clipboard_capture` was read with `.get` after catching only
    the errors of a missing key or a non-dict above it, so `null` (what
    `service.confirm` stores for a pending file with `"capture": null`) or a
    number raised AttributeError -- out of `_filed_copy_of`, out of the
    RECOPIED branch of `watch`, which has no handler, and so out of the whole
    watcher. One odd sidecar in the library stopped every later capture.
    `provenance` and `service` already read the same field as optional."""
    library = tmp_path / "library"
    monkeypatch.setattr(store, "LIBRARY", library)
    # Sorts first, so the scan reaches it before the good one.
    _sidecar(library, "a-odd.png", {"clipboard_capture": bad})
    good = _sidecar(library, "b-good.png", {"clipboard_capture": _capture(f"clip-1-{MD5[:8]}.png")})

    assert clipboard._filed_copy_of(MD5, "40", "30") == good
    # Positive control: a size that disagrees is still no match.
    assert clipboard._filed_copy_of(MD5, "41", "30") is None


def test_an_image_deleted_while_the_library_is_scanned_is_passed_over(tmp_path, monkeypatch):
    """The image was checked with `exists()` and only later `stat()`ed for its
    mtime, so a figure deleted in between (the web UI and the CLI file into the
    same library as the watcher) raised FileNotFoundError out of the watcher.
    Modelled by an `exists()` that answers for the moment before the delete."""
    library = tmp_path / "library"
    monkeypatch.setattr(store, "LIBRARY", library)
    gone = _sidecar(library, "a-gone.png", {"clipboard_capture": _capture(f"clip-1-{MD5[:8]}.png")})
    kept = _sidecar(library, "b-kept.png", {"clipboard_capture": _capture(f"clip-2-{MD5[:8]}.png")})
    gone.unlink()
    real_exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda p: p == gone or real_exists(p))

    assert clipboard._filed_copy_of(MD5, "40", "30") == kept


def test_a_watcher_keeps_running_past_a_recopy_that_meets_an_odd_sidecar(tmp_path, monkeypatch):
    """The same failure seen where it cost something: the RECOPIED line ended
    `watch`, so the capture announced after it was never filed."""
    library = tmp_path / "library"
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setattr(store, "LIBRARY", library)
    _sidecar(library, "a-odd.png", {"clipboard_capture": None})
    filed = _sidecar(
        library, "b-good.png", {"clipboard_capture": _capture(f"clip-1-{MD5[:8]}.png")}
    )
    png = staging / "clip-2-ABCDEF01.png"
    Image.new("RGB", (4, 3), (1, 2, 3)).save(png)

    exe = tmp_path / "powershell.exe"
    exe.write_bytes(b"")
    written: list[str] = []
    finalized: list[str] = []

    class _In:
        def write(self, text):
            written.append(text)

        def flush(self):
            pass

        def close(self):
            pass

    class _Proc:
        def __init__(self, *args, **kwargs):
            self.stdin = _In()
            self.stdout = iter([f"RECOPIED {MD5} 40 30\n", f"CAPTURED W:\\{png.name}\n"])

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(clipboard, "PS_EXE", str(exe))
    monkeypatch.setattr(clipboard, "staging_dirs", lambda: ("W:", staging))
    monkeypatch.setattr(clipboard, "win_to_wsl", lambda p: str(staging / p.split("\\")[-1]))
    monkeypatch.setattr(clipboard, "wsl_to_win", lambda p: f"W:\\{Path(p).name}")
    monkeypatch.setattr(clipboard.subprocess, "Popen", _Proc)
    monkeypatch.setattr(clipboard, "enrich", lambda p: {"inference": {}})
    monkeypatch.setattr(clipboard, "auto_finalize", lambda p, pending: finalized.append(p))

    assert clipboard.watch() == 0
    # The re-copy was handed back, and the capture after it was still filed.
    assert [w.split()[0:2] for w in written] == [["HANDBACK", MD5]]
    assert written[0].rstrip("\n").endswith(f"W:\\{filed.name}")
    assert finalized == [str(png)]


# ------------------------------------------------- list_pending


@pytest.fixture
def staging(tmp_path, monkeypatch):
    folder = tmp_path / "staging"
    folder.mkdir()
    monkeypatch.setattr(clipboard, "staging_dirs", lambda: (r"C:\s", folder))
    return folder


def _good_pending(folder: Path, base: str) -> dict:
    doc = {
        "png": str(folder / f"{base}.png"),
        "capture": {"process": "firefox", "title": "A conserved ARF-DNA interface"},
        "inference": {"kind": "clipboard-from-web", "doi": None},
    }
    (folder / f"{base}.png").write_bytes(b"\x89PNG stand-in")
    (folder / f"{base}.pending.json").write_text(json.dumps(doc), encoding="utf-8")
    return doc


@pytest.mark.parametrize(
    "doc",
    [
        [],
        None,
        "clip-1-odd.png",
        {},
        {"png": None},
        {"png": 7},
        {"png": "{staging}/clip-1-odd.png", "inference": "clipboard-from-web"},
        {"png": "{staging}/clip-1-odd.png", "capture": ["firefox"]},
    ],
    ids=repr,
)
def test_one_pending_file_that_is_not_a_record_does_not_break_the_listing(staging, doc):
    """A pending file was skipped only when it was not JSON. JSON of another
    shape -- a list, `null`, a record without its `png` -- raised KeyError or
    TypeError out of `list_pending`, so `figcite pending` and every card in
    `figcite ui` failed for every capture, not the one. It is now read as the
    unreadable file it is, and its capture, if staged, is listed as
    unenriched beside the rest."""
    doc = json.loads(json.dumps(doc).replace("{staging}", str(staging)))
    (staging / "clip-1-odd.png").write_bytes(b"\x89PNG stand-in")
    (staging / "clip-1-odd.pending.json").write_text(json.dumps(doc), encoding="utf-8")
    good = _good_pending(staging, "clip-2-good")

    assert clipboard.list_pending() == [
        good,
        {
            "png": str(staging / "clip-1-odd.png"),
            "capture": {},
            "inference": {"kind": "unenriched"},
        },
    ]
    # The aggregate the CLI and the web UI render from lists both captures.
    refs = sorted(i.ref for i in service.pending_items() if i.kind == "staged")
    assert refs == ["staged:clip-1-odd.png", "staged:clip-2-good.png"]


def test_a_pending_record_with_null_capture_and_inference_is_kept(staging):
    """Positive control for the shape check: `service` reads `capture` and
    `inference` as optional (`or {}`), so a record holding `null` for them is
    still a record, and is listed as written."""
    doc = {"png": str(staging / "clip-1-a.png"), "capture": None, "inference": None}
    (staging / "clip-1-a.png").write_bytes(b"\x89PNG stand-in")
    (staging / "clip-1-a.pending.json").write_text(json.dumps(doc), encoding="utf-8")
    good = _good_pending(staging, "clip-2-b")

    assert clipboard.list_pending() == [doc, good]
