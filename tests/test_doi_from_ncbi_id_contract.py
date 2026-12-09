"""`browser.doi_from_ncbi_id`, compared whole: what it asks NCBI, what it answers.

Issue #19: the nightly mutation run left 69 of this function's 125 mutants
alive. Its tests replaced `requests.get` with a stand-in and checked one thing
about each request: that its URL contained "idconv" or "esummary". A dropped
`ids`, a renamed `retmode`, a blank contact address, a lost timeout or
User-Agent, and an error that read "None" all passed.

So the network is replaced at the transport adapter, one layer below
`requests.get`. The real `requests` stack builds each request (query string,
headers, timeout) and reads each answer (`raise_for_status`, `json`), and the
tests compare the request as it would leave this machine, and the function's
answer, each whole. Nothing leaves: the adapter answers from a queue, and
conftest blocks sockets besides.

What NCBI itself returns is checked by the live test in `test_browser.py`
(`test_real_identifier_paths_resolve_and_discriminate`). The answers queued
here carry only the fields this function reads.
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
from figcite.crossref import LookupUnavailable

PMC_URL = "https://pmc.ncbi.nlm.nih.gov/articles/PMC7140940/"
PMID_URL = "https://pubmed.ncbi.nlm.nih.gov/16107481/"

IDCONV = "https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/"
ESUMMARY = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"

# The two answers that carry a DOI. esummary lists every identifier a record
# has, so the DOI need not come first: here the PubMed id does.
IDCONV_DOI = {"records": [{"pmcid": "PMC7140940", "doi": "10.1104/pp.19.01474"}]}
ESUMMARY_DOI = {
    "result": {
        "uids": ["16107481"],
        "16107481": {
            "uid": "16107481",
            "articleids": [
                {"idtype": "pubmed", "value": "16107481"},
                {"idtype": "doi", "value": "10.1242/dev.01955"},
            ],
        },
    }
}

# Stands in for whatever FIGCITE_MAILTO holds; example.org is reserved.
CONTACT = "curator@example.org"


class Sent(NamedTuple):
    """One request, as it would go out."""

    method: str
    endpoint: str  # scheme, host and path: everything before the query
    query: dict[str, str]
    user_agent: str | None
    timeout: Any


def to_idconv(*, email: str = "", timeout: Any = B.FETCH_TIMEOUT) -> Sent:
    """The id converter request for PMC7140940."""
    return Sent(
        "GET",
        IDCONV,
        {"ids": "PMC7140940", "format": "json", "tool": "figcite", "email": email},
        B.UA,
        timeout,
    )


def to_esummary(*, pmid: str = "16107481", email: str = "", timeout: Any = B.FETCH_TIMEOUT) -> Sent:
    """The esummary request for one PMID."""
    return Sent(
        "GET",
        ESUMMARY,
        {"db": "pubmed", "id": pmid, "retmode": "json", "tool": "figcite", "email": email},
        B.UA,
        timeout,
    )


# Each identifier, the request it must produce, the answer that carries its
# DOI, and that DOI.
ROUTES = [
    pytest.param(PMC_URL, to_idconv, IDCONV_DOI, "10.1104/pp.19.01474", id="pmcid"),
    pytest.param(PMID_URL, to_esummary, ESUMMARY_DOI, "10.1242/dev.01955", id="pmid"),
]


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
    """A network that answers only what the test queued, and no
    FIGCITE_MAILTO unless the test sets one."""
    monkeypatch.delenv("FIGCITE_MAILTO", raising=False)
    w = Wire()

    def send(adapter, request, **kwargs):
        return w.send(request, **kwargs)

    monkeypatch.setattr(HTTPAdapter, "send", send)
    return w


# ------------------------------------------------------- both identifiers


@pytest.mark.parametrize(("url", "request_for", "answer", "doi"), ROUTES)
def test_each_identifier_is_asked_of_its_own_service_and_its_doi_returned(
    wire, url, request_for, answer, doi
):
    """The whole request: endpoint, every query parameter, the User-Agent
    and the timeout. A PMCID goes to the id converter and a PMID to
    esummary, because a PMID need not be in PMC at all.

    With FIGCITE_MAILTO unset the request still names its contact field,
    empty, rather than leaving it out.
    """
    wire.replies = [(200, answer)]

    assert B.doi_from_ncbi_id(url) == doi
    assert wire.sent == [request_for()]


@pytest.mark.parametrize(("url", "request_for", "answer", "doi"), ROUTES)
def test_the_contact_address_in_figcite_mailto_goes_with_each_request(
    wire, monkeypatch, url, request_for, answer, doi
):
    """NCBI asks E-utility callers to say who they are: `tool` and `email`.
    The address comes from FIGCITE_MAILTO, by that exact name."""
    monkeypatch.setenv("FIGCITE_MAILTO", CONTACT)
    wire.replies = [(200, answer)]

    assert B.doi_from_ncbi_id(url) == doi
    assert wire.sent == [request_for(email=CONTACT)]


@pytest.mark.parametrize(("url", "request_for", "answer", "doi"), ROUTES)
def test_a_timeout_passed_in_is_the_timeout_each_request_carries(
    wire, url, request_for, answer, doi
):
    """The caller's timeout reaches the request, not just the default one."""
    wire.replies = [(200, answer)]

    assert B.doi_from_ncbi_id(url, timeout=7) == doi
    assert wire.sent == [request_for(timeout=7)]


