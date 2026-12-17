"""Scale audit: many items, long inputs, deep nesting.

Every bound here is a WORK COUNT (requests made, manifest parses, entries
written) or a MEMORY bound (tracemalloc peak), never a wall-clock budget: a
slow host must not fail these, and a fast host must not hide a regression.

Each test pairs the scale case with a positive control on the same code path,
so "refuse everything" or "do nothing" cannot pass it. Network is never
reached: every request goes to a stand-in that records what was asked.

Tests marked `xfail(strict=True)` reproduce a real defect found by this audit
and pass (XPASS -> failure) the moment it is fixed, so the marker has to be
removed together with the fix.
"""

from __future__ import annotations

import io
import json
import random
import re
import socket
import struct
import threading
import tracemalloc
import urllib.parse
from types import SimpleNamespace

import pytest
import requests
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

try:
    import pymupdf as fitz
except ImportError:  # PyMuPDF older than 1.24
    import fitz  # noqa: TID251

from figcite import bibtex, corpus, crossref, deck, pdfdeck, pmc, service, session_tabs, store
from figcite import web, zotero
from figcite.provenance import Record, dhash_bytes, hamming, sha256_bytes

# --------------------------------------------------------------- helpers


def _noise_png(seed: int, size: int = 64) -> bytes:
    """A PNG with real gradients everywhere, so its dhash is comparable."""
    rng = random.Random(seed)
    im = Image.new("L", (size, size))
    im.putdata([rng.randrange(256) for _ in range(size * size)])
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _far_dhashes(n: int, queries: list[str], seed: int = 7) -> list[str]:
    """`n` random comparable dhashes, each further than the fuzzy threshold
    from every query hash, so no picture can match a record perceptually."""
    rng = random.Random(seed)
    out: list[str] = []
    while len(out) < n:
        h = f"{rng.getrandbits(64):016x}"
        bits = bin(int(h, 16)).count("1")
        if 0 < bits < 64 and all(hamming(h, q) > 12 for q in queries):
            out.append(h)
    return out


def _mozlz4_literal_only(payload: bytes) -> bytes:
    """A mozlz4 file holding `payload` as ONE literal-only LZ4 sequence.

    That is a valid LZ4 block (the last sequence of a block is literals with
    no match), so it is what a real encoder may emit for incompressible data.
    """
    n = len(payload)
    body = bytearray()
    if n >= 15:
        body.append(0xF0)
        rest = n - 15
        while rest >= 255:
            body.append(255)
            rest -= 255
        body.append(rest)
    else:
        body.append(n << 4)
    body += payload
    return session_tabs.MAGIC + struct.pack("<I", n) + bytes(body)


def _count_manifest_reads(monkeypatch) -> list[int]:
    """Count full passes over the manifest (every reader goes through iter_records)."""
    calls: list[int] = []
    real = store.iter_records

    def counted():
        calls.append(1)
        yield from real()

    monkeypatch.setattr(store, "iter_records", counted)
    return calls


# ------------------------------------------------------------ the store


def test_a_large_manifest_is_parsed_once_per_line_and_last_write_wins(monkeypatch):
    """2,500 lines, 500 of them overwrites, one corrupt line in the middle:
    every valid line is parsed exactly once and costs only itself."""
    n, overwrites = 2_000, 500
    for i in range(n):
        store.put(Record(sha256=f"{i:064x}", doi=f"10.5555/first.{i}"))
    with open(store.MANIFEST, "a", encoding="utf-8") as fh:
        fh.write('{"sha256": "broken\n')  # a torn write: must cost only itself
    for i in range(overwrites):
        store.put(Record(sha256=f"{i:064x}", doi=f"10.5555/second.{i}"))

    parsed: list[int] = []
    real = Record.from_dict.__func__

    def counting(cls, d):
        parsed.append(1)
        return real(cls, d)

    monkeypatch.setattr(Record, "from_dict", classmethod(counting))
    recs = store.all_records()

    assert len(parsed) == n + overwrites  # the torn line never reached from_dict
    assert len(recs) == n
    assert recs[f"{0:064x}"].doi == "10.5555/second.0"
    assert recs[f"{overwrites - 1:064x}"].doi == f"10.5555/second.{overwrites - 1}"
    # Positive control: records never overwritten keep their only value.
    assert recs[f"{overwrites:064x}"].doi == f"10.5555/first.{overwrites}"
    assert recs[f"{n - 1:064x}"].doi == f"10.5555/first.{n - 1}"


