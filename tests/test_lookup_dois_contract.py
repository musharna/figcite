"""`pmc.lookup_dois`, compared whole: what it asks Europe PMC, what it returns.

The network is replaced at requests' transport adapter, one layer below
`requests.get`. The real `_get_with_retry`, `_get` and `requests` stack build
each request and read each answer, and the tests compare the request as it
would leave this machine, and the `Lookup` that comes back, each whole.
Nothing leaves: the adapter answers from a queue, and conftest blocks sockets
besides.

What Europe PMC itself returns is checked by the live tests in
`test_pmc_live.py`. The answers queued here carry only the fields this
function reads.
"""

from __future__ import annotations

import http
import json
from typing import Any, NamedTuple
from urllib.parse import parse_qsl, urlsplit

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import pmc

SEARCH = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"


class Sent(NamedTuple):
    """One request, as it would go out."""

    method: str
    endpoint: str  # scheme, host and path: everything before the query
    query: dict[str, str]


def search(query: str) -> Sent:
    """The Europe PMC search for one batch, whose query is `query`."""
    return Sent(
        "GET",
        SEARCH,
        {"query": query, "format": "json", "pageSize": "25", "resultType": "core"},
    )


def answer(*records: dict[str, Any]) -> tuple[int, bytes]:
    """A 200 from Europe PMC holding `records`."""
    return 200, json.dumps({"resultList": {"result": list(records)}}).encode()


class Unexpected(BaseException):
    """A request no test queued an answer for.

    A BaseException, so the function's `except Exception` cannot turn a
    request the test did not expect into an unreachable batch that passes.
    """


class Wire:
    """The network, as `requests`' transport adapter meets it.

    Each request is recorded as it would go out, then answered with the next
    queued reply: `(status, body bytes)`, or an exception to raise.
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
        response._content = body
        response.encoding = "utf-8"
        response.url = request.url or ""
        response.request = request
        return response


@pytest.fixture
def wire(monkeypatch):
    """A network that answers only what the test queued.

    The throttle and the retry back-off belong to `_get` and
    `_get_with_retry`; here they would only make the tests sleep.
    """
    w = Wire()

    def send(adapter, request, **kwargs):
        return w.send(request, **kwargs)

    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setattr(pmc, "MIN_INTERVAL", 0.0)
    monkeypatch.setattr(pmc, "_RETRY_WAIT", 0.0)
    return w


# The records Europe PMC answers with, and what each must become.
GAMMA = {"doi": "10.1/c", "pmcid": "PMC3", "title": "Gamma", "pubYear": "2021", "isOpenAccess": "N"}
GAMMA_RECORD = pmc.PmcRecord("10.1/c", "PMC3", "Gamma", "2021", False)
DELTA = {"doi": "10.1/d", "pmcid": "PMC4", "title": "Delta", "pubYear": "2022", "isOpenAccess": "Y"}
DELTA_RECORD = pmc.PmcRecord("10.1/d", "PMC4", "Delta", "2022", True)


# ------------------------------------------------- a reply with no answer


@pytest.mark.parametrize(
    ("body", "error"),
    [
        pytest.param(b'{"errMsg": "query could not be run"}', "'resultList'", id="no-resultList"),
        pytest.param(b'{"resultList": {}}', "'result'", id="no-result"),
        pytest.param(
            b'{"resultList": {"result": null}}',
            "'NoneType' object is not iterable",
            id="null-result",
        ),
        pytest.param(b"null", "'NoneType' object is not subscriptable", id="null-body"),
        pytest.param(
            b'{"resultList": {"result": [null]}}',
            "'NoneType' object has no attribute 'get'",
            id="null-record",
        ),
    ],
)
def test_a_reply_that_carries_no_answer_fails_its_batch_and_only_its_batch(wire, body, error):
    """A 200 whose body holds no `resultList.result` list has not answered.

    Its DOIs are unreachable, with the reason, never absent: `corpus.build`
    reports an absent DOI as `not-in-europe-pmc`, which says "we asked and
    it is not there" and suggests the DOI is wrong. Read with `.get`
    defaults, the first three replies said exactly that about every DOI in
    the batch. The last two raised outside the per-request boundary, which
    discarded every batch, the answered ones too.

    Positive control in the same sweep: the batches on either side of the
    bad one answer, and their records come back.
    """
    wire.replies = [answer(GAMMA), (200, body), answer(DELTA)]

    assert pmc.lookup_dois(["10.1/c", "10.1/X", "10.1/d"], batch=1) == pmc.Lookup(
        records=[GAMMA_RECORD, DELTA_RECORD],
        unreachable={"10.1/x": f"lookup did not complete: {error}"},
    )
    assert wire.sent == [search('DOI:"10.1/c"'), search('DOI:"10.1/X"'), search('DOI:"10.1/d"')]
