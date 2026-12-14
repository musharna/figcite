"""`browser.url_to_doi`, compared whole: the DOI and the evidence sentence,
on every route, and what each step was handed.

Issue #19: the nightly mutation run left 35 of this function's 54 mutants
alive. Its tests looked for a fragment of the evidence ("verified in
CrossRef", "LOOKUP FAILED", "citation_doi"), so the rest of each sentence,
the label naming where a DOI came from, and the separator between several
failures or candidates could be anything. Their stand-ins ignored what they
were handed, so asking CrossRef about None, or reading the publisher
pattern of no address, passed. Every call passed `allow_fetch`, so its
default was never used, and none put a failed identifier lookup ahead of a
working one.

So every test here compares the whole `(doi, evidence)` pair. The four
steps that go to the network -- `fetch_work` (CrossRef), the PII and
PubMed/PMC lookups, and the page's own meta tag -- answer from the test and
record what they were handed, bound to their real signatures. The two that
only read the address run for real.

One test drives the real stack instead, through `requests`' transport
adapter, so the steps' own requests and the cache `fetch_work` writes are
the real ones too.
"""

from __future__ import annotations

import http
import inspect
import json
from typing import Any

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import browser as B
from figcite import crossref as C
from figcite.crossref import LookupUnavailable

# What the evidence says for each route that found a DOI.
FROM_URL = "the URL itself (verified in CrossRef)"
FROM_PATTERN = "a known publisher URL pattern (verified in CrossRef)"
FROM_PII = "a publisher article ID (PII) in the URL, resolved and verified in CrossRef"
FROM_NCBI = "a PubMed/PMC identifier in the URL, resolved and verified in CrossRef"
FROM_META = "the page's own citation_doi meta tag (verified in CrossRef)"
NOTHING = (
    "no DOI in the URL, no publisher pattern matched, no PubMed/PMC id, no citation_doi meta tag"
)
FAILED = "LOOKUP FAILED (not an absence of provenance -- retry): "
UNRESOLVED = "candidate DOIs found but none resolved in CrossRef: "

WILEY = "https://nph.onlinelibrary.wiley.com/doi/10.1111/nph.71477"
WILEY_DOI = "10.1111/nph.71477"
NATURE = "https://www.nature.com/articles/s41598-019-42976-3"
NATURE_DOI = "10.1038/s41598-019-42976-3"
ELSEVIER = "https://www.sciencedirect.com/science/article/abs/pii/S0092867425003460"
ELSEVIER_DOI = "10.1016/j.cell.2025.03.028"
PUBMED = "https://pubmed.ncbi.nlm.nih.gov/16107481/"
PUBMED_DOI = "10.1242/dev.01955"
# An address that names no identifier figcite reads: only its page can say.
OUP = "https://academic.oup.com/plphys/article/194/1/258/7273633"
OUP_DOI = "10.1093/plphys/kiad510"


class Recorder:
    """Stands in for one step and answers through `answer(**arguments)`.

    Each call is bound to the real function's signature first, so a call the
    real one would reject fails here too, and it is recorded as the
    arguments it binds to with every default filled in.
    """

    def __init__(self, real, answer) -> None:
        self._signature = inspect.signature(real)
        self.answer = answer
        self.calls: list[dict[str, Any]] = []

    def __call__(self, *args, **kwargs):
        bound = self._signature.bind(*args, **kwargs)
        bound.apply_defaults()
        self.calls.append(dict(bound.arguments))
        return self.answer(**bound.arguments)


