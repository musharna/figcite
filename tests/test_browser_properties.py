"""Property-based tests for `figcite/browser.py`'s main invariants.

Each property is one the clipboard watcher relies on when it grounds a snip
taken from a browser, checked over generated input:

- a browser's window-title suffix comes off, and only the suffix;
- a DOI written in an address, with its slash literal or percent-encoded and
  any query or fragment after it, is read back as itself;
- a page's citation_doi tag gives its DOI back whatever the DOI holds, with
  the attribute entity-encoded as HTML requires;
- the history lookups answer the newest exact-title page and the visit
  nearest the capture, as a model computed in Python says, over real sqlite;
- `url_to_doi` returns only a DOI CrossRef confirmed, the first in route
  order, and says LOOKUP FAILED whenever a failure could have hidden one;
- any JSON NCBI or CrossRef answers ends a route as the model of that route
  says: the first DOI in record order, None, or LookupUnavailable when the
  reply went wrong before giving one, never an exception `url_to_doi` does
  not catch;
- `resolve_from_capture` leaves no copy of the history behind and grounds
  only an exact, unambiguous title match.

Deterministic and fast, like `test_property_fuzz.py`: `derandomize=True`, no
example database, bounded `max_examples`; the network is replaced at
`requests`' transport adapter or the route is replaced by a stand-in.
"""

from __future__ import annotations

import http
import json
import sqlite3
import tempfile
from contextlib import contextmanager
from html import escape
from pathlib import Path
from typing import Any, Iterator

import pytest
import requests
from hypothesis import HealthCheck, assume, example, given, settings
from hypothesis import strategies as st
from requests.adapters import HTTPAdapter

from figcite import browser as B
from figcite.crossref import LookupUnavailable, normalize_doi


def _fast(n: int):
    return settings(
        max_examples=n,
        derandomize=True,
        database=None,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
    )


class Unexpected(BaseException):
    """A request nothing answers; not an Exception, so it cannot be caught
    as a failed lookup."""


@contextmanager
def served(*bodies: bytes, ctype: str = "application/json") -> Iterator[list[str]]:
    """Answer each request through `requests`' real stack with the next body."""
    queue = list(bodies)
    sent: list[str] = []

    def send(adapter, request, **kwargs):
        sent.append(request.url or "")
        if not queue:
            raise Unexpected(f"no reply for {request.url}")
        response = requests.Response()
        response.status_code = 200
        response.reason = http.HTTPStatus(200).phrase
        response.headers["Content-Type"] = ctype
        response._content = queue.pop(0)
        response.encoding = "utf-8"
        response.url = request.url or ""
        response.request = request
        return response

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(HTTPAdapter, "send", send)
        yield sent


# A DOI prefix and a suffix made of characters DOIs use. The suffix's last
# character is a letter or digit: `normalize_doi` trims trailing punctuation
# on purpose, so a DOI ending in it is not one this property is about.
prefix = st.from_regex(r"10\.[0-9]{4,9}", fullmatch=True)
suffix_body = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._()"),
    max_size=30,
)
suffix_end = st.sampled_from("abcdeXYZ0123456789")
doi_strategy = st.builds(lambda p, b, e: f"{p}/{b}{e}", prefix, suffix_body, suffix_end)


# ------------------------------------------------------------ title suffixes

SUFFIXES = [
    " — Mozilla Firefox",
    " - Mozilla Firefox",
    " – Mozilla Firefox Private Browsing",
    " - Google Chrome",
    " - Microsoft Edge",
    " — Brave",
    " - Opera",
    " - Vivaldi",
    " - Chromium",
]


@_fast(300)
@given(st.text(max_size=80), st.sampled_from(SUFFIXES))
@example("Frontiers | Phenotyping roots in darkness", " — Mozilla Firefox")
def test_a_browser_suffix_comes_off_and_nothing_else(title, suffix):
    assume(B.strip_browser_suffix(title) == title.strip())  # no suffix of its own
    assert B.strip_browser_suffix(title + suffix) == title.strip()


# --------------------------------------------------------- DOIs in addresses


@_fast(300)
@given(
    doi_strategy,
    st.sampled_from(["https://doi.org/", "https://example.org/article/", "https://x.io/a/b/"]),
    st.booleans(),
    st.sampled_from(["", "?download=true", "#Fig1", "?a=1&b=2#x", "/"]),
)
@example("10.1007/s11192-019-03217-6", "https://link.springer.com/article/", True, "")
def test_a_doi_written_in_an_address_reads_back_as_itself(doi, base, encode_slash, tail):
    assume(not B.URL_DOI_TAIL.search(doi))  # ends like a publisher's suffix
    written = doi.replace("/", "%2F", 1) if encode_slash else doi
    assert B.doi_from_url_text(base + written + tail) == doi