# ------------------------------------------------------ deck / pdf audits


def _deck_of(tmp_path, blobs: list[bytes]):
    prs = Presentation()
    for i, blob in enumerate(blobs):
        p = tmp_path / f"pic{i}.png"
        p.write_bytes(blob)
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        slide.shapes.add_picture(str(p), Inches(1), Inches(1), width=Inches(3))
    out = tmp_path / f"deck{len(blobs)}.pptx"
    prs.save(str(out))
    return out


@pytest.mark.xfail(
    strict=True,
    reason="deck.match_picture ignores the manifest it is handed and re-reads the whole manifest via store.find_similar for every picture with no sha256 hit",
)
def test_deck_audit_reads_the_manifest_once_however_many_pictures_miss(tmp_path, monkeypatch):
    blobs = [_noise_png(100 + i) for i in range(6)]
    queries = [dhash_bytes(b) for b in blobs]
    for i, dh in enumerate(_far_dhashes(40, queries)):
        store.put(Record(sha256=f"{i:064x}", dhash=dh, doi=f"10.5555/other.{i}", confirmed=True))
    reads = _count_manifest_reads(monkeypatch)

    # Positive control: pictures that match by sha256 cost one read in all.
    hit_blobs = [_noise_png(900 + i) for i in range(3)]
    for i, b in enumerate(hit_blobs):
        store.put(
            Record(
                sha256=sha256_bytes(b), dhash=dhash_bytes(b), doi=f"10.5555/hit.{i}", confirmed=True
            )
        )
    rep = deck.audit(_deck_of(tmp_path, hit_blobs))
    assert (rep["pictures"], rep["tagged"]) == (3, 3)
    assert len(reads) == 1

    reads.clear()
    rep = deck.audit(_deck_of(tmp_path, blobs))
    assert (rep["pictures"], rep["tagged"], rep["untagged_substantive"]) == (6, 0, 6)
    assert [r["matched_by"] for r in rep["rows"]] == ["no match"] * 6
    # One read for the audit's own snapshot. Observed: 1 + one per picture (7).
    assert len(reads) == 1, f"{len(reads)} full manifest reads for a 6-picture deck"


@pytest.mark.xfail(
    strict=True,
    reason="pdfdeck.match_image ignores the manifest it is handed and re-reads the whole manifest via store.find_similar for every image with no sha256 hit",
)
def test_pdf_audit_reads_the_manifest_once_however_many_images_miss(tmp_path, monkeypatch):
    def pdf_of(blobs, name):
        doc = fitz.open()
        for b in blobs:
            doc.new_page(width=612, height=792).insert_image(fitz.Rect(72, 72, 360, 360), stream=b)
        path = tmp_path / name
        doc.save(str(path))
        doc.close()
        return path

    def extracted(path):
        doc = fitz.open(str(path))
        try:
            return [im["blob"] for im in pdfdeck.iter_pdf_images(doc)]
        finally:
            doc.close()

    misses = pdf_of([_noise_png(200 + i) for i in range(6)], "miss.pdf")
    queries = [dhash_bytes(b) for b in extracted(misses)]
    for i, dh in enumerate(_far_dhashes(40, queries, seed=8)):
        store.put(Record(sha256=f"{i:064x}", dhash=dh, doi=f"10.5555/other.{i}", confirmed=True))

    # Positive control: images registered by the exact bytes the PDF holds.
    hits = pdf_of([_noise_png(800 + i) for i in range(3)], "hit.pdf")
    for i, b in enumerate(extracted(hits)):
        store.put(
            Record(
                sha256=sha256_bytes(b), dhash=dhash_bytes(b), doi=f"10.5555/hit.{i}", confirmed=True
            )
        )
    reads = _count_manifest_reads(monkeypatch)
    rep = pdfdeck.audit(hits)
    assert (rep["pictures"], rep["tagged"]) == (3, 3)
    assert len(reads) == 1

    reads.clear()
    rep = pdfdeck.audit(misses)
    assert (rep["pictures"], rep["tagged"], rep["untagged_substantive"]) == (6, 0, 6)
    assert len(reads) == 1, f"{len(reads)} full manifest reads for a 6-image PDF"


