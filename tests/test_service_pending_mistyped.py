"""One capture holding a value of the wrong type costs only itself.

`Record.source_detail` is free-form (any JSON object round-trips through
`Record.from_dict`), and a pending.json is JSON the watcher wrote, so either
can hold any type under the keys `pending_items` reads. One such record or
capture raised AttributeError or TypeError out of `pending_items`, which
emptied the queue in both front ends and failed every `confirm`, since that
looks its ref up through the same list. A value of the wrong type now reads
as absent -- the rule `Record.context_line` already follows (issue #11) --
and every test here lists a well-formed item beside the bad one and checks
it is read whole.

`grounded` is the one field where reading a wrong type as truthy is worse
than a crash: it licenses a confirm of a DOI no human typed, and
`bool("false")` is True.
"""

from __future__ import annotations

import json

import pytest
from PIL import Image

from figcite import service, store
from figcite.provenance import Record, now_stamps

SHA = "5e" * 32
GOOD = "9a" * 32


def _stage(tmp_path, monkeypatch, inference, name="clip-1", capture=None):
    staging = tmp_path / "staging"
    staging.mkdir(exist_ok=True)
    png = staging / f"{name}.png"
    Image.new("RGB", (4, 4), (30, 90, 140)).save(png)
    (staging / f"{name}.pending.json").write_text(
        json.dumps(
            {
                "png": str(png),
                "capture": {"process": "firefox"} if capture is None else capture,
                "inference": inference,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(service.clipboard, "staging_dirs", lambda: (None, staging))
    return png


def _record_for_spy(monkeypatch):
    calls: list[tuple] = []

    def fake(doi, cite, url, *, confirmed, kind, detail, adapted_from=None, note=""):
        calls.append((doi, cite, detail))
        u, loc = now_stamps()
        return Record(
            doi=doi,
            citation=cite or "",
            source_kind=kind,
            source_detail=detail,
            captured_utc=u,
            captured_local=loc,
            confirmed=confirmed,
        )

    monkeypatch.setattr(service, "record_for", fake)
    return calls


@pytest.mark.parametrize(
    "detail",
    [
        {"clipboard_capture": 1},
        {"clipboard_capture": ["w", 3]},
        {"candidates": 5},
        {"candidates": {"doi": "10.1/x"}},
        {"candidates": ["10.1/x", None]},
        {"doi_evidence": 7},
        {"clipboard_capture": {"width": "wide", "height": True}},
    ],
)
def test_a_filed_record_with_a_mistyped_detail_costs_only_itself(detail):
    store.put(
        Record(
            sha256=GOOD,
            source_kind="clipboard",
            source_detail={
                "clipboard_capture": {"width": 640, "height": 480},
                "doi_evidence": "no DOI on screen",
                "candidates": [{"doi": "10.1/tab"}],
            },
        )
    )
    store.put(Record(sha256=SHA, source_kind="clipboard", source_detail=detail))

    items = {i.ref: i for i in service.pending_items()}

    assert set(items) == {f"filed:{GOOD}", f"filed:{SHA}"}
    bad = items[f"filed:{SHA}"]
    assert (bad.width, bad.height, bad.doi_evidence, bad.candidates) == (None, None, "", [])
    ok = items[f"filed:{GOOD}"]
    assert (ok.width, ok.height, ok.doi_evidence, ok.candidates) == (
        640,
        480,
        "no DOI on screen",
        [{"doi": "10.1/tab"}],
    )


def test_a_candidate_is_picked_by_the_number_it_is_shown_under(monkeypatch):
    """Dropping a non-object candidate renumbers the rest, so `pick` must
    count in the list the item shows, not the raw one."""
    calls = _record_for_spy(monkeypatch)
    store.put(
        Record(
            sha256=SHA,
            source_kind="clipboard",
            source_detail={"candidates": ["junk", {"doi": "10.1/shown-first"}]},
        )
    )
    (item,) = service.pending_items()
    assert item.candidates == [{"doi": "10.1/shown-first"}]

    assert service.confirm(f"filed:{SHA}", pick=0).record.doi == "10.1/shown-first"
    assert [c[:2] for c in calls] == [("10.1/shown-first", None)]


def test_a_staged_capture_with_a_mistyped_field_costs_only_itself(tmp_path, monkeypatch):
    """Fields of the wrong type inside a well-formed pending.json read as
    absent here. A `capture` or `inference` that is not an object at all is
    refused one layer down, by `clipboard.list_pending`, which lists that
    capture as unenriched; clip-3 checks it is still listed, not lost."""
    _stage(tmp_path, monkeypatch, {"doi": "10.1/good", "grounded": True}, name="clip-1")
    _stage(
        tmp_path,
        monkeypatch,
        {"candidates": 5, "doi_evidence": 3, "error": ["x"], "doi": 9},
        name="clip-2",
        capture={"width": "wide", "height": True},
    )
    _stage(tmp_path, monkeypatch, "not an object", name="clip-3", capture={"title": "T"})

    items = {i.ref: i for i in service.pending_items()}

    assert set(items) == {"staged:clip-1.png", "staged:clip-2.png", "staged:clip-3.png"}
    two = items["staged:clip-2.png"]
    assert (two.width, two.height, two.doi, two.doi_evidence, two.candidates, two.error) == (
        None,
        None,
        None,
        "",
        [],
        None,
    )
    three = items["staged:clip-3.png"]
    assert (three.context, three.candidates, three.doi) == ("", [], None)
    one = items["staged:clip-1.png"]
    assert (one.context, one.doi, one.grounded) == ("firefox", "10.1/good", True)


def test_a_staged_capture_with_mistyped_fields_still_confirms(tmp_path, monkeypatch):
    """Its ref is found through `pending_items`, so before the fix it could
    not be confirmed at all; the record keeps only what was well formed."""
    calls = _record_for_spy(monkeypatch)
    png = _stage(
        tmp_path,
        monkeypatch,
        {"candidates": ["junk", {"doi": "10.1/c"}], "kind": 4, "doi_evidence": None},
        capture={"process": "firefox"},
    )

    res = service.confirm("staged:clip-1.png", pick=0)

    assert res.record.doi == "10.1/c" and not png.exists()
    assert calls[0][2] == {
        "clipboard_capture": {"process": "firefox"},
        "inference_kind": "",
        "doi_evidence": "",
    }


def test_a_null_capture_or_inference_reads_as_empty(tmp_path, monkeypatch):
    """`clipboard.list_pending` admits null for both (read as empty); here is
    where that reading happens."""
    staging = tmp_path / "staging"
    staging.mkdir()
    Image.new("RGB", (4, 4)).save(staging / "clip-1.png")
    (staging / "clip-1.pending.json").write_text(
        json.dumps({"png": str(staging / "clip-1.png"), "capture": None, "inference": None}),
        encoding="utf-8",
    )
    monkeypatch.setattr(service.clipboard, "staging_dirs", lambda: (None, staging))

    (item,) = service.pending_items()
    assert (item.ref, item.context, item.doi, item.candidates) == (
        "staged:clip-1.png",
        "",
        None,
        [],
    )
    with pytest.raises(ValueError):
        service.confirm("staged:clip-1.png")


def test_only_a_json_true_grounds_a_staged_doi(tmp_path, monkeypatch):
    calls = _record_for_spy(monkeypatch)
    _stage(tmp_path, monkeypatch, {"doi": "10.1/guess", "grounded": "false"})

    (item,) = service.pending_items()
    assert item.grounded is False
    with pytest.raises(service.NotGrounded):
        service.confirm("staged:clip-1.png")
    assert calls == []

    # Positive control: a real JSON true is still evidence.
    _stage(tmp_path, monkeypatch, {"doi": "10.1/real", "grounded": True})
    (item,) = service.pending_items()
    assert item.grounded is True
    assert service.confirm("staged:clip-1.png").record.doi == "10.1/real"