@_fast(300)
@given(st.text(max_size=200))
def test_whatever_an_address_holds_a_doi_read_from_it_is_shaped_like_one(url):
    for doi in (B.doi_from_url_text(url), B.doi_from_publisher_pattern(url)):
        assert doi is None or doi.startswith("10.")


# ---------------------------------------------------- a page's citation_doi


@_fast(200)
@given(
    doi_strategy,
    st.text(alphabet=st.sampled_from("<>&\"'"), max_size=4),
    st.text(max_size=60).filter(lambda s: "<" not in s and ">" not in s),
    st.sampled_from(["citation_doi", "DC.Identifier", "dc.identifier"]),
)
@example("10.1002/(SICI)1097-4636(199601)30:1", "<1::>", "", "citation_doi")
def test_a_page_declaring_its_doi_gives_back_exactly_that_doi(doi, specials, noise, name):
    """Any DOI, holding the characters HTML must encode, declared in a tag
    among other markup, comes back as written."""
    full = f"{doi[:-1]}{specials}{doi[-1]}"
    page = (
        f"<html><head><title>{escape(noise)}</title><meta charset='utf-8'>"
        f'<meta name="{name}" content="{escape(full, quote=True)}">'
        "</head></html>"
    ).encode()
    with served(page, ctype="text/html; charset=utf-8"):
        assert B.doi_from_page_meta("https://example.org/a") == full


# ------------------------------------------------------- reading the history


def _places(path: Path, rows: list[tuple[str, str, int | None]]) -> None:
    con = sqlite3.connect(path)
    con.execute(
        "create table moz_places (id integer primary key, url text, title text, "
        "last_visit_date integer)"
    )
    con.execute(
        "create table moz_historyvisits (id integer primary key, place_id integer, "
        "visit_date integer)"
    )
    for url, title, when in rows:
        pid = con.execute(
            "insert into moz_places (url, title, last_visit_date) values (?, ?, ?)",
            (url, title, when),
        ).lastrowid
        if when is not None:
            con.execute(
                "insert into moz_historyvisits (place_id, visit_date) values (?, ?)", (pid, when)
            )
    con.commit()
    con.close()


history_rows = st.lists(
    st.tuples(
        st.sampled_from(["https://", "http://", "file:///", "place:", "about:"]),
        st.sampled_from(["A", "B", "Paper title", "é—ü"]),
        st.one_of(st.none(), st.integers(min_value=0, max_value=4_000_000_000_000_000)),
    ),
    max_size=8,
)


@_fast(150)
@given(history_rows, st.sampled_from(["A", "B", "Paper title", "é—ü", "absent"]))
def test_a_title_lookup_answers_the_newest_web_page_with_exactly_that_title(rows, wanted):
    # One URL per place, as moz_places keeps it; distinct visit times, so
    # "the newest" is one row.
    rows = [
        (f"{scheme}example.org/{i}", title, when) for i, (scheme, title, when) in enumerate(rows)
    ]
    times = [w for _, _, w in rows if w is not None]
    assume(len(times) == len(set(times)))
    web = [r for r in rows if r[1] == wanted and r[0].startswith("http")]
    with tempfile.TemporaryDirectory() as d:
        db = Path(d) / "places.sqlite"
        _places(db, rows)
        hit = B.lookup_by_title(db, wanted)
    if not web:
        assert hit is None
        return

    # sqlite sorts NULL below every time, so a page with no visit on record
    # is answered only when no page with that title has one; among several
    # such, any of them.
    def rank(r):
        return (r[2] is not None, r[2] or 0)

    best = max(rank(r) for r in web)
    newest = {r[0] for r in web if rank(r) == best}
    assert hit is not None
    assert hit["url"] in newest
    assert (hit["title"], hit["match"]) == (wanted, "exact-title")
    assert hit["ambiguous"] is (len(web) > 1)
    assert (hit["visited"] == "") is (best[0] is False)


@_fast(150)
@given(
    st.lists(st.integers(min_value=-400, max_value=400), max_size=8),
    st.integers(min_value=0, max_value=300),
)
def test_a_clock_lookup_answers_a_visit_nearest_the_capture_inside_the_window(offsets, window):
    capture_s = 1_787_109_132
    rows = [
        (f"https://example.org/{i}", f"t{i}", (capture_s + off) * 10**6)
        for i, off in enumerate(offsets)
    ]
    inside = [abs(off) for off in offsets if abs(off) <= window]
    with tempfile.TemporaryDirectory() as d:
        db = Path(d) / "places.sqlite"
        _places(db, rows)
        hit = B.lookup_by_time(db, float(capture_s), window_s=window)
    if not inside:
        assert hit is None
        return
    assert hit is not None and hit["match"] == "nearest-visit" and hit["ambiguous"] is True
    i = int(hit["url"].rsplit("/", 1)[1])
    assert abs(offsets[i]) == min(inside)