class Steps:
    """The four network steps, each a Recorder. CrossRef knows the DOIs in
    `works` and no other; a DOI in `crossref_fails` makes it raise. The
    identifier and page steps answer from the dicts given, by address."""

    def __init__(self, monkeypatch) -> None:
        self.works: set[str] = set()
        self.crossref_fails: dict[str, Exception] = {}
        self.pii: dict[str, Any] = {}
        self.ncbi: dict[str, Any] = {}
        self.meta: dict[str, Any] = {}

        def fetch_work(doi, use_cache):
            if doi in self.crossref_fails:
                raise self.crossref_fails[doi]
            return {"DOI": doi} if doi in self.works else None

        def by_address(table):
            def answer(url, timeout):
                found = table.get(url)
                if isinstance(found, Exception):
                    raise found
                return found

            return answer

        self.fetch_work = Recorder(C.fetch_work, fetch_work)
        self.alternative_id = Recorder(B.doi_from_alternative_id, by_address(self.pii))
        self.ncbi_id = Recorder(B.doi_from_ncbi_id, by_address(self.ncbi))
        self.page_meta = Recorder(B.doi_from_page_meta, by_address(self.meta))
        monkeypatch.setattr(B, "fetch_work", self.fetch_work)
        monkeypatch.setattr(B, "doi_from_alternative_id", self.alternative_id)
        monkeypatch.setattr(B, "doi_from_ncbi_id", self.ncbi_id)
        monkeypatch.setattr(B, "doi_from_page_meta", self.page_meta)

    def asked_crossref(self) -> list[str]:
        """Each DOI CrossRef was asked about, in order."""
        assert all(c["use_cache"] is True for c in self.fetch_work.calls)
        return [c["doi"] for c in self.fetch_work.calls]

    def addresses(self, recorder: Recorder) -> list[str]:
        assert all(c["timeout"] == B.FETCH_TIMEOUT for c in recorder.calls)
        return [c["url"] for c in recorder.calls]


@pytest.fixture
def steps(monkeypatch):
    return Steps(monkeypatch)


def at(url: str) -> dict[str, Any]:
    return {"url": url, "timeout": B.FETCH_TIMEOUT}


# ------------------------------------------------- routes that find a DOI


def test_a_doi_written_in_the_address_is_verified_and_named_as_from_the_url(steps):
    """The first route: the address carries the DOI. CrossRef is asked
    about that DOI, and nothing else is asked at all."""
    steps.works = {WILEY_DOI}

    assert B.url_to_doi(WILEY) == (WILEY_DOI, FROM_URL)
    assert steps.asked_crossref() == [WILEY_DOI]
    assert steps.alternative_id.calls == steps.ncbi_id.calls == steps.page_meta.calls == []


def test_a_publisher_pattern_maps_the_address_to_a_doi_named_as_from_the_pattern(steps):
    """The second route: Nature's article address carries no DOI, but maps
    to one by Nature's own scheme."""
    steps.works = {NATURE_DOI}

    assert B.url_to_doi(NATURE) == (NATURE_DOI, FROM_PATTERN)
    assert steps.asked_crossref() == [NATURE_DOI]
    assert steps.alternative_id.calls == steps.ncbi_id.calls == steps.page_meta.calls == []


@pytest.mark.parametrize(
    ("url", "table", "doi", "why", "asked_ncbi"),
    [
        pytest.param(ELSEVIER, "pii", ELSEVIER_DOI, FROM_PII, False, id="pii"),
        pytest.param(PUBMED, "ncbi", PUBMED_DOI, FROM_NCBI, True, id="pubmed"),
    ],
)
def test_an_identifier_in_the_address_is_resolved_verified_and_named(
    steps, url, table, doi, why, asked_ncbi
):
    """The third and fourth routes: a PII, then a PubMed/PMC id, each
    handed the address itself and resolved to a DOI that CrossRef then
    confirms. The PII is tried first; the page is never fetched."""
    getattr(steps, table)[url] = doi
    steps.works = {doi}

    assert B.url_to_doi(url) == (doi, why)
    assert steps.asked_crossref() == [doi]
    assert steps.alternative_id.calls == [at(url)]
    assert steps.ncbi_id.calls == ([at(url)] if asked_ncbi else [])
    assert steps.page_meta.calls == []


