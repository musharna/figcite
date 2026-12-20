"""`clipboard.auto_finalize`, compared whole, on every route it can take.

Issue #19: the nightly mutation run left 86 of this function's 137 mutants
alive (85 in a local run of mutmut 3.8.1 on master). `auto_finalize` files a
staged capture, and what it produces is all observable: the record in the
manifest and the sidecar, the library file, the lines it writes to the
watcher's log, and a staging folder with the capture gone. The tests that
reached it checked properties of that -- `confirmed is False`, a substring of
the context line, `rec.doi` -- and four things they never looked at:

- `source_detail` was never compared, though `figcite pending` reads it back
  (`service.pending_items`: the evidence, the candidates and the image size
  on the card) and so does the watcher's re-copy handback
  (`clipboard._filed_copy_of`: the capture's name and size). A key could be
  respelt or a value dropped, and nothing failed.
- The stand-in for `record_from_doi` defaulted `confirmed` to True, which the
  real one does not, so dropping that argument -- or `source_kind`, or
  `source_detail` -- passed.
- No test made the CrossRef lookup fail, so the branch that files a grounded
  capture as a trail instead never ran.
- Nothing read what was printed. Under `figcite autostart` the watcher's
  stdout is `>> watch.log`, a regular file, which Python block-buffers: a
  line without `flush=True` sits in memory, invisible to `figcite autostart
  status` (it shows the log's tail), until later output fills the buffer
  (8 KB on Python 3.13) or the process exits.

So each test here compares the whole record (manifest line and sidecar), the
log as it stands on disk after each flush, the library and staging folders,
and what CrossRef was asked. Replaced: `crossref.fetch_work` (the network:
`record_from_doi` runs for real around it), the clock, and stdout (a real
block-buffered file, as `>> watch.log` is). The store, the embedding, the
context record and the clean-up all run for real.
"""

from __future__ import annotations

import contextlib
import copy
import json
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest
from PIL import Image

from figcite import clipboard, crossref, provenance, store
from figcite.provenance import Record

# `now_stamps`, as `record_from_doi` and `_context_record` both call it.
UTC = "2026-12-09T14:30:05+00:00"
LOCAL = "2026-12-09T09:30:05-05:00"

# Every field at its default: a record states only what it changes on top.
BLANK = json.loads(Record().to_json())

STAGING_WIN = r"C:\Users\me\AppData\Local\figcite\staging"

# --- a capture whose DOI the browser grounded, and CrossRef's record of it

DOI = "10.5555/figcite.19"
CITED_CAPTURE = {
    "png": rf"{STAGING_WIN}\clip-20261209-092958-0A1B2C3D.png",
    "title": "Auxin response factors bind DNA as dimers - Mozilla Firefox",
    "process": "firefox",
    "process_path": r"C:\Program Files\Mozilla Firefox\firefox.exe",
    "captured_local": "2026-12-09T09:29:58.1234567-05:00",
    "width": 120,
    "height": 80,
}
CITED_INFERENCE = {
    "kind": "clipboard-from-web",
    "doi": DOI,
    "doi_evidence": (
        f"exact-title in Firefox history -> https://example.org/doi/{DOI} "
        "-> DOI from the URL itself (verified in CrossRef)"
    ),
    "candidates": [],
    "pdf": None,
    "url": f"https://example.org/doi/{DOI}",
    "grounded": True,
    "error": None,
}
# What `fetch_work` returns: the "message" of CrossRef's /works/<doi>.
WORK = {
    "DOI": DOI,
    "type": "journal-article",
    "title": ["Auxin response factors bind DNA as dimers"],
    "container-title": ["Journal of Improbable Botany"],
    "author": [
        {"given": "Ada", "family": "Okafor", "sequence": "first"},
        {"given": "Bo", "family": "Lindqvist", "sequence": "additional"},
        {"given": "Chen", "family": "Mbeki", "sequence": "additional"},
    ],
    "issued": {"date-parts": [[2025, 3, 14]]},
    "license": [{"URL": "http://creativecommons.org/licenses/by/4.0/"}],
}

