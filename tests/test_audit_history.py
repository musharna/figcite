"""Regressions from history: one test per past bug, so each stays fixed.

Each test below names the commit that fixed a bug (from `git log`) or the
LESSONS.md line that recorded it, drives the code path the bug lived on,
and compares the result whole with a value written down here. Each also
carries a positive control: the legitimate input on the same path still
gives its answer, so a test cannot pass by the path refusing everything.

Two tests at the end are strict xfails: bugs of a class history already
fixed once, still present in a sibling of the code that was fixed. Each
reason names the defect; they turn into failures (XPASS, strict) the day
the bug is fixed, so the marker comes off with the fix.

No test here opens PowerPoint, a GUI or the network: HTTP is answered at
`requests`' transport adapter (the real `requests` stack builds each
request), PowerShell is stood in for where a function would launch it, and
the web UI is driven over a loopback socket, which conftest admits.
"""

from __future__ import annotations

import http
import http.client
import io
import json
import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pymupdf
import pytest
import requests
from PIL import Image
from requests.adapters import HTTPAdapter

from figcite import (
    _actions,
    browser as B,
    cli,
    clipboard,
    crossref,
    deck,
    pdfdeck,
    pdfgrab,
    pmc,
    provenance,
    service,
    store,
    web,
)
from figcite.provenance import Record

# ------------------------------------------------------------------ helpers


class Unexpected(BaseException):
    """A request no test queued an answer for. A BaseException, so a
    function's own `except Exception` cannot turn it into an answer."""


class Wire:
    """The network as `requests`' transport adapter meets it: each request's
    URL recorded, then answered with the next queued `(status, body)` or
    `(status, body, content type)`, or an exception raised."""

    def __init__(self) -> None:
        self.urls: list[str] = []
        self.replies: list[Any] = []

    def send(self, request: requests.PreparedRequest, **_: Any) -> requests.Response:
        self.urls.append(request.url or "")
        if not self.replies:
            raise Unexpected(f"no reply queued for {request.url}")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        status, body, *ctype = reply
        response = requests.Response()
        response.status_code = status
        response.reason = http.HTTPStatus(status).phrase
        response.headers["Content-Type"] = ctype[0] if ctype else "application/json"
        response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
        response.encoding = "utf-8"
        response.url = request.url or ""
        response.request = request
        return response


