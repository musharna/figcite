"""`clipboard.infer_source`, compared whole, on every route it can take.

Issue #19: the nightly mutation run left 125 of this function's 231 mutants
alive. The tests that reached it checked PROPERTIES of the answer -- "focus"
is somewhere in the evidence, `error is not None`, the candidate list is not
empty -- and a property holds for many wrong answers. A mutant that renamed a
key, dropped an argument or blanked a message produced one of those wrong
answers and passed. Two routes had no test through `infer_source` at all: a
PDF that IS on disk, and a CrossRef search that fails.

So every test here compares the COMPLETE dict `infer_source` returns, and
every stand-in records what it was handed so the test compares that too: a
stand-in that ignores its arguments cannot tell `browser_resolve(capture)`
from `browser_resolve(None)`.

What is replaced is each collaborator that would leave this process -- a
browser's history and session store, the Zotero API, CrossRef, Windows. The
rest runs for real: the title parsing, `_zotero_try`, the PDF search (`find`
over a temporary directory) and MuPDF reading the PDF it finds.
"""

import copy
import sqlite3
from types import SimpleNamespace

import fitz
import pytest

from figcite import clipboard, pdfgrab, zotero

# What `infer_source` answers when it found nothing and nothing failed. Each
# test states what its route changes on top of this and compares the whole
# dict, so a renamed key or a value left at its default shows up as a
# difference instead of passing a membership check.
NOTHING = {
    "kind": "unknown",
    "doi": None,
    "doi_evidence": "",
    "candidates": [],
    "pdf": None,
    "url": None,
    "grounded": False,
    "error": None,
}

CROSSREF_CAVEAT = (
    "title-derived candidates only -- CrossRef title search is unreliable "
    "(it ranks reviews and commentaries above the paper itself), so pick one explicitly"
)

# The shape `zotero.resolve` and `zotero.resolve_page_title` answer in.
ZOTERO_HIT = {
    "doi": "10.1073/pnas.2501915122",
    "grounded": True,
    "available": True,
    "evidence": "exact title match in your Zotero library",
    "candidates": [],
}
ZOTERO_MISS = {
    "doi": None,
    "grounded": False,
    "available": True,
    "evidence": "no item in your Zotero library has that title",
    "candidates": [],
}

# One row in the shape `crossref.search_bibliographic` returns.
CANDIDATE = {
    "doi": "10.5555/badger.2021",
    "score": 41.2,
    "title": "Quantum badger husbandry",
    "year": 2021,
    "container": "Journal of Improbable Husbandry",
    "type": "journal-article",
    "source": "crossref",
}

# `browser.resolve_from_capture` for a page it found in history whose URL
# held no DOI.
BROWSER_MISS = {
    "url": "https://example.org/badgers",
    "doi": None,
    "grounded": False,
    "evidence": "matched exact-title -> https://example.org/badgers but no DOI in the URL",
    "history_match": {"match": "exact-title", "ambiguous": False},
}

BADGERS = "Quantum badger husbandry in zero gravity"
ARF = "A conserved ARF-DNA interface underlies auxin response"


class Unexpected(BaseException):
    """Raised by a stand-in that the route under test must not reach.

    A BaseException, like conftest's `_InteropBlocked`, so the `except
    Exception` handlers in `infer_source` and `_zotero_try` cannot turn it
    into an `error` string and carry on.
    """


class StandIn:
    """Replaces one collaborator: records each call, then answers.

    The answer is returned, or raised if it is an exception; until a test sets
    one it is `Unexpected`. Arguments are copied at the call, so what a test
    compares is what the collaborator was handed.
    """

    def __init__(self, name):
        self.answer = Unexpected(f"{name} was reached on a route that must not reach it")
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append((copy.deepcopy(args), copy.deepcopy(kwargs)))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