# --- a capture grounded by a DOI that CrossRef does not register. Read from a
# PDF's text, it is grounded without being checked against CrossRef (only the
# browser route verifies), and arXiv's 10.48550 DOIs are DataCite's.

PREPRINT_DOI = "10.48550/arXiv.2412.01234"
PREPRINT_CAPTURE = {
    "png": rf"{STAGING_WIN}\clip-20261209-093112-5E6F7A8B.png",
    "title": "badgers-preprint.pdf - SumatraPDF",
    "process": "SumatraPDF",
    "process_path": r"C:\Users\me\AppData\Local\SumatraPDF\SumatraPDF.exe",
    "captured_local": "2026-12-09T09:31:12.4821193-05:00",
    "width": 120,
    "height": 80,
}
PREPRINT_INFERENCE = {
    "kind": "clipboard-from-pdf",
    "doi": PREPRINT_DOI,
    "doi_evidence": "text of page 1",
    "candidates": [],
    "pdf": "/mnt/c/Users/me/Downloads/badgers-preprint.pdf",
    "url": None,
    "grounded": True,
    "error": None,
}

# --- a capture nothing grounded: the browser found the page but no DOI, and
# the fallback left two CrossRef candidates for a human to pick from.

GUESSED_CAPTURE = {
    "png": rf"{STAGING_WIN}\clip-20261209-093340-9C8D7E6F.png",
    "title": "Quantum badger husbandry in zero gravity - Mozilla Firefox",
    "process": "firefox",
    "process_path": r"C:\Program Files\Mozilla Firefox\firefox.exe",
    "captured_local": "2026-12-09T09:33:40.0518346-05:00",
    "width": 120,
    "height": 80,
}
CANDIDATES = [
    {
        "doi": "10.5555/badger.2021",
        "score": 41.2,
        "title": "Quantum badger husbandry",
        "year": 2021,
        "container": "Journal of Improbable Husbandry",
        "type": "journal-article",
        "source": "crossref",
    },
    {
        "doi": "10.5555/badger.2019",
        "score": 22.7,
        "title": "Badgers in orbit: a review",
        "year": 2019,
        "container": "Annals of Improbable Reviews",
        "type": "journal-article",
        "source": "crossref",
    },
]
GUESSED_INFERENCE = {
    "kind": "clipboard-from-web",
    "doi": None,
    "doi_evidence": (
        "matched exact-title -> https://example.org/badgers but no DOI in the URL, "
        "no publisher pattern matched, no PubMed/PMC id, no citation_doi meta tag; "
        "fell back to no item in your Zotero library has that title; "
        "title-derived candidates only -- CrossRef title search is unreliable "
        "(it ranks reviews and commentaries above the paper itself), so pick one explicitly"
    ),
    "candidates": CANDIDATES,
    "pdf": None,
    "url": "https://example.org/badgers",
    "grounded": False,
    "error": None,
}

# Another capture waiting in staging. Filing one capture must remove that
# capture's three files and nothing else.
BYSTANDER = [
    "clip-20261209-094500-FFFFFFFF" + s for s in (".capture.json", ".pending.json", ".png")
]

RESOLVE_LATER = "      (resolve later with `figcite pending`)"


class Unexpected(BaseException):
    """Raised by a stand-in that the route under test must not reach.

    A BaseException, so `auto_finalize`'s `except Exception` cannot turn it
    into a "citation lookup failed" filing and carry on.
    """


class StandIn:
    """Replaces one collaborator: records each call, then answers.

    The answer is returned, or raised if it is an exception; until a test sets
    one it is `Unexpected`.
    """

    def __init__(self, name):
        self.answer = Unexpected(f"{name} was reached on a route that must not reach it")
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append((copy.deepcopy(args), copy.deepcopy(kwargs)))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return copy.deepcopy(self.answer)


