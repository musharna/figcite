"""API misuse: calls in the wrong order, twice, with the wrong types, or after close.

Each test asks whether a misuse is answered with a clear error or with silent
corruption, and every test also drives the legitimate path as a positive
control.

Positive controls in the strict-xfail tests raise `_ControlFailed`, which is
not an AssertionError, and every xfail marker here says
`raises=AssertionError`. So a positive control that breaks shows up as a
FAILED test. It cannot hide as the expected failure. Only the assertion that
names the bug can produce the xfail.

Network: the one path that reaches CrossRef (`record_for` with a DOI) runs
against a stand-in `requests.get` that checks the URL it was given. Nothing
here opens PowerPoint, a GUI or a socket.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from figcite import bibtex, corpus, crossref, deck, mplhook, pdfdeck, pdfgrab, provenance
from figcite import service, store
from figcite.provenance import Record

try:
    import pymupdf as fitz
except ImportError:  # PyMuPDF older than 1.24
    import fitz  # noqa: TID251


class _ControlFailed(Exception):
    """A positive control broke: the legitimate path no longer works."""


def _control(ok: bool, what: str) -> None:
    if not ok:
        raise _ControlFailed(what)


# ---------------------------------------------------------------- fixtures


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """A manifest, staging and library of this test's own."""
    h = tmp_path / "home"
    monkeypatch.setattr(store, "DATA_DIR", h)
    monkeypatch.setattr(store, "MANIFEST", h / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", h / "staging")
    monkeypatch.setattr(store, "LIBRARY", h / "library")
    return h


def _manifest_lines(home: Path) -> list[dict]:
    m = home / "manifest.jsonl"
    if not m.exists():
        return []
    return [json.loads(x) for x in m.read_text(encoding="utf-8").split("\n") if x]


def _textured(path: Path, size: int = 64, seed: int = 0) -> Path:
    """A PNG of random 8x8-pixel blocks, so its dhash has both 0s and 1s.

    A smooth gradient hashes to all zeros, which `can_compare_dhash` rightly
    refuses, and a dhash test over one would test the refusal instead.
    """
    import random

    rng = random.Random(seed)
    im = Image.new("RGB", (size, size))
    for bx in range(0, size, 8):
        for by in range(0, size, 8):
            im.paste(tuple(rng.randrange(256) for _ in range(3)), (bx, by, bx + 8, by + 8))
    dh = provenance.dhash_bytes(_png_bytes(im))
    _control(corpus.can_compare_dhash(dh), f"fixture image hashes to {dh}")
    im.save(path)
    return path


def _png_bytes(im: Image.Image) -> bytes:
    import io

    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


class _Resp:
    def __init__(self, status: int, payload: dict):
        self.status_code = status
        self._payload = payload
        self.headers: dict = {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


@pytest.fixture
def crossref_stub(tmp_path, monkeypatch):
    """`requests.get` for CrossRef only: answers /works/<doi> with a minimal work.

    Any other URL is a test bug and fails loudly. The DOIs asked for are kept
    so a test can say exactly which work was looked up.
    """
    asked: list[str] = []
    prefix = "https://api.crossref.org/works/"

    def fake_get(url, timeout=None, **kw):
        if not url.startswith(prefix):
            raise _ControlFailed(f"unexpected network call to {url!r}")
        doi = url[len(prefix) :]
        asked.append(doi)
        return _Resp(
            200,
            {
                "message": {
                    "DOI": doi,
                    "title": [f"Work {doi}"],
                    "author": [{"family": "Smith", "given": "J"}],
                    "issued": {"date-parts": [[2020]]},
                    "container-title": ["J Test"],
                }
            },
        )

    monkeypatch.setattr(crossref.requests, "get", fake_get)
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "crossref-cache")
    monkeypatch.setattr(crossref, "_MIN_INTERVAL", 0.0)
    return asked


def _stage(staging: Path, name: str, inference: dict) -> Path:
    staging.mkdir(parents=True, exist_ok=True)
    png = staging / f"{name}.png"
    Image.new("RGB", (4, 4), (30, 90, 140)).save(png)
    (staging / f"{name}.pending.json").write_text(
        json.dumps(
            {
                "png": str(png),
                "capture": {"process": "firefox", "title": "A paper"},
                "inference": inference,
            }
        ),
        encoding="utf-8",
    )
    return png


@pytest.fixture
def staging(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "staging"
    d.mkdir()
    monkeypatch.setattr(service.clipboard, "staging_dirs", lambda: (None, d))
    return d


# ---------------------------------------------------------- Record and store


def test_record_names_the_field_a_wrong_type_was_given_for(home):
    """Wrong type at construction: a ValueError that names the field and the value."""
    ok = Record(year=2020, authors=["Smith, J"])
    assert (ok.year, ok.authors) == (2020, ["Smith, J"])

    with pytest.raises(ValueError) as e:
        Record(year="2020")
    assert str(e.value) == "Record.year must be an integer or null, not str: '2020'"

    with pytest.raises(ValueError) as e:
        Record(authors="Smith, J")
    assert str(e.value) == "Record.authors must be a list of strings, not str: 'Smith, J'"

    # `true` is an int to Python and is not a year.
    with pytest.raises(ValueError) as e:
        Record.from_dict({"year": True})
    assert str(e.value) == "Record.year must be an integer or null, not bool: True"


def test_put_refuses_a_record_with_no_sha_and_a_second_put_wins(home):
    with pytest.raises(ValueError) as e:
        store.put(Record(citation="no hash"))
    assert str(e.value) == "refusing to store a record with no sha256"
    assert not (home / "manifest.jsonl").exists()

    sha = "ab" * 32
    store.put(Record(sha256=sha, citation="first"))
    store.put(Record(sha256=sha, citation="second", confirmed=True))
    assert [r["citation"] for r in _manifest_lines(home)] == ["first", "second"]
    got = store.get(sha)
    assert got is not None
    assert (got.citation, got.confirmed) == ("second", True)


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="store.put writes a Record whose fields were set to the wrong type after "
    "construction; iter_records then drops that line and the record is lost silently",
)
def test_put_of_a_record_mutated_to_a_wrong_type_is_refused_or_kept(home):
    sha = "cd" * 32
    good = Record(sha256="ef" * 32, citation="kept", year=2020)
    store.put(good)
    _control(store.get("ef" * 32) == good, "a well-typed record must read back")

    rec = Record(sha256=sha, citation="Smith J (2020). Title.", confirmed=True)
    rec.year = "2020"  # __post_init__ has already run; nothing checks this
    try:
        store.put(rec)
        refused = False
    except ValueError:
        refused = True
    lines = _manifest_lines(home)
    # Fixed means one of two things: put refuses and writes nothing, or the
    # line it wrote can be read back. Today it writes the line and the read
    # drops it.
    assert (refused and len(lines) == 1) or (not refused and store.get(sha) is not None), (
        f"put returned normally, wrote {len(lines)} lines, and get({sha[:8]}...) is "
        f"{store.get(sha)!r}"
    )


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="provenance.embed writes a PNG chunk and sidecar from a Record mutated to a "
    "wrong type; read_embedded and read_sidecar then return None for that file",
)
def test_embed_of_a_record_mutated_to_a_wrong_type_is_refused_or_readable(tmp_path):
    src = _textured(tmp_path / "src.png")
    ok = provenance.embed(
        src, tmp_path / "ok.png", Record(citation="Smith 2020", authors=["Smith, J"])
    )
    back = provenance.read_embedded((tmp_path / "ok.png").read_bytes())
    _control(back is not None and back.authors == ["Smith, J"], "a good record must round-trip")
    _control(provenance.read_sidecar(tmp_path / "ok.png") == ok, "the good sidecar must read back")

    rec = Record(citation="Smith 2020")
    rec.authors = "Smith, J"  # a str where a list belongs
    dst = tmp_path / "bad.png"
    try:
        provenance.embed(src, dst, rec)
    except ValueError:
        return  # refusing is a fix
    embedded = provenance.read_embedded(dst.read_bytes())
    sidecar = provenance.read_sidecar(dst)
    assert embedded is not None and sidecar is not None, (
        f"embed wrote {dst.name} and its sidecar, but read_embedded -> {embedded!r} and "
        f"read_sidecar -> {sidecar!r}"
    )


