"""Property-based tests of `figcite.crossref`'s main invariants.

`test_property_fuzz.py` already asks that these functions do not crash and
return the right shapes. The properties here are the module's promises, each
stated so that the bugs fixed in the same review break it:

- `normalize_doi` is idempotent, and a DOI in prose is found as itself;
- `find_dois` lists only DOIs (a registrant code of ASCII digits and a
  suffix), once each, and finds them again in its own output;
- CrossRef is asked for exactly the DOI given, whatever characters it holds;
- the cache answers a DOI only with that DOI's work, and its file never
  leaves the cache directory;
- `classify_reuse` gives a work the verdict of its most restrictive CC
  licence, in any order, and reports a URL it was given;
- `_authors` credits every author that has any name at all;
- `throttled_get` survives any `Retry-After` and backs off 1 to 15 s.

The network is replaced at `requests`' transport adapter; nothing leaves.
"""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import unquote, urlsplit

import requests
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from requests.adapters import HTTPAdapter

from figcite import crossref as C


def _fast(n: int):
    return settings(
        max_examples=n,
        derandomize=True,
        database=None,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow],
    )


# A registrant code and a suffix of the characters `DOI_RE` reads, ending in
# a letter or digit so no prose trim can take any of it.
SUFFIX_CHARS = "-._;()/:<>[]abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
ALNUM = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
dois = st.builds(
    lambda reg, mid, end: f"10.{reg}/{mid}{end}",
    st.from_regex(r"[0-9]{4,9}", fullmatch=True),
    st.text(alphabet=SUFFIX_CHARS, max_size=30),
    st.text(alphabet=ALNUM, min_size=1, max_size=3),
)
SHAPE = re.compile(r"10\.[0-9]{4,9}/\S+")


# ------------------------------------------------------------ normalize_doi


@_fast(400)
@given(st.text(max_size=80))
@example("10.5555/x. .")
@example("DOI: https://doi.org/10.5555/x")
@example("doi" + " " * 50 + ":")
def test_normalize_doi_is_idempotent(text):
    once = C.normalize_doi(text)
    assert C.normalize_doi(once) == once
    assert once == once.strip()
    assert not once.endswith(tuple(".,;)]}>"))


@_fast(300)
@given(
    dois,
    st.sampled_from(["", "doi:", "DOI: ", "doi ", "https://doi.org/", "DOI: https://dx.doi.org/"]),
    st.sampled_from(["", ".", ").", " ;", ". ", ">"]),
)
def test_a_doi_with_any_label_link_and_trailing_prose_normalises_to_itself(doi, before, after):
    assert C.normalize_doi(f"  {before}{doi}{after} ") == doi


# ------------------------------------------------------------ find_dois


@_fast(400)
@given(st.text(max_size=200))
@example("10.1234/. and 10.١٢٣٤/x")
def test_find_dois_lists_only_dois_once_each_and_finds_them_again(text):
    found = C.find_dois(text)
    for doi in found:
        assert SHAPE.fullmatch(doi), doi
        assert C.find_dois(doi) == [doi]
    assert len({d.lower() for d in found}) == len(found)
    assert C.find_dois(" ".join(found)) == found


@_fast(300)
@given(st.text(max_size=60), dois, st.text(max_size=60))
def test_a_doi_set_in_any_prose_is_found(left, doi, right):
    found = C.find_dois(f"{left} {doi} {right}")
    assert doi.lower() in {d.lower() for d in found}


# ---------------------------------------------- fetch_work: URL and cache