def test_the_page_itself_is_read_by_default_and_only_when_allowed(steps):
    """The last route: the page's own citation_doi tag. Reading it means
    fetching the page, which is the default; with `allow_fetch=False` the
    page is not fetched and the address alone is the evidence."""
    steps.meta[OUP] = OUP_DOI
    steps.works = {OUP_DOI}

    assert B.url_to_doi(OUP) == (OUP_DOI, FROM_META)
    assert steps.addresses(steps.page_meta) == [OUP]
    assert steps.asked_crossref() == [OUP_DOI]

    # Refusal in the same test: not allowed to fetch, there is no route left.
    assert B.url_to_doi(OUP, allow_fetch=False) == (None, NOTHING)
    assert steps.addresses(steps.page_meta) == [OUP]  # not fetched again
    assert steps.addresses(steps.alternative_id) == [OUP, OUP]
    assert steps.addresses(steps.ncbi_id) == [OUP, OUP]


# ----------------------------------------- routes that end without a DOI


def test_an_address_with_nothing_to_go_on_says_each_route_was_tried(steps):
    assert B.url_to_doi(OUP) == (None, NOTHING)
    assert steps.asked_crossref() == []
    for step in (steps.alternative_id, steps.ncbi_id, steps.page_meta):
        assert steps.addresses(step) == [OUP]

    # Positive control: the same address, with a tag CrossRef confirms.
    steps.meta[OUP] = OUP_DOI
    steps.works = {OUP_DOI}
    assert B.url_to_doi(OUP) == (OUP_DOI, FROM_META)


def test_every_candidate_crossref_rejected_is_listed_in_the_order_tried(steps):
    """Each route found a DOI and CrossRef had none of them. The evidence
    lists every candidate and where it came from, so whoever reads it can
    see the address was not empty-handed. CrossRef refusing to confirm a
    DOI from the address or the page is the same as not having it."""
    url = "https://doi.org/10.5555/in.the.url"
    steps.pii[url] = "10.5555/from.pii"
    steps.ncbi[url] = "10.5555/from.pubmed"
    steps.meta[url] = "10.5555/from.meta"

    assert B.url_to_doi(url) == (
        None,
        UNRESOLVED + "10.5555/in.the.url from the URL itself; "
        "10.5555/from.pii from a publisher article ID (PII); "
        "10.5555/from.pubmed from a PubMed/PMC identifier; "
        "10.5555/from.meta from citation_doi",
    )
    assert steps.asked_crossref() == [
        "10.5555/in.the.url",
        "10.5555/from.pii",
        "10.5555/from.pubmed",
        "10.5555/from.meta",
    ]

    # The publisher pattern's candidate is listed under its own name.
    steps.meta[NATURE] = "10.5555/from.meta"
    assert B.url_to_doi(NATURE) == (
        None,
        UNRESOLVED + f"{NATURE_DOI} from a known publisher URL pattern; "
        "10.5555/from.meta from citation_doi",
    )

    # Positive control: once CrossRef has the last of them, it is the answer.
    steps.works = {"10.5555/from.meta"}
    assert B.url_to_doi(url) == ("10.5555/from.meta", FROM_META)


def test_a_lookup_that_failed_is_reported_as_failed_not_as_no_doi(steps):
    """Both identifier lookups failed, and CrossRef failed to verify a third
    candidate: the evidence is a failure to retry, naming each in order,
    and not "no DOI". Each message is kept as the step gave it."""
    url = ELSEVIER
    steps.pii[url] = LookupUnavailable("CrossRef alternative-id lookup failed for S1: 503")
    steps.ncbi[url] = LookupUnavailable("NCBI esummary failed for PMID 1: 429")
    steps.meta[url] = OUP_DOI
    steps.crossref_fails = {OUP_DOI: RuntimeError("CrossRef request failed for x: reset")}

    assert B.url_to_doi(url) == (
        None,
        FAILED + "CrossRef alternative-id lookup failed for S1: 503; "
        "NCBI esummary failed for PMID 1: 429; "
        "CrossRef verification failed for 10.1093/plphys/kiad510: "
        "CrossRef request failed for x: reset",
    )
    # A verification that failed on an identifier route is a failure too.
    steps.pii[url] = PUBMED_DOI
    steps.crossref_fails = {PUBMED_DOI: RuntimeError("CrossRef request failed for y: reset")}
    assert B.url_to_doi(url) == (
        None,
        FAILED + "CrossRef verification failed for 10.1242/dev.01955: "
        "CrossRef request failed for y: reset; NCBI esummary failed for PMID 1: 429",
    )

    # Positive control: with CrossRef answering, the PII route resolves.
    steps.crossref_fails = {}
    steps.works = {PUBMED_DOI}
    assert B.url_to_doi(url) == (PUBMED_DOI, FROM_PII)


