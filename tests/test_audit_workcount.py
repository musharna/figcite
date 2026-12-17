"""Work-count guards for figcite's hot paths.

Every test here counts WORK -- manifest reads, HTTP requests, sqlite queries,
subprocess launches, page-text extractions, bytes produced -- and asserts an
exact value or an upper bound. None of them times anything: a wall-clock budget
cannot tell a slow host from a regression, a count can.

Each test also carries a positive control: the path under guard still produces
its real answer, so a "0 requests" result cannot come from a function that
silently stopped working.

Tests marked `xfail(strict=True)` reproduce a defect that exists today. When the
defect is fixed they XPASS, strict turns that into a failure, and the marker
comes off.

No test here opens PowerPoint, the clipboard, or any GUI app, and every network
call is replaced by a counting fake (the conftest socket guard stays in place
underneath as a backstop).
"""

from __future__ import annotations

import io
import json
import sqlite3
import subprocess
import tempfile
import time
import types
from pathlib import Path

import pymupdf
import pytest
import requests
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from figcite import (
    browser,
    clipboard,
    corpus,
    crossref,
    deck,
    pdfdeck,
    pdfgrab,
    pmc,
    service,
    session_tabs,
    store,
    zotero,
)
from figcite.provenance import Record, dhash_bytes, sha256_bytes

# ----------------------------------------------------------------- helpers


def _png(seed: int, size: int = 64) -> bytes:
    """A PNG with real gradients (so its dhash is comparable), distinct per seed."""
    im = Image.new("RGB", (size, size))
    px = im.load()
    for x in range(size):
        for y in range(size):
            px[x, y] = (
                (x * seed * 5) % 256,
                (y * (seed + 3) * 3) % 256,
                ((x ^ y) * (seed + 1) * 7) % 256,
            )
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


class _Resp:
    """The slice of `requests.Response` the code under test reads."""

    def __init__(self, status=200, *, body=None, content=b"", headers=None, text=""):
        self.status_code = status
        self._body = body
        self.content = content
        self.headers = headers or {}
        self.text = text

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code}", response=self)


def _time_proxy(real, sleeps: list, monotonic=None):
    """A stand-in for a module's `time` that records sleeps instead of sleeping."""
    return types.SimpleNamespace(
        sleep=sleeps.append,
        monotonic=monotonic or real.monotonic,
        time=real.time,
        strftime=real.strftime,
        gmtime=real.gmtime,
    )


@pytest.fixture
def manifest_reads(monkeypatch):
    """Every read of the manifest FILE, counted at the filesystem call itself.

    Counting `store.iter_records` would miss a second reader that bypassed it;
    counting `Path.read_bytes` on the manifest path catches any of them.
    """
    reads: list[Path] = []
    real = Path.read_bytes

    def counting(self):
        if self == store.MANIFEST:
            reads.append(self)
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", counting)
    return reads


# ===================================================================== store


def test_all_records_reads_the_manifest_once_and_parses_each_line_once(monkeypatch, manifest_reads):
    for i in range(5):
        store.put(Record(sha256=f"{i:064x}", doi=f"10.1/{i}"))
    store.put(Record(sha256=f"{0:064x}", doi="10.1/newer"))  # last write wins

    parsed: list[str] = []
    real_loads = json.loads
    monkeypatch.setattr(
        store,
        "json",
        types.SimpleNamespace(loads=lambda s: (parsed.append(s), real_loads(s))[1]),
    )

    out = store.all_records()

    # positive control: newest record per sha, all five shas present
    assert len(out) == 5
    assert out[f"{0:064x}"].doi == "10.1/newer"
    # work: one file read, one parse per line written
    assert len(manifest_reads) == 1
    assert len(parsed) == 6