def test_pictures_under_deeply_nested_groups_are_all_found(tmp_path):
    """120 groups deep (python-pptx's parser refuses past ~250): the walk
    reaches the picture and names its innermost group as the container."""
    img = tmp_path / "a.png"
    img.write_bytes(_noise_png(3))
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(str(img), Inches(0.2), Inches(0.2), width=Inches(1.5))  # control
    shapes = slide.shapes
    for _ in range(120):
        group = shapes.add_group_shape()
        shapes = group.shapes
    shapes.add_picture(str(img), Inches(1), Inches(1), width=Inches(2))
    innermost_id = group.shape_id
    path = tmp_path / "deep.pptx"
    prs.save(str(path))

    found = list(deck.iter_pictures(Presentation(str(path)).slides[0]))
    assert len(found) == 2
    (top, top_container), (nested, container) = found
    assert top_container.slide_id == Presentation(str(path)).slides[0].slide_id
    assert deck._tag(container) == "grpSp"
    assert container.shape_id == innermost_id
    assert deck.audit(path)["pictures"] == 2


# ----------------------------------------------------------- credit pages


def test_pptx_credits_are_chunked_eight_to_a_slide():
    prs = Presentation()
    entries = [f"[{i}] Entry {i}" for i in range(1, 18)]
    made = deck._add_credits_slides(prs, entries, "3 image(s) have no recorded source.")
    assert made == 3

    def texts(slide):
        title = body = None
        for sh in slide.shapes:
            if sh.name.startswith(deck.CREDITS_MARKER + "-body-"):
                body = [p.text for p in sh.text_frame.paragraphs]
            elif sh.name.startswith(deck.CREDITS_MARKER):
                title = sh.text_frame.text
        return title, body

    got = [texts(s) for s in prs.slides]
    assert got == [
        ("Image credits (1/3)", entries[0:8]),
        ("Image credits (2/3)", entries[8:16]),
        ("Image credits (3/3)", entries[16:] + ["3 image(s) have no recorded source."]),
    ]
    # Positive control: eight entries fit one slide with no "(n/m)" counter.
    prs1 = Presentation()
    assert deck._add_credits_slides(prs1, entries[:8], "") == 1
    assert texts(prs1.slides[0]) == ("Image credits", entries[:8])


def test_pdf_credits_spill_onto_new_pages_without_losing_an_entry():
    doc = fitz.open()
    doc.new_page(width=612, height=792)
    entries = [f"[{i}] Author{i}, A. (2020). Title number {i}. Journal {i}." for i in range(1, 121)]
    pages = pdfdeck._credits_pages(doc, entries, "")
    assert pages == doc.page_count - 1
    assert pages >= 2
    # Text extraction is clipped to each page, so an entry drawn off a page
    # would be missing here.
    text = " ".join(doc[i].get_text() for i in range(1, doc.page_count)).replace("\n", " ")
    found = re.findall(r"\[(\d+)\] Author\1,", text)
    assert [int(x) for x in found] == list(range(1, 121))
    headings = [doc[i].get_text().splitlines()[0] for i in range(1, doc.page_count)]
    assert headings == ["Image credits"] + [
        f"Image credits (cont. {k})" for k in range(2, pages + 1)
    ]


