"""`figcite._actions`, compared whole: the slug, the library path, the filing
and the Record every capture path builds.

Issue #19: the nightly mutation run left `library_dest` 7, `slug` 6 and
`record_for` 1 mutant alive. The tests that reached this module stubbed
`record_for` out, or read a library path back only through the name the
code under test had just built, so no slug of a title with capitals, a
leading `X` or 61 characters, no file name of a record with no DOI, no
citation, no capture time or a source with no suffix, and no Record of the
manual arm was compared with a value written down.

Each function is driven over the real `store` (pointed at `tmp_path`) and
the real `provenance.embed`; `record_for`'s DOI arm is driven once through a
stand-in bound to `record_from_doi`'s real signature, and once through the
real `record_from_doi`, `fetch_work` and `throttled_get` with the network
replaced at `requests`' transport adapter. 10.5555 is CrossRef's example
prefix.
"""

from __future__ import annotations

import http
import inspect
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import requests
from PIL import Image
from requests.adapters import HTTPAdapter

from figcite import _actions, crossref, store
from figcite.provenance import Record, read_embedded, sha256_bytes

STAMPS = ("2026-12-09T15:04:05+00:00", "2026-12-09T10:04:05-05:00")


@pytest.fixture
def library(monkeypatch, tmp_path):
    """The real store, in a folder of this test's own that does not exist yet."""
    home = tmp_path / "home"
    monkeypatch.setattr(store, "DATA_DIR", home)
    monkeypatch.setattr(store, "MANIFEST", home / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", home / "staging")
    monkeypatch.setattr(store, "LIBRARY", tmp_path / "lib")
    return tmp_path / "lib"


# ---------------------------------------------------------------- slug


@pytest.mark.parametrize(
    "text, want",
    [
        # Every run of characters outside [A-Za-z0-9._-] is one hyphen, and
        # capitals and lower case both stay.
        ("Smith & Jones: Fig 2/b?", "Smith-Jones-Fig-2-b"),
        ("10.5555/ABC.def_g-1", "10.5555-ABC.def_g-1"),
        # Hyphens at either end go, and only hyphens: an `X` is a letter.
        ("--Xenopus  laevis--", "Xenopus-laevis"),
        ("X-ray (X)", "X-ray-X"),
        # Nothing usable, or nothing at all, is "image".
        ("Müller", "M-ller"),
        ("ÄÖÜ", "image"),
        ("---", "image"),
        ("", "image"),
        (None, "image"),
    ],
)
def test_slug_keeps_the_safe_characters_and_joins_the_rest_with_one_hyphen(text, want):
    assert _actions.slug(text) == want


def test_slug_cuts_at_sixty_characters_unless_told_otherwise():
    """Called with no length, the cut is 60; a length passed is the cut."""
    assert _actions.slug("a" * 59 + "bcd") == "a" * 59 + "b"
    assert _actions.slug("a" * 60) == "a" * 60
    assert _actions.slug("abcdef", 3) == "abc"
    # The cut comes after the ends are trimmed, and a cut that leaves
    # nothing is still "image".
    assert _actions.slug("--abcdef", 2) == "ab"
    assert _actions.slug("abc", 0) == "image"


# ---------------------------------------------------------------- library_dest


def _rec(**kw: Any) -> Record:
    return Record(**kw)


@pytest.mark.parametrize(
    "rec, src, want",
    [
        # The DOI names the file even when there is a citation too.
        (
            _rec(
                doi="10.5555/Fig.2020",
                short_cite="Harris et al. 2020",
                captured_local=STAMPS[1],
            ),
            "capture.PNG",
            "10.5555-Fig.2020--20261209T100405.png",
        ),
        # No DOI: the short citation.
        (
            _rec(short_cite="Harris et al. 2020", captured_local=STAMPS[1]),
            "capture.Jpg",
            "Harris-et-al.-2020--20261209T100405.jpg",
        ),
        # Neither: the source file's own stem.
        (
            _rec(captured_local=STAMPS[1]),
            "clip 7.jpeg",
            "clip-7--20261209T100405.jpeg",
        ),
        # The offset east of UTC is cut off with the rest, its `+` included
        # (west of UTC, its `-` would go with the date's hyphens anyway).
        (
            _rec(short_cite="Lee 2019", captured_local="2026-12-09T16:04:05+01:00"),
            "a.png",
            "Lee-2019--20261209T160405.png",
        ),
        # No capture time: "na". No suffix: ".png".
        (_rec(short_cite="Lee 2019"), "clip", "Lee-2019--na.png"),
        # A capture time without seconds is cut short, not padded.
        (
            _rec(short_cite="Lee 2019", captured_local="2026-12-09T10:04"),
            "a.gif",
            "Lee-2019--20261209T1004.gif",
        ),
    ],
)
def test_library_dest_names_the_file_from_the_record(library, rec, src, want):
    got = _actions.library_dest(rec, Path(src))
    assert got == library / want
    # The folders the file goes into exist once the name is handed out.
    assert library.is_dir() and store.STAGING.is_dir() and store.DATA_DIR.is_dir()


# ---------------------------------------------------------------- finalize


def _png(path: Path, colour=(200, 30, 30)) -> Path:
    Image.new("RGB", (24, 16), colour).save(path, "PNG")
    return path


def _manifest() -> list[dict]:
    return [json.loads(line) for line in store.MANIFEST.read_text(encoding="utf-8").splitlines()]


def test_finalize_files_into_the_library_and_records_the_written_bytes(library, tmp_path):
    src = _png(tmp_path / "capture.png")
    rec = Record(doi="10.5555/fin", short_cite="Fin 2020", captured_local=STAMPS[1])

    got = _actions.finalize(src, rec, None)

    assert got == library / "10.5555-fin--20261209T100405.png"
    blob = got.read_bytes()
    assert rec.sha256 == sha256_bytes(blob)
    # The chunk is written before the output's own hashes exist, so those
    # two fields are the only ones that may differ from the record filed.
    assert replace(read_embedded(blob), sha256="", dhash="") == Record(
        doi="10.5555/fin", short_cite="Fin 2020", captured_local=STAMPS[1]
    )
    assert _manifest() == [json.loads(rec.to_json())]
    assert Path(str(got) + ".figcite.json").read_text(encoding="utf-8") == rec.to_json()
    # The source is left as it was.
    assert src.read_bytes() != blob and Image.open(src).size == (24, 16)


def test_finalize_writes_to_out_when_given_and_nothing_to_the_library(library, tmp_path):
    src = _png(tmp_path / "capture.png")
    out = tmp_path / "elsewhere" / "mine.png"
    out.parent.mkdir()
    rec = Record(short_cite="Out 2021", captured_local=STAMPS[1])

    got = _actions.finalize(src, rec, str(out))

    assert got == out
    assert rec.sha256 == sha256_bytes(out.read_bytes())
    assert _manifest() == [json.loads(rec.to_json())]
    assert list(library.iterdir()) == []


# ---------------------------------------------------------------- record_for


@pytest.fixture
def stamps(monkeypatch):
    monkeypatch.setattr(_actions, "now_stamps", lambda: STAMPS)


LONG = "Harris, C. R. et al. (2020) Array programming with NumPy. Nature."


@pytest.mark.parametrize(
    "cite, url, citation, short, confirmed",
    [
        # A citation over 40 characters: the short form is its first 40.
        (LONG, None, LONG, LONG[:40], True),
        # A URL alone confirms the record, with no citation at all.
        (None, "https://example.org/fig", "", "", True),
        # Neither: an unconfirmed record that says nothing it was not told.
        (None, None, "", "", False),
        # Exactly 40 characters stays whole.
        ("C" * 40, None, "C" * 40, "C" * 40, True),
    ],
)
def test_record_for_without_a_doi_is_exactly_what_it_was_told(
    stamps, cite, url, citation, short, confirmed
):
    """`confirmed` is ignored on this arm: a citation or URL a person typed is
    the confirmation, and with neither there is nothing to confirm."""
    detail = {"original_file": "/x/capture.png"}

    got = _actions.record_for(
        None, cite, url, confirmed=not confirmed, kind="manual", detail=detail
    )

    assert got == Record(
        citation=citation,
        short_cite=short,
        url=url,
        source_kind="manual",
        source_detail={"original_file": "/x/capture.png"},
        captured_utc=STAMPS[0],
        captured_local=STAMPS[1],
        confirmed=confirmed,
    )
    assert got.confirmed is confirmed
    assert got.source_detail is detail
    # Neither optional field was passed, so neither is set.
    assert got.adapted_from is None and got.note == ""


def test_record_for_with_a_doi_hands_every_argument_to_record_from_doi(monkeypatch):
    real = inspect.signature(crossref.record_from_doi)
    calls: list[tuple] = []
    made: list[Record] = []

    def spy(*args, **kwargs):
        bound = real.bind(*args, **kwargs)  # TypeError on a call the real one refuses
        calls.append((bound.args, bound.kwargs))
        made.append(
            Record(doi=bound.args[0], citation="from CrossRef", confirmed=bound.kwargs["confirmed"])
        )
        return made[-1]

    monkeypatch.setattr(_actions, "record_from_doi", spy)
    detail = {"pdf": "/x/paper.pdf", "page": 3}

    got = _actions.record_for(
        "10.5555/Up", "ignored", "ignored", confirmed=False, kind="pdf-crop", detail=detail
    )
    got2 = _actions.record_for(
        "10.5555/Two", None, None, confirmed=True, kind="clipboard", detail={}
    )

    assert calls == [
        (("10.5555/Up",), {"confirmed": False, "source_kind": "pdf-crop", "source_detail": detail}),
        (("10.5555/Two",), {"confirmed": True, "source_kind": "clipboard", "source_detail": {}}),
    ]
    assert calls[0][1]["confirmed"] is False and calls[1][1]["confirmed"] is True
    assert calls[0][1]["source_detail"] is detail
    # The record returned is CrossRef's, untouched: the typed citation and
    # URL do not override it.
    assert got is made[0] and got == Record(doi="10.5555/Up", citation="from CrossRef")
    assert got2 is made[1]


@pytest.mark.parametrize("doi", [None, "10.5555/Up"])
def test_record_for_sets_adapted_from_and_note_only_when_given(monkeypatch, stamps, doi):
    monkeypatch.setattr(
        _actions, "record_from_doi", lambda d, **kw: Record(doi=d, captured_local=STAMPS[1])
    )

    plain = _actions.record_for(doi, "Cite 2020", None, confirmed=True, kind="manual", detail={})
    given = _actions.record_for(
        doi,
        "Cite 2020",
        None,
        confirmed=True,
        kind="manual",
        detail={},
        adapted_from=" https://doi.org/10.5555/Source.Fig. ",
        note="redrawn, colours changed",
    )

    assert (plain.adapted_from, plain.note) == (None, "")
    assert (given.adapted_from, given.note) == ("10.5555/Source.Fig", "redrawn, colours changed")


class Wire:
    """`requests`' transport, answering from a queue and logging each URL."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.replies: list[tuple[int, Any]] = []

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        self.sent.append(request.url or "")
        status, work = self.replies.pop(0)
        response = requests.Response()
        response.status_code = status
        response.reason = http.HTTPStatus(status).phrase
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps({"status": "ok", "message": work}).encode("utf-8")
        response.encoding = "utf-8"
        response.url = request.url or ""
        response.request = request
        return response


def test_record_for_with_a_doi_through_the_real_crossref_client(monkeypatch, tmp_path):
    """The real `record_from_doi` behind `record_for`: a DOI CrossRef does not
    know is refused with its name, and one it knows is the whole Record."""
    wire = Wire()
    monkeypatch.setattr(
        HTTPAdapter, "send", lambda adapter, request, **kw: wire.send(request, **kw)
    )
    monkeypatch.setattr(crossref, "_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(crossref, "_last_call", 0.0)
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "crossref")
    monkeypatch.setattr(crossref, "now_stamps", lambda: STAMPS)
    wire.replies = [
        (404, None),
        (
            200,
            {
                "DOI": "10.5555/badger.2021",
                "author": [{"family": "Brock", "given": "Meles"}],
                "issued": {"date-parts": [[2021]]},
                "title": ["Setts of Europe"],
                "container-title": ["Mammal Review"],
                "type": "journal-article",
            },
        ),
    ]

    with pytest.raises(LookupError) as refused:
        _actions.record_for("10.5555/nobody", None, None, confirmed=True, kind="manual", detail={})
    got = _actions.record_for(
        "doi:10.5555/badger.2021",
        None,
        None,
        confirmed=True,
        kind="pdf-crop",
        detail={"page": 2},
        adapted_from="10.5555/Up",
        note="cropped",
    )

    assert str(refused.value) == "DOI not found in CrossRef: 10.5555/nobody"
    assert wire.sent == [
        "https://api.crossref.org/works/10.5555/nobody",
        "https://api.crossref.org/works/10.5555/badger.2021",
    ]
    assert got == Record(
        doi="10.5555/badger.2021",
        url="https://doi.org/10.5555/badger.2021",
        citation="Brock, Meles (2021). Setts of Europe. Mammal Review.",
        short_cite="Brock 2021",
        authors=["Brock, Meles"],
        year=2021,
        title="Setts of Europe",
        container="Mammal Review",
        license_url=None,
        reuse="unknown-ask-publisher",
        retracted=False,
        adapted_from="10.5555/Up",
        source_kind="pdf-crop",
        source_detail={"page": 2},
        captured_utc=STAMPS[0],
        captured_local=STAMPS[1],
        confirmed=True,
        note="cropped",
    )