# ---------------------------------------------------------- corpus (sqlite)


def test_corpus_upsert_twice_keeps_one_row_and_a_closed_connection_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(corpus, "CORPUS_DIR", tmp_path / "corpus")
    monkeypatch.setattr(corpus, "DB_PATH", tmp_path / "corpus" / "figures.sqlite")
    monkeypatch.setattr(corpus, "IMAGE_DIR", tmp_path / "corpus" / "images")

    def row(caption: str) -> corpus.FigureRow:
        return corpus.FigureRow(
            pmcid="PMC1",
            doi="10.1/a",
            label="Fig 1",
            caption=caption,
            licence="cc-by",
            source_url="https://x/1.png",
            dhash="0f" * 8,
            width=10,
            height=20,
            image_path="PMC1/1.png",
        )

    conn = corpus.connect()
    corpus.upsert(conn, row("first"))
    corpus.upsert(conn, row("second"))
    assert corpus.count(conn) == 1
    assert corpus.all_rows(conn) == [row("second")]

    conn.close()
    with pytest.raises(sqlite3.ProgrammingError) as e:
        corpus.upsert(conn, row("third"))
    assert str(e.value) == "Cannot operate on a closed database."

    # Reopening sees what was committed before close.
    again = corpus.connect()
    try:
        assert corpus.all_rows(again) == [row("second")]
    finally:
        again.close()


