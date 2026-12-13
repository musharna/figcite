"""`service.pending_items`: the queue both front ends draw, compared whole.

mutmut run on the function left 19 of its 152 mutants alive (issue #19 lists
the nightly run's). The tests before these read a few fields of one item:
none read `grounded` of a staged capture, `note` of a filed capture whose
note repeats its evidence, or the short name (`cli_ref`) of a third staged
capture, so a grounded capture listed as a guess, a note of `None` and a
numbering of 0, 1, 1 all passed.

So each test here compares the complete list of `PendingItem`s, every field,
against literal values, over a queue holding two filed and three staged
captures that between them leave every optional field set and unset.
"""

from __future__ import annotations

import json

from PIL import Image

from figcite import service, store
from figcite.provenance import Record
from figcite.service import PendingItem

SHA_A = "a1" * 32
SHA_B = "b2" * 32


def _stage(staging, name, pending):
    png = staging / f"{name}.png"
    Image.new("RGB", (4, 3), (10, 20, 30)).save(png)
    if pending is not None:
        (staging / f"{name}.pending.json").write_text(
            json.dumps({"png": str(png), **pending}), encoding="utf-8"
        )
    return png


def _queue(tmp_path, monkeypatch):
    """Two filed captures and three staged ones, every optional field covered."""
    # Filed, its note the same sentence as its evidence bar the whitespace: the
    # card must print it once, so `note` reads "" (not None, not the sentence).
    store.put(
        Record(
            sha256=SHA_A,
            dhash="0f" * 8,
            source_kind="clipboard",
            confirmed=False,
            captured_local="2026-12-01 09:15:00",
            note="  no DOI on the page  ",
            source_detail={
                "clipboard_capture": {"process": "firefox", "width": 640, "height": 480},
                "doi_evidence": "no DOI on the page",
                "candidates": [{"doi": "10.1/cand-a", "title": "Cand A"}],
            },
        )
    )
    # Filed, a note of its own and nothing else recorded.
    store.put(
        Record(
            sha256=SHA_B,
            dhash="f0" * 8,
            source_kind="clipboard",
            confirmed=False,
            note="watcher stopped mid-capture",
            source_detail={},
        )
    )

    staging = tmp_path / "staging"
    staging.mkdir()
    # Grounded, every inference field set.
    _stage(
        staging,
        "clip-1",
        {
            "capture": {
                "process": "acrord32",
                "title": "Smith 2020.pdf",
                "when": "2026-12-01T10:00",
                "width": 800,
                "height": 600,
            },
            "inference": {
                "kind": "pdf",
                "doi": "10.1234/grounded.1",
                "doi_evidence": "DOI printed on page 1",
                "grounded": True,
                "candidates": [{"doi": "10.1234/grounded.1"}],
                "error": None,
            },
        },
    )
    # A guess: a DOI, no `grounded` key at all, and a lookup error.
    _stage(
        staging,
        "clip-2",
        {
            "capture": {"process": "firefox"},
            "inference": {"doi": "10.9/guess", "error": "CrossRef unreachable"},
        },
    )
    # A capture with no pending.json: the watcher saw it but never enriched it.
    _stage(staging, "clip-3", None)
    monkeypatch.setattr(service.clipboard, "staging_dirs", lambda: (None, staging))
    return staging


FILED_A = PendingItem(
    ref=f"filed:{SHA_A}",
    kind="filed",
    context="captured from firefox — 2026-12-01 09:15:00",
    width=640,
    height=480,
    doi=None,
    doi_evidence="no DOI on the page",
    grounded=False,
    candidates=[{"doi": "10.1/cand-a", "title": "Cand A"}],
    error=None,
    note="",
    cli_ref="m0",
)
FILED_B = PendingItem(
    ref=f"filed:{SHA_B}",
    kind="filed",
    context="",
    width=None,
    height=None,
    doi=None,
    doi_evidence="",
    grounded=False,
    candidates=[],
    error=None,
    note="watcher stopped mid-capture",
    cli_ref="m1",
)
STAGED_1 = PendingItem(
    ref="staged:clip-1.png",
    kind="staged",
    context="acrord32 - Smith 2020.pdf - 2026-12-01T10:00",
    width=800,
    height=600,
    doi="10.1234/grounded.1",
    doi_evidence="DOI printed on page 1",
    grounded=True,
    candidates=[{"doi": "10.1234/grounded.1"}],
    error=None,
    note="",
    cli_ref="0",
)
STAGED_2 = PendingItem(
    ref="staged:clip-2.png",
    kind="staged",
    context="firefox",
    width=None,
    height=None,
    doi="10.9/guess",
    doi_evidence="",
    grounded=False,
    candidates=[],
    error="CrossRef unreachable",
    note="",
    cli_ref="1",
)
STAGED_3 = PendingItem(
    ref="staged:clip-3.png",
    kind="staged",
    context="",
    width=None,
    height=None,
    doi=None,
    doi_evidence="",
    grounded=False,
    candidates=[],
    error=None,
    note="",
    cli_ref="2",
)


def _same(got, want):
    """Dataclass `==`, plus the types it cannot see (`1 == True`, `"" == ""`
    whatever the type of an unset note)."""
    assert got == want
    for g, w in zip(got, want):
        assert type(g.grounded) is bool, (g.ref, g.grounded)
        assert type(g.note) is type(w.note), (g.ref, g.note)


def test_the_whole_queue_reads_back_field_for_field(tmp_path, monkeypatch):
    _queue(tmp_path, monkeypatch)

    _same(service.pending_items(), [FILED_A, FILED_B, STAGED_1, STAGED_2, STAGED_3])


def test_skipping_moves_an_item_back_and_renumbers_behind_it(tmp_path, monkeypatch):
    """The short names are assigned after the skip sort, per kind, from 0.

    Skipping the first staged capture moves it behind the other two, and the
    two that move up take the names 0 and 1; a filed skip renumbers the filed
    side only.
    """
    _queue(tmp_path, monkeypatch)
    service.skip("staged:clip-1.png")
    service.skip(f"filed:{SHA_A}")

    def renamed(item, cli_ref):
        return PendingItem(**{**item.__dict__, "cli_ref": cli_ref})

    _same(
        service.pending_items(),
        [
            renamed(FILED_B, "m0"),
            renamed(STAGED_2, "0"),
            renamed(STAGED_3, "1"),
            renamed(FILED_A, "m1"),
            renamed(STAGED_1, "2"),
        ],
    )


def test_a_filed_note_that_differs_from_its_evidence_is_kept(tmp_path, monkeypatch):
    """Positive control for the de-duplication above: only a repeat is dropped."""
    store.put(
        Record(
            sha256=SHA_A,
            dhash="0f" * 8,
            source_kind="clipboard",
            confirmed=False,
            note="dhash too smooth",
            source_detail={"doi_evidence": "no DOI on the page"},
        )
    )
    monkeypatch.setattr(service.clipboard, "staging_dirs", lambda: (None, tmp_path / "none"))

    (item,) = service.pending_items()
    assert (item.note, item.doi_evidence) == ("dhash too smooth", "no DOI on the page")
