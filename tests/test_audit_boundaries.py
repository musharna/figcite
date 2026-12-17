"""Boundary audit: zero, one, the maximum, one past it, the empty and the huge.

Each test drives a public entry point at an edge -- a 27th author-year
collision, a DOI longer than a cache file name keeps, a `Retry-After` of
`nan`, a sub-pixel crop, a credit longer than a page, a year before 1900,
two filings inside one second, an index of -1 -- and compares exact values.

The bugs this audit found are kept as `known_bug` tests: strict xfails that
expect ONE exception type, `BugReproduced`, raised only by the assertion that
reproduces the bug. Every other assertion in those tests is a positive control
on the legitimate path next to the edge, and it is a plain `assert`: if a
positive control breaks, the test FAILS rather than hiding inside the xfail.
When a bug is fixed, its test XPASSes, strict turns that into a failure, and
the marker comes off.

The network is replaced at `requests.get` (CrossRef), and conftest blocks real
sockets besides. PDFs and images are written and read for real under
`tmp_path`; nothing opens PowerPoint or any other application.
"""

from __future__ import annotations

import copy
import json
import math
import random
import re
import string
import time
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest
from PIL import Image, ImageDraw

from figcite import _actions, bibtex, cli, pdfdeck, pdfgrab, service, store, zotero
from figcite import crossref as C
from figcite.provenance import Record, embed, sha256_bytes


class BugReproduced(AssertionError):
    """Raised by the one assertion in a `known_bug` test that reproduces it."""


def bug_unless(holds: bool, what: str) -> None:
    """The reproducing assertion. Positive controls use plain `assert`."""
    if not holds:
        raise BugReproduced(what)


def known_bug(reason: str):
    return pytest.mark.xfail(strict=True, raises=BugReproduced, reason=reason)


# ------------------------------------------------------------------ helpers


def _figure(path: Path, seed: int, size=(260, 180)) -> Path:
    """A structured image whose perceptual hash is far from other seeds'."""
    rng = random.Random(seed)
    im = Image.new("RGB", size, (250, 250, 248))
    d = ImageDraw.Draw(im)
    for _ in range(28):
        x0, y0 = rng.randrange(size[0] - 60), rng.randrange(size[1] - 60)
        w, h = rng.randrange(20, 90), rng.randrange(15, 70)
        d.rectangle(
            [x0, y0, x0 + w, y0 + h],
            fill=(rng.randrange(256), rng.randrange(256), rng.randrange(256)),
        )
    im.save(path)
    return path