@pytest.fixture
def wire(monkeypatch):
    w = Wire()
    monkeypatch.setattr(HTTPAdapter, "send", lambda adapter, request, **kw: w.send(request, **kw))
    # Neither throttle may sleep on the real clock between queued answers.
    monkeypatch.setattr(crossref, "_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(pmc, "MIN_INTERVAL", 0.0)
    return w


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A store of this test's own: manifest, staging folder and library."""
    data = tmp_path / "home"
    monkeypatch.setattr(store, "DATA_DIR", data)
    monkeypatch.setattr(store, "MANIFEST", data / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", data / "staging")
    monkeypatch.setattr(store, "LIBRARY", data / "library")
    return data


@pytest.fixture
def cache(tmp_path, monkeypatch):
    """An empty CrossRef cache, so every `fetch_work` asks the wire."""
    c = tmp_path / "crossref-cache"
    monkeypatch.setattr(crossref, "CACHE", c)
    return c


def work(**fields: Any) -> dict[str, Any]:
    """A CrossRef `message` for a journal article, with `fields` over it."""
    msg: dict[str, Any] = {
        "DOI": "10.1234/abc",
        "author": [{"family": "Smith", "given": "Jane"}],
        "issued": {"date-parts": [[2020]]},
        "title": ["A title"],
        "container-title": ["Journal of Things"],
        "volume": "3",
        "page": "1-9",
        "type": "journal-article",
    }
    msg.update(fields)
    return msg


def png_bytes(size=(64, 48), colour=(200, 30, 30)) -> bytes:
    """A PNG with gradients in both directions, so its perceptual hash has
    bits set; `colour` tints it, so two calls can give two files."""
    im = Image.new("RGB", size)
    w, h = size
    im.putdata([(x * 255 // w, y * 255 // h, colour[2]) for y in range(h) for x in range(w)])
    im.paste(colour[:3], (0, 0, w // 4, h // 4))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


# ======================================================= store (manifest read)


def test_a_record_holding_a_unicode_line_separator_is_read_back_whole(home):
    """3fcfb7f / LESSONS 2026-12-13: `iter_records` split the manifest with
    `str.splitlines()`, which also breaks at U+2028, U+2029 and U+0085;
    `put` leaves those raw (`ensure_ascii=False`), so such a record was cut in
    two and silently dropped."""
    titles = ["para graph", "line sep", "next\u0085line", "plain"]
    for i, t in enumerate(titles):
        store.put(Record(sha256=f"{i:064x}", title=t))

    got = [(r.sha256, r.title) for r in store.iter_records()]

    assert got == [(f"{i:064x}", t) for i, t in enumerate(titles)]
    # The manifest really is four lines: the separators sit inside lines.
    assert store.MANIFEST.read_bytes().count(b"\n") == 4


def test_one_manifest_line_that_is_not_utf8_costs_only_itself(home):
    """f63802f / LESSONS 2026-12-13: the manifest was decoded whole before it
    was split, so one byte that is not UTF-8 raised out of every
    `all_records()` and every command that reads the store."""
    store.put(Record(sha256="1" * 64, citation="Müller, Ö. (2020)"))
    with open(store.MANIFEST, "ab") as fh:
        fh.write(b'{"sha256": "' + b"2" * 64 + b'", "title": "caf\xe9"}\n')
    store.put(Record(sha256="3" * 64, title="after"))

    got = store.all_records()

    assert sorted(got) == ["1" * 64, "3" * 64]
    assert got["1" * 64].citation == "Müller, Ö. (2020)"
    assert got["3" * 64].title == "after"


# ============================================================ crossref


@pytest.mark.parametrize(
    "fields, full, short",
    [
        pytest.param(
            {"author": [], "publisher": None, "issued": None},
            "Anon. A title. Journal of Things 3: 1-9.",
            "Anon.",
            id="anon",
        ),
        pytest.param(
            {"author": [{"family": "Smith", "given": "J. R."}], "issued": None},
            "Smith, J. R. A title. Journal of Things 3: 1-9.",
            "Smith",
            id="initials",
        ),
        pytest.param(
            {"title": ["Is it?"], "container-title": ["Mammal Rev."], "volume": None, "page": None},
            "Smith, Jane (2020). Is it? Mammal Rev.",
            "Smith 2020",
            id="question-and-abbreviation",
        ),
        pytest.param(
            {},
            "Smith, Jane (2020). A title. Journal of Things 3: 1-9.",
            "Smith 2020",
            id="control-plain",
        ),
    ],
)
def test_each_citation_part_ends_with_one_full_stop(fields, full, short):
    """ebe0790 / LESSONS 2026-12-12: `format_citation` closed every part with
    "." whatever it already ended with, giving "Anon..", "Smith, J. R..",
    "…?." and "Mammal Rev..". The plain work is the positive control."""
    assert crossref.format_citation(work(**fields)) == (full, short)


@pytest.mark.parametrize(
    "body, ctype",
    [
        pytest.param(b"<html>Service unavailable</html>", "text/html", id="html"),
        pytest.param({"status": "ok"}, "application/json", id="no-message"),
        pytest.param({"message": {"items": ["10.1/x"]}}, "application/json", id="item-not-object"),
    ],
)
def test_a_search_reply_that_is_not_a_work_list_is_a_failed_search(wire, body, ctype):
    """2973a85 / LESSONS 2026-12-10: `search_bibliographic` read the reply
    outside the `try` that words its failures, so `figcite search` printed
    "error: 'message'" for a 200 that was not a list of works."""
    item = {"DOI": "10.1/x", "score": 12.34, "title": ["T"], "type": "journal-article"}
    wire.replies = [(200, body, ctype), (200, {"message": {"items": [item]}})]

    with pytest.raises(RuntimeError) as e:
        crossref.search_bibliographic("a query")
    assert str(e.value).startswith("CrossRef search failed: ")
    assert e.value.__cause__ is not None

    # Positive control: a real work list on the same route.
    assert crossref.search_bibliographic("a query") == [
        {
            "doi": "10.1/x",
            "score": 12.3,
            "title": "T",
            "year": None,
            "container": "",
            "type": "journal-article",
            "source": "crossref",
        }
    ]


# ============================================================ browser


@pytest.mark.parametrize(
    "reply",
    [
        pytest.param((200, {"status": "error", "message": "bad id"}), id="no-records"),
        pytest.param((200, b"<html>busy</html>", "text/html"), id="not-json"),
    ],
)
def test_an_ncbi_reply_without_records_is_a_failed_lookup_not_no_doi(wire, reply):
    """3a558d2 / LESSONS 2026-12-09: the id converter's reply was read with
    `.get("records", [])`, so a reply that carried no answer read as "this
    PMC article has no DOI"."""
    url = "https://pmc.ncbi.nlm.nih.gov/articles/PMC5383700/"
    wire.replies = [reply, (200, {"records": [{"pmcid": "PMC5383700", "doi": "10.3389/X"}]})]

    with pytest.raises(crossref.LookupUnavailable) as e:
        B.doi_from_ncbi_id(url)
    assert str(e.value).startswith("NCBI id converter failed for PMC5383700: ")

    assert B.doi_from_ncbi_id(url) == "10.3389/X"


@pytest.mark.parametrize(
    "url, doi",
    [
        (
            "https://www.frontiersin.org/articles/10.3389/fpls.2017.00491/full/",
            "10.3389/fpls.2017.00491",
        ),
        (
            "https://www.frontiersin.org/articles/10.3389/fpls.2017.00491/full",
            "10.3389/fpls.2017.00491",
        ),
        ("https://onlinelibrary.wiley.com/doi/epdf/10.1111/mam.12345/", "10.1111/mam.12345"),
        (
            "https://www.biorxiv.org/content/10.1101/2020.01.01.123456v2.full.pdf/",
            "10.1101/2020.01.01.123456",
        ),
    ],
)
def test_a_publisher_view_is_cut_from_a_url_doi_when_a_slash_follows_it(url, doi):
    """182c92d / LESSONS 2026-12-12: the view pattern was anchored at the end
    of the address, so `…/fpls.2017.00491/full/` gave the DOI
    `10.3389/fpls.2017.00491/full`. The slash-less forms are the control."""
    assert B.doi_from_url_text(url) == doi


@pytest.mark.parametrize(
    "url",
    [
        "https://www.nature.com/articles/s41586-020-2649-2",
        "https://www.nature.com/articles/s41586-020-2649-2#Fig1",
        "https://www.nature.com/articles/s41586-020-2649-2?error=cookies_not_supported",
        "https://www.nature.com/articles/s41586-020-2649-2.pdf#page=2",
        "https://www.nature.com/articles/s41586-020-2649-2/",
    ],
)
def test_a_nature_article_gives_its_doi_with_a_query_or_anchor_after_it(url):
    """c3776af / LESSONS 2026-12-12: Nature's pattern was anchored at the end
    of the whole address, so a fragment, query or `.pdf#page=` gave no DOI.
    The bare address is the control; an address that is not an article
    gives none."""
    assert B.doi_from_publisher_pattern(url) == "10.1038/s41586-020-2649-2"
    assert B.doi_from_publisher_pattern("https://www.nature.com/subjects/ecology") is None


def test_an_elsevier_figure_asset_resolves_through_its_pii(wire):
    """3d2dea5: Elsevier's high-resolution figure and PDF are named
    `1-s2.0-<PII>-gr1_lrg.jpg`; the PII in that asset name is now read and
    resolved through CrossRef's alternative-id, `-gr1` kept out of it."""
    url = "https://ars.els-cdn.com/content/image/1-s2.0-S0092867420301234-gr1_lrg.jpg"
    wire.replies = [
        (200, {"message": {"items": [{"DOI": "10.1016/j.cell.2020.01.001"}]}}),
        # Control: two works share the identifier, which is no evidence.
        (200, {"message": {"items": [{"DOI": "10.1/a"}, {"DOI": "10.1/b"}]}}),
    ]

    assert B.doi_from_alternative_id(url) == "10.1016/j.cell.2020.01.001"
    assert B.doi_from_alternative_id(url) is None
    assert [u.split("filter=")[1].split("&")[0] for u in wire.urls] == [
        "alternative-id%3AS0092867420301234"
    ] * 2


def test_a_crossref_check_that_fails_is_lookup_failed_not_none_resolved(monkeypatch):
    """b1727ff / LESSONS 2026-12-14: on two of `url_to_doi`'s three
    verification routes a CrossRef failure was swallowed and reported as
    "candidate DOIs found but none resolved in CrossRef", a settled miss."""
    url = "https://doi.org/10.1234/abc"
    answers: list[Any] = [RuntimeError("CrossRef request failed for 10.1234/abc: timed out"), {}]

    def fetch_work(doi):
        assert doi == "10.1234/abc"
        a = answers.pop(0)
        if isinstance(a, BaseException):
            raise a
        return a

    monkeypatch.setattr(B, "fetch_work", fetch_work)

    assert B.url_to_doi(url, allow_fetch=False) == (
        None,
        "LOOKUP FAILED (not an absence of provenance -- retry): CrossRef verification "
        "failed for 10.1234/abc: CrossRef request failed for 10.1234/abc: timed out",
    )
    # Positive control: CrossRef answers, and the DOI is verified.
    assert B.url_to_doi(url, allow_fetch=False) == (
        "10.1234/abc",
        "the URL itself (verified in CrossRef)",
    )


def _places(path: Path) -> Path:
    """A Firefox profile folder whose places.sqlite has no pages in it."""
    path.mkdir()
    con = sqlite3.connect(path / "places.sqlite")
    con.execute(
        "create table moz_places (id integer primary key, url text, title text, last_visit_date integer)"
    )
    con.execute(
        "create table moz_historyvisits (id integer primary key, place_id integer, visit_date integer)"
    )
    con.commit()
    con.close()
    return path


@pytest.mark.parametrize(
    "process, prefix, suffix",
    [
        (
            "msedge.exe",
            "the capture came from 'msedge', whose history figcite cannot read "
            "(only firefox is supported); ",
            "",
        ),
        ("firefox.exe", "", " (private-browsing windows leave no history)"),
    ],
)
def test_a_history_miss_names_an_unreadable_browser_and_never_blames_private_browsing(
    tmp_path, monkeypatch, process, prefix, suffix
):
    """d3d366a and 8510564 / LESSONS 2026-12-10: a capture from Edge, whose
    history figcite cannot read, was searched for in Firefox's history and
    the miss blamed on private browsing, and on one route the unreadable
    browser went unnamed. Firefox's own miss is the control: only it is
    offered private browsing."""
    prof = _places(tmp_path / "abcd.default")
    monkeypatch.setattr(B, "firefox_profiles", lambda: [prof])

    got = B.resolve_from_capture({"title": "Some page - Mozilla Firefox", "process": process})

    assert got == {
        "url": None,
        "doi": None,
        "grounded": False,
        "evidence": prefix + "no history entry titled 'Some page'" + suffix,
        "history_match": None,
    }

    # The no-profile route names the browser too.
    monkeypatch.setattr(B, "firefox_profiles", lambda: [])
    assert B.resolve_from_capture({"title": "Some page", "process": process})["evidence"] == (
        prefix + "no Firefox profile with a places.sqlite was found"
    )


def test_a_history_sqlite_cannot_read_is_named_not_read_as_no_entry(tmp_path, monkeypatch):
    """b1727ff / LESSONS 2026-12-14: `lookup_by_title` answered None for a
    history copy sqlite could not read, so the evidence blamed private
    browsing for what was a failure to look."""
    prof = tmp_path / "abcd.default"
    prof.mkdir()
    (prof / "places.sqlite").write_bytes(b"this is not a database" * 100)
    monkeypatch.setattr(B, "firefox_profiles", lambda: [prof])
    monkeypatch.setattr(B, "snapshot_history", lambda p: p / "places.sqlite")

    got = B.resolve_from_capture({"title": "Some page", "process": "firefox.exe"})

    assert got["evidence"] == (
        f"could not read the Firefox history copied to {prof / 'places.sqlite'}: "
        "DatabaseError: file is not a database (from profile abcd.default)"
    )
    assert (got["url"], got["doi"], got["grounded"]) == (None, None, False)

    # Positive control: a readable history that holds the page finds it.
    good = _places(tmp_path / "efgh.default")
    con = sqlite3.connect(good / "places.sqlite")
    con.execute("insert into moz_places values (1, 'https://example.org/p', 'Some page', 1)")
    con.commit()
    con.close()
    monkeypatch.setattr(B, "firefox_profiles", lambda: [good])
    monkeypatch.setattr(B, "url_to_doi", lambda url, allow_fetch=True: (None, "no DOI"))
    assert B.resolve_from_capture({"title": "Some page", "process": "firefox.exe"})["evidence"] == (
        "matched exact-title -> https://example.org/p but no DOI"
    )


# ============================================================ pmc


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"errCode": 500, "errMsg": "busy"}, id="no-resultList"),
        pytest.param({"resultList": {}}, id="no-result"),
        pytest.param(None, id="null-body"),
        pytest.param({"resultList": {"result": [None]}}, id="null-record"),
    ],
)
def test_a_europe_pmc_reply_without_an_answer_fails_its_batch_and_only_its_batch(wire, body):
    """5dc1e95 / LESSONS 2026-12-10: the reply was read with `.get` defaults
    outside the per-request boundary, so a reply without an answer reported
    every DOI `not-in-europe-pmc`, and a null body aborted the sweep and
    discarded the batches already answered (b9d872f: one bad request must
    not erase every other answer). The second batch is the control."""
    rec = {"doi": "10.1/B", "pmcid": "PMC1", "title": "T", "pubYear": "2020", "isOpenAccess": "Y"}
    wire.replies = [(200, body), (200, {"resultList": {"result": [rec]}})]

    got = pmc.lookup_dois(["10.1/A", "10.1/B"], batch=1)

    assert got.records == [pmc.PmcRecord("10.1/b", "PMC1", "T", "2020", True)]
    assert list(got.unreachable) == ["10.1/a"]
    assert got.unreachable["10.1/a"].startswith("lookup did not complete: ")


# ============================================================ provenance


def test_a_jpeg_citation_is_stored_as_utf8_not_ascii_with_question_marks(tmp_path):
    """a7c3ba0 / LESSONS 2026-12-12: the EXIF description and copyright were
    handed to Pillow as `str`, which it writes as ASCII with "replace", so
    `Müller` was stored and read back as `M?ller`."""
    src = tmp_path / "fig.jpg"
    Image.new("RGB", (40, 30), (10, 120, 200)).save(src, "JPEG")
    cite = "Müller, Ö. & Ñúñez — Café (2020)"

    provenance.embed(src, tmp_path / "out.jpg", Record(citation=cite, confirmed=True))
    blob = (tmp_path / "out.jpg").read_bytes()

    with Image.open(io.BytesIO(blob)) as im:
        exif = im.getexif()
        stored = {tag: str(exif[tag]).encode("latin-1") for tag in (0x010E, 0x8298)}
    assert stored == {0x010E: cite.encode("utf-8"), 0x8298: cite.encode("utf-8")}
    got = provenance.read_embedded(blob)
    assert got is not None and got.citation == cite

    # Positive control: an ASCII citation reads back the same way.
    provenance.embed(src, tmp_path / "ascii.jpg", Record(citation="Smith (2020)", confirmed=True))
    back = provenance.read_embedded((tmp_path / "ascii.jpg").read_bytes())
    assert back is not None and back.citation == "Smith (2020)"


def test_a_transparent_webp_stays_transparent_when_tagged(tmp_path):
    """ad1644b / LESSONS 2026-12-12: `embed_image` converted every image to
    RGB before writing the PNG that carries the record, so a transparent
    WebP was tagged with its background opaque black."""
    clear = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    clear.paste((255, 0, 0, 255), (8, 8, 24, 24))
    clear.save(tmp_path / "clear.webp", "WEBP", lossless=True)
    Image.new("RGB", (32, 32), (0, 200, 0)).save(tmp_path / "solid.webp", "WEBP", lossless=True)

    provenance.embed(
        tmp_path / "clear.webp", tmp_path / "clear.webp.out.webp", Record(citation="x")
    )
    provenance.embed(tmp_path / "solid.webp", tmp_path / "solid.out.webp", Record(citation="x"))

    with Image.open(tmp_path / "clear.webp.out.png") as im:
        assert (im.format, im.mode, im.getpixel((0, 0)), im.getpixel((16, 16))) == (
            "PNG",
            "RGBA",
            (0, 0, 0, 0),
            (255, 0, 0, 255),
        )
    # Positive control: an opaque figure stays an opaque RGB one.
    with Image.open(tmp_path / "solid.out.png") as im:
        assert (im.format, im.mode, im.getpixel((0, 0))) == ("PNG", "RGB", (0, 200, 0))


def test_finalize_names_the_png_it_wrote_for_a_webp(home, tmp_path):
    """f96707b / LESSONS 2026-12-14: `_actions.finalize` returned the name
    it asked `embed` to write, but `embed` writes a WebP as a PNG beside it,
    so `figcite tag figure.webp` printed a path that does not exist."""
    Image.new("RGB", (40, 30), (1, 2, 3)).save(tmp_path / "fig.webp", "WEBP")
    (tmp_path / "fig.png").write_bytes(png_bytes())
    rec = Record(citation="C", short_cite="Smith 2020", captured_local="2026-01-02T03:04:05-05:00")

    got = _actions.finalize(tmp_path / "fig.webp", rec, None)

    assert got == store.LIBRARY / "Smith-2020--20260102T030405.png"
    assert got.is_file() and Image.open(got).format == "PNG"
    assert not (store.LIBRARY / "Smith-2020--20260102T030405.webp").exists()

    # Positive control: a PNG is filed at the name asked for.
    rec2 = Record(citation="C", short_cite="Jones 2021", captured_local="2026-01-02T03:04:05")
    got2 = _actions.finalize(tmp_path / "fig.png", rec2, None)
    assert got2 == store.LIBRARY / "Jones-2021--20260102T030405.png" and got2.is_file()


def test_a_wrong_typed_field_from_untrusted_json_is_refused_where_it_is_read():
    """69180f1 / issue #11: a sidecar or PNG chunk holding `"doi": [null]`
    reached `.lower()` and crashed in a renderer; `Record` now checks each
    field where it is made."""
    with pytest.raises(ValueError) as e:
        Record.from_dict({"doi": [None], "citation": "C"})
    assert str(e.value) == "Record.doi must be a string or null, not list: [None]"
    with pytest.raises(ValueError) as e:
        Record.from_dict({"authors": "Smith", "citation": "C"})
    assert str(e.value) == "Record.authors must be a list of strings, not str: 'Smith'"

    # Positive control: the same fields, of the right types, are read.
    r = Record.from_dict({"doi": "10.1/x", "authors": ["Smith"], "citation": "C"})
    assert (r.doi, r.authors, r.citation) == ("10.1/x", ["Smith"], "C")


# ============================================================ pdfgrab


def _pdf(path: Path, *, text: str = "no identifiers here", xmp: str | None = None) -> Path:
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), text)
    if xmp is not None:
        doc.set_xml_metadata(xmp)
    doc.save(str(path))
    doc.close()
    return path


def test_a_doi_stamped_only_in_xmp_is_found_there(tmp_path):
    """84b93db / LESSONS 2026-12-12: `discover_doi` handed `find_dois` the
    XMP packet's xref number (an int) inside `except Exception: pass`, so a
    DOI stamped only in XMP was lost while the message said XMP was searched."""
    packet = (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
        'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/">'
        "<prism:doi>10.1093/plphys/kiad510</prism:doi></rdf:Description></rdf:RDF></x:xmpmeta>"
    )

    assert pdfgrab.discover_doi(_pdf(tmp_path / "x.pdf", xmp=packet)) == (
        "10.1093/plphys/kiad510",
        "pdf XMP packet",
    )
    # Positive control: with no DOI anywhere, the miss says what was read.
    assert pdfgrab.discover_doi(_pdf(tmp_path / "none.pdf")) == (
        None,
        "no DOI in metadata, XMP, or the first 2 pages of text",
    )


@pytest.mark.parametrize(
    "rect, dpi, message",
    [
        (
            (float("nan"), 0, 1, 1),
            72,
            "rect coordinates must be finite numbers, not (nan, 0, 1, 1)",
        ),
        (
            (0, 0, float("inf"), 1),
            72,
            "rect coordinates must be finite numbers, not (0, 0, inf, 1)",
        ),
        ((0.5, 0, 0.5, 1), 72, "rect wants x0 < x1 and y0 < y1, got (0.5, 0, 0.5, 1)"),
        ((0, 0, 1, 1), 0, "dpi must be positive, not 0"),
    ],
)
def test_crop_refuses_a_rect_or_dpi_mupdf_cannot_render(tmp_path, rect, dpi, message):
    """69180f1 / issue #11 item 2: NaN/inf rects rendered a wrong image and
    reported success, and dpi 0 or an empty rect raised a raw native error."""
    pdf = _pdf(tmp_path / "x.pdf")
    with pytest.raises(ValueError) as e:
        pdfgrab.crop(pdf, 1, tmp_path / "bad.png", rect=rect, frac=True, dpi=dpi)
    assert str(e.value) == message
    assert not (tmp_path / "bad.png").exists()

    # Positive control: the top half of the page, at 72 dpi.
    got = pdfgrab.crop(pdf, 1, tmp_path / "ok.png", rect=(0, 0, 1, 0.5), frac=True, dpi=72)
    assert (got["rect_points"], got["pixels"]) == ([0.0, 0.0, 595.0, 421.0], [595, 421])


# ============================================================ deck (.pptx)


def _deck(path: Path, blob: bytes) -> Path:
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(io.BytesIO(blob), Inches(1), Inches(1), Inches(3), Inches(2))
    prs.save(str(path))
    return path


@pytest.mark.parametrize(
    "citation, alt",
    [
        pytest.param(
            "Smith, J.\x0bA title.\x0cJournal￿",
            "Smith, J. A title. Journal  https://doi.org/10.1/x",
            id="controls",
        ),
        pytest.param(
            "Smith, J. A title. Journal",
            "Smith, J. A title. Journal https://doi.org/10.1/x",
            id="control-printable",
        ),
    ],
)
def test_a_control_character_in_a_citation_is_written_into_a_deck_as_a_space(
    home, tmp_path, citation, alt
):
    """401e171 / LESSONS 2026-12-14: `set_alt_text` set a record's text as an
    XML attribute, which lxml refuses for a vertical tab (Office's soft line
    break), so `figcite apply deck.pptx` failed with "All strings must be XML
    compatible". A printable citation is the control."""
    from pptx import Presentation

    blob = png_bytes()
    store.put(
        Record(
            sha256=provenance.sha256_bytes(blob),
            doi="10.1/x",
            citation=citation,
            short_cite="Smith 2020",
            confirmed=True,
        )
    )
    out = tmp_path / "talk.cited.pptx"

    rep = deck.apply(_deck(tmp_path / "talk.pptx", blob), out)

    assert (rep["pictures"], rep["cited"], rep["unsourced"]) == (1, 1, 0)
    prs = Presentation(str(out))
    ((pic, _),) = list(deck.iter_pictures(prs.slides[0]))
    assert deck.get_alt_text(pic) == alt
    credits = [s.text_frame.text for s in prs.slides[1].shapes if s.has_text_frame]
    assert credits == ["Image credits", "[1] " + alt]


def test_a_credits_slide_with_no_entries_has_no_blank_line_above_the_warning():
    """9f1c324 / LESSONS 2026-12-11: when every picture was unsourced, the
    missing-source note was added as a second paragraph under an empty first
    one. One entry is the control: entry first, then the note."""
    from pptx import Presentation

    def body(entries):
        prs = Presentation()
        deck._add_credits_slides(
            prs, entries, "⚠ 1 image(s) on slide(s) 2 have no recorded source."
        )
        (shape,) = [s for s in prs.slides[0].shapes if s.name == f"{deck.CREDITS_MARKER}-body-0"]
        return [p.text for p in shape.text_frame.paragraphs]

    assert body([]) == ["⚠ 1 image(s) on slide(s) 2 have no recorded source."]
    assert body(["[1] Smith (2020)."]) == [
        "[1] Smith (2020).",
        "⚠ 1 image(s) on slide(s) 2 have no recorded source.",
    ]


# ============================================================ pdfdeck (.pdf)


def test_a_credit_pasted_with_line_breaks_is_drawn_as_one_paragraph(tmp_path):
    """53b1373 / LESSONS 2026-12-14: `_measure` sized each credit from its
    words while `insert_textbox` started a new line at every break, so a
    citation pasted with `\\r\\n` stopped `figcite apply deck.pdf` with "text
    does not fit". The one-line citation is the control."""
    broken = "[1] Smith, Jane (2020).\r\nA title.\r\nJournal of Things\r\n3: 1-9."
    doc = pymupdf.open()
    doc.new_page()

    assert pdfdeck._credits_pages(doc, [broken, "[2] Jones (2021). Another."], "") == 1

    lines = doc[1].get_text().splitlines()
    assert lines == [
        "Image credits",
        "[1] Smith, Jane (2020). A title. Journal of Things 3: 1-9.",
        "[2] Jones (2021). Another.",
    ]


def test_a_caption_for_a_figure_that_overhangs_the_page_stays_on_the_page():
    """1c6acab / LESSONS 2026-12-11: the caption box was taken from the
    image's own edges, so for a full-bleed figure it was drawn below the
    page, unseen, and `_fit_textbox` reported success."""
    doc = pymupdf.open()
    doc.new_page(width=600, height=400)
    doc.new_page(width=600, height=400)
    over, inside = doc[0], doc[1]

    pdfdeck._caption(over, pymupdf.Rect(-30, 50, 630, 450), "[1] Smith 2020")
    pdfdeck._caption(inside, pymupdf.Rect(100, 50, 400, 250), "[1] Smith 2020")

    everywhere = pymupdf.Rect(-1e4, -1e4, 1e4, 1e4)
    # The box is (0, 379, 600, 399): the page's last 21 points, against the
    # visible part of the figure. The control's is (100, 251, 400, 271),
    # just under its figure.
    for page, top, bottom in ((over, 379, 399), (inside, 251, 271)):
        words = page.get_text("words", clip=everywhere)
        assert [w[4] for w in words] == ["[1]", "Smith", "2020"]
        assert all(top <= w[1] and w[3] <= bottom for w in words), words


def test_an_image_pymupdf_cannot_extract_is_counted_not_dropped(home, tmp_path):
    """3fec2f0 / LESSONS 2026-12-14: `iter_pdf_images` answered an image it
    could not extract with `continue`, so the audit counted one picture fewer
    than the PDF shows. The readable image beside it is the control."""
    doc = pymupdf.open()
    for colour in ((200, 30, 30), (30, 30, 200)):
        doc.new_page().insert_image(pymupdf.Rect(72, 72, 288, 216), stream=png_bytes(colour=colour))
    xref = doc[1].get_images(full=True)[0][0]
    doc.xref_set_key(xref, "ColorSpace", "/NoSuchSpace")
    doc.save(str(tmp_path / "deck.pdf"))
    doc.close()

    rep = pdfdeck.audit(tmp_path / "deck.pdf")

    assert (rep["pictures"], rep["tagged"], rep["untagged_substantive"]) == (2, 0, 2)
    assert [(r["page"], r["matched_by"]) for r in rep["rows"]] == [
        (1, "no match"),
        (2, "unreadable image (FzErrorSyntax: code=8: unknown colorspace: NoSuchSpace)"),
    ]


def test_a_query_image_that_cannot_be_decoded_is_could_not_decide_not_an_oserror():
    """f51dce7: `by_dhash` handed the query to PIL outside its verdicts, so
    `figcite whereis` on a truncated or non-image file escaped as OSError
    rather than answering; and an undecodable query must never be NoMatch,
    an absence asserted on a search that never ran."""
    from types import SimpleNamespace

    from figcite import match

    blob = png_bytes()
    rows = [
        SimpleNamespace(
            doi="10.1/x", pmcid="PMC1", label="Figure 1", dhash=provenance.dhash_bytes(blob)
        )
    ]

    assert match.by_dhash(blob[:40], rows) == match.CouldNotDecide(
        "the query image could not be decoded"
    )
    assert match.by_dhash(b"not an image", rows) == match.CouldNotDecide(
        "the query image could not be decoded"
    )
    # Positive control: the figure itself is found, at distance 0.
    assert match.by_dhash(blob, rows) == match.Match(
        doi="10.1/x",
        pmcid="PMC1",
        label="Figure 1",
        method="dhash",
        score=0.0,
        margin=64.0,
        score_label="hamming 0",
    )


# ============================================================ web UI


class _Serving:
    def __enter__(self) -> int:
        self.srv = web.make_server(0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        return self.srv.server_address[1]

    def __exit__(self, *exc: Any) -> None:
        self.srv.shutdown()
        self.srv.server_close()


def _ask(port: int, method: str, path: str, body: bytes = b"", **headers: str):
    """(status, headers as sent, body) for one request over a real socket."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    hdrs = {"Host": f"127.0.0.1:{port}", **{k.replace("_", "-"): v for k, v in headers.items()}}
    if method == "POST":
        hdrs["Content-Length"] = str(len(body))
    conn.request(method, path, body=body or None, headers=hdrs)
    r = conn.getresponse()
    got = (r.status, r.getheaders(), r.read())
    conn.close()
    return got


def test_the_ui_page_refuses_to_be_framed_and_json_replies_carry_no_page_headers(monkeypatch):
    """f3504b0 / LESSONS 2026-12-14: `figcite ui` served its page with no
    framing policy, so another site could frame its one-click buttons."""
    monkeypatch.setattr(service, "pending_items", lambda: [])
    with _Serving() as port:
        status, headers, body = _ask(port, "GET", "/")
        api = _ask(port, "GET", "/api/pending")

    assert status == 200 and body == web.PAGE.encode()
    assert [h for h in headers if h[0] not in ("Server", "Date")] == [
        ("Content-Type", "text/html; charset=utf-8"),
        ("Content-Length", str(len(web.PAGE.encode()))),
        ("X-Frame-Options", "DENY"),
        ("Content-Security-Policy", "frame-ancestors 'none'"),
    ]
    # Control: the JSON route is answered, without the page's headers.
    assert (api[0], api[2]) == (200, b'{"items": []}')
    assert [h[0] for h in api[1]] == ["Server", "Date", "Content-Type", "Content-Length"]


def test_a_get_whose_service_call_fails_is_answered_not_hung_up(monkeypatch):
    """e8fcb03 / LESSONS 2026-12-14: `do_GET` caught only what
    `service.thumbnail` documents, so a cut-off staged PNG (Pillow's OSError)
    closed the connection with no response at all."""

    def thumbnail(ref, max_px=480):
        if ref == "staged:cut.png":
            raise OSError("image file is truncated")
        return b"\x89PNG-bytes", "image/png"

    monkeypatch.setattr(service, "thumbnail", thumbnail)
    with _Serving() as port:
        bad = _ask(port, "GET", "/api/thumb?ref=staged:cut.png")
        good = _ask(port, "GET", "/api/thumb?ref=staged:ok.png")

    assert (bad[0], bad[2]) == (500, b'{"error": "OSError: image file is truncated"}')
    assert (good[0], good[2]) == (200, b"\x89PNG-bytes")


def test_a_reply_whose_body_write_fails_is_not_followed_by_a_second_status_line(monkeypatch):
    """ca17b5a / LESSONS 2026-12-14: the catch-all wrapped the response's own
    writes, so a body write that failed after a 200 was committed was
    answered with a 500 on the same connection."""
    attempts: list[bytes] = []

    class Gone:
        closed = False

        def write(self, data):
            attempts.append(bytes(data))
            raise BrokenPipeError(32, "Broken pipe")

        def flush(self):
            pass

        def close(self):
            pass

    real = web._Handler.end_headers

    def end_headers(self):
        real(self)
        if self.path.startswith("/api/thumb"):
            self.wfile = Gone()

    monkeypatch.setattr(web._Handler, "end_headers", end_headers)
    monkeypatch.setattr(service, "thumbnail", lambda ref, max_px=480: (b"PNG", "image/png"))
    monkeypatch.setattr(service, "pending_items", lambda: [])
    with _Serving() as port:
        import socket

        with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
            s.sendall(f"GET /api/thumb?ref=x HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
            sent = b""
            while chunk := s.recv(65536):
                sent += chunk
        ok = _ask(port, "GET", "/api/pending")

    assert sent.count(b"HTTP/1.0 ") == 1 and sent.startswith(b"HTTP/1.0 200 OK\r\n")
    assert attempts == [b"PNG"]
    # Control: a reply whose write succeeds arrives whole.
    assert (ok[0], ok[2]) == (200, b'{"items": []}')


def test_a_forged_host_or_foreign_origin_is_refused_and_a_local_one_served(monkeypatch):
    """6a940ed / d07cf5d (round-2 web-security review): a DNS-rebound page
    could read `/api/pending` and a page the user merely visits could POST;
    a field the route does not know was splatted into the service call."""
    skipped: list[str] = []
    monkeypatch.setattr(service, "skip", skipped.append)
    monkeypatch.setattr(service, "pending_items", lambda: [])
    body = json.dumps({"ref": "staged:a.png"}).encode()
    with _Serving() as port:
        forged = _ask(port, "GET", "/api/pending", Host="evil.example:80")
        foreign = _ask(port, "POST", "/api/skip", body, Origin="https://evil.example")
        extra = _ask(port, "POST", "/api/skip", json.dumps({"ref": "a", "out": "/x"}).encode())
        local = _ask(port, "POST", "/api/skip", body, Origin=f"http://localhost:{port}")

    assert (forged[0], forged[2]) == (403, b'{"error": "unrecognized Host"}')
    assert (foreign[0], foreign[2]) == (403, b'{"error": "cross-origin request refused"}')
    assert (extra[0], extra[2]) == (400, b'{"error": "unknown field(s): out"}')
    assert (local[0], local[2]) == (200, b'{"ok": true}')
    assert skipped == ["staged:a.png"]


# ============================================================ CLI


def _ghostcite(tmp_path: Path, monkeypatch, answer: str) -> None:
    """A `ghostcite` on PATH that prints `answer` whatever it is asked."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    exe = bin_dir / "ghostcite"
    exe.write_text(f"#!/bin/sh\ncat <<'EOF'\n{answer}\nEOF\n")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


def test_bib_check_reports_a_ghostcite_answer_without_a_verdict_as_an_error(
    home, tmp_path, monkeypatch, capsys
):
    """716c922 / LESSONS 2026-12-12: `figcite bib --check` read ghostcite's
    JSON with `.get` defaults, so an answer holding no verdict printed
    "0 finding(s)" and exited 0, the clean result `--check` exists to earn."""
    store.put(
        Record(
            sha256="a" * 64,
            doi="10.1/x",
            citation="Smith (2020).",
            authors=["Smith, J"],
            year=2020,
            title="T",
            container="J",
            confirmed=True,
        )
    )
    out = tmp_path / "refs.bib"

    _ghostcite(tmp_path, monkeypatch, '{"ok": true}')
    assert cli.main(["bib", "-o", str(out), "--check"]) == 1
    o, e = capsys.readouterr()
    assert o == f"wrote {out}\n"
    assert e.splitlines()[-2:] == [
        'error: could not read a verdict in ghostcite\'s answer (it has no summary and findings): {"ok": true}',
        "  (FIGCITE_TRACEBACK=1 for the full traceback)",
    ]

    # Positive control: a clean verdict is clean.
    _ghostcite(
        tmp_path,
        monkeypatch,
        '{"summary": {"total": 1, "with_doi": 1, "findings": 0}, "findings": []}',
    )
    assert cli.main(["bib", "-o", str(out), "--check"]) == 0
    o, e = capsys.readouterr()
    assert o == f"wrote {out}\n\nghostcite: 1 entr(ies), 1 with a DOI, 0 finding(s)\n"


@pytest.mark.parametrize("suffix", [".pptx", ".pdf"])
def test_apply_names_its_manifest_after_the_cited_copy_not_over_the_users_files(
    home, tmp_path, capsys, suffix
):
    """f0079b4 and 89d81fb / LESSONS 2026-12-10: from 0.1.0 `figcite apply
    talk.pptx` wrote its manifest to talk.csv / talk.json over the user's own
    files, not talk.cited.csv / .json as the README says, and on a PDF never
    named the JSON half."""
    src = tmp_path / f"talk{suffix}"
    if suffix == ".pptx":
        from pptx import Presentation

        Presentation().save(str(src))
    else:
        _pdf(src)
    (tmp_path / "talk.csv").write_text("my,own\n")
    (tmp_path / "talk.json").write_text('{"mine": 1}')

    assert cli.main(["apply", str(src)]) == 0

    noun = "picture(s)" if suffix == ".pptx" else "image(s)"
    assert capsys.readouterr().out == (
        f"wrote {tmp_path}/talk.cited{suffix}\n"
        f"  0 {noun}, 0 credited, 0 unsourced\n"
        f"  manifest: {tmp_path}/talk.cited.csv\n"
        f"            {tmp_path}/talk.cited.json\n"
    )
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("talk")) == sorted(
        [
            "talk.csv",
            "talk.json",
            f"talk{suffix}",
            f"talk.cited{suffix}",
            "talk.cited.csv",
            "talk.cited.json",
        ]
    )
    # The user's own files, byte for byte.
    assert (tmp_path / "talk.csv").read_text() == "my,own\n"
    assert (tmp_path / "talk.json").read_text() == '{"mine": 1}'


def test_the_help_summary_says_audit_reads_a_pdf_too(capsys, monkeypatch):
    """8599ad7 / LESSONS 2026-12-10: `figcite --help` summarised `audit` as
    covering "a .pptx" though it reads PDF decks too. `apply`'s line is the
    control, unchanged."""
    monkeypatch.setenv("COLUMNS", "120")  # no wrap, whatever the terminal
    with pytest.raises(SystemExit) as e:
        cli.main(["--help"])
    assert e.value.code == 0
    lines = [" ".join(ln.split()) for ln in capsys.readouterr().out.splitlines()]
    assert "audit report provenance coverage of a .pptx or .pdf" in lines
    assert "apply write alt-text, captions, credits slide, manifest" in lines


def test_corpus_build_asks_about_a_doi_held_in_zoteros_doi_field(monkeypatch):
    """3817fa5 / LESSONS 2026-12-11: `_corpus_dois` ran the raw-API extractor
    `zotero._doi_of` over snapshot items, which hold the DOI under `doi`, so
    every paper whose DOI sat in Zotero's DOI field was dropped."""
    from figcite import zotero

    snapshot = [
        {"key": "A", "title": "From the DOI field", "doi": "10.1/field", "url": ""},
        {
            "key": "B",
            "title": "From a doi.org url",
            "doi": "10.1/url",
            "url": "https://doi.org/10.1/url",
        },
        {"key": "C", "title": "No DOI at all", "doi": "", "url": "https://example.org"},
    ]
    asked: list[Any] = []

    def library(max_age_hours=24.0, **kw):
        asked.append(max_age_hours)
        return snapshot

    monkeypatch.setattr(zotero, "library", library)

    assert cli._corpus_dois() == ["10.1/field", "10.1/url"]
    assert asked == [None]


def test_figcite_never_loads_pymupdfs_deprecated_fitz_alias():
    """246807c / LESSONS 2026-12-11: figcite imported PyMuPDF as `fitz`, so
    every PDF command printed PyMuPDF's deprecation notice. A fresh
    interpreter that imports every PDF module must not load `fitz`; the
    same interpreter does load `pymupdf` (the control)."""
    code = (
        "import sys;"
        "import figcite.cli, figcite.pdfdeck, figcite.pdfgrab;"
        "print('fitz' in sys.modules, 'pymupdf' in sys.modules)"
    )
    r = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=Path(__file__).resolve().parents[1],
    )
    assert (r.returncode, r.stdout, r.stderr) == (0, "False True\n", "")


# ============================================================ autostart, clipboard


def test_a_reinstall_that_cannot_be_ascii_leaves_the_working_launcher_intact(
    home, tmp_path, monkeypatch
):
    """a4b279e / LESSONS 2026-12-12: `install` wrote the launcher with
    `write_text(..., encoding="ascii")`, which truncates before it encodes,
    so a non-ASCII path left an empty launcher in Startup. PowerShell is
    never started: the Windows paths are stood in for."""
    from figcite import autostart

    vbs = tmp_path / "Startup" / autostart.VBS_NAME
    vbs.parent.mkdir()
    monkeypatch.setattr(autostart, "_startup_dir_win", lambda: "C:\\Users\\REX\\Startup")
    monkeypatch.setattr(autostart, "win_to_wsl", lambda p: str(vbs))
    monkeypatch.setattr(autostart, "wsl_to_win", lambda p: "C:\\log\\watch.log")
    monkeypatch.setattr(autostart, "_launcher", lambda: "/home/rex/.local/bin/figcite")
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    working = b"' the launcher a working install wrote\r\n"
    vbs.write_bytes(working)

    monkeypatch.setattr(store, "DATA_DIR", tmp_path / "Données")
    with pytest.raises(UnicodeEncodeError):
        autostart.install(hours=24.0, start_now=False)
    assert vbs.read_bytes() == working

    # Positive control: an ASCII folder installs the new launcher.
    monkeypatch.setattr(store, "DATA_DIR", tmp_path / "Donnees")
    got = autostart.install(hours=24.0, start_now=False)
    assert (got["ok"], got["started"], got["vbs"]) == (
        True,
        False,
        "C:\\Users\\REX\\Startup\\figcite-watch.vbs",
    )
    assert vbs.read_bytes() == autostart.vbs_source(24.0).encode("ascii")


def test_enrich_reads_its_own_context_file_for_a_dotted_capture_name(tmp_path, monkeypatch, capsys):
    """6434111 / LESSONS 2026-12-10: `enrich` spelt the context file with a
    chained `with_suffix`, which names clip-1's file for clip-1.5.png, so a
    dotted capture read another capture's window title and process."""
    for stem, title in (("clip-1", "Paper one"), ("clip-1.5", "Paper one point five")):
        (tmp_path / f"{stem}.png").write_bytes(png_bytes())
        (tmp_path / f"{stem}.capture.json").write_text(
            json.dumps({"title": title}), encoding="utf-8"
        )
    seen: list[dict] = []

    def infer_source(cap):
        seen.append(cap)
        return {"doi": None, "candidates": [], "doi_evidence": "nothing"}

    monkeypatch.setattr(clipboard, "infer_source", infer_source)

    got = clipboard.enrich(tmp_path / "clip-1.5.png")
    clipboard.enrich(tmp_path / "clip-1.png")  # the control: an undotted name

    assert seen == [{"title": "Paper one point five"}, {"title": "Paper one"}]
    assert got["capture"] == {"title": "Paper one point five"}
    written = json.loads((tmp_path / "clip-1.5.pending.json").read_text(encoding="utf-8"))
    assert written == {
        "png": str(tmp_path / "clip-1.5.png"),
        "capture": {"title": "Paper one point five"},
        "inference": {"doi": None, "candidates": [], "doi_evidence": "nothing"},
    }
    assert capsys.readouterr().out == "    no source inferred: nothing\n" * 2


# ============================================== still present: strict xfails


@pytest.mark.xfail(
    strict=True,
    reason="crossref.fetch_work reads a 200 reply outside its try, so a reply that is "
    "not a work (HTML, no 'message') escapes as a bare JSONDecodeError/KeyError naming "
    "no DOI, not a RuntimeError naming the failed lookup",
)
@pytest.mark.parametrize(
    "reply",
    [
        pytest.param(
            (200, b"<html>Service temporarily unavailable</html>", "text/html"), id="html"
        ),
        pytest.param((200, {"status": "ok"}), id="no-message"),
    ],
)
def test_a_work_reply_that_is_not_a_work_is_a_failed_lookup_naming_the_doi(wire, cache, reply):
    """2973a85 fixed this class in `search_bibliographic`; LESSONS
    2026-12-10 notes that `fetch_work` beside it reads its reply outside its
    `try` in the same way and has no test. `figcite tag fig.png --doi
    10.1234/abc` then prints "error: 'message'" or "error: Expecting value:
    line 1 column 1 (char 0)", which names neither CrossRef nor the DOI."""
    # Positive control first, so the xfail is the refusal and not this.
    wire.replies = [(200, {"status": "ok", "message": work()})]
    assert crossref.fetch_work("10.1234/abc") == work()
    (cache / "10.1234_abc.json").unlink()

    wire.replies = [reply]
    # Today a JSONDecodeError or KeyError escapes this `raises`, which is
    # the failure the xfail stands for.
    with pytest.raises(RuntimeError) as e:
        crossref.fetch_work("10.1234/abc")
    assert "10.1234/abc" in str(e.value)
    assert list(cache.iterdir()) == []


@pytest.mark.xfail(
    strict=True,
    reason="store.finalize_into_library returns the name it asked embed() to write, "
    "but embed() writes a WebP/GIF/TIFF/BMP as a PNG beside it, so the path returned "
    "does not exist (the bug f96707b fixed in _actions.finalize, left in its copy)",
)
def test_finalize_into_library_names_the_png_it_wrote_for_a_webp(home, tmp_path):
    """LESSONS 2026-12-14 (f96707b): "`store.finalize_into_library`, which
    copies the same code, still has it". `clipboard.auto_finalize` prints the
    returned name ("AUTO-TAGGED -> <name>") and compares it with the staged
    capture before deleting that capture."""
    rec = Record(citation="C", short_cite="Smith 2020", captured_local="2026-01-02T03:04:05")
    (tmp_path / "cap.png").write_bytes(png_bytes())
    # Positive control first: a PNG is filed where the name says.
    got = store.finalize_into_library(tmp_path / "cap.png", rec)
    assert got == store.LIBRARY / "Smith-2020--20260102T030405.png" and got.is_file()

    Image.new("RGB", (40, 30), (1, 2, 3)).save(tmp_path / "cap.webp", "WEBP")
    rec2 = Record(citation="C", short_cite="Jones 2021", captured_local="2026-01-02T03:04:05")
    got = store.finalize_into_library(tmp_path / "cap.webp", rec2)
    assert (store.LIBRARY / "Jones-2021--20260102T030405.png").is_file()
    assert got == store.LIBRARY / "Jones-2021--20260102T030405.png"