class WatchLog:
    """The watcher's stdout as `figcite autostart` hands it over: `>> watch.log`.

    A regular file, which Python block-buffers just as it does a redirected
    stdout, so a line reaches the disk only when it is flushed. Each flush
    records what the file then holds, read back through a separate handle.
    """

    def __init__(self, path: Path):
        self.path = path
        self._file = open(path, "w", encoding="utf-8")
        self.on_disk: list[str] = []

    def write(self, s):
        return self._file.write(s)

    def flush(self):
        self._file.flush()
        self.on_disk.append(self.path.read_text(encoding="utf-8"))

    def close(self):
        self._file.close()


def line_by_line(*lines):
    """What the log holds after each flush when every line is flushed as printed."""
    return ["".join(f"{line}\n" for line in lines[: n + 1]) for n in range(len(lines))]


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A staging folder holding one bystander capture, a fixed clock, and a
    CrossRef that answers nothing until a test says what it answers."""
    staging = tmp_path / "staging"
    staging.mkdir()
    for i, name in enumerate(BYSTANDER):
        (staging / name).write_bytes(b"bystander %d" % i)
    fetch = StandIn("crossref.fetch_work")
    monkeypatch.setattr(crossref, "fetch_work", fetch)
    monkeypatch.setattr(crossref, "now_stamps", lambda: (UTC, LOCAL))
    monkeypatch.setattr(provenance, "now_stamps", lambda: (UTC, LOCAL))
    return SimpleNamespace(staging=staging, fetch=fetch, tmp=tmp_path)


def stage(env, capture, inference, color):
    """Stage a capture as the watcher and `enrich` leave it, and return the
    pending dict `watch` hands `auto_finalize` (`enrich`'s return value)."""
    name = PureWindowsPath(capture["png"]).name
    png = env.staging / name
    Image.new("RGB", (capture["width"], capture["height"]), color).save(png)
    pending = {"png": str(png), "capture": capture, "inference": inference}
    (env.staging / (name[: -len(".png")] + ".capture.json")).write_text(
        json.dumps(capture, separators=(",", ":")), encoding="utf-8"
    )
    (env.staging / (name[: -len(".png")] + ".pending.json")).write_text(
        json.dumps(pending, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return png, copy.deepcopy(pending)


def file_capture(env, png, pending):
    """Run `auto_finalize` with stdout going to a fresh watch.log.

    Returns where it filed the capture and what the log held at each flush.
    """
    log = WatchLog(env.tmp / f"watch-{png.stem}.log")
    try:
        with contextlib.redirect_stdout(log):
            dest = clipboard.auto_finalize(png, pending)
    finally:
        log.close()
    return dest, log.on_disk


def manifest():
    return [json.loads(line) for line in store.MANIFEST.read_text(encoding="utf-8").splitlines()]


def sidecar(dest):
    return json.loads(Path(provenance.sidecar_path(dest)).read_text(encoding="utf-8"))


def hashes(dest):
    """The hashes a record of `dest` carries: those of the filed bytes."""
    blob = dest.read_bytes()
    return {"sha256": provenance.sha256_bytes(blob), "dhash": provenance.dhash_bytes(blob)}


def listing(folder):
    return sorted(p.name for p in folder.iterdir())


# --------------------------------------------------------- a grounded DOI


def test_a_grounded_doi_is_cited_and_one_crossref_cannot_find_is_filed_as_a_trail(env):
    """A grounded DOI is looked up with `confirmed=True`, `source_kind=
    "clipboard"` and the capture's detail, and filed as whatever
    `record_from_doi` makes of exactly those arguments. Dropping any of the
    three survived: the stand-in defaulted `confirmed` to True, and nothing
    compared the kind or the detail. The two log lines were never read.

    When the lookup fails the capture is still filed, unconfirmed, with the
    failure as its note. No test made it fail, so the whole branch -- what it
    prints and what it files -- could change unnoticed.
    """
    detail = {
        "clipboard_capture": CITED_CAPTURE,
        "inference_kind": "clipboard-from-web",
        "url": f"https://example.org/doi/{DOI}",
        "pdf": None,
        "doi_evidence": CITED_INFERENCE["doi_evidence"],
        "candidates": [],
    }
    env.fetch.answer = WORK
    want = crossref.record_from_doi(
        DOI, confirmed=True, source_kind="clipboard", source_detail=copy.deepcopy(detail)
    )
    # The log's second line is `short_cite or doi`; a short cite that is empty
    # or the DOI itself could not tell that from `short_cite and doi`.
    assert want.short_cite not in ("", DOI), want.short_cite
    env.fetch.calls.clear()

    png, pending = stage(env, CITED_CAPTURE, CITED_INFERENCE, (200, 30, 30))
    dest, log = file_capture(env, png, pending)

    assert dest == store.LIBRARY / "10.5555-figcite.19--20261209T093005.png"
    cited = {**json.loads(want.to_json()), **hashes(dest)}
    assert manifest() == [cited]
    assert sidecar(dest) == cited
    assert log == line_by_line(
        "    AUTO-TAGGED -> 10.5555-figcite.19--20261209T093005.png",
        f"      {want.short_cite} | {want.reuse}",
    )
    assert env.fetch.calls == [((DOI,), {})]
    assert listing(env.staging) == BYSTANDER
    assert listing(store.LIBRARY) == [dest.name, dest.name + ".figcite.json"]

    # CrossRef has no record of the DOI: `fetch_work` answers None, as it does
    # for a 404, and the real `record_from_doi` raises LookupError.
    env.fetch.answer = None
    png, pending = stage(env, PREPRINT_CAPTURE, PREPRINT_INFERENCE, (30, 200, 30))
    dest2, log = file_capture(env, png, pending)

    # Named by its type as well as its message, so a messageless error still
    # says what failed.
    failure = f"LookupError: DOI not found in CrossRef: {PREPRINT_DOI}"
    assert dest2 == store.LIBRARY / "clip-20261209-093112-5E6F7A8B--20261209T093112.png"
    trail = {
        **BLANK,
        **hashes(dest2),
        "source_kind": "clipboard",
        "source_detail": {
            "clipboard_capture": PREPRINT_CAPTURE,
            "inference_kind": "clipboard-from-pdf",
            "url": None,
            "pdf": "/mnt/c/Users/me/Downloads/badgers-preprint.pdf",
            "doi_evidence": "text of page 1",
            "candidates": [],
        },
        "captured_utc": UTC,
        "captured_local": "2026-12-09T09:31:12.4821193-05:00",
        "confirmed": False,
        "note": f"citation lookup failed: {failure}",
    }
    assert manifest() == [cited, trail]
    assert sidecar(dest2) == trail
    assert log == line_by_line(
        f"    (citation lookup failed, filing with context only: {failure})",
        "    filed unconfirmed -> clip-20261209-093112-5E6F7A8B--20261209T093112.png",
        # the context line, cut at 110 characters
        '      captured from SumatraPDF — window: "badgers-preprint.pdf - SumatraPDF" — '
        "pdf: /mnt/c/Users/me/Downloads/badger",
        RESOLVE_LATER,
    )
    assert env.fetch.calls == [((DOI,), {}), ((PREPRINT_DOI,), {})]
    assert listing(env.staging) == BYSTANDER
    assert listing(store.LIBRARY) == sorted(
        [dest.name, dest.name + ".figcite.json", dest2.name, dest2.name + ".figcite.json"]
    )


# ------------------------------------------------------- nothing grounded


def test_an_ungrounded_capture_is_filed_with_everything_its_inference_found(env):
    """A capture nothing grounded is filed as a trail: the capture, the
    inference's kind, URL, PDF, evidence and candidates go into the record's
    `source_detail`, CrossRef is not asked, and the log says how to resolve it.

    `source_detail` is what `figcite pending` shows for a filed capture -- its
    evidence, its candidates, its size -- yet no test compared it: each key
    could be respelt, each value read from the wrong key or dropped, and the
    candidates emptied, all unnoticed. Neither was any of the three lines
    printed, nor the 110-character cut of the context line.
    """
    png, pending = stage(env, GUESSED_CAPTURE, GUESSED_INFERENCE, (30, 30, 200))
    dest, log = file_capture(env, png, pending)

    assert dest == store.LIBRARY / "clip-20261209-093340-9C8D7E6F--20261209T093340.png"
    trail = {
        **BLANK,
        **hashes(dest),
        "url": "https://example.org/badgers",
        "source_kind": "clipboard",
        "source_detail": {
            "clipboard_capture": GUESSED_CAPTURE,
            "inference_kind": "clipboard-from-web",
            "url": "https://example.org/badgers",
            "pdf": None,
            "doi_evidence": GUESSED_INFERENCE["doi_evidence"],
            "candidates": CANDIDATES,
        },
        "captured_utc": UTC,
        "captured_local": "2026-12-09T09:33:40.0518346-05:00",
        "confirmed": False,
        "note": GUESSED_INFERENCE["doi_evidence"],
    }
    assert manifest() == [trail]
    assert sidecar(dest) == trail
    assert log == line_by_line(
        "    filed unconfirmed -> clip-20261209-093340-9C8D7E6F--20261209T093340.png",
        '      captured from firefox — window: "Quantum badger husbandry in zero gravity - '
        'Mozilla Firefox" — https://example',
        RESOLVE_LATER,
    )
    assert env.fetch.calls == []
    assert listing(env.staging) == BYSTANDER
    assert listing(store.LIBRARY) == [dest.name, dest.name + ".figcite.json"]


def test_a_capture_with_nothing_known_about_it_is_still_filed(env):
    """The docstring says "File EVERY capture": a pending entry that records
    no capture and no inference is filed too, as a trail holding only when it
    was filed. The defaults that make it so were never exercised. With the
    inference defaulting to None the filing crashed; with the capture
    defaulting to None the sidecar held `"clipboard_capture": null`, on which
    `_filed_copy_of` (the watcher's re-copy handback) raises AttributeError
    where `{}` reads as "no match"; with the kind or the evidence defaulting
    to None or "XXXX" the record said so. All survived.

    `watch` always hands over `enrich`'s dict, which has both keys, so this
    pins the function's own contract rather than a route `watch` takes today.
    The existing clean-up test already calls it with an inference that has no
    `kind`, `doi_evidence`, `url` or `pdf`.
    """
    png = env.staging / "clip-20261209-093005-1A2B3C4D.png"
    Image.new("RGB", (120, 80), (90, 90, 90)).save(png)

    dest, log = file_capture(env, png, {"png": str(png)})

    assert dest == store.LIBRARY / "clip-20261209-093005-1A2B3C4D--20261209T093005.png"
    trail = {
        **BLANK,
        **hashes(dest),
        "source_kind": "clipboard",
        "source_detail": {
            "clipboard_capture": {},
            "inference_kind": "",
            "url": None,
            "pdf": None,
            "doi_evidence": "",
            "candidates": [],
        },
        "captured_utc": UTC,
        "captured_local": LOCAL,
        "confirmed": False,
    }
    assert manifest() == [trail]
    assert sidecar(dest) == trail
    assert log == line_by_line(
        "    filed unconfirmed -> clip-20261209-093005-1A2B3C4D--20261209T093005.png",
        "      2026-12-09 09:30:05",
        RESOLVE_LATER,
    )
    assert env.fetch.calls == []
    assert listing(env.staging) == BYSTANDER
    assert listing(store.LIBRARY) == [dest.name, dest.name + ".figcite.json"]