# ---------------------------------------------------------- service.confirm


def test_confirming_a_staged_capture_twice_files_it_once(home, staging, crossref_stub):
    png = _stage(staging, "clip-1", {"doi": "10.1/a", "grounded": True, "candidates": []})
    first = service.confirm("staged:clip-1.png")
    assert first.record.doi == "10.1/a"
    assert first.record.confirmed is True
    assert first.path is not None and first.path.exists()
    assert not png.exists()
    assert crossref_stub == ["10.1/a"]

    with pytest.raises(KeyError) as e:
        service.confirm("staged:clip-1.png")
    assert e.value.args == ("no pending item 'staged:clip-1.png'",)
    assert [r["doi"] for r in _manifest_lines(home)] == ["10.1/a"]
    assert crossref_stub == ["10.1/a"]  # the second call never reached CrossRef


def test_confirm_with_two_selectors_is_refused_before_anything_is_filed(
    home, staging, crossref_stub
):
    png = _stage(staging, "clip-1", {"doi": None, "grounded": False, "candidates": []})
    with pytest.raises(ValueError) as e:
        service.confirm("staged:clip-1.png", doi="10.1/a", cite="Smith 2020")
    assert str(e.value) == (
        "confirm takes at most one of doi=, pick=, cite=, own_work=True (got 2)"
    )
    assert png.exists() and _manifest_lines(home) == [] and crossref_stub == []

    # Positive control: one selector files it.
    res = service.confirm("staged:clip-1.png", cite="Smith 2020")
    assert (res.record.citation, res.record.confirmed) == ("Smith 2020", True)
    assert not png.exists()


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="service.confirm(cite='') or (doi='') passes the `is None` guard, files an "
    "unconfirmed uncited record and deletes the capture's pending.json",
)
@pytest.mark.parametrize("empty", [{"cite": ""}, {"doi": ""}], ids=["cite", "doi"])
def test_confirm_with_an_empty_selector_is_refused_and_keeps_the_capture(
    home, staging, crossref_stub, empty
):
    inference = {"doi": None, "grounded": False, "candidates": [], "doi_evidence": "ev"}
    _stage(staging, "clip-ok", inference)
    ok = service.confirm("staged:clip-ok.png", cite="Smith 2020")
    _control(ok.record.confirmed is True, "a non-empty cite must confirm")

    png = _stage(staging, "clip-1", inference)
    pending = staging / "clip-1.pending.json"
    try:
        res = service.confirm("staged:clip-1.png", **empty)
    except ValueError as e:
        assert str(e) == "nothing to confirm with: pass doi=, pick=, cite=, or own_work=True"
        assert png.exists() and pending.exists()
        return
    assert False, (
        f"confirm({empty}) filed {res.path.name if res.path else None} with "
        f"confirmed={res.record.confirmed}, citation={res.record.citation!r}; "
        f"pending.json still there: {pending.exists()}"
    )