@pytest.fixture
def stand_ins(tmp_path, monkeypatch):
    """Every collaborator `infer_source` can reach that leaves this process.

    None of them answers until a test says what it answers. The PDF search
    runs for real, over a directory that is empty unless a test puts a PDF in
    it.
    """
    s = SimpleNamespace(
        browser=StandIn("browser_resolve"),
        tabs=StandIn("_infer_from_open_tabs"),
        library=StandIn("zotero.resolve"),
        library_page=StandIn("zotero.resolve_page_title"),
        crossref=StandIn("search_bibliographic"),
        pdf_dir=tmp_path / "Downloads",
    )
    s.pdf_dir.mkdir()
    monkeypatch.setattr(clipboard, "browser_resolve", s.browser)
    monkeypatch.setattr(clipboard, "_infer_from_open_tabs", s.tabs)
    monkeypatch.setattr(zotero, "resolve", s.library)
    monkeypatch.setattr(zotero, "resolve_page_title", s.library_page)
    monkeypatch.setattr(clipboard, "search_bibliographic", s.crossref)
    monkeypatch.setattr(clipboard, "SEARCH_ROOTS", [s.pdf_dir])
    # find_pdfs_on_disk also searches the Windows profile's folders. There is
    # no Windows here, and conftest refuses to launch PowerShell to ask.
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: None)
    return s


def _pdf(path, text):
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), text)
    doc.save(str(path))
    doc.close()


# --------------------------------------------------------- a capture tool


def test_a_capture_tool_snip_goes_to_the_open_tab_route_with_a_blank_answer(stand_ins):
    """A screenshot utility's window title is its own name, so the snip goes to
    the open-tab route, and that route's answer is returned as it is.

    What `infer_source` hands over was never checked. The route writes the
    process name into the evidence the user reads ("'snippingtool' held focus
    at the snip, ..."), and handing it None survived. So did changes to the
    blank answer it fills in: a respelt `kind`, `pdf` or `url` key, and
    `kind` or `doi_evidence` starting out as other text.
    """
    answer = {"kind": "clipboard-from-capture-tool"}
    stand_ins.tabs.answer = answer

    out = clipboard.infer_source({"process": " SnippingTool.EXE ", "title": "Snipping Tool"})

    assert out is answer
    assert stand_ins.tabs.calls == [((NOTHING, "snippingtool"), {})]


# --------------------------------------------------------------- a browser


def test_a_browser_doi_comes_back_with_its_page_url_and_the_resolvers_evidence(stand_ins):
    """The browser route's answer, compared whole.

    Only `doi` and `grounded` were checked, so `kind`, `url` and
    `doi_evidence` could each be dropped, blanked or read from a misspelt key,
    and `browser_resolve` could be handed None instead of the capture. `url`
    is the page the filed record points back to; `doi_evidence` is the only
    account of why the DOI is believed.
    """
    capture = {
        "process": "firefox",
        "title": "AUXIN RESPONSE FACTORs - Mozilla Firefox",
        "captured_local": "2026-12-01T10:00:00",
    }
    hit = {
        "url": "https://nph.onlinelibrary.wiley.com/doi/10.1111/nph.71477",
        "doi": "10.1111/nph.71477",
        "grounded": True,
        "evidence": (
            "exact-title in Firefox history -> "
            "https://nph.onlinelibrary.wiley.com/doi/10.1111/nph.71477 -> DOI from the URL"
        ),
        "history_match": {"match": "exact-title", "ambiguous": False},
    }
    stand_ins.browser.answer = hit

    out = clipboard.infer_source(dict(capture))

    assert out == {
        **NOTHING,
        "kind": "clipboard-from-web",
        "doi": "10.1111/nph.71477",
        "doi_evidence": hit["evidence"],
        "url": hit["url"],
        "grounded": True,
    }
    assert stand_ins.browser.calls == [((capture,), {})]


