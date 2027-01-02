r"""`clipboard.enrich`, asserted whole: what it reads, hands on, writes, prints and returns.

Issue #19: the nightly mutation run left 44 of the 87 mutants of `enrich`
alive. Its tests each checked a fragment -- "unconfirmed candidates" is in
stdout, the window title reached the inference -- so the `.pending.json` it
writes, the line it prints, whether that line is flushed, and the encodings it
reads and writes with could each change unseen. One survivor was a real bug: a
capture with a dot in its name read another capture's context
(`test_clipboard_guards.py` pins the fix).

`watch` calls `enrich` once per capture, after the watcher announces it and
before `auto_finalize` files it. Every test here compares the whole of what
`enrich` produces:

- what `infer_source` is handed: the capture's context, decoded from
  `<base>.capture.json`. `watch_clipboard.ps1` writes that file beside
  `<base>.png` as one line of compressed JSON, UTF-8 without a byte-order mark;
- the `<base>.pending.json` it writes, byte for byte, and that nothing else in
  the staging folder changes. `figcite pending` reads that file back as UTF-8
  (`list_pending`);
- the one line it prints, and that it is flushed on its own. `figcite
  autostart` runs `figcite watch --hours N >> watch.log 2>&1`, so stdout is a
  file, which Python buffers in blocks: an unflushed line reaches the log that
  `figcite autostart status` shows only when the buffer fills;
- what it returns, which `watch` hands to `auto_finalize`.

`infer_source` runs for real, so every inference here is one it gives on that
route. What it would reach outside this process is stood in, and each stand-in
records what it was asked: the browser's history (`browser_resolve`), the
open-tab store (`session_tabs.tab_candidates`) and the Zotero library. The
CrossRef search and the PDF search are stood in too; no route here may reach
them.
"""

from __future__ import annotations

import copy
import io
import json
import sys

import pytest
from PIL import Image

from figcite import clipboard as C
from figcite import session_tabs, zotero

STAGED = "clip-20261209-101112-AB12CD34"
WIN_PNG = rf"C:\Users\Jane Doe\.figcite\staging\{STAGED}.png"

# Three captures, each as `watch_clipboard.ps1` records it: the [ordered]
# hashtable at ps1:498-506, so these keys in this order.
FIREFOX = {
    "png": WIN_PNG,
    "title": "Auxin response factors bind DNA as dimers — Mozilla Firefox",
    "process": "firefox",
    "process_path": r"C:\Program Files\Mozilla Firefox\firefox.exe",
    "captured_local": "2026-12-09T10:11:12.3456789-05:00",
    "width": 640,
    "height": 480,
}
SNIP = {
    "png": WIN_PNG,
    "title": "Snipping Tool",
    "process": "SnippingTool",
    "process_path": (
        r"C:\Program Files\WindowsApps\Microsoft.ScreenSketch_11.2409.25.0_x64__8wekyb3d8bbwe"
        r"\SnippingTool\SnippingTool.exe"
    ),
    "captured_local": "2026-12-09T10:15:30.1234567-05:00",
    "width": 812,
    "height": 377,
}
SLIDES = {
    "png": WIN_PNG,
    "title": "Lecture 7 – auxin signalling.pptx - PowerPoint",
    "process": "POWERPNT",
    "process_path": r"C:\Program Files\Microsoft Office\root\Office16\POWERPNT.EXE",
    "captured_local": "2026-12-09T10:20:05.5000000-05:00",
    "width": 960,
    "height": 540,
}

# What the stood-in collaborators answer, in the shapes the real ones return.
HISTORY_HIT = {  # browser.resolve_from_capture, an exact title match
    "url": "https://www.nature.com/articles/s41477-026-02101-3",
    "doi": "10.1038/s41477-026-02101-3",
    "grounded": True,
    "evidence": (
        "exact-title in Firefox history -> "
        "https://www.nature.com/articles/s41477-026-02101-3 -> DOI from the URL"
    ),
    "history_match": {"match": "exact-title", "ambiguous": False},
}
OPEN_TABS = [  # session_tabs.tab_candidates
    {
        "source": "open-tab",
        "score": "",
        "doi": "10.1038/s41477-026-02101-3",
        "title": "Auxin response factors bind DNA as dimers | Nature Plants",
        "container": "www.nature.com",
        "year": "",
        "type": "",
        "url": "https://www.nature.com/articles/s41477-026-02101-3",
    },
    {
        "source": "open-tab",
        "score": "",
        "doi": "10.1111/nph.71477",
        "title": "ARF–DNA binding specificity – New Phytologist",
        "container": "nph.onlinelibrary.wiley.com",
        "year": "",
        "type": "",
        "url": "https://nph.onlinelibrary.wiley.com/doi/10.1111/nph.71477",
    },
]
LIBRARY_MISS = {  # zotero.resolve_page_title, nothing by that title
    "doi": None,
    "grounded": False,
    "available": True,
    "evidence": "no item in your Zotero library has that title",
    "candidates": [],
}