@pytest.mark.xfail(
    strict=True,
    reason="pdfdeck._credits_pages draws a missing-sources note taller than a page past the page bottom, so the warning is invisible",
)
def test_the_unsourced_warning_stays_on_the_page_for_a_large_pdf(tmp_path):
    def run(n_pages):
        doc = fitz.open()
        blob, xref = _noise_png(5), 0
        for i in range(n_pages):
            page = doc.new_page(width=612, height=792)
            rect = fitz.Rect(72, 72, 288, 288)  # 3 in: substantive, not decorative
            xref = (
                page.insert_image(rect, stream=blob)
                if i == 0
                else page.insert_image(rect, xref=xref)
            )
        src, out = tmp_path / f"in{n_pages}.pdf", tmp_path / f"out{n_pages}.pdf"
        doc.save(str(src))
        doc.close()
        res = pdfdeck.apply(src, out)
        done = fitz.open(str(out))
        try:
            text = " ".join(done[i].get_text() for i in range(n_pages, done.page_count))
        finally:
            done.close()
        return res, " ".join(text.split())

    # Positive control: 600 unsourced pages, and the whole note is readable.
    res, text = run(600)
    assert res["unsourced"] == 600
    assert "600 image(s) on page(s) 1, 2, 3," in text
    assert "599, 600 have no recorded source." in text

    res, text = run(1500)
    assert res["unsourced"] == 1500
    assert "1500 image(s) on page(s) 1, 2, 3," in text
    assert "1499, 1500 have no recorded source." in text


# ------------------------------------------------------------------ bibtex


# Was a strict xfail until the fix landed: bibtex.cite_key runs past 'z' after 26 collisions and
# emits keys ending '{', '|', '}', which break the .bib
def test_cite_keys_stay_valid_past_twenty_six_collisions():
    recs = [
        Record(doi=f"10.5555/anon.{i}", year=2020, title=f"Report {i}", confirmed=True)
        for i in range(30)
    ]
    rep = bibtex.records_to_bibtex(recs)
    keys = re.findall(r"^@article\{(.*),$", rep["bibtex"], flags=re.M)
    assert rep["included"] == 30
    assert len(keys) == 30
    # Positive control: the first 27 follow the documented a, b, c scheme.
    assert keys[:3] == ["anon2020", "anon2020a", "anon2020b"]
    assert keys[26] == "anon2020z"
    assert len(set(keys)) == 30
    bad = [k for k in keys if not re.fullmatch(r"[a-z0-9]+", k)]
    assert bad == [], f"keys BibTeX cannot parse: {bad}"


# ----------------------------------------------------------- crossref cache


class _Resp:
    def __init__(self, status: int, payload=None):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


@pytest.mark.xfail(
    strict=True,
    reason="crossref._cache_file truncates the sanitised DOI to 180 chars, so two long DOIs sharing that prefix share a cache file and the second is answered with the first's work",
)
def test_two_long_dois_never_share_a_cached_work(tmp_path, monkeypatch):
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "cache")
    asked: list[str] = []

    def fake_get(url, **kw):
        doi = urllib.parse.unquote(url.split("/works/", 1)[1])
        asked.append(doi)
        return _Resp(200, {"message": {"DOI": doi, "title": [f"Work {doi[-2:]}"]}})

    monkeypatch.setattr(crossref, "throttled_get", fake_get)

    # Positive control: short DOIs, each asked once, the second time cached.
    assert crossref.fetch_work("10.5555/short-1")["DOI"] == "10.5555/short-1"
    assert crossref.fetch_work("10.5555/short-2")["DOI"] == "10.5555/short-2"
    assert crossref.fetch_work("10.5555/short-1")["DOI"] == "10.5555/short-1"
    assert asked == ["10.5555/short-1", "10.5555/short-2"]

    stem = "10.5555/" + "a" * 200
    first, second = stem + "-1", stem + "-2"
    assert crossref.fetch_work(first)["DOI"] == first
    got = crossref.fetch_work(second)
    assert asked[2:] == [first, second]
    assert got["DOI"] == second


# ----------------------------------------------------------- PMC / Europe PMC


