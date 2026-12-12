"""`browser.doi_from_alternative_id`, compared whole: what it asks CrossRef,
and what it answers.

Issue #19: the nightly mutation run left 23 of this function's 51 mutants
alive. Its tests replaced `throttled_get` with a stand-in that took any
arguments and read only the filter, so the endpoint, `rows`, `select`, the
User-Agent, the timeout, and the message of a failed lookup could all be
anything, and a single hit with no DOI was never offered.

So the network is replaced at `requests`' transport adapter, one layer
below `throttled_get`. The real `throttled_get` and the real `requests`
stack build each request and read each answer, and the tests compare the
request as it would leave this machine, and the function's answer, each
whole. Nothing leaves: the adapter answers from a queue, and conftest blocks
sockets besides.

What CrossRef itself returns is checked by the live test in
`test_browser.py` (`test_real_identifier_paths_resolve_and_discriminate`).
The answers queued here carry only the fields this function reads.
"""

from __future__ import annotations

import http
import json
from typing import Any, NamedTuple
from urllib.parse import parse_qsl, urlsplit

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import browser as B
from figcite import crossref as C
from figcite.crossref import LookupUnavailable

WORKS = "https://api.crossref.org/works"

ARTICLE_URL = "https://www.sciencedirect.com/science/article/abs/pii/S0092867425003460"
ARTICLE_PII = "S0092867425003460"
ARTICLE_DOI = "10.1016/j.cell.2025.03.028"

# An asset path naming the issue first and the article second.
ASSET_URL = (
    "https://pdf.sciencedirectassets.com/272284/1-s2.0-S2211124726X00059/"
    "1-s2.0-S2211124726006339/main.pdf"
)
ISSUE_PII = "S2211124726X00059"
CELL_REPORTS_PII = "S2211124726006339"
CELL_REPORTS_DOI = "10.1016/j.celrep.2026.117555"


class Sent(NamedTuple):
    """One request, as it would go out."""

    method: str
    endpoint: str  # scheme, host and path: everything before the query
    query: dict[str, str]
    user_agent: str | None
    timeout: Any


def asked(pii: str, *, timeout: Any = B.FETCH_TIMEOUT) -> Sent:
    """The request that looks `pii` up among CrossRef's alternative ids."""
    return Sent(
        "GET",
        WORKS,
        {"filter": f"alternative-id:{pii}", "rows": "3", "select": "DOI,alternative-id"},
        B.UA,
        timeout,
    )


def hits(*dois: str) -> tuple[int, dict]:
    """CrossRef's answer listing one work per DOI."""
    return 200, {"message": {"items": [{"DOI": d, "alternative-id": ["x"]} for d in dois]}}


class Unexpected(BaseException):
    """A request no test queued an answer for.

    A BaseException, so the function's `except Exception` cannot turn a
    request the test did not expect into a LookupUnavailable that passes.
    """


class Wire:
    """The network, as `requests`' transport adapter meets it.

    Each request is recorded as it would go out, then answered with the next
    queued reply: `(status, JSON body)`, or an exception to raise.
    """

    def __init__(self) -> None:
        self.sent: list[Sent] = []
        self.replies: list[Any] = []

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        parts = urlsplit(request.url or "")
        self.sent.append(
            Sent(
                request.method or "",
                f"{parts.scheme}://{parts.netloc}{parts.path}",
                dict(parse_qsl(parts.query, keep_blank_values=True)),
                request.headers.get("User-Agent"),
                kwargs.get("timeout"),
            )
        )
        if not self.replies:
            raise Unexpected(f"no reply queued for {request.method} {request.url}")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        status, body = reply
        response = requests.Response()
        response.status_code = status
        response.reason = http.HTTPStatus(status).phrase
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(body).encode()
        response.encoding = "utf-8"
        response.url = request.url or ""
        response.request = request
        return response