def _filed_with_candidates(sha: str) -> None:
    store.put(
        Record(
            sha256=sha,
            dhash="0f" * 8,
            source_kind="clipboard",
            confirmed=False,
            source_detail={"candidates": [{"doi": "10.1/a"}, {"doi": "10.1/b"}]},
        )
    )


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="service.confirm(pick=-1) indexes the candidate list from the end and "
    "confirms the last candidate instead of answering 'no candidate -1'",
)
@pytest.mark.parametrize("kind", ["staged", "filed"])
def test_confirm_with_a_negative_pick_is_refused(home, staging, crossref_stub, kind):
    cands = [{"doi": "10.1/a"}, {"doi": "10.1/b"}]
    refs = []
    for i in range(2):
        if kind == "staged":
            _stage(staging, f"clip-{i}", {"doi": None, "grounded": False, "candidates": cands})
            refs.append(f"staged:clip-{i}.png")
        else:
            sha = f"a{i}" * 32
            _filed_with_candidates(sha)
            refs.append(f"filed:{sha}")
    ok_ref, ref = refs

    # Positive control on its own item: a valid pick confirms that candidate.
    ok = service.confirm(ok_ref, pick=1)
    _control(ok.record.doi == "10.1/b" and ok.record.confirmed, f"pick=1 gave {ok.record!r}")
    _control(crossref_stub == ["10.1/b"], f"pick=1 looked up {crossref_stub}")
    # The refusal this misuse should share: one past the end.
    try:
        service.confirm(ref, pick=2)
        raise _ControlFailed("pick=2 of 2 candidates must be refused")
    except KeyError as e:
        _control(e.args == (f"no candidate 2 on {ref}",), f"unexpected KeyError {e.args!r}")

    try:
        res = service.confirm(ref, pick=-1)
    except KeyError as e:
        assert e.args == (f"no candidate -1 on {ref}",)
        assert crossref_stub == ["10.1/b"]
        return
    assert False, f"pick=-1 confirmed {res.record.doi!r} (looked up {crossref_stub})"


def test_dismiss_refuses_misuse_and_round_trips_with_undismiss(home):
    sha = "b2" * 32
    store.put(Record(sha256=sha, source_kind="clipboard", confirmed=False))
    ref = f"filed:{sha}"

    with pytest.raises(ValueError) as e:
        service.dismiss(ref, reason="   ")
    assert str(e.value) == "a dismissal needs a reason: say why this is not attributable"

    with pytest.raises(KeyError) as e:
        service.dismiss("filed:" + "00" * 32, reason="blank")
    assert e.value.args == (f"no filed record {'filed:' + '00' * 32!r}",)

    rec = service.dismiss(ref, reason=" blank capture ")
    assert rec.dismissed == "blank capture"
    assert [i.ref for i in service.dismissed_items()] == [ref]
    assert [i.ref for i in service.pending_items()] == []

    back = service.undismiss(ref)
    assert back.dismissed == ""
    assert [i.ref for i in service.pending_items()] == [ref]
    assert service.dismissed_items() == []

    confirmed_sha = "c3" * 32
    store.put(Record(sha256=confirmed_sha, citation="Kept 2020", confirmed=True))
    with pytest.raises(ValueError) as e:
        service.dismiss(f"filed:{confirmed_sha}", reason="oops")
    assert str(e.value) == (
        f"filed:{confirmed_sha} is already confirmed as 'Kept 2020'; "
        "dismissing it would discard a citation someone accepted"
    )
    assert store.get(confirmed_sha).dismissed == ""


# ---------------------------------------------------------- bibtex