def test_doi_lookup_batches_by_eight_and_a_failed_batch_costs_only_its_dois(monkeypatch):
    dois = [f"10.5555/paper.{i}" for i in range(17)]
    seen: list[list[str]] = []

    def fake(url, **kw):
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["query"][0]
        batch = re.findall(r'DOI:"([^"]+)"', q)
        seen.append(batch)
        if len(seen) == 2:
            raise requests.exceptions.HTTPError("503 Service Unavailable")
        results = [
            {"doi": d.upper(), "pmcid": f"PMC{i}", "isOpenAccess": "Y", "pubYear": 2020, "title": d}
            for i, d in enumerate(batch)
        ]
        return json.dumps({"resultList": {"result": results}}).encode()

    monkeypatch.setattr(pmc, "_get_with_retry", fake)
    res = pmc.lookup_dois(dois)

    assert seen == [dois[0:8], dois[8:16], dois[16:17]]
    assert sorted(res.unreachable) == sorted(dois[8:16])
    assert set(res.unreachable.values()) == {"lookup did not complete: 503 Service Unavailable"}
    # Positive control: the batches that answered are all kept, lower-cased.
    assert [r.doi for r in res.records] == dois[0:8] + dois[16:17]
    assert all(r.is_open_access for r in res.records)


def _s3_listing(keys, token=None):
    contents = "".join(f"<Contents><Key>{k}</Key></Contents>" for k in keys)
    trunc = "true" if token else "false"
    nxt = f"<NextContinuationToken>{token}</NextContinuationToken>" if token else ""
    return (
        f"<?xml version='1.0'?><ListBucketResult><IsTruncated>{trunc}</IsTruncated>"
        f"{contents}{nxt}</ListBucketResult>"
    ).encode()


@pytest.mark.xfail(
    strict=True,
    reason="pmc.image_urls reads only the first S3 ListObjectsV2 page (1,000 keys) and ignores IsTruncated, so figures listed after it are never indexed",
)
def test_figure_urls_are_read_past_the_first_thousand_keys(monkeypatch):
    def serve(pages):
        asked: list[str] = []

        def fake(url, **kw):
            asked.append(url)
            if "delimiter=" in url:
                return b"<ListBucketResult><CommonPrefixes><Prefix>PMC1.1/</Prefix></CommonPrefixes></ListBucketResult>"
            token = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get(
                "continuation-token"
            )
            return pages[token[0] if token else None]

        monkeypatch.setattr(pmc, "_get", fake)
        return asked

    url = f"{pmc.S3_BUCKET}/PMC1.1/"
    # Positive control: one page, not truncated: its images and nothing else.
    asked = serve({None: _s3_listing(["PMC1.1/a.xml", "PMC1.1/g1.jpg", "PMC1.1/g2.PNG"])})
    assert pmc.image_urls("PMC1") == {"g1.jpg": url + "g1.jpg", "g2.PNG": url + "g2.PNG"}
    assert len(asked) == 2

    # An article whose prefix holds 1,001 objects: S3 lists 1,000 and says so.
    first = [f"PMC1.1/supp-{i:04d}.csv" for i in range(998)] + ["PMC1.1/g1.jpg", "PMC1.1/g2.jpg"]
    asked = serve(
        {
            None: _s3_listing(first, token="page2"),
            "page2": _s3_listing(["PMC1.1/g3.jpg"]),
        }
    )
    got = pmc.image_urls("PMC1")
    assert got == {
        "g1.jpg": url + "g1.jpg",
        "g2.jpg": url + "g2.jpg",
        "g3.jpg": url + "g3.jpg",
    }
    assert len(asked) == 3


@pytest.mark.xfail(
    strict=True,
    reason="corpus.build breaks out of its loop at --limit, so every DOI after that point gets no outcome at all, though the build promises one per DOI",
)
def test_a_limited_corpus_build_still_accounts_for_every_doi(monkeypatch):
    dois = [f"10.5555/oa.{i}" for i in range(5)]
    recs = [
        pmc.PmcRecord(doi=d, pmcid=f"PMC{i}", title=d, year="2020", is_open_access=True)
        for i, d in enumerate(dois)
    ]
    monkeypatch.setattr(pmc, "lookup_dois", lambda ds: pmc.Lookup(records=recs, unreachable={}))
    fetched: list[str] = []
    monkeypatch.setattr(pmc, "figures_of", lambda p: fetched.append(p) or [])
    monkeypatch.setattr(pmc, "image_urls", lambda p: {})
    monkeypatch.setattr(pmc, "licence_of", lambda p: "")

    # Positive control: no limit, one outcome per DOI, every paper fetched.
    out = corpus.build(dois)
    assert [(o.doi, o.status) for o in out] == [(d, "indexed") for d in dois]
    assert fetched == [f"PMC{i}" for i in range(5)]

    fetched.clear()
    out = corpus.build(dois, limit=2)
    assert fetched == ["PMC0", "PMC1"]  # the limit itself is honoured
    assert [o.status for o in out[:2]] == ["indexed", "indexed"]
    assert [o.doi for o in out] == dois, f"outcomes for {len(out)} of {len(dois)} DOIs"


