"""`service._confirm_filed`: confirming a capture already in the manifest.

mutmut left 10 of its 56 mutants alive (issue #19). The tests before these
confirmed a filed capture by DOI through a stand-in `record_for` that took
any arguments, so what `record_for` was handed (`confirmed=True`, the note
when none is given, the own-work citation) went unread, as did each
refusal's message, the `own_work` default, and which manifest record an item
whose ref carries extra text addresses.

So `record_for` is replaced by a spy bound to the real function's signature:
every call is recorded as the complete set of arguments the real one would
receive, and a call the real one would refuse fails here too. Without a DOI
the spy runs the real `record_for` (it touches no network); with one it
returns the record the real one would build from those arguments, minus the
CrossRef fields, so no test here reaches the network. The manifest is the
real one, on this test's private store.
"""

from __future__ import annotations

import inspect

import pytest

from figcite import _actions, service, store
from figcite.provenance import Record
from figcite.service import ConfirmResult, PendingItem

SHA = "9d" * 32
DETAIL = {
    "clipboard_capture": {"process": "acrord32", "title": "Smith 2020.pdf"},
    "doi_evidence": "two DOIs on page 1",
    "candidates": [{"doi": "10.1/first"}, {"doi": "10.1/second"}],
}


@pytest.fixture
def calls(monkeypatch):
    real = _actions.record_for
    sig = inspect.signature(real)
    seen: list[dict] = []

    def spy(*a, **kw):
        bound = sig.bind(*a, **kw)
        bound.apply_defaults()
        seen.append(dict(bound.arguments))
        args = bound.arguments
        if not args["doi"]:
            return real(*a, **kw)
        return Record(
            doi=args["doi"],
            confirmed=args["confirmed"],
            source_kind=args["kind"],
            source_detail=args["detail"],
            note=args["note"],
        )

    monkeypatch.setattr(service, "record_for", spy)
    return seen


@pytest.fixture
def filed():
    rec = Record(
        sha256=SHA,
        dhash="5a" * 8,
        source_kind="clipboard",
        confirmed=False,
        captured_utc="2026-12-01T09:15:00Z",
        captured_local="2026-12-01 10:15:00",
        source_detail=DETAIL,
    )
    store.put(rec)
    return rec


def _call(**over):
    """The arguments `record_for` is handed when confirming SHA, by default."""
    return {
        "doi": None,
        "cite": None,
        "url": None,
        "confirmed": True,
        "kind": "clipboard",
        "detail": DETAIL,
        "adapted_from": None,
        "note": "",
        **over,
    }


def _assert_filed_as(result, *, doi, citation, note=""):
    """The returned record, and the manifest's newest record for SHA, are
    the confirmation, carrying the capture's own hashes and timestamps."""
    assert type(result) is ConfirmResult
    assert result.path is None
    rec = result.record
    assert (rec.sha256, rec.dhash) == (SHA, "5a" * 8)
    assert (rec.captured_utc, rec.captured_local) == (
        "2026-12-01T09:15:00Z",
        "2026-12-01 10:15:00",
    )
    assert (rec.doi, rec.citation, rec.confirmed, rec.note) == (doi, citation, True, note)
    assert store.get(SHA) == rec


def test_a_citation_confirms_it_and_record_for_is_told_so(filed, calls):
    result = service.confirm(f"filed:{SHA}", cite="Okafor & Lindqvist 2019")

    assert calls == [_call(cite="Okafor & Lindqvist 2019")]
    _assert_filed_as(result, doi=None, citation="Okafor & Lindqvist 2019")


def test_own_work_confirms_it_as_this_work(filed, calls):
    result = service.confirm(f"filed:{SHA}", own_work=True, note="my plot")

    assert calls == [_call(cite="This work", note="my plot")]
    _assert_filed_as(result, doi=None, citation="This work", note="my plot")


def test_a_pick_confirms_the_candidate_the_item_shows(filed, calls):
    result = service.confirm(f"filed:{SHA}", pick=1, adapted_from="10.1/orig")

    assert calls == [_call(doi="10.1/second", adapted_from="10.1/orig")]
    _assert_filed_as(result, doi="10.1/second", citation="")


def test_a_pick_with_no_such_candidate_is_refused_by_name(filed, calls):
    for pick in (2, -3):
        with pytest.raises(KeyError) as e:
            service.confirm(f"filed:{SHA}", pick=pick)
        assert e.value.args == (f"no candidate {pick} on filed:{SHA}",)
    assert calls == []
    assert store.get(SHA).confirmed is False

    # Positive control: the last candidate there is, by either index.
    service.confirm(f"filed:{SHA}", pick=-1)
    assert calls == [_call(doi="10.1/second")]


def test_nothing_to_confirm_with_is_refused_by_name(filed, calls):
    for kwargs in ({}, {"doi": ""}, {"cite": ""}):
        with pytest.raises(ValueError) as e:
            service.confirm(f"filed:{SHA}", **kwargs)
        assert e.value.args == ("a filed capture needs doi=, pick=, cite=, or own_work=True",)
    assert calls == []
    assert store.get(SHA).confirmed is False

    _assert_filed_as(
        service.confirm(f"filed:{SHA}", doi="10.1/typed"), doi="10.1/typed", citation=""
    )
    assert calls == [_call(doi="10.1/typed")]


def _item(ref):
    return PendingItem(ref=ref, kind="filed", context="", candidates=DETAIL["candidates"])


def test_own_work_is_off_unless_asked_for(filed, calls):
    """Called as `confirm` would without `own_work`: a typed DOI is just that
    DOI, and no selector at all is refused rather than read as "mine"."""
    with pytest.raises(ValueError) as e:
        service._confirm_filed(_item(f"filed:{SHA}"), doi=None, adapted_from=None, note=None)
    assert e.value.args == ("a filed capture needs doi=, pick=, cite=, or own_work=True",)
    assert calls == []

    result = service._confirm_filed(
        _item(f"filed:{SHA}"), doi="10.1/typed", adapted_from=None, note=None
    )
    assert calls == [_call(doi="10.1/typed")]
    _assert_filed_as(result, doi="10.1/typed", citation="")


@pytest.mark.parametrize(
    "ref",
    [
        f"filed:{SHA}:x",  # a split at every colon reads SHA out of this
        f"filed:filed:{SHA}",  # a split at the last colon reads SHA out of this
    ],
)
def test_an_item_whose_ref_carries_more_than_the_sha_names_nothing(filed, calls, ref):
    with pytest.raises(KeyError) as e:
        service._confirm_filed(_item(ref), doi="10.1/typed", adapted_from=None, note=None)
    assert e.value.args == (f"no filed record {ref!r}",)
    assert calls == []
    assert store.get(SHA).confirmed is False

    result = service._confirm_filed(
        _item(f"filed:{SHA}"), doi="10.1/typed", adapted_from=None, note=None
    )
    _assert_filed_as(result, doi="10.1/typed", citation="")