def test_a_failed_pii_lookup_does_not_stop_the_pubmed_route(steps):
    """One identifier lookup failing is no reason to skip the next: the
    PubMed/PMC route still runs and its verified DOI is the answer."""
    steps.pii[PUBMED] = LookupUnavailable("CrossRef alternative-id lookup failed for S1: 503")
    steps.ncbi[PUBMED] = PUBMED_DOI
    steps.works = {PUBMED_DOI}

    assert B.url_to_doi(PUBMED) == (PUBMED_DOI, FROM_NCBI)
    assert steps.addresses(steps.ncbi_id) == [PUBMED]

    # Refusal: with that DOI unknown to CrossRef, the failed lookup is what
    # the evidence reports, not the rejected candidate.
    steps.works = set()
    assert B.url_to_doi(PUBMED, allow_fetch=False) == (
        None,
        FAILED + "CrossRef alternative-id lookup failed for S1: 503",
    )


# ------------------------------------------------------- the real stack


class Wire:
    """The network at `requests`' transport adapter: each request's URL is
    recorded and answered by `routes`, keyed by that URL."""

    def __init__(self, routes: dict[str, tuple[int, Any]]) -> None:
        self.routes = routes
        self.sent: list[tuple[str, str | None]] = []

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        url = request.url or ""
        self.sent.append((url, request.headers.get("User-Agent")))
        if url not in self.routes:
            raise ConnectionRefusedError(f"nothing answers {url}")
        status, body = self.routes[url]
        response = requests.Response()
        response.status_code = status
        response.reason = http.HTTPStatus(status).phrase
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(body).encode()
        response.encoding = "utf-8"
        response.url = url
        response.request = request
        return response


def test_through_the_real_stack_a_pii_is_resolved_and_verified_in_crossref(monkeypatch, tmp_path):
    """No stand-ins above `requests`: the PII lookup, CrossRef's
    verification and its cache run as they do on a user's machine. The
    address carries a PII and no DOI; the alternative-id lookup maps it to
    a DOI, and CrossRef confirms the work."""
    lookup = (
        "https://api.crossref.org/works?filter=alternative-id%3AS0092867425003460"
        "&rows=3&select=DOI%2Calternative-id"
    )
    work = f"https://api.crossref.org/works/{ELSEVIER_DOI}"
    wire = Wire(
        {
            lookup: (200, {"message": {"items": [{"DOI": ELSEVIER_DOI}]}}),
            work: (200, {"message": {"DOI": ELSEVIER_DOI, "title": ["A cell paper"]}}),
        }
    )
    monkeypatch.setattr(HTTPAdapter, "send", lambda adapter, request, **kw: wire.send(request))
    monkeypatch.setattr(C, "_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(C, "CACHE", tmp_path / "crossref")

    assert B.url_to_doi(ELSEVIER, allow_fetch=False) == (ELSEVIER_DOI, FROM_PII)
    assert wire.sent == [(lookup, B.UA), (work, C.UA)]
    cached = json.loads((tmp_path / "crossref" / "10.1016_j.cell.2025.03.028.json").read_text())
    assert cached == {"DOI": ELSEVIER_DOI, "title": ["A cell paper"]}

    # Refusal through the same stack: a DOI in an address that CrossRef
    # does not have (404) is not returned, and nothing else is asked.
    missing = "https://api.crossref.org/works/10.1111/nph.00000"
    wire.routes[missing] = (404, {"status": "error"})
    wire.sent.clear()
    assert B.url_to_doi(
        "https://nph.onlinelibrary.wiley.com/doi/10.1111/nph.00000", allow_fetch=False
    ) == (None, UNRESOLVED + "10.1111/nph.00000 from the URL itself")
    assert wire.sent == [(missing, C.UA)]
