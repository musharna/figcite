"""`clipboard._context_record`: the unconfirmed record a capture with no citation is filed under.

It carries what was seen at the snip -- the app, the window, the URL, when --
and a note saying why there is no citation, cut at 400 characters so a long
exception message or evidence string cannot swell every manifest line.

Issue #19: the nightly mutation run left 2 of its 40 mutants alive. One drops
`confirmed=False`, which is the field's default (equivalent). The other cuts
the note at 401: no test handed it a note longer than 400 characters. The
records here are compared whole, with the clock stood in.
"""

from __future__ import annotations

import pytest

from figcite import clipboard, provenance
from figcite.provenance import Record

NOW = ("2026-12-09T10:11:12+00:00", "2026-12-09T11:11:12+01:00")


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(provenance, "now_stamps", lambda: NOW)


def _detail(capture):
    return {"clipboard_capture": capture, "inference_kind": "unknown", "candidates": []}


@pytest.mark.parametrize("length", [399, 400, 401, 450])
def test_the_note_is_cut_at_400_characters(length):
    evidence = ("no rule for process 'acrord32' with title " + "x" * 500)[:length]
    note = ("citation lookup failed: " + "y" * 500)[:length]
    detail = _detail({"captured_local": "2026-12-09T09:00:00-05:00"})
    inf = {"url": "https://example.org/paper", "doi_evidence": evidence}

    from_evidence = clipboard._context_record(detail, inf)
    from_note = clipboard._context_record(detail, inf, note=note)

    expected = dict(
        url="https://example.org/paper",
        source_kind="clipboard",
        source_detail=detail,
        captured_utc=NOW[0],
        captured_local="2026-12-09T09:00:00-05:00",
        confirmed=False,
    )
    assert from_evidence == Record(**expected, note=evidence[:400])
    assert from_note == Record(**expected, note=note[:400])
    assert len(from_note.note) == min(length, 400)


def test_with_nothing_known_the_clock_supplies_the_local_time_and_the_note_is_empty():
    rec = clipboard._context_record({"clipboard_capture": None}, {})
    assert rec == Record(
        url=None,
        source_kind="clipboard",
        source_detail={"clipboard_capture": None},
        captured_utc=NOW[0],
        captured_local=NOW[1],
        confirmed=False,
        note="",
    )