class _Wire:
    """Answers every request with a work for the DOI in its path, and keeps
    the path each request asked for, decoded as the server would."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def send(self, request: requests.PreparedRequest, **kwargs: Any):
        path = unquote(urlsplit(request.url or "").path)
        self.asked.append(path)
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(
            {"message": {"DOI": path.removeprefix("/works/").lower(), "title": [path]}}
        ).encode("utf-8")
        response.encoding = "utf-8"
        response.request = request
        return response


def _offline(cache: Path, wire: _Wire):
    stack = mock.patch.multiple(C, CACHE=cache, _MIN_INTERVAL=0.0)
    adapter = mock.patch.object(
        HTTPAdapter, "send", lambda _adapter, request, **kw: wire.send(request, **kw)
    )
    return stack, adapter


# Anything a DOI may hold after its prefix, `#?%` and non-ASCII included,
# except whitespace and control characters, which `requests` drops or a
# CrossRef DOI cannot hold.
any_suffix = st.text(
    alphabet=st.characters(blacklist_categories=("Cs", "Cc", "Zs", "Zl", "Zp")),
    min_size=1,
    max_size=24,
)


def _askable(doi: str) -> bool:
    """A DOI with a suffix and no `.`/`..` path segment, which no URL can
    ask for (`fetch_work` answers None for it without asking)."""
    return bool(doi.partition("/")[2]) and not any(s in (".", "..") for s in doi.split("/"))


@_fast(300)
@given(any_suffix)
@example("(SICI)1097-0177;2-#")
@example("what?x=1")
@example("50%25off")
def test_crossref_is_asked_for_exactly_the_doi_given(suffix):
    doi = C.normalize_doi(f"10.5555/{suffix}")
    if not _askable(doi):
        return
    wire = _Wire()
    with tempfile.TemporaryDirectory() as tmp:
        stack, adapter = _offline(Path(tmp), wire)
        with stack, adapter:
            work = C.fetch_work(doi)
    assert wire.asked == [f"/works/{doi}"]
    assert work is not None and work["DOI"] == doi.lower()


@_fast(200)
@given(any_suffix, any_suffix)
@example("a:b", "a;b")
@example("(x)y", "<x>y")
def test_the_cache_answers_a_doi_only_with_its_own_work(one, other):
    first, second = (C.normalize_doi(f"10.5555/{s}") for s in (one, other))
    if not (_askable(first) and _askable(second)):
        return
    wire = _Wire()
    with tempfile.TemporaryDirectory() as tmp:
        stack, adapter = _offline(Path(tmp), wire)
        with stack, adapter:
            assert C.fetch_work(first)["DOI"] == first.lower()
            assert C.fetch_work(second)["DOI"] == second.lower()
            asked = len(wire.asked)
            assert C.fetch_work(second)["DOI"] == second.lower()
            assert len(wire.asked) == asked, "a warm cache was not used"
    same = first.lower() == second.lower()
    assert asked == (1 if same else 2)


@_fast(300)
@given(st.text(max_size=300))
@example("../../../etc/passwd")
@example("10.5555/" + "/.." * 80)
def test_a_cache_file_is_always_a_json_file_directly_in_the_cache(doi):
    with mock.patch.object(C, "CACHE", Path("/cache-root")):
        cf = C._cache_file(doi)
    assert cf.parent == Path("/cache-root")
    stem, ext = cf.name[:-5], cf.name[-5:]
    assert ext == ".json"
    assert re.fullmatch(r"[a-z0-9._-]{0,180}", stem), stem


# ----------------------------------------------------------- classify_reuse

CC = "https://creativecommons.org/licenses"
RANKED = [  # strictest first
    (f"{CC}/by-nc-nd/4.0/", "restricted-no-derivatives"),
    (f"{CC}/by-nd/4.0/", "restricted-no-derivatives"),
    (f"{CC}/by-nc/4.0/", "noncommercial-only"),
    (f"{CC}/by-nc-sa/4.0/", "noncommercial-only"),
    (f"{CC}/by-sa/4.0/", "reuse-ok-share-alike-attribution-required"),
    (f"{CC}/by/4.0/", "reuse-ok-attribution-required"),
    ("https://creativecommons.org/publicdomain/zero/1.0/", "public-domain"),
    ("https://creativecommons.org/publicdomain/mark/1.0/", "public-domain"),
]
STRICTNESS = {
    "restricted-no-derivatives": 0,
    "noncommercial-only": 1,
    "reuse-ok-share-alike-attribution-required": 2,
    "reuse-ok-attribution-required": 3,
    "public-domain": 4,
}


@_fast(300)
@given(st.lists(st.sampled_from(RANKED), min_size=1, max_size=5), st.randoms())
def test_a_work_with_several_cc_licences_gets_the_strictest_in_any_order(picked, rnd):
    urls = [u for u, _ in picked]
    strictest = min((v for _, v in picked), key=STRICTNESS.__getitem__)
    lic, verdict = C.classify_reuse(urls)
    assert verdict == strictest
    assert lic in urls
    shuffled = list(urls)
    rnd.shuffle(shuffled)
    assert C.classify_reuse(shuffled)[1] == verdict


# ----------------------------------------------------------- _authors

author = st.fixed_dictionaries(
    {},
    optional={
        "family": st.text(max_size=8),
        "given": st.text(max_size=8),
        "name": st.text(max_size=8),
    },
)


@_fast(300)
@given(st.lists(author, max_size=6))
def test_every_author_with_any_name_is_credited_once_in_order(authors):
    named = [a for a in authors if a.get("family") or a.get("given") or a.get("name")]
    got = C._authors({"author": authors})
    assert len(got) == len(named)
    for a, credit in zip(named, got):
        assert credit
        assert (a.get("family") or a.get("name") or a.get("given")) in credit


# ----------------------------------------------------------- throttled_get


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.naps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        if seconds != seconds or seconds < 0:
            raise ValueError(f"cannot sleep {seconds!r}")
        self.naps.append(seconds)
        self.now += seconds


@_fast(300)
@given(st.text(max_size=12) | st.floats().map(repr))
@example("nan")
@example("inf")
@example("-1e309")
def test_any_retry_after_backs_off_between_one_and_fifteen_seconds(header):
    replies = [(429, {"retry-after": header}), (200, {})]

    def send(adapter, request, **kwargs):
        status, headers = replies.pop(0)
        response = requests.Response()
        response.status_code = status
        response.headers.update(headers)
        response._content = b"{}"
        response.request = request
        return response

    clock = _Clock()
    with (
        mock.patch.multiple(C, time=clock, _last_call=0.0, _MIN_INTERVAL=1.05),
        mock.patch.object(HTTPAdapter, "send", send),
    ):
        assert C.throttled_get("https://api.crossref.org/works/10.5555/x").status_code == 200
    assert len(clock.naps) == 1
    assert 1.0 <= clock.naps[0] <= 15.0
