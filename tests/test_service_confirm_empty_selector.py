"""`service.confirm` with a selector that is there but says nothing.

Controller Ruling 4 refuses a staged confirm with nothing to cite, because
filing it deletes the pending.json holding the candidates, the inference kind
and the error field -- the only copy of them. The guard tested
`doi is None and cite is None`, so an EMPTY string passed it: `--doi ""`, a
picked candidate whose DOI is "", or an inference that wrote "" all filed
the capture as an uncited record and deleted its candidates. The filed path
refused "" but took a citation of blanks as a confirmed citation.

Each refusal below is checked in the same test as the confirm that succeeds
on the same capture.
"""

from __future__ import annotations

import json

import pytest
from PIL import Image

from figcite import service, store
from figcite.provenance import Record, now_stamps

SHA = "5e" * 32
NOTHING = "nothing to confirm with: pass doi=, pick=, cite=, or own_work=True"


def _stage(tmp_path, monkeypatch, inference, name="clip-1"):
    staging = tmp_path / "staging"
    staging.mkdir(exist_ok=True)
    png = staging / f"{name}.png"
    Image.new("RGB", (4, 4), (30, 90, 140)).save(png)
    (staging / f"{name}.pending.json").write_text(
        json.dumps({"png": str(png), "capture": {"process": "firefox"}, "inference": inference}),
        encoding="utf-8",
    )
    monkeypatch.setattr(service.clipboard, "staging_dirs", lambda: (None, staging))
    return png


def _record_for_spy(monkeypatch):
    """`record_for` without CrossRef, recording each (doi, cite) asked for."""
    calls: list[tuple] = []

    def fake(doi, cite, url, *, confirmed, kind, detail, adapted_from=None, note=""):
        calls.append((doi, cite))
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
    "kwargs, inference",
    [
        ({"doi": ""}, {"candidates": [{"doi": "10.1/kept"}]}),
        ({"doi": "  "}, {"candidates": [{"doi": "10.1/kept"}]}),
        ({"cite": ""}, {"candidates": [{"doi": "10.1/kept"}]}),
        ({"cite": "   "}, {"candidates": [{"doi": "10.1/kept"}]}),
        ({"pick": 0}, {"candidates": [{"doi": ""}, {"doi": "10.1/kept"}]}),
        ({}, {"doi": "", "grounded": True, "candidates": [{"doi": "10.1/kept"}]}),
    ],
    ids=[
        "doi-empty",
        "doi-blank",
        "cite-empty",
        "cite-blank",
        "picked-candidate-empty",
        "inferred-empty",
    ],
)
def test_an_empty_selector_files_nothing_and_keeps_the_candidates(
    tmp_path, monkeypatch, kwargs, inference
):
    calls = _record_for_spy(monkeypatch)
    png = _stage(tmp_path, monkeypatch, inference)
    pending = png.with_name("clip-1.pending.json")

    with pytest.raises(ValueError) as e:
        service.confirm("staged:clip-1.png", **kwargs)
    assert e.value.args == (NOTHING,)
    assert calls == []
    assert pending.is_file() and png.is_file()
    assert store.all_records() == {}

    # Positive control: the same capture, confirmed with a real DOI, files.
    res = service.confirm("staged:clip-1.png", doi="10.1/kept")
    assert calls == [("10.1/kept", None)]
    assert res.record.doi == "10.1/kept" and res.path.is_file()
    assert not pending.exists()


def test_a_blank_citation_does_not_confirm_a_filed_capture(monkeypatch):
    """The filed path refused "" but stored "   " as a CONFIRMED record
    whose citation prints as nothing on a slide."""
    calls = _record_for_spy(monkeypatch)
    store.put(Record(sha256=SHA, source_kind="clipboard", source_detail={}))

    for blank in ({"cite": "  \t "}, {"doi": " "}):
        with pytest.raises(ValueError) as e:
            service.confirm(f"filed:{SHA}", **blank)
        assert e.value.args == ("a filed capture needs doi=, pick=, cite=, or own_work=True",)
    assert calls == [] and store.get(SHA).confirmed is False

    res = service.confirm(f"filed:{SHA}", cite="Okafor 2019")
    assert calls == [(None, "Okafor 2019")]
    assert store.get(SHA).citation == "Okafor 2019" and res.record.confirmed
