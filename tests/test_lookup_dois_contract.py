"""`pmc.lookup_dois`, compared whole: what it asks Europe PMC, what it returns.

Issue #19: the nightly mutation run left 45 of this function's 105 mutants
alive. Its tests replaced `pmc._get` with stand-ins that ignored the URL they
were handed, and read one or two fields of each record that came back. A
query of `None`, a lower-case ` or ` between the DOIs, a renamed or misspelt
request parameter, a default batch of 9, and a title or year read from the
wrong key all passed.

So the network is replaced at requests' transport adapter, one layer below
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


# The records Europe PMC answers with, and what each must become. Europe PMC
# may spell a DOI in capitals; the record carries it lower-cased.
ALPHA = {"doi": "10.1/A", "pmcid": "PMC1", "title": "Alpha", "pubYear": "2019", "isOpenAccess": "Y"}
ALPHA_RECORD = pmc.PmcRecord("10.1/a", "PMC1", "Alpha", "2019", True)
BETA = {"doi": "10.1/b", "pmcid": "PMC2", "title": "Beta", "pubYear": "2020", "isOpenAccess": "N"}
BETA_RECORD = pmc.PmcRecord("10.1/b", "PMC2", "Beta", "2020", False)
GAMMA = {"doi": "10.1/c", "pmcid": "PMC3", "title": "Gamma", "pubYear": "2021", "isOpenAccess": "N"}
GAMMA_RECORD = pmc.PmcRecord("10.1/c", "PMC3", "Gamma", "2021", False)
DELTA = {"doi": "10.1/d", "pmcid": "PMC4", "title": "Delta", "pubYear": "2022", "isOpenAccess": "Y"}
DELTA_RECORD = pmc.PmcRecord("10.1/d", "PMC4", "Delta", "2022", True)

# The first batch of the three-DOI sweeps below, exactly as it goes on the wire.
FIRST_BATCH_URL = (
    "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
    "?query=DOI%3A%2210.1%2FA%22+OR+DOI%3A%2210.1%2Fb%22"
    "&format=json&pageSize=25&resultType=core"
)


# ------------------------------------------------- what it asks, what it returns


def test_each_batch_is_one_search_and_every_record_comes_back_whole(wire):
    """One request per batch: its DOIs, each quoted and joined with an
    upper-case OR, and the four parameters, each by its exact name. Every
    field of every record."""
    wire.replies = [answer(ALPHA, BETA), answer(GAMMA)]

    assert pmc.lookup_dois(["10.1/A", "10.1/b", "10.1/c"], batch=2) == pmc.Lookup(
        records=[ALPHA_RECORD, BETA_RECORD, GAMMA_RECORD], unreachable={}
    )
    assert wire.sent == [search('DOI:"10.1/A" OR DOI:"10.1/b"'), search('DOI:"10.1/c"')]


def test_the_default_batch_is_eight_dois(wire):
    """`corpus.build` passes no batch, so the default is the one in use."""
    dois = [f"10.1/{n}" for n in range(9)]
    wire.replies = [answer(), answer()]

    assert pmc.lookup_dois(dois) == pmc.Lookup(records=[], unreachable={})
    assert wire.sent == [
        search(" OR ".join(f'DOI:"10.1/{n}"' for n in range(8))),
        search('DOI:"10.1/8"'),
    ]


def test_a_field_a_record_does_not_carry_reads_as_empty(wire):
    """Europe PMC does not promise every field on every record. A missing
    pmcid, title, year or DOI is "", never None or "None", and a missing
    open-access flag is not a grant."""
    wire.replies = [
        answer(
            {"pmcid": "PMC5", "title": "No DOI", "pubYear": "2018", "isOpenAccess": "Y"},
            {"doi": "10.1/bare"},
        )
    ]

    assert pmc.lookup_dois(["10.1/bare"]) == pmc.Lookup(
        records=[
            pmc.PmcRecord("", "PMC5", "No DOI", "2018", True),
            pmc.PmcRecord("10.1/bare", "", "", "", False),
        ],
        unreachable={},
    )
    assert wire.sent == [search('DOI:"10.1/bare"')]


# ------------------------------------------------- a batch that fails


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        pytest.param(
            (404, b'{"errMsg": "not found"}'),
            f"404 Client Error: Not Found for url: {FIRST_BATCH_URL}",
            id="http-404",
        ),
        pytest.param(
            (200, b"<html>Service unavailable</html>"),
            "Expecting value: line 1 column 1 (char 0)",
            id="not-json",
        ),
        pytest.param(
            requests.exceptions.ConnectionError("Connection aborted."),
            "Connection aborted.",
            id="connection-aborted",
        ),
    ],
)
def test_a_batch_that_fails_is_unreachable_with_its_reason_and_the_sweep_goes_on(
    wire, reply, error
):
    """Each DOI of the failed batch is named, lower-cased as `corpus.build`
    looks it up, with the reason the lookup did not complete.

    Positive control in the same sweep: the next batch is still asked, and
    its record comes back."""
    wire.replies = [reply, answer(GAMMA)]

    assert pmc.lookup_dois(["10.1/A", "10.1/b", "10.1/c"], batch=2) == pmc.Lookup(
        records=[GAMMA_RECORD],
        unreachable={
            "10.1/a": f"lookup did not complete: {error}",
            "10.1/b": f"lookup did not complete: {error}",
        },
    )
    assert wire.sent == [search('DOI:"10.1/A" OR DOI:"10.1/b"'), search('DOI:"10.1/c"')]


def test_a_name_that_does_not_resolve_ends_the_sweep_at_the_first_batch(wire):
    """DNS is total, not per batch: the error escapes, and no later batch is
    asked. Positive control in the same test: once the name resolves, the
    same DOIs are looked up and answered."""
    dois = [f"10.1/{n}" for n in range(9)]
    first_batch = search(" OR ".join(f'DOI:"10.1/{n}"' for n in range(8)))
    wire.replies = [
        requests.exceptions.ConnectionError(
            "HTTPSConnectionPool(host='www.ebi.ac.uk', port=443): Max retries exceeded "
            "(Caused by NameResolutionError(\"Failed to resolve 'www.ebi.ac.uk'\"))"
        )
    ]

    with pytest.raises(pmc.DnsUnreachable) as failed:
        pmc.lookup_dois(dois)
    assert str(failed.value) == (
        "www.ebi.ac.uk did not resolve; the corpus will be incomplete. "
        "This is a DNS failure, not an absence of figures."
    )
    assert wire.sent == [first_batch]

    zero = {"doi": "10.1/0", "pmcid": "PMC10", "title": "Zero", "pubYear": "2017"}
    wire.replies = [answer(zero), answer()]
    assert pmc.lookup_dois(dois) == pmc.Lookup(
        records=[pmc.PmcRecord("10.1/0", "PMC10", "Zero", "2017", False)], unreachable={}
    )
    assert wire.sent == [first_batch, first_batch, search('DOI:"10.1/8"')]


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
