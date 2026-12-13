"""`clipboard._infer_from_open_tabs`: a screenshot tool's snip, answered from the open tabs.

Under Win+Shift+S the window in front is the snipping tool, so its title says
nothing about the source; the papers open in the browser are the shortlist.
The answer never grounds and never sets a DOI, and "could not read the
session store" must read differently from "read it and found nothing".

Issue #19: the nightly mutation run left 3 of its 29 mutants alive, all on
the evidence written when the session store cannot be read: its test checked
that `error` named the store, and never read `doi_evidence`. Each route here
compares the whole answer.
"""

from __future__ import annotations

import pytest

from figcite import clipboard, session_tabs

TAB = {
    "doi": "10.1016/j.celrep.2026.117555",
    "title": "A conserved ARF-DNA interface",
    "url": "https://www.cell.com/cell-reports/fulltext/S2211-1247(26)00555-5",
    "source": "open tab",
}
WHY = (
    "'snippingtool' held focus at the snip, so the window title names the "
    "capture tool and not the source"
)


def _blank():
    return {
        "kind": "unknown",
        "doi": None,
        "doi_evidence": "",
        "candidates": [],
        "pdf": None,
        "url": None,
        "grounded": False,
        "error": None,
    }


def _tabs(monkeypatch, answer):
    calls = []

    def tab_candidates(*args, **kwargs):
        calls.append((args, kwargs))
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(session_tabs, "tab_candidates", tab_candidates)
    return calls


def test_an_unreadable_session_store_is_an_error_and_says_so_in_the_evidence(monkeypatch):
    calls = _tabs(monkeypatch, OSError("session store is being rewritten"))
    out = _blank()

    got = clipboard._infer_from_open_tabs(out, "snippingtool")

    error = "could not read the browser session store: session store is being rewritten"
    assert got is out
    assert got == {
        **_blank(),
        "kind": "clipboard-from-capture-tool",
        "error": error,
        "doi_evidence": f"{WHY}; {error}",
    }
    assert calls == [((), {})]

    # Positive control: the same snip, once the store reads, is no error.
    _tabs(monkeypatch, [TAB])
    assert clipboard._infer_from_open_tabs(_blank(), "snippingtool")["error"] is None


@pytest.mark.parametrize(
    "tabs, evidence",
    [
        (
            [TAB, {**TAB, "doi": "10.1038/s41586-026-01234-5"}],
            f"{WHY}. These are the 2 open browser tab(s) with a resolvable DOI -- "
            "which one was on screen is a guess, so pick one.",
        ),
        (
            [TAB],
            f"{WHY}. These are the 1 open browser tab(s) with a resolvable DOI -- "
            "which one was on screen is a guess, so pick one.",
        ),
        ([], f"{WHY}; no open browser tab has a resolvable DOI"),
    ],
)
def test_the_open_tabs_are_the_candidates_and_never_a_grounded_doi(monkeypatch, tabs, evidence):
    """A readable store is no error, whatever it holds."""
    calls = _tabs(monkeypatch, tabs)

    got = clipboard._infer_from_open_tabs(_blank(), "snippingtool")

    assert got == {
        **_blank(),
        "kind": "clipboard-from-capture-tool",
        "candidates": tabs,
        "doi_evidence": evidence,
    }
    assert calls == [((), {})]