@pytest.fixture
def wire(monkeypatch):
    """A network that answers only what the test queued.

    `throttled_get` keeps CrossRef calls 1.05 s apart; that spacing has
    tests of its own, and here the interval is zero, so a test's second
    lookup does not wait.
    """
    w = Wire()

    def send(adapter, request, **kwargs):
        return w.send(request, **kwargs)

    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setattr(C, "_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(C, "_last_call", 0.0)
    return w


# ----------------------------------------------------------------- requests


def test_the_pii_in_the_address_is_asked_of_crossref_and_its_one_work_returned(wire):
    """The whole request: CrossRef's works endpoint, an alternative-id
    filter on the PII, at most three rows (one is an answer, more say the
    identifier is ambiguous), only the two fields read, figcite's
    User-Agent, and this function's own 20 s timeout, not CrossRef's
    module default of 25."""
    wire.replies = [hits(ARTICLE_DOI)]

    assert B.doi_from_alternative_id(ARTICLE_URL) == ARTICLE_DOI
    assert wire.sent == [asked(ARTICLE_PII)]
    assert B.FETCH_TIMEOUT == 20 and C.TIMEOUT == 25  # the two defaults differ


def test_a_timeout_passed_in_is_the_timeout_the_request_carries(wire):
    wire.replies = [hits(ARTICLE_DOI)]

    assert B.doi_from_alternative_id(ARTICLE_URL, timeout=7) == ARTICLE_DOI
    assert wire.sent == [asked(ARTICLE_PII, timeout=7)]


def test_a_punctuated_lower_case_pii_is_asked_about_in_crossrefs_form(wire):
    """Cell Press punctuates the PII, and the address may carry it in lower
    case; CrossRef indexes it in capitals with no punctuation."""
    wire.replies = [hits("10.1016/j.molp.2018.04.006")]

    url = "https://www.cell.com/molecular-plant/fulltext/s1674-2052(18)30156-4"
    assert B.doi_from_alternative_id(url) == "10.1016/j.molp.2018.04.006"
    assert wire.sent == [asked("S1674205218301564")]


def test_every_pii_in_the_address_is_asked_about_in_order_until_one_has_a_work(wire):
    """The issue's PII comes first in an asset path and has no work of its
    own; the article's is asked about next. A PII named twice is asked
    about once."""
    wire.replies = [hits(), hits(CELL_REPORTS_DOI)]

    assert B.doi_from_alternative_id(ASSET_URL) == CELL_REPORTS_DOI
    assert wire.sent == [asked(ISSUE_PII), asked(CELL_REPORTS_PII)]

    wire.sent.clear()
    wire.replies = [hits(CELL_REPORTS_DOI)]
    twice = (
        f"https://ars.els-cdn.com/content/image/1-s2.0-{CELL_REPORTS_PII}-gr1_lrg.jpg"
        f"?from=/pii/{CELL_REPORTS_PII}"
    )
    assert [m.group(1) for p in (B.PII_IN_URL, B.PII_IN_ASSET) for m in p.finditer(twice)] == [
        CELL_REPORTS_PII,
        CELL_REPORTS_PII,
    ]
    assert B.doi_from_alternative_id(twice) == CELL_REPORTS_DOI
    assert wire.sent == [asked(CELL_REPORTS_PII)]


# ------------------------------------------------------------------ answers


def test_an_identifier_with_more_than_one_work_is_not_evidence(wire):
    """Two or three works under one PII: none of them is THE work in the
    address, so the answer is no DOI, after asking about every PII."""
    for many in (hits(ARTICLE_DOI, CELL_REPORTS_DOI), hits("10.1/a", "10.1/b", "10.1/c")):
        wire.sent.clear()
        wire.replies = [many]
        assert B.doi_from_alternative_id(ARTICLE_URL) is None
        assert wire.sent == [asked(ARTICLE_PII)]

    # Positive control: the same PII with one work resolves.
    wire.replies = [hits(ARTICLE_DOI)]
    assert B.doi_from_alternative_id(ARTICLE_URL) == ARTICLE_DOI


def test_the_doi_of_the_one_work_is_returned_in_its_plain_form(wire):
    """CrossRef's DOI is normalised as every other DOI figcite reads is."""
    wire.replies = [hits(f"https://doi.org/{ARTICLE_DOI} ")]

    assert B.doi_from_alternative_id(ARTICLE_URL) == ARTICLE_DOI


def test_a_single_work_without_a_doi_gives_an_empty_doi(wire):
    """A work listed without a DOI is answered with the empty string, which
    `url_to_doi` reads as no candidate at all; it is not made up. (CrossRef
    always lists a work's DOI, so this is a malformed answer, and it ends
    the search there.)"""
    wire.replies = [(200, {"message": {"items": [{"alternative-id": [ARTICLE_PII]}]}})]

    assert B.doi_from_alternative_id(ARTICLE_URL) == ""
    assert wire.sent == [asked(ARTICLE_PII)]

    # Positive control: with its DOI, the same work resolves.
    wire.replies = [hits(ARTICLE_DOI)]
    assert B.doi_from_alternative_id(ARTICLE_URL) == ARTICLE_DOI


@pytest.mark.parametrize(
    ("reply", "cause_type", "cause_text"),
    [
        pytest.param(
            (503, {"status": "error"}), requests.HTTPError, None, id="crossref-unavailable"
        ),
        pytest.param((200, {"status": "ok"}), KeyError, "'message'", id="no-message"),
        pytest.param((200, {"message": {}}), KeyError, "'items'", id="no-items"),
        pytest.param(
            requests.ConnectionError("connection reset"),
            requests.ConnectionError,
            "connection reset",
            id="connection-lost",
        ),
    ],
)
def test_a_failed_lookup_is_lookup_unavailable_naming_the_pii_and_the_cause(
    wire, reply, cause_type, cause_text
):
    """A refused or unreadable answer is not "this address has no DOI":
    `url_to_doi` reports it as a lookup to retry. The message names the PII
    and the cause, and the cause stays attached."""
    wire.replies = [reply, hits(ARTICLE_DOI)]

    with pytest.raises(LookupUnavailable) as failed:
        B.doi_from_alternative_id(ARTICLE_URL)
    cause = failed.value.__cause__
    assert type(cause) is cause_type
    if cause_text is not None:
        assert str(cause) == cause_text
    assert str(failed.value) == f"CrossRef alternative-id lookup failed for {ARTICLE_PII}: {cause}"

    # Positive control: once CrossRef answers, the same address resolves.
    assert B.doi_from_alternative_id(ARTICLE_URL) == ARTICLE_DOI
    assert wire.sent == [asked(ARTICLE_PII), asked(ARTICLE_PII)]


def test_an_address_with_no_pii_asks_nothing(wire):
    """No PII: no request and no DOI. That covers an address with none, an
    Elsevier asset that is not named after one, and no address at all."""
    for url in (
        "https://example.org/no/identifier/here",
        "https://ars.els-cdn.com/content/image/logo-gr1.jpg",
        "",
        None,
    ):
        assert B.doi_from_alternative_id(url) is None, url  # type: ignore[arg-type]
    assert wire.sent == []

    # Positive control: an address with a PII is looked up.
    wire.replies = [hits(ARTICLE_DOI)]
    assert B.doi_from_alternative_id(ARTICLE_URL) == ARTICLE_DOI
    assert wire.sent == [asked(ARTICLE_PII)]