# ------------------------------------------------------------- url_to_doi

# What each route can do: give nothing, give a DOI, or fail to answer.
route = st.one_of(
    st.none(),
    st.sampled_from(["10.1000/a", "10.1000/b", "10.1000/c"]),
    st.just(LookupUnavailable("down")),
)
# What CrossRef says about each DOI: a work, no such work, or no answer.
verdict = st.sampled_from(["work", "none", "fail"])


@_fast(400)
@given(
    st.sampled_from(
        [
            "https://example.org/plain",
            "https://example.org/10.1000/a",
            "https://www.nature.com/articles/s41598-019-42976-3",
        ]
    ),
    route,
    route,
    st.one_of(st.none(), st.sampled_from(["10.1000/a", "10.1000/d"])),
    st.fixed_dictionaries(
        {
            d: verdict
            for d in (
                "10.1000/a",
                "10.1000/b",
                "10.1000/c",
                "10.1000/d",
                "10.1038/s41598-019-42976-3",
            )
        }
    ),
    st.booleans(),
)
def test_url_to_doi_returns_only_a_confirmed_doi_and_never_hides_a_failure(
    url, pii, ncbi, meta, crossref, allow_fetch
):
    def answer(value):
        def fn(u, timeout=B.FETCH_TIMEOUT):
            if isinstance(value, BaseException):
                raise value
            return value

        return fn

    def fetch_work(doi):
        v = crossref[doi]
        if v == "fail":
            raise RuntimeError(f"CrossRef request failed for {doi}")
        return {"DOI": doi} if v == "work" else None

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(B, "doi_from_alternative_id", answer(pii))
        mp.setattr(B, "doi_from_ncbi_id", answer(ncbi))
        mp.setattr(B, "doi_from_page_meta", answer(meta))
        mp.setattr(B, "fetch_work", fetch_work)
        doi, why = B.url_to_doi(url, allow_fetch=allow_fetch)

    # The model: the candidates in the order the routes are tried.
    steps: list[Any] = [B.doi_from_url_text(url), B.doi_from_publisher_pattern(url), pii, ncbi]
    if allow_fetch:
        steps.append(meta)
    expected, failed = None, False
    for s in steps:
        if isinstance(s, BaseException):
            failed = True
        elif s:
            if crossref[s] == "work":
                expected = s
                break
            failed = failed or crossref[s] == "fail"

    assert doi == expected
    if doi is None:
        assert why.startswith("LOOKUP FAILED") is failed
    else:
        assert "verified in CrossRef" in why


# --------------------------------------------- any reply, one route's answer

json_leaf = (
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=10)
)
json_value = st.recursive(
    json_leaf,
    lambda inner: (
        st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=8), inner, max_size=3)
    ),
    max_leaves=10,
)
# Records that mix DOIs, fields that are not text, records that are not
# objects, and records with no DOI, in every order: the order is what decides
# whether a reply gave a DOI before it went wrong.
some_doi = st.sampled_from(["10.1/a", "10.1/b", " doi:10.1/c "])


def records(field: str, extra: dict | None = None):
    record = st.one_of(
        st.fixed_dictionaries({field: st.one_of(some_doi, json_leaf), **(extra or {})}),
        st.fixed_dictionaries({}, optional={"pmcid": st.text(max_size=5)}),
        json_leaf,
    )
    return st.lists(record, max_size=4)


idconv = st.one_of(
    json_value,
    st.fixed_dictionaries({"records": json_value}),
    st.fixed_dictionaries({"records": records("doi")}),
)
esummary = st.one_of(
    json_value,
    st.fixed_dictionaries({"result": st.fixed_dictionaries({"31234567": json_value})}),
    st.fixed_dictionaries(
        {
            "result": st.fixed_dictionaries(
                {
                    "31234567": st.fixed_dictionaries(
                        {
                            "articleids": st.one_of(
                                json_value,
                                records(
                                    "value", {"idtype": st.sampled_from(["doi", "pmid", "pii"])}
                                ),
                            )
                        }
                    )
                }
            )
        }
    ),
)
crossref_items = st.one_of(
    json_value,
    st.fixed_dictionaries({"message": st.fixed_dictionaries({"items": json_value})}),
    st.fixed_dictionaries({"message": st.fixed_dictionaries({"items": records("DOI")})}),
)

# The model, written from what each route promises rather than from its code:
# the records are read in order and the first DOI is the answer; a record
# that is not an object, or a DOI field that is not text, met before any DOI
# means the reply did not answer (FAILED); a container of the wrong shape
# did not answer either.
FAILED = object()


