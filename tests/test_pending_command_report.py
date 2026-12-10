"""`figcite pending`, asserted whole: every line it prints, on every route.

Issue #19 (the nightly mutation run) counted 55 of `cmd_pending`'s mutants
alive, and mutmut 3.8.1 run on the function alone, before this file, left the
same 55 of its 115. The command prints three lists -- captures already filed
in the manifest (`m0, m1, ...`), captures still in the staging folder (`0, 1,
...`), and captures dismissed as not attributable (`d0, d1, ...`) -- and the
suite read them by substring: "[0]", "firefox", "nothing pending", "1 filed
capture(s)", one candidate's DOI. So:

- nothing read the dismissed list, the one place a dismissal stays visible,
  so it could print `None`, vanish, or crash `pending` outright;
- each list cuts its long values (a staged window at 90 characters, a
  dismissal's context and reason at 92, a "why" at 96, a filed context at
  100, a candidate's title at 80), and no value in the suite was long enough
  to reach a cut;
- each candidate `pending` printed carried every key its list shows, so a
  candidate without `source`, `container`, `year` or `type` could print
  `None` or `XXXX`;
- nothing read the size a staged capture is listed with, or the `?` that
  stands in for a missing one, and no staged capture was named with a colon,
  which is what `ref.split(":", 1)` is there for;
- the "no source inferred" route was only ever asserted absent.

So every test here compares the whole of stdout and stderr and the exit code,
with values long enough to reach each cut (each test says so in a premise)
and candidates with and without their optional keys. Nothing is replaced but
the browser's session store, in the last test: the manifest is real
(`store.put` into this test's own `FIGCITE_HOME`), the staging folder is real
(`FIGCITE_STAGING_WIN`, read by the real `staging_dirs` and `list_pending`),
and the last test has the real `clipboard.enrich` and `clipboard.auto_finalize`
write the files `figcite pending` then reads, so the layout read here is the
writers', not this file's belief about it.

One input is deliberately absent: a filed capture whose `note` and
`doi_evidence` both hold text, and different text. `pending` prints only the
evidence then, so pinning that output would pin the note's loss; it is
reported on the pull request instead of being asserted here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from figcite import cli, clipboard, session_tabs, store
from figcite.provenance import Record

UTC = "2026-12-09T15:04:05+00:00"
# `captured_local` as the watcher writes it: PowerShell's round-trip ("o") form.
LOCAL = "2026-12-09T10:04:05.1234567-05:00"
WIN_STAGING = "C:\\Users\\someone\\.figcite\\staging"

NOTHING_PENDING = "nothing pending (run `figcite watch`, then snip something)\n"

# Candidates in the shapes figcite's own searches file them. CrossRef's title
# is longer than the 80 characters either list shows of it.
CROSSREF_HIT = {
    "doi": "10.1111/nph.71477",
    "score": 61.3,
    "title": (
        "AUXIN RESPONSE FACTORs: from transcription factors to auxin effectors "
        "in the nucleus and beyond"
    ),
    "year": 2025,
    "container": "New Phytologist",
    "type": "journal-article",
    "source": "crossref",
}
CROSSREF_HIT_2 = {
    "doi": "10.1111/nph.70012",
    "score": 48.9,
    "title": "Auxin signalling in the root apical meristem",
    "year": 2024,
    "container": "New Phytologist",
    "type": "journal-article",
    "source": "crossref",
}
# `session_tabs.tab_candidates`: no score and no year, the host as container.
OPEN_TAB = {
    "source": "open-tab",
    "score": "",
    "doi": "10.1038/s41477-025-02113-0",
    "title": "Root hair growth tracks soil water potential",
    "container": "www.nature.com",
    "year": "",
    "type": "",
    "url": "https://www.nature.com/articles/s41477-025-02113-0",
}
# Only the keys `pending` indexes: no source, container, year or type. figcite
# always writes all seven, but these lists are read back from files on disk,
# and `pending` reads the four with `.get(..., "")` for a candidate without.
BARE = {
    "doi": "10.5555/typed-by-hand",
    "score": 12.5,
    "title": "A candidate with no optional fields",
}

# What `infer_source` says, in its own words, on the routes used below.
ZOTERO_OFF = (
    "Zotero not configured (no Zotero credentials. Run `figcite zotero configure "
    "--api-key ... --library-id ... --type group`, or set FIGCITE_ZOTERO_API_KEY "
    "and FIGCITE_ZOTERO_LIBRARY_ID)"
)
ZOTERO_EMPTY = "Zotero library snapshot is empty"
TITLE_ONLY = (
    "title-derived candidates only -- CrossRef title search is unreliable (it ranks "
    "reviews and commentaries above the paper itself), so pick one explicitly"
)
WEB_EVIDENCE = f"{ZOTERO_OFF}; {TITLE_ONLY}"
TOOL_EVIDENCE = (
    "'snippingtool' held focus at the snip, so the window title names the capture "
    "tool and not the source. These are the 1 open browser tab(s) with a resolvable "
    "DOI -- which one was on screen is a guess, so pick one."
)
PAINT_EVIDENCE = f"no rule for process 'mspaint' with title 'Untitled - Paint'; {ZOTERO_EMPTY}"
TIMEOUT = (
    "HTTPSConnectionPool(host='api.crossref.org', port=443): Read timed out. (read timeout=25)"
)
# `browser_resolve`, for a page found by its exact title in Firefox's history.
DOI_URL = "https://nph.onlinelibrary.wiley.com/doi/10.1111/nph.71477"
DOI_EVIDENCE = (
    f"exact-title in Firefox history -> {DOI_URL} -> DOI from the URL itself (verified in CrossRef)"
)

WEB_TITLE = "Auxin response factors | New Phytologist — Mozilla Firefox"
WEB_URL = "https://nph.onlinelibrary.wiley.com/action/doSearch?AllField=auxin+response+factors"
# `Record.context_line()` of a capture of that window: app, window, URL, time.
WEB_CONTEXT = f'captured from firefox — window: "{WEB_TITLE}" — {WEB_URL} — 2026-12-09 10:04:05'
TOOL_CONTEXT = 'captured from SnippingTool — window: "Snipping Tool" — 2026-12-09 10:04:05'

OUP_TITLE = "Figure 3 | Plant Physiology | Oxford Academic — Mozilla Firefox"
OUP_URL = "https://academic.oup.com/plphys/article/199/2/kiaf101/8012345"
OUP_CONTEXT = f'captured from firefox — window: "{OUP_TITLE}" — {OUP_URL} — 2026-12-09 10:04:05'
LONG_REASON = (
    "a crop of my own slide's title bar, snipped by mistake while copying the "
    "figure beside it; nothing in it needs a citation"
)


@pytest.fixture
def staging(tmp_path, monkeypatch) -> Path:
    """This test's own staging folder, found the way `figcite watch` finds it."""
    d = tmp_path / "staging"
    d.mkdir()
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(d))
    return d