# ------------------------------------------------------------------ Zotero


def test_zotero_paging_reads_every_page_and_stops_on_a_short_or_empty_one(monkeypatch):
    monkeypatch.setattr(zotero, "credentials", lambda: ("key", "42", "user"))

    def library_of(n):
        items = [
            {"data": {"key": f"K{i}", "title": "" if i % 97 == 0 else f"T{i}", "url": ""}}
            for i in range(n)
        ]
        starts: list[int] = []

        def fake_get(url, params=None, headers=None, timeout=None):
            assert url == f"{zotero.API}/users/42/items"
            assert params["limit"] == zotero.PAGE
            starts.append(params["start"])
            page = items[params["start"] : params["start"] + params["limit"]]
            return SimpleNamespace(status_code=200, json=lambda: page)

        monkeypatch.setattr(zotero.requests, "get", fake_get)
        sleeps: list[float] = []
        monkeypatch.setattr(zotero, "time", SimpleNamespace(sleep=sleeps.append))
        return starts, sleeps

    # 250 items: pages of 100, 100, 50; the short page ends the walk.
    starts, sleeps = library_of(250)
    got = zotero.fetch_library()
    assert starts == [0, 100, 200]
    assert sleeps == [0.2, 0.2]
    titled = [i for i in range(250) if i % 97 != 0]  # 0, 97, 194 have no title
    assert [g["key"] for g in got] == [f"K{i}" for i in titled]

    # Exactly two full pages: one more request, answered empty, ends it.
    starts, sleeps = library_of(200)
    got = zotero.fetch_library()
    assert starts == [0, 100, 200]
    assert [g["key"] for g in got] == [f"K{i}" for i in range(200) if i % 97 != 0]
    assert len(got) == 197  # 0, 97 and 194 have no title


# ---------------------------------------------------- Firefox session store


def test_a_large_session_store_yields_every_open_tab_in_order(tmp_path):
    windows, per = 30, 40
    session = {"windows": []}
    expected = []
    for w in range(windows):
        tabs = []
        for t in range(per):
            n = w * per + t
            url = f"https://doi.org/10.5555/paper.{n % 300}"
            # Two history entries; index 1 means the tab was sent Back.
            tabs.append(
                {
                    "index": 1,
                    "entries": [
                        {"url": url, "title": f"Paper {n}"},
                        {"url": f"https://example.org/{n}", "title": "later"},
                    ],
                }
            )
            expected.append({"url": url, "title": f"Paper {n}"})
        session["windows"].append({"tabs": tabs})
    path = tmp_path / "recovery.jsonlz4"
    path.write_bytes(_mozlz4_literal_only(json.dumps(session).encode()))

    assert session_tabs.open_tabs(path) == expected
    cands = session_tabs.tab_candidates(path)
    assert [c["doi"] for c in cands] == [f"10.5555/paper.{i}" for i in range(300)]
    # Positive control: an unreadable store is no tabs, not a crash.
    bad = tmp_path / "bad.jsonlz4"
    bad.write_bytes(b"not mozlz4")
    assert session_tabs.open_tabs(bad) == []