def test_a_resolver_answer_without_evidence_leaves_the_evidence_a_string(stand_ins):
    """`browser.resolve_from_capture` always sets "evidence" today. These pin
    what `infer_source`'s two `.get("evidence", "")` defaults are for:
    changing either default to None or "XXXX" survived.

    `doi_evidence` must stay a str. Filing a capture that is not grounded
    slices it (`_context_record`: `note[:400]`), and on None that is a
    TypeError: an ungrounded browser DOI without evidence would not file.
    """
    stand_ins.browser.answer = {"url": None, "doi": "10.1111/nph.71477", "grounded": False}

    out = clipboard.infer_source(
        {"process": "firefox", "title": "AUXIN RESPONSE FACTORs - Mozilla Firefox"}
    )

    assert out == {**NOTHING, "kind": "clipboard-from-web", "doi": "10.1111/nph.71477"}

    # With no DOI either, the fallback's evidence would open with the
    # browser's reason, and there is none: no "<reason>; fell back to".
    stand_ins.browser.answer = {"url": None, "doi": None, "grounded": False}
    stand_ins.library_page.answer = ZOTERO_MISS
    stand_ins.crossref.answer = [CANDIDATE]

    out = clipboard.infer_source({"process": "firefox", "title": f"{BADGERS} - Mozilla Firefox"})

    assert out == {
        **NOTHING,
        "kind": "clipboard-from-web",
        "candidates": [CANDIDATE],
        "doi_evidence": f"{ZOTERO_MISS['evidence']}; {CROSSREF_CAVEAT}",
    }


def test_a_browser_miss_falls_back_to_the_library_then_crossref_and_says_so(stand_ins):
    """The fallback route, compared whole, with each lookup's arguments.

    The evidence is built in three steps -- CrossRef's caveat, the library's
    answer in front of it, the browser's reason in front of that -- and any
    step could be dropped, blanked or written under a misspelt key unnoticed.
    The library is asked through `resolve_page_title`, which also tries the
    title with a trailing site name cut off; asking `resolve` survived.
    CrossRef is asked for five rows by `infer_source` itself: passing 6, None,
    or no `rows` at all (leaning on `search_bibliographic`'s own default)
    survived.
    """
    stand_ins.browser.answer = BROWSER_MISS
    stand_ins.library_page.answer = ZOTERO_MISS
    stand_ins.crossref.answer = [CANDIDATE]

    out = clipboard.infer_source({"process": "firefox", "title": f"{BADGERS} - Mozilla Firefox"})

    assert out == {
        **NOTHING,
        "kind": "clipboard-from-web",
        "candidates": [CANDIDATE],
        "url": BROWSER_MISS["url"],
        "doi_evidence": (
            f"{BROWSER_MISS['evidence']}; fell back to {ZOTERO_MISS['evidence']}; {CROSSREF_CAVEAT}"
        ),
    }
    assert stand_ins.library_page.calls == [((BADGERS,), {})]
    assert stand_ins.crossref.calls == [((BADGERS,), {"rows": 5})]


def test_a_library_hit_settles_a_browser_miss_and_crossref_is_not_asked(stand_ins):
    """When the library grounds the capture, its evidence IS the evidence.
    Writing None there, or writing it under a misspelt key so the evidence
    stayed blank, survived.
    """
    stand_ins.browser.answer = {
        "url": None,
        "doi": None,
        "grounded": False,
        "evidence": f"no history entry titled {ARF!r} (private-browsing windows leave no history)",
    }
    stand_ins.library_page.answer = ZOTERO_HIT

    out = clipboard.infer_source({"process": "firefox", "title": f"{ARF} - Mozilla Firefox"})

    assert out == {
        **NOTHING,
        "kind": "clipboard-from-web",
        "doi": ZOTERO_HIT["doi"],
        "doi_evidence": ZOTERO_HIT["evidence"],
        "grounded": True,
    }
    assert stand_ins.library_page.calls == [((ARF,), {})]
    assert stand_ins.crossref.calls == []