# The `.pending.json` `enrich` writes for each capture, byte for byte once
# encoded as UTF-8. `@PNG@` stands for the staged PNG's path, as JSON.
FIREFOX_PENDING = r"""{
  "png": @PNG@,
  "capture": {
    "png": "C:\\Users\\Jane Doe\\.figcite\\staging\\clip-20261209-101112-AB12CD34.png",
    "title": "Auxin response factors bind DNA as dimers — Mozilla Firefox",
    "process": "firefox",
    "process_path": "C:\\Program Files\\Mozilla Firefox\\firefox.exe",
    "captured_local": "2026-12-09T10:11:12.3456789-05:00",
    "width": 640,
    "height": 480
  },
  "inference": {
    "kind": "clipboard-from-web",
    "doi": "10.1038/s41477-026-02101-3",
    "doi_evidence": "exact-title in Firefox history -> https://www.nature.com/articles/s41477-026-02101-3 -> DOI from the URL",
    "candidates": [],
    "pdf": null,
    "url": "https://www.nature.com/articles/s41477-026-02101-3",
    "grounded": true,
    "error": null
  }
}"""
SNIP_PENDING = r"""{
  "png": @PNG@,
  "capture": {
    "png": "C:\\Users\\Jane Doe\\.figcite\\staging\\clip-20261209-101112-AB12CD34.png",
    "title": "Snipping Tool",
    "process": "SnippingTool",
    "process_path": "C:\\Program Files\\WindowsApps\\Microsoft.ScreenSketch_11.2409.25.0_x64__8wekyb3d8bbwe\\SnippingTool\\SnippingTool.exe",
    "captured_local": "2026-12-09T10:15:30.1234567-05:00",
    "width": 812,
    "height": 377
  },
  "inference": {
    "kind": "clipboard-from-capture-tool",
    "doi": null,
    "doi_evidence": "'snippingtool' held focus at the snip, so the window title names the capture tool and not the source. These are the 2 open browser tab(s) with a resolvable DOI -- which one was on screen is a guess, so pick one.",
    "candidates": [
      {
        "source": "open-tab",
        "score": "",
        "doi": "10.1038/s41477-026-02101-3",
        "title": "Auxin response factors bind DNA as dimers | Nature Plants",
        "container": "www.nature.com",
        "year": "",
        "type": "",
        "url": "https://www.nature.com/articles/s41477-026-02101-3"
      },
      {
        "source": "open-tab",
        "score": "",
        "doi": "10.1111/nph.71477",
        "title": "ARF–DNA binding specificity – New Phytologist",
        "container": "nph.onlinelibrary.wiley.com",
        "year": "",
        "type": "",
        "url": "https://nph.onlinelibrary.wiley.com/doi/10.1111/nph.71477"
      }
    ],
    "pdf": null,
    "url": null,
    "grounded": false,
    "error": null
  }
}"""
SLIDES_PENDING = r"""{
  "png": @PNG@,
  "capture": {
    "png": "C:\\Users\\Jane Doe\\.figcite\\staging\\clip-20261209-101112-AB12CD34.png",
    "title": "Lecture 7 – auxin signalling.pptx - PowerPoint",
    "process": "POWERPNT",
    "process_path": "C:\\Program Files\\Microsoft Office\\root\\Office16\\POWERPNT.EXE",
    "captured_local": "2026-12-09T10:20:05.5000000-05:00",
    "width": 960,
    "height": 540
  },
  "inference": {
    "kind": "unknown",
    "doi": null,
    "doi_evidence": "no rule for process 'powerpnt' with title 'Lecture 7 – auxin signalling.pptx - PowerPoint'; no item in your Zotero library has that title",
    "candidates": [],
    "pdf": null,
    "url": null,
    "grounded": false,
    "error": null
  }
}"""


class Unexpected(BaseException):
    """Raised by a stand-in that the route under test must not reach.

    A BaseException, like conftest's `_InteropBlocked`, so the `except
    Exception` handlers in `infer_source` cannot turn it into an `error`
    string and carry on.
    """


class StandIn:
    """Replaces one collaborator: records each call, then answers.

    Until a test sets an answer it raises `Unexpected`. Arguments are copied
    at the call, so what a test compares is what the collaborator was handed.
    """

    def __init__(self, name: str):
        self.answer: object = Unexpected(f"{name} was reached on a route that must not reach it")
        self.calls: list = []

    def __call__(self, *args, **kwargs):
        self.calls.append((copy.deepcopy(args), copy.deepcopy(kwargs)))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return copy.deepcopy(self.answer)