def test_find_similar_reads_the_manifest_once_and_compares_each_record_once(
    monkeypatch, manifest_reads
):
    near, far = _png(2), _png(9)
    store.put(Record(sha256="a" * 64, dhash=dhash_bytes(near), doi="10.1/near"))
    store.put(Record(sha256="b" * 64, dhash=dhash_bytes(far), doi="10.1/far"))
    store.put(Record(sha256="c" * 64, dhash="", doi="10.1/no-hash"))  # not comparable

    compared: list[tuple[str, str]] = []
    real_hamming = store.hamming
    monkeypatch.setattr(
        store, "hamming", lambda a, b: (compared.append((a, b)), real_hamming(a, b))[1]
    )

    hit = store.find_similar(dhash_bytes(near))

    assert hit is not None and hit[0].doi == "10.1/near" and hit[1] == 0
    assert len(manifest_reads) == 1
    # the record with no hash is skipped before any distance is computed
    assert len(compared) == 2


# ============================================================== deck / pdfdeck


def _deck(tmp_path, blobs) -> Path:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    for i, blob in enumerate(blobs):
        slide.shapes.add_picture(
            io.BytesIO(blob), Inches(0.2 + 2.2 * i), Inches(1), Inches(2), Inches(2)
        )
    p = tmp_path / "talk.pptx"
    prs.save(p)
    return p


def test_deck_audit_reads_the_manifest_once_when_every_picture_matches_by_sha(
    tmp_path, manifest_reads
):
    blobs = [_png(s) for s in (2, 3, 4)]
    for i, b in enumerate(blobs):
        store.put(Record(sha256=sha256_bytes(b), dhash=dhash_bytes(b), doi=f"10.1/{i}"))
    p = _deck(tmp_path, blobs)

    report = deck.audit(p)

    assert report["pictures"] == 3 and report["tagged"] == 3
    assert [r["matched_by"] for r in report["rows"]] == ["manifest-sha256"] * 3
    assert len(manifest_reads) == 1


@pytest.mark.xfail(
    strict=True,
    reason="deck.audit re-reads manifest.jsonl once per picture that misses sha256 "
    "(match_picture -> store.find_similar ignores the manifest it was handed)",
)
def test_deck_audit_reads_the_manifest_once_whatever_the_pictures_match_by(
    tmp_path, manifest_reads
):
    known = _png(2)
    store.put(Record(sha256=sha256_bytes(known), dhash=dhash_bytes(known), doi="10.1/known"))
    p = _deck(tmp_path, [known, _png(5), _png(6), _png(7)])

    report = deck.audit(p)

    # positive control: the known picture is found, the other three are not
    assert report["pictures"] == 4
    assert [r["matched_by"] for r in report["rows"]] == ["manifest-sha256"] + ["no match"] * 3
    # one snapshot per deck; today this is 1 + 3 = 4
    assert len(manifest_reads) == 1


def _pdf_with_images(tmp_path, blobs) -> Path:
    doc = pymupdf.open()
    page = doc.new_page()
    for i, blob in enumerate(blobs):
        page.insert_image(pymupdf.Rect(36 + 170 * i, 72, 196 + 170 * i, 232), stream=blob)
    p = tmp_path / "talk.pdf"
    doc.save(p)
    doc.close()
    return p


@pytest.mark.xfail(
    strict=True,
    reason="pdfdeck.audit re-reads manifest.jsonl once per image (a PDF re-encodes "
    "every image, so every one misses sha256 and reaches store.find_similar)",
)
def test_pdf_audit_reads_the_manifest_once(tmp_path, manifest_reads):
    known = _png(2)
    store.put(Record(sha256="d" * 64, dhash=dhash_bytes(known), doi="10.1/known"))
    p = _pdf_with_images(tmp_path, [known, _png(5), _png(6)])

    report = pdfdeck.audit(p)

    # positive control: the known figure matches perceptually, the others do not
    assert report["pictures"] == 3
    hows = sorted(r["matched_by"] for r in report["rows"])
    assert hows == ["manifest-dhash(d=0)", "no match", "no match"]
    # one snapshot per PDF; today this is 1 + 3 = 4
    assert len(manifest_reads) == 1