def test_cite_key_suffixes_collisions_a_to_z(home):
    taken: set[str] = set()
    keys = [bibtex.cite_key(Record(authors=["Wang, L"], year=2020), taken) for _ in range(27)]
    assert keys[:3] == ["wang2020", "wang2020a", "wang2020b"]
    assert keys[26] == "wang2020z"
    assert len(set(keys)) == 27
    assert bibtex.cite_key(Record(authors=["Wang, L"], year=2020)) == "wang2020"  # no taken set


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="bibtex.cite_key's 28th collision takes chr(ord('a')+26) == '{', so the "
    "key 'wang2020{' breaks the @article{...} entry it heads",
)
def test_cite_key_past_z_stays_a_valid_bibtex_key(home):
    taken: set[str] = set()
    keys = [bibtex.cite_key(Record(authors=["Wang, L"], year=2020), taken) for _ in range(30)]
    _control(keys[26] == "wang2020z" and len(set(keys)) == 30, f"keys were {keys}")
    bad = [k for k in keys if not k.isascii() or not all(c.isalnum() or c in "-_:" for c in k)]
    assert bad == [], f"keys that are not BibTeX-safe: {bad}"


# ---------------------------------------------------------- deck / pdfdeck


def _pptx_with_picture(tmp_path: Path, img: Path) -> Path:
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(str(img), Inches(1), Inches(1), Inches(3), Inches(3))
    out = tmp_path / "deck.pptx"
    prs.save(str(out))
    return out


def _captions_and_credits(path: Path) -> tuple[int, int, int]:
    from pptx import Presentation

    prs = Presentation(str(path))
    caps = sum(
        1 for s in prs.slides for sh in s.shapes if (sh.name or "").startswith(deck.CAPTION_PREFIX)
    )
    credits = sum(
        1
        for s in prs.slides
        if any((sh.name or "").startswith(deck.CREDITS_MARKER) for sh in s.shapes)
    )
    return len(prs.slides), caps, credits


def test_deck_apply_twice_replaces_its_own_captions_and_credits(home, tmp_path):
    img = _textured(tmp_path / "fig.png")
    blob = img.read_bytes()
    store.put(
        Record(
            sha256=provenance.sha256_bytes(blob),
            dhash=provenance.dhash_bytes(blob),
            doi="10.1/a",
            citation="Smith, J (2020). Title. J Test.",
            short_cite="Smith 2020",
            confirmed=True,
        )
    )
    src = _pptx_with_picture(tmp_path, img)
    once = deck.apply(src, tmp_path / "once.pptx")
    twice = deck.apply(tmp_path / "once.pptx", tmp_path / "twice.pptx")

    assert _captions_and_credits(src) == (1, 0, 0)
    assert _captions_and_credits(tmp_path / "once.pptx") == (2, 1, 1)
    assert _captions_and_credits(tmp_path / "twice.pptx") == (2, 1, 1)
    assert once["removed_prior_figcite_shapes"] == 0
    assert twice["removed_prior_figcite_shapes"] == 2  # one caption + one credits slide
    assert (
        once["entries"]
        == twice["entries"]
        == ["[1] Smith, J (2020). Title. J Test. https://doi.org/10.1/a"]
    )


def _pdf_with_image(tmp_path: Path, img: Path) -> Path:
    doc = fitz.open()
    page = doc.new_page()
    # A square box for a square image: PyMuPDF 1.x stretches an image to its
    # box and 2.x keeps its aspect ratio, and the two agree only when they match.
    page.insert_image(fitz.Rect(60, 60, 290, 290), filename=str(img))
    out = tmp_path / "in.pdf"
    doc.save(str(out))
    doc.close()
    return out


def _register_pdf_image(pdf: Path) -> bytes:
    doc = fitz.open(str(pdf))
    try:
        blob = doc.extract_image(doc[0].get_images()[0][0])["image"]
    finally:
        doc.close()
    store.put(
        Record(
            sha256=provenance.sha256_bytes(blob),
            dhash=provenance.dhash_bytes(blob),
            doi="10.1/a",
            citation="Smith, J (2020). Title. J Test.",
            short_cite="Smith 2020",
            confirmed=True,
        )
    )
    return blob