def _capture(stem: str, process: str, title: str, width: int, height: int) -> dict:
    """`<stem>.capture.json`, keyed as watch_clipboard.ps1 writes it."""
    return {
        "png": f"{WIN_STAGING}\\{stem}.png",
        "title": title,
        "process": process,
        "process_path": f"C:\\Program Files\\{process}\\{process}.exe",
        "captured_local": LOCAL,
        "width": width,
        "height": height,
    }


def _inference(**fields) -> dict:
    """An inference as `clipboard.infer_source` returns one: its defaults, then `fields`."""
    out = {
        "kind": "unknown",
        "doi": None,
        "doi_evidence": "",
        "candidates": [],
        "pdf": None,
        "url": None,
        "grounded": False,
        "error": None,
    }
    out.update(fields)
    return out


def _png(path: Path) -> None:
    Image.new("RGB", (36, 24), (20, 60, 120)).save(path)


def _stage(staging: Path, stem: str, capture: dict, inference: dict) -> None:
    """A capture `figcite watch` has enriched but not filed: its PNG, and
    `<stem>.pending.json` laid out as `clipboard.enrich` writes it."""
    png = staging / f"{stem}.png"
    _png(png)
    pending = {"png": str(png), "capture": capture, "inference": inference}
    (staging / f"{stem}.pending.json").write_text(
        json.dumps(pending, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _file(sha: str, detail: dict, *, note: str = "", dismissed: str = "") -> None:
    """An unconfirmed clipboard capture in the manifest."""
    store.put(
        Record(
            sha256=sha,
            dhash="0" * 16,
            source_kind="clipboard",
            confirmed=False,
            captured_utc=UTC,
            captured_local=LOCAL,
            source_detail=detail,
            note=note,
            dismissed=dismissed,
        )
    )


def _filed_detail(capture: dict, kind: str, evidence: str, candidates: list, url=None) -> dict:
    """`source_detail` as `clipboard.auto_finalize` files it."""
    return {
        "clipboard_capture": capture,
        "inference_kind": kind,
        "url": url,
        "pdf": None,
        "doi_evidence": evidence,
        "candidates": candidates,
    }


def _pending(capsys) -> str:
    """Run `figcite pending` and return its stdout, once it has exited 0 with
    nothing on stderr. Checked here, before the caller compares stdout, so a
    crash reports its own message rather than a diff of missing lines."""
    rc = cli.main(["pending"])
    out, err = capsys.readouterr()
    assert (rc, err) == (0, ""), f"exit {rc}, stderr:\n{err}"
    return out


# ------------------------------------------------------------------ nothing


def test_an_empty_queue_says_so_and_nothing_more(staging, capsys):
    """No captures and no dismissals: one line, exit 0, and no empty
    "0 dismissed" section after it."""
    assert _pending(capsys) == NOTHING_PENDING

    # Positive control: the same command lists a capture once there is one,
    # and stops saying that nothing is pending.
    _png(staging / "clip-20261209-101213-8E9FA0B1.png")
    assert _pending(capsys) == (
        "[0] clip-20261209-101213-8E9FA0B1.png  ?x?\n"
        "     no source inferred: \n"
        "     confirm: figcite confirm 0 --doi 10.x/y\n"
    )


def test_an_empty_queue_still_lists_its_dismissals(staging, capsys):
    """A dismissal must stay visible after the queue empties, with its reason,
    under the `dN` name `figcite dismiss --undo` takes."""
    assert len(OUP_CONTEXT) > 92, "premise: the cut at 92 is exercised on a context"
    assert len(LONG_REASON) > 92, "premise: the cut at 92 is exercised on a reason"
    _file(
        "b0" * 32,
        _filed_detail(
            _capture("clip-20261209-100102-0F1E2D3C", "firefox", OUP_TITLE, 900, 700),
            "clipboard-from-web",
            f"{ZOTERO_EMPTY}; {TITLE_ONLY}",
            [],
            url=OUP_URL,
        ),
        dismissed="a blank region of the figure panel: nothing in it to attribute",
    )
    _file(
        "b1" * 32,
        _filed_detail(
            _capture("clip-20261209-100203-1E2D3C4B", "SnippingTool", "Snipping Tool", 640, 32),
            "clipboard-from-capture-tool",
            TOOL_EVIDENCE,
            [OPEN_TAB],
        ),
        dismissed=LONG_REASON,
    )

    assert _pending(capsys) == (
        NOTHING_PENDING + "\n"
        "2 dismissed as not attributable (`figcite dismiss --undo dN` restores one):\n"
        f"[d0] {OUP_CONTEXT[:92]}\n"
        "      reason: a blank region of the figure panel: nothing in it to attribute\n"
        f"[d1] {TOOL_CONTEXT}\n"
        f"      reason: {LONG_REASON[:92]}\n"
    )


# -------------------------------------------------------------------- filed


def test_filed_captures_print_whole(staging, capsys):
    """Four filed captures, one per way a row can end: CrossRef candidates,
    an open tab, a candidate without its optional keys, and none at all."""
    assert len(WEB_CONTEXT) > 100, "premise: the cut at 100 is exercised"
    assert len(WEB_EVIDENCE) > 96 and len(TOOL_EVIDENCE) > 96, "premise: the cut at 96"
    assert len(CROSSREF_HIT["title"]) > 80, "premise: the cut at 80 is exercised"
    _file(
        "a0" * 32,
        _filed_detail(
            _capture("clip-20261209-100405-3F2A9C1B", "firefox", WEB_TITLE, 812, 604),
            "clipboard-from-web",
            WEB_EVIDENCE,
            [CROSSREF_HIT, CROSSREF_HIT_2],
            url=WEB_URL,
        ),
        # auto_finalize files the evidence as the note too; the read path
        # blanks the copy, so "why" is printed once.
        note=WEB_EVIDENCE,
    )
    _file(
        "a1" * 32,
        _filed_detail(
            _capture("clip-20261209-100506-4A5B6C7D", "SnippingTool", "Snipping Tool", 1280, 720),
            "clipboard-from-capture-tool",
            TOOL_EVIDENCE,
            [OPEN_TAB],
        ),
        note=TOOL_EVIDENCE,
    )
    # Written by something other than figcite: a candidate with only the keys
    # `pending` needs, and no reason given at all.
    _file(
        "a2" * 32,
        {
            "clipboard_capture": _capture(
                "clip-20261209-100607-5B6C7D8E",
                "POWERPNT",
                "Lab meeting.pptx - PowerPoint",
                960,
                540,
            ),
            "candidates": [BARE],
        },
    )
    # Its reason only in `note`, with no `doi_evidence` beside it.
    _file(
        "a3" * 32,
        {
            "clipboard_capture": _capture(
                "clip-20261209-100708-6C7D8E9F", "firefox", "New Tab — Mozilla Firefox", 1024, 768
            )
        },
        note="the tab was closed before the DOI could be read",
    )

    assert _pending(capsys) == (
        "4 filed capture(s) with context but no citation:\n"
        f"[m0] {WEB_CONTEXT[:100]}\n"
        f"      why: {WEB_EVIDENCE[:96]}\n"
        "      cand 0: 10.1111/nph.71477  [crossref]\n"
        f"               {CROSSREF_HIT['title'][:80]} (New Phytologist 2025)\n"
        "      cand 1: 10.1111/nph.70012  [crossref]\n"
        "               Auxin signalling in the root apical meristem (New Phytologist 2024)\n"
        "      resolve: figcite confirm m0 --pick N\n"
        f"[m1] {TOOL_CONTEXT}\n"
        f"      why: {TOOL_EVIDENCE[:96]}\n"
        "      cand 0: 10.1038/s41477-025-02113-0  [open-tab]\n"
        "               Root hair growth tracks soil water potential (www.nature.com )\n"
        "      resolve: figcite confirm m1 --pick N\n"
        '[m2] captured from POWERPNT — window: "Lab meeting.pptx - PowerPoint" — 2026-12-09 10:04:05\n'
        "      cand 0: 10.5555/typed-by-hand  []\n"
        "               A candidate with no optional fields ( )\n"
        "      resolve: figcite confirm m2 --pick N\n"
        '[m3] captured from firefox — window: "New Tab — Mozilla Firefox" — 2026-12-09 10:04:05\n'
        "      why: the tab was closed before the DOI could be read\n"
        "      resolve: figcite confirm m3 --doi 10.x/y\n"
        "\n"
    )


# ------------------------------------------------------------------- staged


def test_staged_captures_print_whole(staging, capsys):
    """Five staged captures, one per route: a DOI, a lookup that failed,
    candidates, no source, and a PNG the watcher never enriched.

    The last one's name holds colons. The watcher never writes one, but
    `list_pending` lists any `clip-*.png` in the folder, and on Linux a name
    can hold a colon; `pending` must print the whole name after the `staged:`
    prefix, which is also the name `confirm` looks the capture up by.
    """
    long_window = f"firefox - {CROSSREF_HIT['title']} | New Phytologist — Mozilla Firefox"
    assert len(long_window) > 90, "premise: the cut at 90 is exercised"
    assert len(CROSSREF_HIT["title"]) > 80, "premise: the cut at 80 is exercised"
    _stage(
        staging,
        "clip-20261209-100501-0A1B2C3D",
        _capture("clip-20261209-100501-0A1B2C3D", "firefox", WEB_TITLE, 812, 604),
        _inference(
            kind="clipboard-from-web",
            doi="10.1111/nph.71477",
            doi_evidence=DOI_EVIDENCE,
            grounded=True,
            url=DOI_URL,
        ),
    )
    _stage(
        staging,
        "clip-20261209-100602-1B2C3D4E",
        _capture(
            "clip-20261209-100602-1B2C3D4E",
            "firefox",
            "Search results — Mozilla Firefox",
            1024,
            768,
        ),
        _inference(
            kind="clipboard-from-web",
            doi_evidence=f"{ZOTERO_EMPTY}; CrossRef search failed: {TIMEOUT}",
            error=f"CrossRef search failed: {TIMEOUT}",
        ),
    )
    _stage(
        staging,
        "clip-20261209-100703-2C3D4E5F",
        _capture(
            "clip-20261209-100703-2C3D4E5F",
            "firefox",
            f"{CROSSREF_HIT['title']} | New Phytologist — Mozilla Firefox",
            640,
            480,
        ),
        _inference(
            kind="clipboard-from-web",
            doi_evidence=f"{ZOTERO_EMPTY}; {TITLE_ONLY}",
            candidates=[CROSSREF_HIT, BARE],
        ),
    )
    _stage(
        staging,
        "clip-20261209-100804-3D4E5F60",
        _capture("clip-20261209-100804-3D4E5F60", "mspaint", "Untitled - Paint", 300, 200),
        _inference(doi_evidence=PAINT_EVIDENCE),
    )
    _png(staging / "clip-2026-12-09T10:09:05.png")

    assert _pending(capsys) == (
        "[0] clip-20261209-100501-0A1B2C3D.png  812x604\n"
        f"     window: firefox - {WEB_TITLE}\n"
        f"     DOI: 10.1111/nph.71477   (from {DOI_EVIDENCE})\n"
        "     confirm: figcite confirm 0\n"
        "[1] clip-20261209-100602-1B2C3D4E.png  1024x768\n"
        "     window: firefox - Search results — Mozilla Firefox\n"
        f"     LOOKUP FAILED: CrossRef search failed: {TIMEOUT}\n"
        "[2] clip-20261209-100703-2C3D4E5F.png  640x480\n"
        f"     window: {long_window[:90]}\n"
        "     cand 0: score  61.3  10.1111/nph.71477\n"
        f"               {CROSSREF_HIT['title'][:80]} (New Phytologist 2025) [journal-article]\n"
        "     cand 1: score  12.5  10.5555/typed-by-hand\n"
        "               A candidate with no optional fields ( ) []\n"
        "     confirm: figcite confirm 2 --pick <n>   (or --doi 10.x/y)\n"
        "[3] clip-20261209-100804-3D4E5F60.png  300x200\n"
        "     window: mspaint - Untitled - Paint\n"
        f"     no source inferred: {PAINT_EVIDENCE}\n"
        "     confirm: figcite confirm 3 --doi 10.x/y\n"
        "[4] clip-2026-12-09T10:09:05.png  ?x?\n"
        "     no source inferred: \n"
        "     confirm: figcite confirm 4 --doi 10.x/y\n"
    )


# ------------------------------------------------------------------ layout


def test_filed_then_staged_then_dismissed(staging, capsys):
    """The three lists in their order, each set off by one blank line."""
    _file(
        "c0" * 32,
        _filed_detail(
            _capture("clip-20261209-100909-7E8F9A0B", "mspaint", "Untitled - Paint", 300, 200),
            "unknown",
            PAINT_EVIDENCE,
            [],
        ),
        note=PAINT_EVIDENCE,
    )
    _file(
        "c1" * 32,
        _filed_detail(
            _capture("clip-20261209-101010-8F9A0B1C", "SnippingTool", "Snipping Tool", 640, 32),
            "clipboard-from-capture-tool",
            TOOL_EVIDENCE,
            [OPEN_TAB],
        ),
        dismissed="a blank region: nothing in it to attribute",
    )
    _png(staging / "clip-20261209-101112-7D8E9FA0.png")

    assert _pending(capsys) == (
        "1 filed capture(s) with context but no citation:\n"
        '[m0] captured from mspaint — window: "Untitled - Paint" — 2026-12-09 10:04:05\n'
        f"      why: {PAINT_EVIDENCE}\n"
        "      resolve: figcite confirm m0 --doi 10.x/y\n"
        "\n"
        "[0] clip-20261209-101112-7D8E9FA0.png  ?x?\n"
        "     no source inferred: \n"
        "     confirm: figcite confirm 0 --doi 10.x/y\n"
        "\n"
        "1 dismissed as not attributable (`figcite dismiss --undo dN` restores one):\n"
        f"[d0] {TOOL_CONTEXT}\n"
        "      reason: a blank region: nothing in it to attribute\n"
    )


# ------------------------------------------------------- the real writers


def test_one_capture_as_its_writers_leave_it_staged_then_filed(staging, monkeypatch, capsys):
    """The files `figcite watch` leaves, written by the code that writes them.

    The watcher's `.capture.json` is written here in its own layout (no
    PowerShell runs). From there the real `clipboard.enrich` writes
    `.pending.json`, and `pending` lists the capture as staged; then the real
    `clipboard.auto_finalize` files it into this test's library, and `pending`
    lists it as filed. The one stand-in is the browser's session store, which
    `infer_source` reads for a snip taken with a capture tool.
    """
    stem = "clip-20261209-100405-ABCDEF12"
    png = staging / f"{stem}.png"
    _png(png)
    (staging / f"{stem}.capture.json").write_text(
        json.dumps(_capture(stem, "SnippingTool", "Snipping Tool", 36, 24), separators=(",", ":")),
        encoding="utf-8",
    )
    monkeypatch.setattr(session_tabs, "tab_candidates", lambda: [OPEN_TAB])

    pending = clipboard.enrich(png)
    capsys.readouterr()  # what enrich reports while it works is not under test
    assert _pending(capsys) == (
        f"[0] {stem}.png  36x24\n"
        "     window: SnippingTool - Snipping Tool\n"
        "     cand 0: score        10.1038/s41477-025-02113-0\n"
        "               Root hair growth tracks soil water potential (www.nature.com ) []\n"
        "     confirm: figcite confirm 0 --pick <n>   (or --doi 10.x/y)\n"
    )

    clipboard.auto_finalize(png, pending)
    capsys.readouterr()
    assert sorted(p.name for p in staging.iterdir()) == [], "filing empties the staging folder"
    assert _pending(capsys) == (
        "1 filed capture(s) with context but no citation:\n"
        f"[m0] {TOOL_CONTEXT}\n"
        f"      why: {TOOL_EVIDENCE[:96]}\n"
        "      cand 0: 10.1038/s41477-025-02113-0  [open-tab]\n"
        "               Root hair growth tracks soil water potential (www.nature.com )\n"
        "      resolve: figcite confirm m0 --pick N\n"
        "\n"
    )