def test_service_audit_opens_the_corpus_once_per_tagged_row_and_never_for_untagged(
    tmp_path, monkeypatch
):
    """`_duplicate_dois` reloads the corpus per row on purpose (its docstring
    prices that). The guard is that the reload stays per TAGGED row: a picture
    with no record has no hash to compare and must cost nothing."""
    tagged = [_png(2), _png(3)]
    for i, b in enumerate(tagged):
        store.put(Record(sha256=sha256_bytes(b), dhash=dhash_bytes(b), doi=f"10.1/{i}"))
    p = _deck(tmp_path, tagged + [_png(8)])

    opened: list[int] = []
    real_connect = corpus.connect
    monkeypatch.setattr(corpus, "connect", lambda: (opened.append(1), real_connect())[1])

    report = service.audit(p)

    assert [r["status"] for r in report["rows"]] == ["unconfirmed", "unconfirmed", "no-source"]
    assert [r["duplicate_of"] for r in report["rows"]] == [[], [], []]
    assert len(opened) == 2


# ================================================================== crossref


def test_throttled_get_retries_a_429_exactly_once_and_clamps_the_wait(monkeypatch):
    sleeps: list[float] = []
    calls: list[str] = []
    monkeypatch.setattr(crossref, "time", _time_proxy(time, sleeps))
    monkeypatch.setattr(crossref, "_MIN_INTERVAL", 0.0)

    replies = iter([_Resp(429, headers={"retry-after": "3600"}), _Resp(429)])
    monkeypatch.setattr(
        crossref.requests, "get", lambda url, **kw: (calls.append(url), next(replies))[1]
    )
    r = crossref.throttled_get("https://api.crossref.org/works/10.1/x")
    assert r.status_code == 429
    assert len(calls) == 2  # one retry, never a loop
    assert sleeps == [15.0]  # an hour's retry-after is clamped, not obeyed

    # positive control: a 200 costs one request and no wait
    calls.clear()
    sleeps.clear()
    monkeypatch.setattr(crossref.requests, "get", lambda url, **kw: (calls.append(url), _Resp())[1])
    assert crossref.throttled_get("https://api.crossref.org/works/10.1/y").status_code == 200
    assert len(calls) == 1 and sleeps == []


def test_throttled_get_spaces_back_to_back_calls_by_the_interval(monkeypatch):
    sleeps: list[float] = []
    calls: list[str] = []
    clock = iter([100.0, 100.0, 100.0, 100.0])  # time does not move between calls
    monkeypatch.setattr(crossref, "time", _time_proxy(time, sleeps, lambda: next(clock)))
    monkeypatch.setattr(crossref, "_MIN_INTERVAL", 1.05)
    monkeypatch.setattr(crossref, "_last_call", 0.0)
    monkeypatch.setattr(crossref.requests, "get", lambda url, **kw: (calls.append(url), _Resp())[1])

    crossref.throttled_get("https://api.crossref.org/a")
    crossref.throttled_get("https://api.crossref.org/b")

    assert calls == ["https://api.crossref.org/a", "https://api.crossref.org/b"]
    # the first call is free (last call long ago); the second waits the interval
    assert sleeps == [pytest.approx(1.05)]


def test_fetch_work_hits_the_network_once_per_doi_whatever_its_spelling(tmp_path, monkeypatch):
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "crossref")
    monkeypatch.setattr(crossref, "_MIN_INTERVAL", 0.0)
    calls: list[str] = []
    msg = {"DOI": "10.1234/abc", "title": ["A paper"]}
    monkeypatch.setattr(
        crossref.requests,
        "get",
        lambda url, **kw: (calls.append(url), _Resp(body={"message": msg}))[1],
    )

    first = crossref.fetch_work("10.1234/ABC")
    again = crossref.fetch_work("https://doi.org/10.1234/abc")
    third = crossref.fetch_work("doi:10.1234/Abc.")

    assert first == again == third == msg
    assert calls == ["https://api.crossref.org/works/10.1234/ABC"]

    # positive control: bypassing the cache does go back to the network
    crossref.fetch_work("10.1234/abc", use_cache=False)
    assert len(calls) == 2


# ======================================================================= pmc