def _pdf_counts(path: Path) -> tuple[int, int, int]:
    doc = fitz.open(str(path))
    try:
        credits = sum(1 for p in doc if "Image credits" in p.get_text())
        return doc.page_count, credits, doc[0].get_text().count("Smith 2020")
    finally:
        doc.close()


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="pdfdeck.apply run on its own output draws every caption again and appends "
    "a second credits page; deck.apply (and the README) replace their own",
)
def test_pdf_apply_twice_does_not_stack_captions_or_credits(home, tmp_path):
    pdf = _pdf_with_image(tmp_path, _textured(tmp_path / "fig.png"))
    _register_pdf_image(pdf)
    once = pdfdeck.apply(pdf, tmp_path / "once.pdf")
    _control(_pdf_counts(pdf) == (1, 0, 0), f"input was {_pdf_counts(pdf)}")
    _control(
        _pdf_counts(tmp_path / "once.pdf") == (2, 1, 1),
        f"first apply gave {_pdf_counts(tmp_path / 'once.pdf')}",
    )
    _control(once["cited"] == 1, f"first apply cited {once['cited']}")

    pdfdeck.apply(tmp_path / "once.pdf", tmp_path / "twice.pdf")
    assert _pdf_counts(tmp_path / "twice.pdf") == (2, 1, 1)


def _near_record(blob: bytes) -> Record:
    """A store record with this image's dhash but another image's sha256."""
    return Record(
        sha256="9e" * 32,
        dhash=provenance.dhash_bytes(blob),
        doi="10.1/elsewhere",
        citation="Elsewhere (2019).",
        confirmed=True,
    )


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="deck.match_picture reads the caller's manifest for the sha256 pass but "
    "store.find_similar (the global store) for the dhash pass",
)
def test_match_picture_uses_only_the_manifest_it_was_given(home, tmp_path):
    from pptx import Presentation

    img = _textured(tmp_path / "fig.png")
    store.put(_near_record(img.read_bytes()))
    pic = next(deck.iter_pictures(Presentation(str(_pptx_with_picture(tmp_path, img))).slides[0]))[
        0
    ]

    rec, how = deck.match_picture(pic)  # no manifest: the store, both passes
    _control(how == "manifest-dhash(d=0)", f"store lookup gave {how!r}")
    _control(rec is not None and rec.doi == "10.1/elsewhere", f"store lookup gave {rec!r}")

    rec, how = deck.match_picture(pic, manifest={})
    assert (rec, how) == (None, "no match")


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="pdfdeck.match_image reads the caller's manifest for the sha256 pass but "
    "store.find_similar (the global store) for the dhash pass",
)
def test_match_image_uses_only_the_manifest_it_was_given(home, tmp_path):
    blob = _textured(tmp_path / "fig.png").read_bytes()
    near = _near_record(blob)
    store.put(near)

    rec, how = pdfdeck.match_image(blob, store.all_records())
    _control(how == "manifest-dhash(d=0)", f"store lookup gave {how!r}")
    _control(rec is not None and rec.doi == "10.1/elsewhere", f"store lookup gave {rec!r}")

    rec, how = pdfdeck.match_image(blob, {})
    assert (rec, how) == (None, "no match")


# ---------------------------------------------------------- pdfgrab / service.apply


def test_crop_refuses_bad_arguments_and_crops_with_good_ones(tmp_path):
    pdf = _pdf_with_image(tmp_path, _textured(tmp_path / "fig.png"))
    out = tmp_path / "crop.png"

    cases = [
        (dict(page=0), "page 0 out of range (pdf has 1)"),
        (dict(page=2), "page 2 out of range (pdf has 1)"),
        (dict(page=1, dpi=0), "dpi must be positive, not 0"),
        (dict(page=1, rect=(10, 10, 5, 50)), "rect wants x0 < x1 and y0 < y1, got (10, 10, 5, 50)"),
        (dict(page=1, image_index=1), "image index 1 out of range (1 images on page 1)"),
    ]
    for kw, msg in cases:
        with pytest.raises(ValueError) as e:
            pdfgrab.crop(pdf, out_path=out, **kw)
        assert str(e.value) == msg, kw
    assert not out.exists()

    info = pdfgrab.crop(pdf, 1, out, image_index=0, dpi=72)
    assert info["rect_points"] == [60.0, 60.0, 290.0, 290.0]
    assert info["pixels"] == [230, 230]
    with Image.open(out) as im:
        assert im.size == (230, 230)