@pytest.mark.parametrize(
    ("url", "request_for", "answer", "doi", "status", "names"),
    [
        pytest.param(
            PMC_URL,
            to_idconv,
            IDCONV_DOI,
            "10.1104/pp.19.01474",
            503,
            "NCBI id converter failed for PMC7140940",
            id="pmcid",
        ),
        pytest.param(
            PMID_URL,
            to_esummary,
            ESUMMARY_DOI,
            "10.1242/dev.01955",
            429,
            "NCBI esummary failed for PMID 16107481",
            id="pmid",
        ),
    ],
)
def test_an_ncbi_outage_is_a_failed_lookup_naming_the_identifier_and_the_cause(
    wire, url, request_for, answer, doi, status, names
):
    """A refused or failed request is LookupUnavailable, never None.
    `url_to_doi` reports the one as "LOOKUP FAILED ... retry" and the other
    as "no DOI", and after an outage only the first is true. The message
    names the identifier and carries the HTTP error, and the error stays
    attached as the cause."""
    wire.replies = [(status, {"error": http.HTTPStatus(status).phrase}), (200, answer)]

    with pytest.raises(LookupUnavailable) as failed:
        B.doi_from_ncbi_id(url)
    cause = failed.value.__cause__
    assert type(cause) is requests.HTTPError
    assert cause.response.status_code == status
    assert str(failed.value) == f"{names}: {cause}"

    # Positive control: once NCBI answers, the same URL resolves.
    assert B.doi_from_ncbi_id(url) == doi
    assert wire.sent == [request_for(), request_for()]


def test_a_url_without_an_ncbi_identifier_asks_nothing(wire):
    """No PMCID and no PMID: no request and no DOI. That covers a PubMed
    search page, an address with no identifier, and no address at all."""
    for url in (
        "https://pubmed.ncbi.nlm.nih.gov/?term=auxin+response+factor",
        "https://example.org/no/identifier/here",
        "",
        None,
    ):
        assert B.doi_from_ncbi_id(url) is None, url  # type: ignore[arg-type]
    assert wire.sent == []

    # Positive control: an address that carries a PMCID is looked up.
    wire.replies = [(200, IDCONV_DOI)]
    assert B.doi_from_ncbi_id(PMC_URL) == "10.1104/pp.19.01474"
    assert wire.sent == [to_idconv()]


# ------------------------------------------------------- the id converter


def test_an_id_converter_answer_without_records_is_a_failed_lookup(wire):
    """The id converter puts its answer in `records`; a reply without that
    list did not answer the question.

    The code read it with `.get("records", [])`, so such a reply (an error
    object, a changed format) came back as "no DOI", and `url_to_doi` then
    reported "no PubMed/PMC id" for a URL that has one. The PMID branch
    already reads its container strictly (`["result"][pmid]`) and reports the
    lookup as failed; this applies the same rule to the PMC branch. Found
    through the two surviving mutants of that `.get`'s default (issue #19).
    """
    wire.replies = [
        (200, {"status": "error"}),
        (200, {"records": [{"pmcid": "PMC7140940"}]}),
        (200, {"records": [{"pmcid": "PMC7140940", "doi": "10.1104/pp.19.01474"}]}),
    ]

    with pytest.raises(LookupUnavailable) as failed:
        B.doi_from_ncbi_id(PMC_URL)
    assert str(failed.value) == "NCBI id converter failed for PMC7140940: 'records'"
    assert type(failed.value.__cause__) is KeyError

    # Positive controls: a record without a DOI is still an absence, and a
    # record with one still resolves.
    assert B.doi_from_ncbi_id(PMC_URL) is None
    assert B.doi_from_ncbi_id(PMC_URL) == "10.1104/pp.19.01474"
    assert wire.sent == [to_idconv()] * 3


# --------------------------------------------------------------- esummary


def test_a_summary_record_that_lists_no_identifiers_has_no_doi(wire):
    """esummary answered, and its record for the PMID carries no
    `articleids` (here, a record that is only an error): the PMID has no DOI
    to give. That is an absence and reads as None, where a reply with no
    record for the PMID at all is a failed lookup.
    """
    wire.replies = [
        (
            200,
            {
                "result": {
                    "uids": ["99999999"],
                    "99999999": {"uid": "99999999", "error": "cannot get document summary"},
                }
            },
        ),
        (200, ESUMMARY_DOI),
    ]

    assert B.doi_from_ncbi_id("https://pubmed.ncbi.nlm.nih.gov/99999999/") is None

    # Positive control: a record that lists a DOI resolves.
    assert B.doi_from_ncbi_id(PMID_URL) == "10.1242/dev.01955"
    assert wire.sent == [to_esummary(pmid="99999999"), to_esummary()]


def test_an_esummary_answer_without_the_pmids_record_is_a_failed_lookup(wire):
    """The rule the id converter now follows, on the PMID side, where it
    already held: an answer with no `result`, or a `result` with no record
    for the PMID asked about, did not answer the question. That is a failed
    lookup, not "no DOI". (The error record in the test above IS a record
    for the PMID, and reads as an absence.)
    """
    wire.replies = [
        (200, {}),
        (200, {"result": {"uids": []}}),
        (200, ESUMMARY_DOI),
    ]

    for missing in ("result", "16107481"):
        with pytest.raises(LookupUnavailable) as failed:
            B.doi_from_ncbi_id(PMID_URL)
        assert str(failed.value) == f"NCBI esummary failed for PMID 16107481: '{missing}'"
        assert type(failed.value.__cause__) is KeyError

    # Positive control: an answer that carries the PMID's record resolves.
    assert B.doi_from_ncbi_id(PMID_URL) == "10.1242/dev.01955"
    assert wire.sent == [to_esummary()] * 3