@pytest.mark.xfail(
    strict=True,
    reason="session_tabs.lz4_block_decompress builds the whole output before truncating to the declared size, so a block that expands past it allocates without bound",
)
def test_lz4_output_is_bounded_by_the_declared_size(tmp_path):
    # Positive control: literals, then an overlapping match (offset 1), then
    # trailing literals -- decoded exactly, at the declared size.
    good = bytes([0x2F, ord("a"), ord("b"), 1, 0, 255, 6, 0x30]) + b"xyz"
    want = b"ab" + b"b" * (15 + 255 + 6 + 4) + b"xyz"
    assert session_tabs.lz4_block_decompress(good, len(want)) == want

    # A 64 KiB block whose one match expands to ~16 MiB, in a file whose header
    # declares 16 bytes.
    chunks = 64 * 1024
    block = bytes([0x1F, ord("A"), 1, 0]) + b"\xff" * chunks + b"\x00"
    path = tmp_path / "recovery.jsonlz4"
    path.write_bytes(session_tabs.MAGIC + struct.pack("<I", 16) + block)

    tracemalloc.start()
    try:
        try:
            out = session_tabs.read_mozlz4(path)
        except ValueError:
            out = None  # refusing the oversized block is an equally good answer
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert out in (None, b"A" * 16)
    assert peak < 2 * 1024 * 1024, f"decoding a 16-byte file peaked at {peak:,} bytes"


# ---------------------------------------------------------- deep nesting


def _deep_json(depth: int) -> str:
    return "[" * depth + "]" * depth


# Was a strict xfail until the fix landed: service._library_path_for skipped a sidecar json.loads
# raises ValueError on, but a deeply nested one raised RecursionError, which escaped and failed
# every thumbnail lookup. Whether it raised at all depended on the stack rlimit (8 MB: raised;
# 64 MB or unlimited on CPython 3.14: parsed), so the xfail XPASSed on a runner with a big stack.
def test_a_deeply_nested_sidecar_is_skipped_like_any_unreadable_one():
    lib = store.LIBRARY
    lib.mkdir(parents=True, exist_ok=True)
    blob = _noise_png(41, size=32)
    sha = sha256_bytes(blob)
    (lib / "b-real.png").write_bytes(blob)
    (lib / "b-real.png.figcite.json").write_text(json.dumps({"sha256": sha}), encoding="utf-8")
    store.put(Record(sha256=sha, doi="10.5555/real", confirmed=True))

    # Positive control: a sidecar that is not JSON at all sorts first and is skipped.
    (lib / "a-garbled.png.figcite.json").write_text("{not json", encoding="utf-8")
    png, mime = service.thumbnail(f"filed:{sha}")
    assert mime == "image/png"
    assert Image.open(io.BytesIO(png)).size == (32, 32)

    (lib / "a-nested.png.figcite.json").write_text(_deep_json(100_000), encoding="utf-8")
    png, mime = service.thumbnail(f"filed:{sha}")
    assert mime == "image/png"
    assert Image.open(io.BytesIO(png)).size == (32, 32)


# Was a strict xfail until the fix landed: web do_POST answers a deeply nested JSON body with 500
# RecursionError instead of the 400 every other unparsable body gets
def test_a_deeply_nested_post_body_is_a_client_error(monkeypatch):
    skipped: list[str] = []
    monkeypatch.setattr(service, "skip", skipped.append)
    srv = web.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]

    def post(body: bytes):
        head = (
            f"POST /api/skip HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            f"Content-Type: application/json\r\nConnection: close\r\n"
            f"Content-Length: {len(body)}\r\n\r\n"
        ).encode()
        with socket.create_connection(("127.0.0.1", port), timeout=15) as sock:
            sock.sendall(head + body)
            import http.client

            resp = http.client.HTTPResponse(sock, method="POST")
            resp.begin()
            return resp.status, json.loads(resp.read())

    try:
        # Positive controls: a valid body succeeds, a malformed one is a 400.
        assert post(b'{"ref": "r"}') == (200, {"ok": True})
        status, reply = post(b"{")
        assert status == 400
        assert skipped == ["r"]

        body = _deep_json(200_000).encode()  # 400 KB, well under MAX_BODY
        assert len(body) < web.MAX_BODY
        status, reply = post(body)
        assert skipped == ["r"]
        assert status == 400, f"{status} {reply}"
    finally:
        srv.shutdown()
        srv.server_close()