def test_a_failed_crossref_search_is_an_error_and_a_working_one_is_not(stand_ins):
    """No test made CrossRef fail, so setting `error` to None, or writing
    either message under a misspelt key, survived: a search that could not
    run read as one that ran and found nothing.

    The failure is a ValueError because that is what leaves
    `search_bibliographic` unwrapped (a body that is not JSON: its parse is
    outside its own try). An HTTP failure arrives already worded "CrossRef
    search failed: ..." and comes out with that prefix twice. That is a defect
    in how the two functions split the message, and this test leaves it out
    rather than pin it.
    """
    stand_ins.browser.answer = BROWSER_MISS
    stand_ins.library_page.answer = ZOTERO_MISS
    stand_ins.crossref.answer = ValueError("Expecting value: line 1 column 1 (char 0)")
    capture = {"process": "firefox", "title": f"{BADGERS} - Mozilla Firefox"}

    out = clipboard.infer_source(dict(capture))

    failure = "CrossRef search failed: Expecting value: line 1 column 1 (char 0)"
    assert out == {
        **NOTHING,
        "kind": "clipboard-from-web",
        "url": BROWSER_MISS["url"],
        "error": failure,
        "doi_evidence": (
            f"{BROWSER_MISS['evidence']}; fell back to {ZOTERO_MISS['evidence']}; {failure}"
        ),
    }

    # Positive control: the same capture, with CrossRef answering.
    stand_ins.crossref.answer = [CANDIDATE]

    out = clipboard.infer_source(dict(capture))

    assert out == {
        **NOTHING,
        "kind": "clipboard-from-web",
        "candidates": [CANDIDATE],
        "url": BROWSER_MISS["url"],
        "doi_evidence": (
            f"{BROWSER_MISS['evidence']}; fell back to {ZOTERO_MISS['evidence']}; {CROSSREF_CAVEAT}"
        ),
    }


def test_a_crashed_browser_lookup_is_an_error_and_the_fallback_still_runs(stand_ins):
    """A browser lookup that raises is "could not look" (`error`), and its
    reason opens the fallback's evidence the way a browser miss's reason does.
    Storing that reason under a misspelt key dropped it from the evidence, and
    survived.
    """
    stand_ins.browser.answer = sqlite3.DatabaseError("database disk image is malformed")
    stand_ins.library_page.answer = ZOTERO_MISS
    stand_ins.crossref.answer = [CANDIDATE]
    capture = {"process": "firefox", "title": f"{BADGERS} - Mozilla Firefox"}

    out = clipboard.infer_source(dict(capture))

    failure = "browser grounding failed: database disk image is malformed"
    assert out == {
        **NOTHING,
        "kind": "clipboard-from-web",
        "candidates": [CANDIDATE],
        "error": failure,
        "doi_evidence": f"{failure}; fell back to {ZOTERO_MISS['evidence']}; {CROSSREF_CAVEAT}",
    }

    # Positive control: the same capture, with the browser lookup answering.
    stand_ins.browser.answer = BROWSER_MISS

    out = clipboard.infer_source(dict(capture))

    assert out == {
        **NOTHING,
        "kind": "clipboard-from-web",
        "candidates": [CANDIDATE],
        "url": BROWSER_MISS["url"],
        "doi_evidence": (
            f"{BROWSER_MISS['evidence']}; fell back to {ZOTERO_MISS['evidence']}; {CROSSREF_CAVEAT}"
        ),
    }


# -------------------------------------------------------------- a PDF


def test_a_pdf_on_disk_is_read_for_its_doi_and_an_unreadable_one_is_an_error(
    stand_ins, monkeypatch
):
    """The route no test reached: the window title names a PDF that IS on disk.

    All twenty mutants on it survived -- the path, kind, DOI, evidence and
    grounding could each be dropped or blanked, and the PDF reader handed
    None. This is the route's boundary with the filesystem and the PDF
    library, so it runs on real files, found by the real `find` and read by
    real MuPDF; a stand-in for either would only restate what the test
    assumes of them.
    """
    good = stand_ins.pdf_dir / "good.pdf"
    _pdf(good, "Figures and their sources\nReceived 2025. https://doi.org/10.5555/figcite.19")
    work = {"title": ["Figures and their sources"]}
    monkeypatch.setattr(pdfgrab, "fetch_work", lambda doi: work)
    bad = stand_ins.pdf_dir / "bad.pdf"
    bad.write_bytes(b"%PDF-1.7 truncated garbage")

    out = clipboard.infer_source({"process": "SumatraPDF", "title": "good.pdf - SumatraPDF"})

    assert out == {
        **NOTHING,
        "kind": "clipboard-from-pdf",
        "doi": "10.5555/figcite.19",
        "doi_evidence": "text of page 1",
        "pdf": str(good),
        "grounded": True,
    }

    # A PDF that cannot be read is "could not look", not "looked and found no
    # DOI". How MuPDF words its refusal is MuPDF's business, so the wording is
    # taken from the same call `infer_source` makes and compared exactly.
    with pytest.raises(fitz.FileDataError) as unreadable:
        pdfgrab.discover_doi(bad)
    failure = f"could not read {bad}: {unreadable.value}"

    out = clipboard.infer_source({"process": "SumatraPDF", "title": "bad.pdf - SumatraPDF"})

    assert out == {
        **NOTHING,
        "kind": "clipboard-from-pdf",
        "doi_evidence": failure,
        "pdf": str(bad),
        "error": failure,
    }


