"""`browser.doi_from_ncbi_id`, compared whole: what it asks NCBI, what it answers.

The network is replaced at the transport adapter, one layer below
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