def test_pmc_get_with_retry_is_bounded_and_skips_definite_answers(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(pmc, "time", _time_proxy(time, sleeps))
    monkeypatch.setattr(pmc, "MIN_INTERVAL", 0.0)
    calls: list[str] = []

    def serve(status):
        monkeypatch.setattr(
            pmc.requests,
            "get",
            lambda url, **kw: (calls.append(url), _Resp(status, content=b"ok"))[1],
        )

    serve(503)
    with pytest.raises(requests.exceptions.HTTPError):
        pmc._get_with_retry("https://example.invalid/a")
    assert len(calls) == pmc.MAX_ATTEMPTS == 3
    assert sleeps == [2.0, 4.0]

    calls.clear()
    sleeps.clear()
    serve(404)
    with pytest.raises(requests.exceptions.HTTPError):
        pmc._get_with_retry("https://example.invalid/b")
    assert len(calls) == 1 and sleeps == []  # a 404 is an answer, not a blip

    # positive control: transient then success costs exactly one retry
    calls.clear()
    sleeps.clear()
    replies = iter([_Resp(504), _Resp(200, content=b"payload")])
    monkeypatch.setattr(
        pmc.requests, "get", lambda url, **kw: (calls.append(url), next(replies))[1]
    )
    assert pmc._get_with_retry("https://example.invalid/c") == b"payload"
    assert len(calls) == 2 and sleeps == [2.0]


def test_lookup_dois_sends_one_request_per_batch_of_eight(monkeypatch):
    monkeypatch.setattr(pmc, "MIN_INTERVAL", 0.0)
    queries: list[str] = []

    def fake(url, **kw):
        from urllib.parse import parse_qs, urlsplit

        q = parse_qs(urlsplit(url).query)["query"][0]
        queries.append(q)
        dois = [part.split('"')[1] for part in q.split(" OR ")]
        hits = [{"doi": d, "pmcid": f"PMC{i}", "isOpenAccess": "Y"} for i, d in enumerate(dois)]
        return _Resp(content=json.dumps({"resultList": {"result": hits}}).encode())

    monkeypatch.setattr(pmc.requests, "get", fake)
    dois = [f"10.1/{i}" for i in range(17)]

    got = pmc.lookup_dois(dois)

    assert [q.count("DOI:") for q in queries] == [8, 8, 1]
    assert sorted(r.doi for r in got.records) == sorted(dois)
    assert got.unreachable == {}

    queries.clear()
    assert pmc.lookup_dois([]).records == [] and queries == []


# ==================================================================== corpus


def _pmc_wire(monkeypatch, papers: dict[str, dict]):
    """Fake every PMC host `corpus.build` touches, and count the requests.

    papers: doi -> {"pmcid", "oa", "figures": [filename...], "in_s3": [filename...]}
    """
    monkeypatch.setattr(pmc, "MIN_INTERVAL", 0.0)
    calls: list[str] = []
    by_pmcid = {p["pmcid"]: p for p in papers.values()}

    def fake(url, **kw):
        calls.append(url)
        if url.startswith(pmc.EUROPE_PMC):
            hits = [
                {"doi": d, "pmcid": p["pmcid"], "isOpenAccess": "Y" if p["oa"] else "N"}
                for d, p in papers.items()
            ]
            return _Resp(content=json.dumps({"resultList": {"result": hits}}).encode())
        if url.endswith("/fullTextXML"):
            pmcid = url.rsplit("/", 2)[-2]
            figs = "".join(
                f"<fig><label>Figure {i}</label><caption>c{i}</caption>"
                f'<graphic xlink:href="{fn}"/></fig>'
                for i, fn in enumerate(by_pmcid[pmcid]["figures"], start=1)
            )
            xml = (
                f'<article xmlns:xlink="http://www.w3.org/1999/xlink"><body>{figs}</body></article>'
            )
            return _Resp(content=xml.encode())
        if url.startswith(pmc.S3_BUCKET) and "delimiter=" in url:
            pmcid = url.split("prefix=")[1].rstrip(".")
            return _Resp(content=f"<Prefix>{pmcid}.1/</Prefix>".encode())
        if url.startswith(pmc.S3_BUCKET + "/?"):
            pmcid = url.split("prefix=")[1].split(".")[0]
            keys = "".join(f"<Key>{pmcid}.1/{fn}</Key>" for fn in by_pmcid[pmcid]["in_s3"])
            return _Resp(content=keys.encode())
        if "oa.fcgi" in url:
            return _Resp(content=b'<record license="CC BY"/>')
        if url.startswith(pmc.S3_BUCKET + "/"):
            return _Resp(content=_png(len(calls)))
        raise AssertionError(f"unexpected request {url}")

    monkeypatch.setattr(pmc.requests, "get", fake)
    return calls


def test_corpus_build_request_count_is_fixed_per_paper_plus_one_per_downloadable_figure(
    monkeypatch,
):
    calls = _pmc_wire(
        monkeypatch,
        {
            "10.1/open": {
                "pmcid": "PMC100",
                "oa": True,
                "figures": ["f1.png", "f2.png", "f3.png"],
                "in_s3": ["f1.png", "f2.png"],  # f3 has no servable copy: no download
            },
            "10.1/closed": {"pmcid": "PMC200", "oa": False, "figures": [], "in_s3": []},
        },
    )

    out = corpus.build(["10.1/open", "10.1/closed"])

    assert [(o.doi, o.status) for o in out] == [
        ("10.1/open", "indexed"),
        ("10.1/closed", "not-open-access"),
    ]
    assert corpus.status() == {"figures": 2, "papers": 1}
    # 1 batched lookup + fulltext + S3 prefix + S3 listing + licence + 2 downloads.
    # The closed paper costs nothing beyond its share of the lookup.
    assert len(calls) == 7
    assert sum(1 for c in calls if "PMC200" in c) == 0


def test_corpus_build_limit_stops_all_fetching_after_the_limit(monkeypatch):
    calls = _pmc_wire(
        monkeypatch,
        {
            "10.1/a": {"pmcid": "PMC1", "oa": True, "figures": ["a.png"], "in_s3": ["a.png"]},
            "10.1/b": {"pmcid": "PMC2", "oa": True, "figures": ["b.png"], "in_s3": ["b.png"]},
        },
    )

    out = corpus.build(["10.1/a", "10.1/b"], limit=1)

    assert [(o.doi, o.status) for o in out] == [("10.1/a", "indexed")]
    assert corpus.status() == {"figures": 1, "papers": 1}
    assert len(calls) == 1 + 5  # lookup, then paper a's five requests
    assert not any("PMC2" in c for c in calls)


# ==================================================================== zotero


def _zotero_env(tmp_path, monkeypatch):
    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "dummy-key")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", "12345")
    monkeypatch.setattr(zotero, "CACHE_DIR", tmp_path / "zotero")
    sleeps: list[float] = []
    monkeypatch.setattr(zotero, "time", _time_proxy(time, sleeps))
    return sleeps