def test_a_pdf_not_on_disk_is_looked_up_in_the_library_by_its_title(stand_ins):
    """A window title naming a PDF that is not on disk is looked up in the
    library, by the paper title a Zotero-style file name carries and through
    the plain resolver. Its `kind` was never checked: dropping it, None and a
    respelling all survived.
    """
    name = f"Rienstra et al. - 2025 - {ARF}.pdf"
    stand_ins.library.answer = ZOTERO_HIT

    out = clipboard.infer_source(
        {"process": "AcroRd32.exe", "title": f"{name} - Adobe Acrobat Reader"}
    )

    assert out == {
        **NOTHING,
        "kind": "clipboard-from-pdf",
        "doi": ZOTERO_HIT["doi"],
        "doi_evidence": (
            f"window title named '{name}' but no such file was found on disk; "
            f"{ZOTERO_HIT['evidence']}"
        ),
        "grounded": True,
    }
    assert stand_ins.library.calls == [((ARF,), {})]


# ------------------------------------------------------- an app with no rule


def test_the_library_decides_a_capture_from_an_app_with_no_rule(stand_ins):
    """An app with no rule of its own is looked up in the library by its window
    title, through the page-title resolver, since an unknown app's title has
    an app-name tail too. A hit makes the capture "clipboard-from-zotero"; a
    miss leaves it "unknown". None of that was checked: the kind, the note,
    the resolver and what it was asked could each change unnoticed.
    """
    hit_title = f"{ARF} - Notepad"
    stand_ins.library_page.answer = ZOTERO_HIT

    out = clipboard.infer_source({"process": "Notepad.exe", "title": hit_title})

    assert out == {
        **NOTHING,
        "kind": "clipboard-from-zotero",
        "doi": ZOTERO_HIT["doi"],
        "doi_evidence": (
            f"no rule for process 'notepad' with title '{hit_title}'; {ZOTERO_HIT['evidence']}"
        ),
        "grounded": True,
    }

    # A miss stays "unknown". The note quotes the first 80 characters of the
    # title; the library is asked with all of it.
    miss_title = (
        "Sequence-specific DNA binding by auxin response factors shapes the "
        "transcriptional landscape of plant development - Notepad"
    )
    stand_ins.library_page.answer = ZOTERO_MISS

    out = clipboard.infer_source({"process": "Notepad.exe", "title": miss_title})

    assert out == {
        **NOTHING,
        "doi_evidence": (
            "no rule for process 'notepad' with title 'Sequence-specific DNA binding by "
            "auxin response factors shapes the transcription'; " + ZOTERO_MISS["evidence"]
        ),
    }
    assert stand_ins.library_page.calls == [((hit_title,), {}), ((miss_title,), {})]


def test_a_capture_without_a_process_or_title_is_described_as_such(stand_ins):
    """A capture file with neither field, or with JSON nulls in both, reads as
    process '?' and title ''. Defaulting either field to other text, and
    writing other text for '?', survived.
    """
    stand_ins.library_page.answer = ZOTERO_MISS
    described = {
        **NOTHING,
        "doi_evidence": f"no rule for process '?' with title ''; {ZOTERO_MISS['evidence']}",
    }

    assert clipboard.infer_source({}) == described
    assert clipboard.infer_source({"process": None, "title": None}) == described

    # Positive control: '?' and '' stand for what is missing; they are not
    # printed whatever the capture says.
    assert clipboard.infer_source({"process": "notepad", "title": "x"}) == {
        **NOTHING,
        "doi_evidence": f"no rule for process 'notepad' with title 'x'; {ZOTERO_MISS['evidence']}",
    }
