"""`crossref.search_bibliographic`, compared whole: what it asks CrossRef, what it answers.

Issue #19: the nightly mutation run left 60 of this function's 82 mutants
alive. One test reached it, through a `throttled_get` stand-in that accepted
any arguments and handed back one canned reply, and it checked which KEYS each
candidate carried. So the address asked, the query, the number of rows, the
User-Agent, the timeout, the wording of a failed search and every VALUE of a
candidate could change unnoticed: a search sent to no address at all passed,
and so did one that gave every candidate the DOI "".

So the network is replaced at the transport adapter, one layer below
`requests.get`. The real `requests` stack and the real `throttled_get` build
each request (query string, headers, timeout) and read each reply
(`raise_for_status`, `json`), and the tests compare the request as it would
leave this machine, and the function's answer, each whole. Nothing leaves:
the adapter answers from a queue, and conftest blocks sockets besides.

What CrossRef itself returns is checked by the live test in `test_live.py`
(`test_crossref_title_search_is_untrustworthy_by_design`). The replies queued
here are written by hand, in the shape of a CrossRef work list. They are not
recorded traffic, and the works in them do not exist (10.5555 is the DOI
prefix CrossRef keeps for examples).
"""

from __future__ import annotations

import http
import json
from typing import Any, NamedTuple
from urllib.parse import parse_qsl, urlsplit

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import crossref as C

SEARCH = "https://api.crossref.org/works"

# A title as a browser tab or a reference list hands it over. Nearly every
# character in it means something else in a URL unless it is escaped.
QUERY = 'Röntgen & co: is 50% of "β-carotene + lutein" = enough? #2'

# Three works as CrossRef lists them, trimmed. Each still carries fields a
# candidate does not use, CrossRef's own "source" among them. The article has
# its title in two languages and the chapter sits in a book inside a series:
# a candidate takes the first of each. The preprint has no container at all.
ARTICLE = {
    "DOI": "10.5555/badger.2021",
    "score": 87.5234,
    "title": ["Quantum badger husbandry", "Élevage quantique des blaireaux"],
    "container-title": ["Journal of Improbable Husbandry"],
    "type": "journal-article",
    "issued": {"date-parts": [[2021, 3, 4]]},
    "publisher": "Sett Press",
    "source": "Crossref",
    "URL": "https://doi.org/10.5555/badger.2021",
    "author": [{"given": "Meles", "family": "Brock", "sequence": "first"}],
}
PREPRINT = {
    "DOI": "10.5555/2020.12.01.555555",
    "score": 41.27,
    "title": ["Sett architecture in zero gravity"],
    "type": "posted-content",
    "issued": {"date-parts": [[2020, 12, 1]]},
    "publisher": "Sett Press",
    "source": "Crossref",
    "URL": "https://doi.org/10.5555/2020.12.01.555555",
}
CHAPTER = {
    "DOI": "10.5555/9780000000002_7",
    "score": 12.0681,
    "title": ["Feeding"],
    "container-title": ["The Badger Keeper's Handbook", "Improbable Husbandry Series"],
    "type": "book-chapter",
    "issued": {"date-parts": [[1998]]},
    "publisher": "Sett Press",
    "source": "Crossref",
    "URL": "https://doi.org/10.5555/9780000000002_7",
}

# The candidate each of them makes. The score is CrossRef's, to one decimal
# place: 87.5234 goes down, 41.27 and 12.0681 go up, and none of the three
# comes out the same rounded to no places or to two.
ARTICLE_ROW = {
    "doi": "10.5555/badger.2021",
    "score": 87.5,
    "title": "Quantum badger husbandry",
    "year": 2021,
    "container": "Journal of Improbable Husbandry",
    "type": "journal-article",
    "source": "crossref",
}
PREPRINT_ROW = {
    "doi": "10.5555/2020.12.01.555555",
    "score": 41.3,
    "title": "Sett architecture in zero gravity",
    "year": 2020,
    "container": "",
    "type": "posted-content",
    "source": "crossref",
}
CHAPTER_ROW = {
    "doi": "10.5555/9780000000002_7",
    "score": 12.1,
    "title": "Feeding",
    "year": 1998,
    "container": "The Badger Keeper's Handbook",
    "type": "book-chapter",
    "source": "crossref",
}


def work_list(*items: dict[str, Any]) -> dict[str, Any]:
    """CrossRef's reply to a search: the works it found, inside its envelope."""
    return {
        "status": "ok",
        "message-type": "work-list",
        "message-version": "1.0.0",
        "message": {
            "facets": {},
            "total-results": len(items),
            "items": list(items),
            "items-per-page": 5,
            "query": {"start-index": 0, "search-terms": None},
        },
    }


