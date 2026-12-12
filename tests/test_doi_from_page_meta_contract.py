"""`browser.doi_from_page_meta`, compared whole: what it fetches, and which
DOI a page's own meta tags give.

Issue #19: the nightly mutation run found no test that runs this function
outside the live tier, so all 21 of its mutants were "no tests": the only
caller in the ordinary suite replaced it with a stand-in. Nothing checked the
request it sends, which tag it reads, a tag whose content is not a DOI, a
page that cannot be fetched, or how much of a page it reads.

So the network is replaced at `requests`' transport adapter: the real
`requests` stack builds each request and decodes each page, and the tests
compare the request as it would leave this machine and the DOI returned.
Nothing leaves: the adapter answers from a queue, and conftest blocks
sockets besides.

A real publisher's page is read by the live test in `test_browser.py`
(`test_citation_doi_meta_tag_path`). The pages served here are written by
hand in the shape publishers use: Highwire's `citation_doi` and Dublin
Core's `DC.Identifier`.
"""

from __future__ import annotations

import http
from typing import Any, NamedTuple

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import browser as B

PAGE = "https://academic.oup.com/plphys/article/194/1/258/7273633"
DOI = "10.1093/plphys/kiad510"


class Sent(NamedTuple):
    """One request, as it would go out."""

    method: str
    url: str
    user_agent: str | None
    timeout: Any


def fetched(url: str = PAGE, *, timeout: Any = B.FETCH_TIMEOUT) -> Sent:
    return Sent("GET", url, B.UA, timeout)


def page(*head: str) -> bytes:
    """An HTML page whose <head> holds `head`."""
    return (
        "<!DOCTYPE html><html><head><title>Plant Physiology</title>"
        + "".join(head)
        + "</head><body><h1>An article</h1></body></html>"
    ).encode()


class Unexpected(BaseException):
    """A request no test queued an answer for. A BaseException, so the
    function's `except Exception` cannot turn it into an answer."""


class Wire:
    """The network, as `requests`' transport adapter meets it: each request
    recorded, then answered with the next queued `(status, HTML bytes)`, or
    an exception raised."""

    def __init__(self) -> None:
        self.sent: list[Sent] = []
        self.replies: list[Any] = []

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        self.sent.append(
            Sent(
                request.method or "",
                request.url or "",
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
        response.headers["Content-Type"] = "text/html; charset=utf-8"
        response._content = body
        response.encoding = "utf-8"
        response.url = request.url or ""
        response.request = request
        return response


@pytest.fixture
def wire(monkeypatch):
    w = Wire()

    def send(adapter, request, **kwargs):
        return w.send(request, **kwargs)

    monkeypatch.setattr(HTTPAdapter, "send", send)
    return w


# ---------------------------------------------------------------- the fetch


def test_the_page_is_fetched_as_figcite_and_its_citation_doi_returned(wire):
    """One GET of the page's own address, with figcite's User-Agent and a
    20 s timeout, and the DOI its citation_doi tag declares."""
    wire.replies = [(200, page(f'<meta name="citation_doi" content="{DOI}">'))]

    assert B.doi_from_page_meta(PAGE) == DOI
    assert wire.sent == [fetched()]


def test_a_timeout_passed_in_is_the_timeout_the_request_carries(wire):
    wire.replies = [(200, page(f'<meta name="citation_doi" content="{DOI}">'))]

    assert B.doi_from_page_meta(PAGE, timeout=7) == DOI
    assert wire.sent == [fetched(timeout=7)]


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param((403, page("<title>Access denied</title>")), id="bot-wall"),
        pytest.param((404, page()), id="gone"),
        pytest.param(requests.ConnectionError("connection reset"), id="connection-lost"),
    ],
)
def test_a_page_that_cannot_be_fetched_declares_no_doi(wire, failure):
    """A publisher that refuses the request, a page that is gone, a
    connection lost: there is no page to read, so no DOI. (This is the
    last of `url_to_doi`'s routes, and publishers bot-wall it routinely; a
    refusal here is not a lookup service being down.) Even a refusal that
    carries a citation_doi tag is not read."""
    if isinstance(failure, tuple):
        failure = (failure[0], page(f'<meta name="citation_doi" content="{DOI}">'))
    wire.replies = [failure, (200, page(f'<meta name="citation_doi" content="{DOI}">'))]

    assert B.doi_from_page_meta(PAGE) is None

    # Positive control: the same page, served, declares its DOI.
    assert B.doi_from_page_meta(PAGE) == DOI
    assert wire.sent == [fetched(), fetched()]