def test_service_apply_refuses_its_input_a_wrong_suffix_and_an_existing_out(home, tmp_path):
    src = _pptx_with_picture(tmp_path, _textured(tmp_path / "fig.png"))
    before = src.read_bytes()

    with pytest.raises(ValueError) as e:
        service.apply(src, src)
    assert str(e.value) == "apply refuses to overwrite its input"

    with pytest.raises(ValueError) as e:
        service.apply(src, tmp_path / "x.pdf")
    assert (
        str(e.value)
        == "apply refuses an output suffix '.pdf' that does not match the input's '.pptx'"
    )

    res = service.apply(src)  # positive control: default out
    out = tmp_path / "deck.cited.pptx"
    assert res["out"] == str(out) and out.exists()

    with pytest.raises(ValueError) as e:
        service.apply(src)  # a second call meets the first one's output
    assert str(e.value) == f"{out} already exists; pass force=True to overwrite it"
    assert service.apply(src, force=True)["out"] == str(out)
    assert src.read_bytes() == before


# ---------------------------------------------------------- mplhook


@pytest.fixture
def fake_mpl(monkeypatch, home):
    """A stand-in `matplotlib.figure` whose savefig writes a real PNG."""
    calls: list = []
    png = Image.new("RGB", (16, 16))
    for x in range(16):
        png.putpixel((x, x), (255, 255, 255))

    class Figure:
        def savefig(self, fname, *args, **kwargs):
            calls.append(fname)
            png.save(fname, "PNG")
            return "saved"

    fig_mod = types.ModuleType("matplotlib.figure")
    fig_mod.Figure = Figure  # type: ignore[attr-defined]
    mpl_mod = types.ModuleType("matplotlib")
    mpl_mod.figure = fig_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "matplotlib", mpl_mod)
    monkeypatch.setitem(sys.modules, "matplotlib.figure", fig_mod)
    monkeypatch.setattr(mplhook, "_ORIGINAL", None)
    monkeypatch.setattr(mplhook, "_DEFAULTS", {})
    return SimpleNamespace(Figure=Figure, original=Figure.savefig, calls=calls)


def test_mplhook_install_and_uninstall_twice_are_harmless(fake_mpl, home, tmp_path):
    mplhook.uninstall()  # before any install: a no-op
    assert fake_mpl.Figure.savefig is fake_mpl.original

    mplhook.install(cite="first")
    mplhook.install(cite="second")  # does not stack a second wrapper
    assert fake_mpl.Figure.savefig is mplhook._wrapped
    assert fake_mpl.Figure().savefig(str(tmp_path / "a.png")) == "saved"
    assert [r["citation"] for r in _manifest_lines(home)] == ["second"]

    mplhook.uninstall()
    mplhook.uninstall()
    assert fake_mpl.Figure.savefig is fake_mpl.original
    assert not mplhook.installed()
    fake_mpl.Figure().savefig(str(tmp_path / "b.png"))
    assert len(_manifest_lines(home)) == 1  # uninstalled: nothing registered


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="a Figure.savefig reference taken while mplhook is installed raises a bare "
    "AssertionError (TypeError under -O) once uninstall() has run, and saves nothing",
)
def test_a_savefig_taken_while_installed_still_saves_after_uninstall(fake_mpl, home, tmp_path):
    mplhook.install()
    held = fake_mpl.Figure.savefig  # e.g. another library wrapping savefig after us
    fig = fake_mpl.Figure()
    _control(
        held(fig, str(tmp_path / "a.png")) == "saved", "the held reference saves while installed"
    )
    _control(len(_manifest_lines(home)) == 1, "and registers the figure")

    mplhook.uninstall()
    out = tmp_path / "after.png"
    try:
        result = held(fig, str(out))
    except AssertionError as e:
        assert False, (
            f"held savefig raised a bare AssertionError({e!r}) and wrote nothing: {out.exists()}"
        )
    assert result == "saved" and out.exists()
    assert os.path.getsize(out) > 0
    assert len(_manifest_lines(home)) == 1  # uninstalled: not registered