class Log(io.StringIO):
    """Stands in for stdout as `watch.log` receives it: in flushes."""

    def __init__(self):
        super().__init__()
        self.flushes: list[str] = []
        self._flushed_to = 0

    def flush(self):
        text = self.getvalue()
        self.flushes.append(text[self._flushed_to :])
        self._flushed_to = len(text)

    def lines(self) -> list[str]:
        """One entry per flush, its newline dropped. A line printed without a
        flush is reported as such instead of being dropped."""
        out = [chunk.removesuffix("\n") for chunk in self.flushes]
        tail = self.getvalue()[self._flushed_to :]
        if tail:
            out.append(f"NEVER FLUSHED: {tail!r}")
        return out


class Rig:
    """A staging folder, and every collaborator of `infer_source` that would
    leave this process, none of them answering until a test says what it
    answers."""

    def __init__(self, tmp_path, monkeypatch):
        self.staging = tmp_path / "Jane Doe" / ".figcite" / "staging"
        self.staging.mkdir(parents=True)
        self.log = Log()
        self.browser = StandIn("browser_resolve")
        self.tabs = StandIn("session_tabs.tab_candidates")
        self.library = StandIn("zotero.resolve")
        self.library_page = StandIn("zotero.resolve_page_title")
        self.crossref = StandIn("search_bibliographic")
        self.pdf_search = StandIn("find_pdfs_on_disk")
        monkeypatch.setattr(C, "browser_resolve", self.browser)
        monkeypatch.setattr(session_tabs, "tab_candidates", self.tabs)
        monkeypatch.setattr(zotero, "resolve", self.library)
        monkeypatch.setattr(zotero, "resolve_page_title", self.library_page)
        monkeypatch.setattr(C, "search_bibliographic", self.crossref)
        monkeypatch.setattr(C, "find_pdfs_on_disk", self.pdf_search)

    def enrich(self, png) -> dict:
        """`enrich(png)`, its stdout going to `self.log`.

        Installed around the call, not by the fixture: pytest puts its own
        capture back on `sys.stdout` when the test body starts.
        """
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(sys, "stdout", self.log)
            return C.enrich(png)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    return Rig(tmp_path, monkeypatch)


def stage(staging, capture):
    """Stage a capture as the watcher does: the PNG, then its context as one
    line of compressed JSON (`ConvertTo-Json -Compress`) in UTF-8 without a
    byte-order mark (`UTF8Encoding($false)`, ps1:516-519). Returns the PNG's
    path as `watch` hands it to `enrich`."""
    png = staging / f"{STAGED}.png"
    Image.new("RGB", (8, 8), "white").save(png)
    text = json.dumps(capture, ensure_ascii=False, separators=(",", ":"))
    (staging / f"{STAGED}.capture.json").write_bytes(text.encode("utf-8"))
    return png


def folder(path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in path.iterdir()}


def written(template: str, png) -> bytes:
    return template.replace("@PNG@", json.dumps(str(png))).encode("utf-8")


# ------------------------------------------------------------------ the routes


def test_a_doi_found_in_the_browser_history_is_written_printed_and_returned_whole(rig):
    """A Firefox capture whose page is in the history with a DOI in its URL.

    The line names the DOI and the evidence for it, the file and the return
    value hold the capture and the inference whole, and the history lookup was
    handed the capture's context as the watcher wrote it.

    Before this test, no test read the file's bytes (its indentation, "—"
    written as itself rather than escaped), the line's wording or its flush,
    or took this route through `enrich` at all.
    """
    png = stage(rig.staging, FIREFOX)
    before = folder(rig.staging)
    rig.browser.answer = HISTORY_HIT

    got = rig.enrich(png)

    assert got == {
        "png": str(png),
        "capture": FIREFOX,
        "inference": {
            "kind": "clipboard-from-web",
            "doi": "10.1038/s41477-026-02101-3",
            "doi_evidence": (
                "exact-title in Firefox history -> "
                "https://www.nature.com/articles/s41477-026-02101-3 -> DOI from the URL"
            ),
            "candidates": [],
            "pdf": None,
            "url": "https://www.nature.com/articles/s41477-026-02101-3",
            "grounded": True,
            "error": None,
        },
    }
    assert rig.log.lines() == [
        "    source: 10.1038/s41477-026-02101-3  (from exact-title in Firefox history -> "
        "https://www.nature.com/articles/s41477-026-02101-3 -> DOI from the URL)"
    ]
    assert folder(rig.staging) == {
        **before,
        f"{STAGED}.pending.json": written(FIREFOX_PENDING, png),
    }
    assert json.loads(written(FIREFOX_PENDING, png)) == got
    assert rig.browser.calls == [((FIREFOX,), {})]