def _first(entries: Any, field) -> Any:
    if not isinstance(entries, list):
        return FAILED
    for e in entries:
        if not isinstance(e, dict):
            return FAILED
        v = field(e)
        if not v:
            continue
        return v if isinstance(v, str) else FAILED
    return None


def _get(container: Any, key: str) -> Any:
    return container[key] if isinstance(container, dict) and key in container else FAILED


def idconv_model(reply: Any) -> Any:
    found = _get(reply, "records")
    found = FAILED if found is FAILED else _first(found, lambda r: r.get("doi"))
    return found if found is FAILED or not found else normalize_doi(found)


def esummary_model(reply: Any) -> Any:
    rec = _get(_get(reply, "result"), "31234567")
    if not isinstance(rec, dict):
        return FAILED
    found = _first(
        rec.get("articleids", []), lambda a: a.get("value") if a.get("idtype") == "doi" else None
    )
    return found if found is FAILED or not found else normalize_doi(found)


def crossref_model(reply: Any) -> Any:
    items = _get(_get(reply, "message"), "items")
    if not isinstance(items, list):
        return FAILED
    if len(items) != 1:
        return None  # an ambiguous identifier, whatever the hits hold
    found = _first(items, lambda i: i.get("DOI"))
    return found if found is FAILED else normalize_doi(found or "")


def _route_answer(fn, url: str, reply: Any) -> Any:
    with served(json.dumps(reply).encode()):
        try:
            return fn(url)
        except LookupUnavailable:
            return FAILED


@_fast(400)
@given(idconv)
@example({"records": [{"doi": "10.1/a"}, {"doi": 12345}]})
@example({"records": [{"doi": "10.1/a"}, "junk"]})
def test_any_idconv_reply_gives_the_first_doi_or_a_failed_lookup_as_the_model_says(reply):
    got = _route_answer(
        B.doi_from_ncbi_id, "https://pmc.ncbi.nlm.nih.gov/articles/PMC1234567/", reply
    )
    assert got is idconv_model(reply) if got is FAILED else got == idconv_model(reply)


@_fast(400)
@given(esummary)
@example({"result": {"31234567": {"articleids": [{"idtype": "doi", "value": "10.1/a"}, None]}}})
def test_any_esummary_reply_gives_the_first_doi_or_a_failed_lookup_as_the_model_says(reply):
    got = _route_answer(B.doi_from_ncbi_id, "https://pubmed.ncbi.nlm.nih.gov/31234567/", reply)
    assert got is esummary_model(reply) if got is FAILED else got == esummary_model(reply)


@_fast(400)
@given(crossref_items)
@example({"message": {"items": [{"DOI": "10.1/a"}, "junk"]}})
def test_any_crossref_reply_gives_the_single_hit_or_a_failed_lookup_as_the_model_says(reply):
    with pytest.MonkeyPatch.context() as mp:
        import figcite.crossref as C

        mp.setattr(C, "_MIN_INTERVAL", 0.0)
        got = _route_answer(
            B.doi_from_alternative_id,
            "https://www.sciencedirect.com/science/article/pii/S0092867419301214",
            reply,
        )
    assert got is crossref_model(reply) if got is FAILED else got == crossref_model(reply)


# ----------------------------------------------------- resolve_from_capture


@_fast(60)
@given(
    st.text(max_size=40),
    st.lists(st.sampled_from(["Paper", "Other", "Paper — Mozilla Firefox"]), max_size=3),
    st.sampled_from(["firefox.exe", "chrome.exe", "", "msedge"]),
)
@example("Paper — Mozilla Firefox", ["Paper"], "firefox.exe")
@example("Paper — Mozilla Firefox", ["Paper", "Paper"], "firefox.exe")
def test_a_capture_leaves_no_copy_of_the_history_and_grounds_only_on_one_exact_title(
    title, titles, proc
):
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        profile = root / "profile"
        profile.mkdir()
        _places(
            profile / "places.sqlite",
            [
                (f"https://example.org/{i}", t, 1_787_109_132_000_000 + i)
                for i, t in enumerate(titles)
            ],
        )
        temp = root / "temp"
        temp.mkdir()
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(B, "firefox_profiles", lambda: [profile])
            mp.setattr(tempfile, "tempdir", str(temp))
            mp.setattr(B, "url_to_doi", lambda url, allow_fetch=True: ("10.1/x", "the URL"))
            out = B.resolve_from_capture({"title": title, "process": proc})
        assert list(temp.iterdir()) == []
        assert (profile / "places.sqlite").is_file()

    page = B.strip_browser_suffix(title)
    matches = [t for t in titles if t == page]
    assert isinstance(out["evidence"], str) and out["evidence"]
    assert out["grounded"] is (bool(page) and len(matches) == 1)
    if out["grounded"]:
        assert out["doi"] == "10.1/x" and out["history_match"]["match"] == "exact-title"