class _Reply:
    """What `requests.get` hands back, as far as crossref.py reads it."""

    def __init__(self, status: int, body=None, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def json(self):
        return copy.deepcopy(self._body)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise C.requests.HTTPError(f"{self.status_code}")


@pytest.fixture
def crossref_wire(tmp_path, monkeypatch):
    """CrossRef replaced at `requests.get`, its cache in `tmp_path`, no throttle wait.

    `/works/<doi>` answers with a work whose DOI and title name that DOI, so
    a reply can be told apart from every other one. `queue` overrides the next
    replies in order.
    """
    cache = tmp_path / "crossref-cache"
    monkeypatch.setattr(C, "CACHE", cache)
    monkeypatch.setattr(C, "_MIN_INTERVAL", 0.0)
    wire = SimpleNamespace(asked=[], queue=[], cache=cache)

    def get(url, timeout=None, **kw):
        wire.asked.append(url)
        if wire.queue:
            return wire.queue.pop(0)
        doi = url.split("/works/", 1)[1]
        return _Reply(200, {"message": {"DOI": doi, "title": [f"title of {doi}"]}})

    monkeypatch.setattr(C.requests, "get", get)
    return wire


# ------------------------------------------------------------------ bibtex


# Was a strict xfail until the fix landed: bibtex.cite_key: the 27th work by one first author in
# one year gets key 'smith2020{' (then '|', '}'), which breaks the .bib
def test_a_twenty_seventh_author_year_collision_still_gets_a_letter_key():
    """`cite_key` suffixes a, b, ... z by `chr(ord('a') + n)` with no stop at z.

    The 27th entry's key is `smith2020{`: a brace inside `@article{key,` ends
    the key early for every BibTeX reader. A deck citing 27 works by Smith
    from one year is large but not absurd for a review talk.
    """
    recs = [
        Record(
            doi=f"10.5555/smith.{i}",
            authors=["Smith, Jane"],
            year=2020,
            title=f"Paper {i}",
            confirmed=True,
        )
        for i in range(28)
    ]
    out = bibtex.records_to_bibtex(recs)
    keys = re.findall(r"^@article\{(.*),$", out["bibtex"], flags=re.M)

    # Positive control: every work is emitted, the first 27 keys are the
    # bare key and then a..z, in order.
    assert out["included"] == 28
    assert len(keys) == 28
    assert keys[:27] == ["smith2020"] + [f"smith2020{c}" for c in string.ascii_lowercase]

    bug_unless(
        all(re.fullmatch(r"[A-Za-z0-9]+", k) for k in keys) and len(set(keys)) == 28,
        f"cite keys past z are not letters: {keys[27:]}",
    )


# ------------------------------------------------------------- crossref cache


@known_bug(
    "crossref._cache_file cuts the name at 180 chars, so two DOIs alike for 180 "
    "chars share a cache file and fetch_work answers the second with the first's work"
)
def test_two_long_dois_alike_for_180_characters_are_cached_apart(crossref_wire):
    """A cache name is the DOI made safe and CUT at 180 characters.

    Nothing else in the name tells two such DOIs apart, so the second lookup
    is served from the first's file: a wrong title, wrong authors and wrong
    licence, filed as that DOI's citation, with no request ever sent.
    """
    stem = "10.5555/" + "long-suffix-" * 15  # 188 characters
    first, second = stem + "a", stem + "b"
    assert len(first) > 180

    # Positive control: one long DOI is fetched once, cached, and then served
    # from the cache with its own work.
    assert C.fetch_work(first)["DOI"] == first
    assert C.fetch_work(first)["DOI"] == first
    assert crossref_wire.asked == [f"https://api.crossref.org/works/{first}"]

    got = C.fetch_work(second)
    bug_unless(
        got["DOI"] == second,
        f"fetch_work({second[-12:]!r}) answered with the work of {got['DOI'][-12:]!r}",
    )
    assert crossref_wire.asked[-1] == f"https://api.crossref.org/works/{second}"


@known_bug(
    "crossref._cache_file maps every character outside [A-Za-z0-9._-] to '_', so "
    "DOIs differing only there (':' vs ';' vs '_') share a cache file"
)
def test_dois_differing_only_in_punctuation_are_cached_apart(crossref_wire):
    """SICI-style DOIs hold `:`, `;`, `<`, `>`, `(` and `)`; each becomes `_`.

    Same mechanism as the length cut: the cache key is not one-to-one, and
    the second DOI is answered from the first's file without a request.
    """
    colon, semi = "10.5555/x:1", "10.5555/x;1"

    # Positive control: a DOI with that punctuation round-trips on its own.
    assert C.fetch_work(colon)["DOI"] == colon
    assert crossref_wire.asked == [f"https://api.crossref.org/works/{colon}"]

    got = C.fetch_work(semi)
    bug_unless(got["DOI"] == semi, f"fetch_work({semi!r}) answered with {got['DOI']!r}")


# ------------------------------------------------------- crossref Retry-After


@pytest.fixture
def clock(monkeypatch):
    """`crossref.time`: moves only when slept; refuses NaN exactly as `time.sleep` does."""
    fake = SimpleNamespace(now=1000.0, naps=[])

    def sleep(seconds):
        fake.naps.append(seconds)
        if math.isnan(seconds):
            raise ValueError("Invalid value NaN (not a number)")
        fake.now += seconds

    monkeypatch.setattr(C, "time", SimpleNamespace(monotonic=lambda: fake.now, sleep=sleep))
    # The module remembers its last call's time; a value left by another test
    # (on either clock) would make the first request wait.
    monkeypatch.setattr(C, "_last_call", 0.0)
    return fake


@pytest.mark.parametrize(
    ("retry_after", "nap"),
    [("inf", 15.0), ("-inf", 1.0), ("1e309", 15.0), ("-0", 1.0)],
    ids=["inf", "-inf", "overflows-to-inf", "minus-zero"],
)
def test_a_non_finite_retry_after_is_clamped_to_the_back_off_range(
    crossref_wire, clock, retry_after, nap
):
    """`float()` reads "inf", "-inf" and "1e309" as numbers; the clamp holds them.

    Exact naps: never less than one second, never more than fifteen.
    """
    doi = "10.5555/badger.2021"
    crossref_wire.queue = [_Reply(429, None, {"retry-after": retry_after})]

    assert C.fetch_work(doi)["DOI"] == doi
    assert clock.naps == [nap]
    assert crossref_wire.asked == [f"https://api.crossref.org/works/{doi}"] * 2


@known_bug(
    "crossref.throttled_get: Retry-After 'nan' parses as float NaN, survives the "
    "min/max clamp, and time.sleep(nan) raises, so the lookup fails instead of backing off"
)
def test_a_retry_after_of_nan_backs_off_like_any_other_unreadable_value(crossref_wire, clock):
    """`min(max(nan, 1.0), 15.0)` is nan: every comparison with NaN is False.

    The fake clock refuses NaN the way `time.sleep` does, and this test checks
    that claim against the real function first. What a caller sees is
    `RuntimeError: CrossRef request failed for <doi>: Invalid value NaN` -- an
    outage, for a server that only asked it to wait.
    """
    with pytest.raises(ValueError, match="NaN"):
        time.sleep(float("nan"))

    doi = "10.5555/badger.2021"
    # Positive control: a Retry-After that is not a number at all (an HTTP
    # date is a legal form) falls back to two seconds and the retry answers.
    crossref_wire.queue = [_Reply(429, None, {"retry-after": "Wed, 21 Oct 2015 07:28:00 GMT"})]
    assert C.fetch_work(doi, use_cache=False)["DOI"] == doi
    assert clock.naps == [2.0]

    crossref_wire.queue = [_Reply(429, None, {"retry-after": "nan"})]
    try:
        got = C.fetch_work(doi, use_cache=False)
    except RuntimeError as e:
        raise BugReproduced(f"fetch_work raised {e}") from e
    assert got["DOI"] == doi
    assert 1.0 <= clock.naps[-1] <= 15.0


def test_doi_registrant_codes_of_four_to_nine_digits_are_found_and_others_are_not():
    """`DOI_RE` wants 4-9 registrant digits; the edges on both sides, exactly."""
    text = "a 10.123/three b 10.1234/four c 10.123456789/nine d 10.1234567890/ten e 10.12345/five."
    assert C.find_dois(text) == ["10.1234/four", "10.123456789/nine", "10.12345/five"]
    assert C.find_dois("") == []


# ------------------------------------------------------------------ pdfgrab


@pytest.fixture
def one_page_pdf(tmp_path):
    path = tmp_path / "paper.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=100)
    page.insert_text((20, 50), "doi 10.5555/abc.def")
    doc.save(str(path))
    doc.close()
    return path


def test_a_rect_one_point_wide_at_72_dpi_renders_one_pixel(one_page_pdf, tmp_path):
    """The smallest rect that is a whole pixel renders as exactly one."""
    got = pdfgrab.crop(one_page_pdf, 1, tmp_path / "o.png", rect=(10, 10, 11, 11), dpi=72)
    assert got["pixels"] == [1, 1]
    assert got["rect_points"] == [10.0, 10.0, 11.0, 11.0]
    with Image.open(tmp_path / "o.png") as im:
        assert im.size == (1, 1)


@known_bug(
    "pdfgrab.crop: a rect with positive area that renders to zero pixels "
    "(e.g. 0.001 pt at 72 dpi) raises MuPDF's raw FzErrorArgument instead of a ValueError"
)
def test_a_sub_pixel_rect_is_refused_by_figcite_not_by_mupdf(one_page_pdf, tmp_path):
    """Issue #11 item 2 moved empty and inverted rects to figcite's own check.

    A rect that is not empty but rounds to no pixels passes that check and
    reaches `get_pixmap`, which raises `FzErrorArgument: Invalid bandwriter
    header dimensions/setup`. `figcite grab --rect 10,10,10.001,10.001` prints
    that native message. Either answer below counts as fixed: refused with a
    ValueError, or rendered as at least one pixel.
    """
    out = tmp_path / "o.png"
    # Positive control: 0.4 pt at 72 dpi rounds up to one pixel.
    small = pdfgrab.crop(one_page_pdf, 1, out, rect=(10, 10, 10.4, 10.4), dpi=72)
    assert small["pixels"] == [1, 1]

    try:
        got = pdfgrab.crop(one_page_pdf, 1, out, rect=(10, 10, 10.001, 10.001), dpi=72)
    except ValueError:
        return
    except pymupdf.mupdf.FzErrorBase as e:
        raise BugReproduced(f"{type(e).__name__}: {e}") from e
    assert got["pixels"][0] >= 1 and got["pixels"][1] >= 1


# ------------------------------------------------------------------ pdfdeck


def _deck(tmp_path: Path, records: list[Record], name: str, seed: int = 1000) -> Path:
    """A PDF with one figure per page, each figure's record filed in the store.

    Figures are matched back perceptually (a PDF re-encodes them), so two decks
    in one test need different `seed`s or the second matches the first's record.
    """
    doc = pymupdf.open()
    for i, rec in enumerate(records):
        page = doc.new_page(width=720, height=540)
        raw = _figure(tmp_path / f"{name}-raw{i}.png", seed + 37 * i)
        img = tmp_path / f"{name}-fig{i}.png"
        store.put(embed(raw, img, rec))
        page.insert_image(pymupdf.Rect(72, 72, 360, 252), filename=str(img))
    path = tmp_path / f"{name}.pdf"
    doc.save(str(path))
    doc.close()
    return path


def _visible_credit_words(pdf: Path, after: int) -> list[str]:
    """Words drawn INSIDE the page box on the pages after the first `after`."""
    doc = pymupdf.open(str(pdf))
    try:
        return [w[4] for pno in range(after, doc.page_count) for w in doc[pno].get_text("words")]
    finally:
        doc.close()


# Was a strict xfail until the fix landed (PR #121): pdfdeck._credits_pages: a credit taller than
# one page is drawn in a box that runs off the bottom of the page, so most of it is invisible and
# apply reports success
def test_a_credit_longer_than_a_page_is_shown_whole(tmp_path):
    """`_credits_pages` starts a new page when an entry does not fit the rest
    of this one, but an entry that does not fit a WHOLE page gets a box
    taller than the page, `insert_textbox` fills it, and the words below the
    page edge exist in the file but on no screen. A pasted citation can be
    any length (`figcite tag --cite`), and the docstring's promise is
    "nothing is silently lost".
    """
    filler = [f"w{i:04d}" for i in range(2000)]
    short = Record(
        doi="10.5555/short",
        citation="Short, S. (2020). A short title. J 1: 1.",
        short_cite="Short 2020",
        confirmed=True,
        source_kind="pdf-crop",
    )
    huge = Record(
        doi="10.5555/huge",
        citation="Huge, H. (2021). " + " ".join(filler),
        short_cite="Huge 2021",
        confirmed=True,
        source_kind="pdf-crop",
    )
    pdf = _deck(tmp_path, [short, huge], "deck")

    res = pdfdeck.apply(pdf, tmp_path / "out.pdf")
    words = _visible_credit_words(tmp_path / "out.pdf", after=2)

    # Positive control: both works are credited and the short one is shown whole.
    assert res["cited"] == 2
    assert res["unsourced"] == 0
    assert ["[1]", "Short,", "S.", "(2020).", "A", "short", "title.", "J", "1:", "1."] == words[
        words.index("[1]") : words.index("[1]") + 10
    ]

    missing = [w for w in filler if w not in set(words)]
    bug_unless(missing == [], f"{len(missing)} of {len(filler)} words of the credit are off-page")


@known_bug(
    "pdfdeck._measure sizes an unbreakable run (a long URL) as at most two lines, so a "
    "credit holding ~680+ such characters raises 'text does not fit' and fails pdfdeck.apply"
)
def test_a_credit_with_a_very_long_url_does_not_fail_the_whole_deck(tmp_path):
    """A record tagged with only a URL (`figcite tag --url`) is credited by its URL.

    `_measure` sizes the box for the URL as at most two lines (it splits on
    spaces only); `insert_textbox` breaks the URL across as many lines as it
    needs, the font steps down to 5 pt, the box is still too short, and
    `_fit_textbox` raises. The caption path has a shorten-and-retry fallback;
    the credits path has none, so one long URL loses the whole output PDF.
    """

    def url_only(tail: str) -> Record:
        return Record(url="https://example.org/" + tail, confirmed=True, source_kind="download")

    # Positive control: a 620-character URL is credited, unbroken in the text.
    ok_dir = tmp_path / "ok"
    ok_dir.mkdir()
    fits = url_only("b" * 600)
    res = pdfdeck.apply(_deck(ok_dir, [fits], "deck"), ok_dir / "out.pdf")
    assert res["cited"] == 1
    assert fits.url in "".join(_visible_credit_words(ok_dir / "out.pdf", after=1))

    long_dir = tmp_path / "long"
    long_dir.mkdir()
    too_long = url_only("a" * 700)
    pdf = _deck(long_dir, [too_long], "deck", seed=5000)
    try:
        pdfdeck.apply(pdf, long_dir / "out.pdf")
    except ValueError as e:
        raise BugReproduced(str(e)[:120]) from e
    assert too_long.url in "".join(_visible_credit_words(long_dir / "out.pdf", after=1))


# ------------------------------------------------------------------- zotero


@known_bug(
    "zotero._year only reads years matching (19|20)\\d{2}, so a library item dated "
    "1866 gets year None and a short cite with no year"
)
def test_a_zotero_item_dated_before_1900_keeps_its_year(monkeypatch):
    """Classics are in real libraries. CrossRef's `_year` reads any year; Zotero's does not."""
    items = [
        {
            "key": "K1866",
            "title": "Versuche über Pflanzen-Hybriden",
            "doi": "10.5555/mendel",
            "date": "1866",
            "creators": ["Mendel"],
            "itemType": "journalArticle",
        },
        {
            "key": "K1900",
            "title": "Zur Theorie des Gesetzes der Energieverteilung",
            "doi": "10.5555/planck",
            "date": "1900-12-14",
            "creators": ["Planck"],
            "itemType": "journalArticle",
        },
    ]
    monkeypatch.setattr(zotero, "library", lambda max_age_hours=None: copy.deepcopy(items))

    # Positive control: the earliest year the pattern accepts.
    planck = zotero.resolve_title("Zur Theorie des Gesetzes der Energieverteilung")
    assert planck["grounded"] is True
    assert planck["evidence"] == "exact unique title match in Zotero (K1900): Planck 1900"
    assert [(c["year"], c["short_cite"]) for c in planck["candidates"]] == [(1900, "Planck 1900")]

    mendel = zotero.resolve_title("Versuche über Pflanzen-Hybriden")
    assert mendel["grounded"] is True
    got = [(c["year"], c["short_cite"]) for c in mendel["candidates"]]
    bug_unless(got == [(1866, "Mendel 1866")], f"an 1866 item reads as {got}")


@known_bug(
    "zotero.title_from_pdf_name only splits '<creators> - <year> - <title>' for "
    "years 1900-2099, so an 1866 attachment is searched by its whole file name"
)
def test_a_zotero_attachment_name_from_before_1900_yields_its_title():
    # Positive control: the same shape with a year the pattern accepts.
    assert (
        zotero.title_from_pdf_name("Planck - 1900 - Zur Theorie des Gesetzes.pdf")
        == "Zur Theorie des Gesetzes"
    )
    got = zotero.title_from_pdf_name("Mendel - 1866 - Versuche über Pflanzen-Hybriden.pdf")
    bug_unless(got == "Versuche über Pflanzen-Hybriden", f"title read as {got!r}")


# ----------------------------------------------------------- library filing


def _file_with(func, src: Path, rec: Record) -> Path:
    if func == "store.finalize_into_library":
        return store.finalize_into_library(src, rec)
    return _actions.finalize(src, rec, None)


# Was a strict xfail until the fix landed: library file names are <doi>--<captured_local to the
# second>: two figures of one paper filed within the same second get the same path and the second
# overwrites the first
@pytest.mark.parametrize("func", ["_actions.finalize", "store.finalize_into_library"])
def test_two_figures_of_one_paper_filed_in_one_second_are_both_kept(tmp_path, func):
    """The name's only disambiguator is a one-second timestamp.

    `figcite tag` run over several figures of one paper (CrossRef answers
    from cache) or two captures auto-filed by the watcher inside one second
    land on one path. The manifest keeps both records, but the first
    record's file is gone: `service.thumbnail` for it then raises
    LibraryFileMissing (the web UI's 410).
    """
    at = "2026-12-15T10:00:00-05:00"
    a = _figure(tmp_path / "a.png", 1)
    b = _figure(tmp_path / "b.png", 2)
    c = _figure(tmp_path / "c.png", 3)

    # Positive control: a filing one second later lands on its own path.
    first = _file_with(func, a, Record(doi="10.5555/fig", captured_local=at, confirmed=True))
    later = _file_with(
        func,
        c,
        Record(doi="10.5555/fig", captured_local="2026-12-15T10:00:01-05:00", confirmed=True),
    )
    assert first.name == "10.5555-fig--20261215T100000.png"
    assert later.name == "10.5555-fig--20261215T100001.png"
    first_sha = sha256_bytes(first.read_bytes())

    second = _file_with(func, b, Record(doi="10.5555/fig", captured_local=at, confirmed=True))
    assert len(store.all_records()) == 3
    bug_unless(
        second != first and sha256_bytes(first.read_bytes()) == first_sha,
        f"both filings were written to {first.name}; the first figure's bytes are gone",
    )


# ------------------------------------------------------- negative indexes


WORKS = {
    "10.5555/first": {"DOI": "10.5555/first", "title": ["First candidate"]},
    "10.5555/last": {"DOI": "10.5555/last", "title": ["Last candidate"]},
}
CANDIDATES = [
    {"doi": "10.5555/first", "title": "First candidate", "source": "crossref"},
    {"doi": "10.5555/last", "title": "Last candidate", "source": "crossref"},
]


@pytest.fixture
def works(monkeypatch):
    asked: list[str] = []

    def fetch_work(doi, *, use_cache=True):
        asked.append(doi)
        return copy.deepcopy(WORKS.get(doi))

    monkeypatch.setattr(C, "fetch_work", fetch_work)
    return asked


def _filed_capture(char: str, candidates=CANDIDATES) -> str:
    """An unconfirmed clipboard capture in the manifest; returns its ref."""
    store.put(
        Record(
            sha256=char * 64,
            dhash="0f" * 8,
            source_kind="clipboard",
            confirmed=False,
            captured_local=f"2026-12-15T10:00:0{len(store.all_records())}-05:00",
            source_detail={"candidates": copy.deepcopy(candidates)},
        )
    )
    return f"filed:{char * 64}"


@known_bug(
    "service.confirm(pick=-1) on a filed capture reads candidates[-1] and files the "
    "LAST candidate as a confirmed citation instead of refusing the index"
)
def test_a_negative_pick_on_a_filed_capture_is_refused(works):
    """`/api/confirm` takes `pick` from the client and `figcite confirm --pick`
    takes any int. Python reads -1 as "the last one", so a typo'd or hostile
    pick becomes a confirmed citation nobody chose.
    """
    chosen, other = _filed_capture("a"), _filed_capture("b")

    # Positive control: the last valid index picks the last candidate.
    res = service.confirm(chosen, pick=1)
    assert res.record.doi == "10.5555/last"
    assert res.record.confirmed is True
    assert works == ["10.5555/last"]

    try:
        res = service.confirm(other, pick=-1)
    except KeyError as e:
        assert e.args == (f"no candidate -1 on {other}",)
    else:
        raise BugReproduced(f"pick=-1 filed {res.record.doi} as a confirmed citation")
    assert store.get("b" * 64).confirmed is False


CAPTURE = {
    "title": "Leaf venation in Capsicum - Mozilla Firefox",
    "process": "firefox",
    "captured_local": "2026-12-15T10:03:59-05:00",
    "width": 64,
    "height": 48,
}


@known_bug(
    "service.confirm(pick=-1) on a staged capture reads candidates[-1] and files it "
    "under the LAST candidate's DOI instead of refusing the index"
)
def test_a_negative_pick_on_a_staged_capture_is_refused(works, tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(staging))
    refs = []
    for i, name in enumerate(["clip-20261215-100359-0A1B2C3D", "clip-20261215-100400-0B1B2C3D"]):
        png = staging / f"{name}.png"
        Image.new("RGB", (64, 48), (10 + 100 * i, 90, 140)).save(png)
        (staging / f"{name}.capture.json").write_text(json.dumps(CAPTURE), encoding="utf-8")
        pending = {
            "png": str(png),
            "capture": CAPTURE,
            "inference": {"kind": "clipboard-from-web", "candidates": CANDIDATES},
        }
        (staging / f"{name}.pending.json").write_text(json.dumps(pending), encoding="utf-8")
        refs.append(f"staged:{name}.png")

    # Positive control: pick=0 files the first candidate and consumes the capture.
    res = service.confirm(refs[0], pick=0)
    assert res.record.doi == "10.5555/first"
    assert res.path is not None and res.path.is_file()
    assert not (staging / "clip-20261215-100359-0A1B2C3D.png").exists()

    try:
        res = service.confirm(refs[1], pick=-1)
    except KeyError as e:
        assert e.args == (f"no candidate -1 on {refs[1]}",)
    else:
        raise BugReproduced(f"pick=-1 filed the capture as {res.record.doi}")
    assert (staging / "clip-20261215-100400-0B1B2C3D.png").exists()


# Was a strict xfail until the fix landed: cli dismiss: index 'm-1' reaches pool[int('-1')] and
# dismisses the LAST pending capture instead of answering 'no pending item'
def test_dismissing_pending_item_minus_one_is_refused(capsys):
    """`figcite dismiss m-1 --reason ...` permanently hides a capture nobody named.

    The same `pool[int(n)]` reads -1 as the last item in `cmd_confirm` and in
    `dismiss --undo d-1`.
    """
    refs = [_filed_capture(c, candidates=[]) for c in "abc"]

    # Positive control: m1 dismisses the second capture, and the rest stay.
    assert cli.main(["dismiss", "m1", "--reason", "blank region"]) == 0
    assert [r.ref for r in service.dismissed_items()] == [refs[1]]
    capsys.readouterr()

    code = cli.main(["dismiss", "m-1", "--reason", "blank region"])
    err = capsys.readouterr().err
    bug_unless(
        code == 2 and [r.ref for r in service.dismissed_items()] == [refs[1]],
        f"exit {code}; dismissed now {[r.ref[7:9] for r in service.dismissed_items()]}",
    )
    assert err == "no pending item m-1 (have 2)\n"


# --------------------------------------------------- unaffected neighbours


def test_a_record_with_every_text_field_empty_round_trips_through_embed(tmp_path):
    """The empty end of `embed`: no DOI, URL, citation or title at all."""
    src = _figure(tmp_path / "src.png", 7)
    out = embed(src, tmp_path / "out.png", Record())
    assert out.sha256 == sha256_bytes((tmp_path / "out.png").read_bytes())
    side = json.loads((tmp_path / "out.png.figcite.json").read_text(encoding="utf-8"))
    assert side == asdict(out)
    assert out.display() == "(no citation)  [UNCONFIRMED]"