class Sent(NamedTuple):
    """One request, as it would go out."""

    method: str
    endpoint: str  # scheme, host and path: everything before the query
    query: dict[str, str]
    user_agent: str | None
    timeout: Any


def search_request(*, rows: int = 5) -> Sent:
    """The one request a search for QUERY makes."""
    return Sent(
        "GET",
        SEARCH,
        {"query.bibliographic": QUERY, "rows": str(rows)},
        C.UA,
        C.TIMEOUT,
    )


class Unexpected(BaseException):
    """A request no test queued a reply for.

    A BaseException, so the function's `except Exception` cannot turn a
    request the test did not expect into a "CrossRef search failed" that
    passes.
    """


class Wire:
    """The network, as `requests`' transport adapter meets it.

    Each request is recorded as it would go out, then answered with the next
    queued reply: `(status, body)`, or an exception to raise. A body that is
    bytes is sent as it is; anything else is sent as JSON, in UTF-8.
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
        if isinstance(body, bytes):
            response.headers["Content-Type"] = "text/html"
            response._content = body
        else:
            response.headers["Content-Type"] = "application/json"
            response._content = json.dumps(body, ensure_ascii=False).encode("utf-8")
        response.encoding = "utf-8"
        response.url = request.url or ""
        response.request = request
        return response


@pytest.fixture
def wire(monkeypatch):
    """A network that answers only what the test queued.

    `throttled_get` keeps CrossRef calls 1.05 s apart, counted from the last
    call anything in this process made. That spacing has tests of its own;
    here the interval is zero, so a test's second search does not wait, and
    the time of its last call is put back afterwards.
    """
    w = Wire()

    def send(adapter, request, **kwargs):
        return w.send(request, **kwargs)

    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setattr(C, "_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(C, "_last_call", 0.0)
    return w


# ------------------------------------------------- what it asks, what it answers


def test_a_search_is_one_request_and_its_candidates_are_crossrefs_works_in_order(wire):
    """The whole request and the whole answer.

    The request: GET to CrossRef's works endpoint, the query under
    `query.bibliographic` (it arrives as it was typed, whatever it holds),
    the number of rows asked for, figcite's User-Agent and a timeout. Each of
    these survived being dropped, blanked or misspelt; so did an upper-cased
    address, though the path of a URL is case-sensitive.

    The answer: one candidate per work, in CrossRef's order, each with exactly
    these seven keys. `service.confirm` files `candidates[pick]["doi"]`, and a
    candidate whose DOI was always "" survived, as did a title read through
    `and`, a year never looked up, a score rounded to no places or to two, and
    a `source` that was not "crossref".
    """
    wire.replies = [(200, work_list(ARTICLE, PREPRINT, CHAPTER))]

    assert C.search_bibliographic(QUERY, rows=3) == [ARTICLE_ROW, PREPRINT_ROW, CHAPTER_ROW]
    assert wire.sent == [search_request(rows=3)]


def test_a_search_asks_for_five_candidates_unless_told_how_many(wire):
    """`rows` defaults to five, and a number passed in is the number asked
    for. A default of six survived."""
    wire.replies = [(200, work_list(ARTICLE)), (200, work_list(ARTICLE, CHAPTER))]

    assert C.search_bibliographic(QUERY) == [ARTICLE_ROW]
    assert C.search_bibliographic(QUERY, 20) == [ARTICLE_ROW, CHAPTER_ROW]
    assert wire.sent == [search_request(rows=5), search_request(rows=20)]


def test_a_work_crossref_describes_only_in_part_still_makes_a_whole_candidate(wire):
    """Every key is there whatever the work lacks, and a lack is "" (or no
    year), never None. `figcite search` slices the title and prints the rest,
    and the review page reads the keys without asking.

    The first work has its title and journal as empty lists and its date as a
    null date-part. The second carries nothing at all, so every key falls
    back at once: a missing DOI or type that came back None or "XXXX", a
    missing score that counted as 1 or raised, and a missing title that read
    "XXXX" all survived.
    """
    untitled = {
        "DOI": "10.5555/issue.14.2",
        "score": 9.4444,
        "title": [],
        "container-title": [],
        "type": "journal-issue",
        "issued": {"date-parts": [[None]]},
    }
    wire.replies = [(200, work_list(untitled, {}))]

    assert C.search_bibliographic(QUERY) == [
        {
            "doi": "10.5555/issue.14.2",
            "score": 9.4,
            "title": "",
            "year": None,
            "container": "",
            "type": "journal-issue",
            "source": "crossref",
        },
        {
            "doi": "",
            "score": 0.0,
            "title": "",
            "year": None,
            "container": "",
            "type": "",
            "source": "crossref",
        },
    ]
    assert wire.sent == [search_request()]


def test_no_candidates_is_an_empty_list_and_only_when_crossref_lists_no_works(wire):
    """A search CrossRef answers with no works found nothing: `[]`, which
    `service` reads as "looked, found nothing". Not None."""
    wire.replies = [(200, work_list()), (200, work_list(PREPRINT))]

    assert C.search_bibliographic(QUERY) == []

    # Positive control: the same search, once CrossRef lists a work.
    assert C.search_bibliographic(QUERY) == [PREPRINT_ROW]
    assert wire.sent == [search_request(), search_request()]


# ------------------------------------------------------------- when it fails


@pytest.mark.parametrize("status", [404, 503])
def test_a_search_crossref_refuses_is_a_failure_that_names_crossref_and_the_cause(wire, status):
    """An HTTP error is a RuntimeError, never an empty list: "CrossRef could
    not be asked" must not read as "CrossRef found nothing". That holds for a
    404 too, which `fetch_work` reads as "no such work" and a search cannot.

    The message is what `figcite search` prints after "error: ", so it says
    which lookup failed and carries the HTTP error, and the error stays
    attached as the cause. A message of "None" survived.
    """
    wire.replies = [(status, {"status": "error"}), (200, work_list(ARTICLE))]

    with pytest.raises(RuntimeError) as failed:
        C.search_bibliographic(QUERY)
    cause = failed.value.__cause__
    assert type(cause) is requests.HTTPError
    assert cause.response.status_code == status
    assert str(failed.value) == f"CrossRef search failed: {cause}"

    # Positive control: once CrossRef answers, the same search finds the work.
    assert C.search_bibliographic(QUERY) == [ARTICLE_ROW]
    assert wire.sent == [search_request(), search_request()]


def test_a_search_that_never_reaches_crossref_fails_with_the_reason_it_was_given(wire):
    """A request that dies on the way (no route, no DNS, a timeout) fails the
    same way, and the reason reads exactly as the transport gave it."""
    unreachable = requests.ConnectionError("no route to api.crossref.org")
    wire.replies = [unreachable, (200, work_list(ARTICLE))]

    with pytest.raises(RuntimeError) as failed:
        C.search_bibliographic(QUERY)
    assert str(failed.value) == "CrossRef search failed: no route to api.crossref.org"
    assert failed.value.__cause__ is unreachable

    # Positive control: once the request gets through, the same search works.
    assert C.search_bibliographic(QUERY) == [ARTICLE_ROW]
    assert wire.sent == [search_request(), search_request()]


@pytest.mark.parametrize(
    ("reply", "cause", "says"),
    [
        pytest.param(
            b"<html><title>Scheduled maintenance</title></html>",
            requests.JSONDecodeError,
            "Expecting value: line 1 column 1 (char 0)",
            id="not-json",
        ),
        pytest.param({"error": "upstream timed out"}, KeyError, "'message'", id="no-message"),
        pytest.param(
            {"status": "ok", "message": {"total-results": 0}},
            KeyError,
            "'items'",
            id="no-items",
        ),
        pytest.param(
            {"status": "ok", "message": {"items": ["10.5555/badger.2021"]}},
            AttributeError,
            "'str' object has no attribute 'get'",
            id="a-work-that-is-not-an-object",
        ),
    ],
)
def test_a_reply_that_is_not_a_work_list_is_a_failed_search_and_says_so(wire, reply, cause, says):
    """CrossRef answered 200, but not with a list of works: a page of HTML,
    JSON with no `message`, a message with no `items`, a work that is not an
    object. The search failed, and fails like any other: a RuntimeError that
    names CrossRef, with the reason and the original error as its cause.

    The reply used to be read after the `try` that words a failure, so these
    left the function as a bare JSONDecodeError, KeyError or AttributeError,
    and `figcite search` printed "error: 'message'" with nothing to say what
    had failed. Found while pinning the wording of a failed search, which no
    test had read (issue #19: a message of "None" survived).
    """
    wire.replies = [(200, reply), (200, work_list(ARTICLE))]

    with pytest.raises(RuntimeError) as failed:
        C.search_bibliographic(QUERY)
    assert type(failed.value.__cause__) is cause
    assert str(failed.value) == f"CrossRef search failed: {says}"

    # Positive control: a work list is still read, and still makes candidates.
    assert C.search_bibliographic(QUERY) == [ARTICLE_ROW]
    assert wire.sent == [search_request(), search_request()]