@pytest.mark.parametrize("n_items, expected_requests", [(0, 1), (99, 1), (200, 3), (250, 3)])
def test_fetch_library_pages_exactly_as_far_as_the_library_goes(
    tmp_path, monkeypatch, n_items, expected_requests
):
    sleeps = _zotero_env(tmp_path, monkeypatch)
    starts: list[int] = []
    items = [
        {"data": {"key": f"K{i}", "title": f"Paper {i}", "DOI": f"10.1/{i}"}}
        for i in range(n_items)
    ]

    def fake(url, params=None, **kw):
        starts.append(params["start"])
        return _Resp(body=items[params["start"] : params["start"] + params["limit"]])

    monkeypatch.setattr(zotero.requests, "get", fake)

    got = zotero.fetch_library()

    assert len(got) == n_items
    assert [g["doi"] for g in got[:2]] == [f"10.1/{i}" for i in range(min(2, n_items))]
    assert starts == [zotero.PAGE * i for i in range(expected_requests)]
    # the courtesy pause sits between full pages only
    assert sleeps == [0.2] * (n_items // zotero.PAGE)


def test_resolve_page_title_stops_at_the_first_unreachable_answer(tmp_path, monkeypatch):
    _zotero_env(tmp_path, monkeypatch)
    title = "Deep learning of things | Nature Reviews | Springer"
    assert len(zotero.title_variants(title)) == 3

    calls: list[str] = []
    monkeypatch.setattr(
        zotero.requests, "get", lambda url, **kw: (calls.append(url), _Resp(503, body=[]))[1]
    )
    r = zotero.resolve_page_title(title)
    assert r["available"] is False and r["grounded"] is False
    assert len(calls) == 1  # not once per variant

    # positive control: a fresh snapshot answers from disk, on the trimmed form
    zotero.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    zotero._cache_file("12345", "user").write_text(
        json.dumps(
            {
                "items": [
                    {
                        "key": "K1",
                        "title": "Deep learning of things",
                        "doi": "10.1/deep",
                        "date": "2020",
                        "creators": ["Lee"],
                        "itemType": "journalArticle",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    calls.clear()
    r = zotero.resolve_page_title(title)
    assert r["grounded"] is True and r["doi"] == "10.1/deep"
    assert calls == []


# =================================================================== browser


def _places(profile: Path, rows) -> None:
    profile.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(profile / "places.sqlite")
    con.executescript(
        "create table moz_places (id integer primary key, url text, title text, "
        "last_visit_date integer);"
        "create table moz_historyvisits (id integer primary key, place_id integer, "
        "visit_date integer);"
    )
    for i, (url, title, when_us) in enumerate(rows, start=1):
        con.execute("insert into moz_places values (?,?,?,?)", (i, url, title, when_us))
        con.execute(
            "insert into moz_historyvisits (place_id, visit_date) values (?,?)", (i, when_us)
        )
    con.commit()
    con.close()


def _offline_browser(monkeypatch):
    """Count every route `browser` has to the network; answer verification."""
    net = {"fetch_work": [], "requests.get": [], "throttled_get": []}
    monkeypatch.setattr(
        browser,
        "fetch_work",
        lambda doi, **kw: (net["fetch_work"].append(doi), {"DOI": doi})[1],
    )
    monkeypatch.setattr(
        browser,
        "requests",
        types.SimpleNamespace(
            get=lambda url, **kw: (net["requests.get"].append(url), _Resp(404))[1]
        ),
    )
    monkeypatch.setattr(
        browser,
        "throttled_get",
        lambda url, **kw: (net["throttled_get"].append(url), _Resp(404))[1],
    )
    return net


def test_url_to_doi_makes_one_verification_and_no_page_fetch_when_the_url_holds_the_doi(
    monkeypatch,
):
    net = _offline_browser(monkeypatch)

    doi, why = browser.url_to_doi("https://journals.example.org/doi/full/10.1234/abcd.5678")

    assert doi == "10.1234/abcd.5678" and "URL itself" in why
    assert net == {"fetch_work": ["10.1234/abcd.5678"], "requests.get": [], "throttled_get": []}

    # positive control of the counters: a URL with nothing in it, fetch allowed,
    # does reach for the page -- exactly once
    net["fetch_work"].clear()
    doi, _ = browser.url_to_doi("https://blog.example.org/post/42")
    assert doi is None
    assert net == {
        "fetch_work": [],
        "requests.get": ["https://blog.example.org/post/42"],
        "throttled_get": [],
    }


def test_resolve_from_capture_queries_history_at_most_twice(tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    when = 1_700_000_000
    _places(
        profile,
        [("https://journals.example.org/doi/10.1234/abcd.5678", "A paper", when * 1_000_000)],
    )
    monkeypatch.setattr(browser, "firefox_profiles", lambda: [profile])
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()
    net = _offline_browser(monkeypatch)
    queries: list[str] = []
    real_query = browser._query_history
    monkeypatch.setattr(
        browser,
        "_query_history",
        lambda db, sql, params: (queries.append(sql.split()[1]), real_query(db, sql, params))[1],
    )

    from datetime import datetime

    local = datetime.fromtimestamp(when).isoformat()
    hit = browser.resolve_from_capture(
        {"title": "A paper - Mozilla Firefox", "captured_local": local}
    )
    assert hit["grounded"] is True and hit["doi"] == "10.1234/abcd.5678"
    assert len(queries) == 1  # the exact title answered; no time fallback

    queries.clear()
    miss = browser.resolve_from_capture(
        {"title": "Some other title - Mozilla Firefox", "captured_local": local}
    )
    assert miss["doi"] == "10.1234/abcd.5678" and miss["grounded"] is False
    assert len(queries) == 2  # title, then nearest visit
    assert len(net["fetch_work"]) == 2  # one verification per resolve


@pytest.mark.xfail(
    strict=True,
    reason="browser.resolve_from_capture leaves a full copy of places.sqlite "
    "(and its -wal) in a new figcite-hist-* temp dir on every call; nothing removes it",
)
def test_resolve_from_capture_leaves_no_history_copy_behind(tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    _places(
        profile,
        [("https://journals.example.org/doi/10.1234/abcd.5678", "A paper", 1_700_000_000_000_000)],
    )
    (profile / "places.sqlite-wal").write_bytes(b"\0" * 4096)
    monkeypatch.setattr(browser, "firefox_profiles", lambda: [profile])
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp))
    _offline_browser(monkeypatch)

    for _ in range(3):
        r = browser.resolve_from_capture({"title": "A paper - Mozilla Firefox"})
        assert r["grounded"] is True  # positive control: each call still resolves

    left = sorted(p.name for p in tmp.iterdir() if p.name.startswith("figcite-hist-"))
    assert left == []  # today: three directories, each holding the db and its -wal


# ============================================================== session_tabs


def _literal_block(data: bytes) -> bytes:
    """An LZ4 block that is one literal run (valid, if uncompressed)."""
    n = len(data)
    if n < 15:
        return bytes([n << 4]) + data
    rest, ext = n - 15, bytearray()
    while rest >= 255:
        ext.append(255)
        rest -= 255
    ext.append(rest)
    return bytes([0xF0]) + bytes(ext) + data


def _mozlz4(path: Path, data: bytes) -> Path:
    path.write_bytes(session_tabs.MAGIC + len(data).to_bytes(4, "little") + _literal_block(data))
    return path


def test_tab_candidates_makes_no_network_call(tmp_path, monkeypatch):
    net = _offline_browser(monkeypatch)
    crossref_calls: list[str] = []
    monkeypatch.setattr(
        crossref.requests, "get", lambda url, **kw: (crossref_calls.append(url), _Resp())[1]
    )
    tabs = [
        "https://journals.example.org/doi/10.1234/one",
        "https://www.nature.com/articles/s41586-020-2649-2",
        "https://journals.example.org/doi/10.1234/one",  # same paper, second tab
        "https://blog.example.org/no-doi-here",
        "http://127.0.0.1:8765/pending",  # figcite's own UI
    ]
    session = {
        "windows": [
            {
                "tabs": [
                    {"index": 1, "entries": [{"url": u, "title": f"t{i}"}]}
                    for i, u in enumerate(tabs)
                ]
            }
        ]
    }
    path = _mozlz4(tmp_path / "recovery.jsonlz4", json.dumps(session).encode())

    got = session_tabs.tab_candidates(path)

    assert [c["doi"] for c in got] == ["10.1234/one", "10.1038/s41586-020-2649-2"]
    assert net == {"fetch_work": [], "requests.get": [], "throttled_get": []}
    assert crossref_calls == []


class _PeakBytearray(bytearray):
    """A bytearray that remembers the largest it ever got."""

    peak = 0

    def _note(self):
        type(self).peak = max(type(self).peak, len(self))

    def append(self, x):
        super().append(x)
        self._note()

    def __iadd__(self, other):
        r = super().__iadd__(other)
        self._note()
        return r


def test_lz4_decoding_a_valid_block_produces_exactly_the_declared_bytes(monkeypatch):
    # literal "ab", then a match of offset 2, length 18 (overlapping copy)
    block = bytes([(2 << 4) | 14]) + b"ab" + (2).to_bytes(2, "little")
    expected = b"ab" * 10
    monkeypatch.setattr(session_tabs, "bytearray", _PeakBytearray, raising=False)
    _PeakBytearray.peak = 0

    assert session_tabs.lz4_block_decompress(block, len(expected)) == expected
    assert _PeakBytearray.peak == len(expected)


@pytest.mark.xfail(
    strict=True,
    reason="session_tabs.lz4_block_decompress decodes past the size the mozlz4 header "
    "declares: a block whose match overruns it is expanded in full (~255x the input) "
    "before being cut down, instead of being refused as corrupt",
)
def test_lz4_decoding_never_produces_more_than_the_declared_size(monkeypatch):
    monkeypatch.setattr(session_tabs, "bytearray", _PeakBytearray, raising=False)

    # positive control: a block that fits decodes, at exactly its size
    _PeakBytearray.peak = 0
    assert session_tabs.lz4_block_decompress(_literal_block(b"x" * 16), 16) == b"x" * 16
    assert _PeakBytearray.peak == 16

    # one literal, then a match of offset 1 whose length escapes 40 times:
    # 46 bytes of input, 10,220 bytes of output, against a declared 16
    overrun = bytes([(1 << 4) | 15]) + b"a" + (1).to_bytes(2, "little") + b"\xff" * 40 + b"\x00"
    _PeakBytearray.peak = 0
    try:
        session_tabs.lz4_block_decompress(overrun, 16)
    except ValueError:
        pass  # refusing it as corrupt is a fine answer too
    assert _PeakBytearray.peak <= 16


# ==================================================================== pdfgrab


def _text_pdf(tmp_path, pages: list[str], subject: str = "") -> Path:
    doc = pymupdf.open()
    for text in pages:
        doc.new_page().insert_text((72, 72), text)
    doc.set_metadata({"subject": subject, "producer": "", "creator": ""})
    p = tmp_path / "paper.pdf"
    doc.save(p)
    doc.close()
    return p


@pytest.fixture
def page_text_reads(monkeypatch):
    reads: list[int] = []
    real = pymupdf.Page.get_text
    monkeypatch.setattr(
        pymupdf.Page,
        "get_text",
        lambda self, *a, **k: (reads.append(self.number), real(self, *a, **k))[1],
    )
    return reads


def test_discover_doi_reads_no_more_pages_than_asked(tmp_path, page_text_reads):
    late = _text_pdf(tmp_path, ["intro", "methods", "results", "doi: 10.1234/late", "refs"])

    doi, why = pdfgrab.discover_doi(late, scan_pages=2)

    assert doi is None and "first 2 pages" in why
    assert page_text_reads == [0, 1]

    # positive control: the same budget finds a DOI that is inside it
    page_text_reads.clear()
    early = _text_pdf(tmp_path, ["intro", "doi: 10.1234/early", "results"])
    assert pdfgrab.discover_doi(early, scan_pages=2)[0] == "10.1234/early"
    assert page_text_reads == [0, 1]


def test_discover_doi_reads_no_page_text_when_the_metadata_answers(tmp_path, page_text_reads):
    p = _text_pdf(tmp_path, ["doi: 10.1234/in-text"] * 3, subject="doi:10.1234/in-meta")

    doi, why = pdfgrab.discover_doi(p)

    assert doi == "10.1234/in-meta" and "subject" in why
    assert page_text_reads == []


# ================================================================= clipboard


def test_find_pdf_on_disk_launches_one_find_per_existing_root_and_stops_at_a_hit(
    tmp_path, monkeypatch
):
    """Drives the real `find` binary: this is a CLI boundary."""
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: None)
    launched: list[str] = []
    monkeypatch.setattr(
        clipboard,
        "subprocess",
        types.SimpleNamespace(
            run=lambda argv, **kw: (launched.append(argv[1]), subprocess.run(argv, **kw))[1]
        ),
    )
    empty, missing, holder, after = (tmp_path / n for n in ("empty", "missing", "holder", "after"))
    empty.mkdir()
    (holder / "deep").mkdir(parents=True)
    (holder / "deep" / "Paper.PDF").write_bytes(b"%PDF-1.4\n")
    after.mkdir()

    got = clipboard.find_pdf_on_disk("paper.pdf", roots=[empty, missing, holder, after])

    assert got == str(holder / "deep" / "Paper.PDF")
    # the missing root costs nothing; the root after the hit is never searched
    assert launched == [str(empty), str(holder)]

    # positive control: nothing anywhere means every existing root is searched once
    launched.clear()
    assert clipboard.find_pdf_on_disk("absent.pdf", roots=[empty, missing, after]) is None
    assert launched == [str(empty), str(after)]