# ------------------------------------------------------------- the meta tags


@pytest.mark.parametrize(
    "tag",
    [
        f'<meta name="citation_doi" content="{DOI}">',
        f"<meta name='citation_doi' content='{DOI}' />",
        f'<META NAME="CITATION_DOI" CONTENT="{DOI}">',
        f'<meta content="{DOI}" name="citation_doi">',
        f'<meta property="citation_doi" content="{DOI}">',
        f'<meta name="DC.Identifier" content="{DOI}">',
        f'<meta name="dc.identifier" content="doi:{DOI}">',
        f'<meta name="citation_doi" content="https://doi.org/{DOI}">',
    ],
)
def test_each_spelling_of_the_tag_gives_the_doi_in_its_plain_form(wire, tag):
    """Publishers write the tag in either quote, any case, either attribute
    order, as `name` or `property`, as Highwire's citation_doi or Dublin
    Core's identifier, and the DOI bare, as `doi:` or as a doi.org link.
    Each gives the plain DOI."""
    wire.replies = [(200, page(tag))]

    assert B.doi_from_page_meta(PAGE) == DOI


def test_a_tag_whose_content_is_not_a_doi_is_passed_over_for_the_next(wire):
    """Dublin Core's identifier can hold an ISBN or a URL, and a tag can
    lack its content: neither is a DOI. The first tag that does hold one is
    returned, wherever it is in the page."""
    wire.replies = [
        (
            200,
            page(
                '<meta name="DC.Identifier" content="ISBN 978-0-19-850673-0">',
                '<meta name="dc.identifier" content="https://academic.oup.com/plphys">',
                '<meta name="citation_doi">',
                f'<meta name="citation_doi" content="{DOI}">',
                '<meta name="citation_doi" content="10.1093/plphys/other">',
            ),
        ),
        (
            200,
            page(
                '<meta name="DC.Identifier" content="ISBN 978-0-19-850673-0">',
                '<meta name="citation_doi">',
                '<meta name="citation_title" content="10.5 reasons">',
            ),
        ),
    ]

    assert B.doi_from_page_meta(PAGE) == DOI
    # Refusal: a page whose tags hold no DOI declares none.
    assert B.doi_from_page_meta(PAGE) is None
    assert wire.sent == [fetched(), fetched()]


def test_only_the_first_400000_characters_of_a_page_are_read(wire):
    """A page is searched for its tags in its first 400,000 characters,
    which hold any page's <head>; a page larger than that is not searched
    through to its end. A tag that closes on the 400,000th character is
    read, and the same tag one character later is not."""
    tag = f'<meta name="citation_doi" content="{DOI}">'

    def ending_at(last: int) -> bytes:
        """A page whose citation_doi tag's closing `>` is its `last`-th
        character (counting from 1)."""
        before = last - len(tag)
        body = "<html><head>" + " " * (before - len("<html><head>")) + tag + "</head></html>"
        assert body.index(tag) + len(tag) == last
        return body.encode()

    wire.replies = [(200, ending_at(400_000)), (200, ending_at(400_001))]

    assert B.doi_from_page_meta(PAGE) == DOI
    assert B.doi_from_page_meta(PAGE) is None
    assert wire.sent == [fetched(), fetched()]