def test_candidates_from_the_open_tabs_are_counted_and_the_user_sent_to_pick(rig):
    """A snip through the Snipping Tool, with two open tabs that carry a DOI.

    No DOI is claimed, so the line says how many candidates there are and
    where to pick one; the candidates themselves go into the file whole, for
    `figcite pending` to list.
    """
    png = stage(rig.staging, SNIP)
    before = folder(rig.staging)
    rig.tabs.answer = OPEN_TABS

    got = rig.enrich(png)

    assert got == {
        "png": str(png),
        "capture": SNIP,
        "inference": {
            "kind": "clipboard-from-capture-tool",
            "doi": None,
            "doi_evidence": (
                "'snippingtool' held focus at the snip, so the window title names the "
                "capture tool and not the source. These are the 2 open browser tab(s) "
                "with a resolvable DOI -- which one was on screen is a guess, so pick one."
            ),
            "candidates": OPEN_TABS,
            "pdf": None,
            "url": None,
            "grounded": False,
            "error": None,
        },
    }
    assert rig.log.lines() == ["    2 unconfirmed candidates -- run `figcite pending`"]
    assert folder(rig.staging) == {
        **before,
        f"{STAGED}.pending.json": written(SNIP_PENDING, png),
    }
    assert json.loads(written(SNIP_PENDING, png)) == got
    assert rig.tabs.calls == [((), {})]


def test_a_capture_nothing_was_found_for_prints_why(rig):
    """A capture from an app figcite has no rule for, whose window title is
    not in the library.

    The line is the evidence: the user's only account in `watch.log` of why
    the capture will be filed without a citation.
    """
    png = stage(rig.staging, SLIDES)
    before = folder(rig.staging)
    rig.library_page.answer = LIBRARY_MISS

    got = rig.enrich(png)

    evidence = (
        "no rule for process 'powerpnt' with title "
        "'Lecture 7 – auxin signalling.pptx - PowerPoint'; "
        "no item in your Zotero library has that title"
    )
    assert got == {
        "png": str(png),
        "capture": SLIDES,
        "inference": {
            "kind": "unknown",
            "doi": None,
            "doi_evidence": evidence,
            "candidates": [],
            "pdf": None,
            "url": None,
            "grounded": False,
            "error": None,
        },
    }
    assert rig.log.lines() == [f"    no source inferred: {evidence}"]
    assert folder(rig.staging) == {
        **before,
        f"{STAGED}.pending.json": written(SLIDES_PENDING, png),
    }
    assert json.loads(written(SLIDES_PENDING, png)) == got
    assert rig.library_page.calls == [(("Lecture 7 – auxin signalling.pptx - PowerPoint",), {})]


# ----------------------------------------------------------------- the encoding


def test_both_files_are_utf_8_whatever_the_locale(rig, monkeypatch):
    r"""`encoding="utf-8-sig"` on the read and `encoding="utf-8"` on the write
    survived being replaced by None and, on the write, being dropped (issue
    #19), because this host decodes and encodes text as UTF-8 by default.

    WSL need not. Under a locale whose encoding is Latin-1 (en_US.ISO-8859-1,
    say), Python 3.11-3.14 reads and writes text as Latin-1 unless told
    otherwise. The watcher writes UTF-8 whatever the locale, so the window
    title "... dimers — Mozilla Firefox" would be read as "... dimers â\x80\x94
    Mozilla Firefox" and looked up in the history under that name; and the
    pending file could not be written at all ("—" has no Latin-1 byte), so
    `watch` would print "(inference failed: ...)" and file nothing.

    pathlib asks `io.text_encoding` which encoding an unnamed one means, so
    the locale is modelled there.
    """
    monkeypatch.setattr(io, "text_encoding", lambda encoding, stacklevel=2: encoding or "latin-1")
    # Premise, checked rather than assumed: the model reaches pathlib's reads
    # and writes, and this capture is text the two encodings treat differently.
    probe = rig.staging.parent / "probe.txt"
    probe.write_text("Müller")
    assert probe.read_bytes() == b"M\xfcller", "the locale model no longer reaches Path.write_text"
    probe.write_bytes("—".encode("utf-8"))
    assert probe.read_text() == "â\x80\x94", "the locale model no longer reaches Path.read_text"
    probe.unlink()
    assert "—" in FIREFOX["title"]

    png = stage(rig.staging, FIREFOX)
    before = folder(rig.staging)
    rig.browser.answer = HISTORY_HIT

    got = rig.enrich(png)

    # Exactly what a UTF-8 host gets: the title as the watcher wrote it, and
    # the same file and return value as in the first test.
    assert rig.browser.calls == [((FIREFOX,), {})]
    assert folder(rig.staging) == {
        **before,
        f"{STAGED}.pending.json": written(FIREFOX_PENDING, png),
    }
    assert json.loads(written(FIREFOX_PENDING, png)) == got
