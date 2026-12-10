"""`zotero.fetch_library`, compared whole: what it asks Zotero, what it keeps, what it says.

Issue #19: the nightly mutation run left 52 of this function's 112 mutants
alive. Its tests stood in for `requests.get` or `_get` and read two of the
five query parameters (`start` and `itemType`) and, of each item, little but
its key. So a request without `limit` passed, though Zotero then answers
with its default of 25 items and the sync stops after one page; so did a
request without the API key, or for the path `None`. Nothing read an item's
url, date, item type or DOI source, what `progress=True` prints or whether
it is flushed, or the pause between pages, and no library ran past two
pages, so `start = PAGE` in place of `start += PAGE`, which asks for page two
forever once a library holds 200 items or more, passed as well.

Here the network is replaced at requests' transport adapter, one layer below
`requests.get`, so the real `requests` stack builds every request and reads
every reply. A stand-in for Zotero serves a library the way its API documents
paging (`start` counts from 0; `limit` is 25 unless given, and at most 100),
and writes each request into one log with each line the function flushes to
stdout and each pause, in the order they happen. Each test compares that log
and the returned items, whole. Nothing leaves this machine: the adapter answers
every request itself, and conftest blocks sockets besides.

Zotero's real API is not driven here, since that needs a live key.
"""

from __future__ import annotations

import contextlib
import http
import json
import sys
import time
from collections.abc import Iterator
from typing import Any, NamedTuple
from urllib.parse import parse_qsl, urlsplit

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import zotero

KEY = "not-a-real-zotero-key"

# (library type, library id, where Zotero serves that library's items)
USER = ("user", "9999999", "https://api.zotero.org/users/9999999/items")
GROUP = ("group", "1234567", "https://api.zotero.org/groups/1234567/items")

# Every page request's parameters but `start`, as Zotero reads them. 100 is
# the most items one request may ask for: the 4,824-item library this was
# written against takes 49 requests at 100, and would stop after 25 items at
# the default, since a short page is how the end is recognised.
PAGE_QUERY = {
    "format": "json",
    "include": "data",
    "itemType": "-attachment || note",
    "limit": "100",
}


class Asked(NamedTuple):
    """One request, as it would leave this machine."""

    method: str
    endpoint: str  # scheme, host and path: everything before the query
    query: dict[str, str]
    api_key: str | None


def page(library: tuple[str, str, str], start: int) -> Asked:
    """The request for the page of `library` that begins at item `start`."""
    return Asked("GET", library[2], {**PAGE_QUERY, "start": str(start)}, KEY)


def progress(kept: int) -> tuple[str, str]:
    """The progress line once `kept` items have been kept, as flushed."""
    return ("flushed", f"    fetched {kept} items...\n")


PAUSE = ("slept", 0.2)


class Runaway(BaseException):
    """More requests than any library here needs.

    A BaseException, so `_get`'s `except Exception` cannot turn it into a
    LookupUnavailable: a paging loop that does not end has to stop the test,
    not hang it or pass as an outage.
    """


class Rig:
    """What `fetch_library` touches outside itself: Zotero, stdout and the
    clock, all writing into one log in the order things happen.

    stdout is modelled as the block-buffered file it is under a pipe or a
    log: text written reaches the log only when flushed.

    `connected()` puts the rig in place. It is entered inside each test,
    not in a fixture, because pytest puts its own `sys.stdout` back when a
    test's call begins.
    """

    MAX_REQUESTS = 6  # the longest library here takes 3

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._monkeypatch = monkeypatch
        self.log: list[Any] = []
        self.unflushed = ""
        self._endpoint = ""
        self._items: list[dict[str, Any]] = []

    def holds(self, library: tuple[str, str, str], items: list[dict[str, Any]]) -> None:
        """Name `library` in the credentials, the way a user does, and serve
        `items` as its contents."""
        library_type, library_id, self._endpoint = library
        self._monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", KEY)
        self._monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", library_id)
        self._monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_TYPE", library_type)
        self._items = items

    @contextlib.contextmanager
    def connected(self) -> Iterator[None]:
        with self._monkeypatch.context() as mp:
            mp.setattr(HTTPAdapter, "send", lambda adapter, request, **kw: self.send(request, **kw))
            mp.setattr(time, "sleep", self.sleep)
            mp.setattr(sys, "stdout", self)
            yield

    # requests' transport adapter
    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        parts = urlsplit(request.url or "")
        asked = Asked(
            request.method or "",
            f"{parts.scheme}://{parts.netloc}{parts.path}",
            dict(parse_qsl(parts.query, keep_blank_values=True)),
            request.headers.get("Zotero-API-Key"),
        )
        self.log.append(asked)
        if sum(isinstance(entry, Asked) for entry in self.log) > self.MAX_REQUESTS:
            raise Runaway(f"still asking after {self.MAX_REQUESTS} requests: {self.log}")
        if asked.endpoint != self._endpoint:
            return self._reply(request, 404, "Not found")
        start = int(asked.query.get("start", "0"))
        limit = min(int(asked.query.get("limit", "25")), 100)
        return self._reply(request, 200, self._items[start : start + limit])

    @staticmethod
    def _reply(request: requests.PreparedRequest, status: int, body: Any) -> requests.Response:
        response = requests.Response()
        response.status_code = status
        response.reason = http.HTTPStatus(status).phrase
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(body).encode()
        response.encoding = "utf-8"
        response.url = request.url or ""
        response.request = request
        return response

    # sys.stdout
    def write(self, text: str) -> int:
        self.unflushed += text
        return len(text)

    def flush(self) -> None:
        if self.unflushed:
            self.log.append(("flushed", self.unflushed))
            self.unflushed = ""

    # time.sleep
    def sleep(self, seconds: float) -> None:
        self.log.append(("slept", seconds))


@pytest.fixture
def rig(monkeypatch):
    return Rig(monkeypatch)


def zotero_item(key: str, **data: Any) -> dict[str, Any]:
    """One item as Zotero sends it for format=json&include=data: the item's
    bookkeeping at the top level, its fields under `data`."""
    return {
        "key": key,
        "version": 7,
        "library": {"type": "group", "id": 1234567, "name": "Example Lab"},
        "meta": {"numChildren": 0},
        "data": {"key": key, "version": 7, **data},
    }


def article(n: int) -> dict[str, Any]:
    """The n-th journal article of a long library, as Zotero sends it."""
    return zotero_item(
        f"ART{n:05d}",
        itemType="journalArticle",
        title=f"Measured result {n}",
        creators=[{"creatorType": "author", "firstName": "Ada", "lastName": f"Author{n}"}],
        publicationTitle="Journal of Examples",
        date="2020-09-16",
        DOI=f"10.5555/result.{n}",
        url=f"https://journal.example.org/result/{n}",
        tags=[],
    )


def article_read(n: int) -> dict[str, Any]:
    """`article(n)` as `fetch_library` hands it on."""
    return {
        "key": f"ART{n:05d}",
        "title": f"Measured result {n}",
        "doi": f"10.5555/result.{n}",
        "doi_source": "doi-field",
        "url": f"https://journal.example.org/result/{n}",
        "date": "2020-09-16",
        "itemType": "journalArticle",
        "creators": [f"Author{n}"],
    }


def untitled(n: int) -> dict[str, Any]:
    """`article(n)` saved without a title, which Zotero allows."""
    item = article(n)
    item["data"]["title"] = ""
    return item


# ------------------------------------------------------------------- paging


def test_a_library_of_several_pages_is_fetched_whole_and_politely(rig):
    """237 items: three requests, `start` 0, 100 and 200, each asking for
    everything but attachments and notes, as JSON with each item's data. After
    each page one progress line, flushed before the pause, then a 0.2 s pause
    before the next request and none after the last.

    The item on page one without a title is skipped, so the progress lines
    count the items kept (99, not 100), while the decision to ask again reads
    the length of the page Zotero sent.
    """
    rig.holds(GROUP, [untitled(n) if n == 42 else article(n) for n in range(237)])

    with rig.connected():
        items = zotero.fetch_library(progress=True)

    assert items == [article_read(n) for n in range(237) if n != 42]
    assert rig.log == [
        page(GROUP, 0),
        progress(99),
        PAUSE,
        page(GROUP, 100),
        progress(199),
        PAUSE,
        page(GROUP, 200),
        progress(236),
    ]
    assert rig.unflushed == ""


def test_a_library_that_ends_on_a_page_boundary_is_asked_once_more(rig):
    """A full last page cannot say it is the last, so one more request goes
    out; its empty reply ends the sync with no progress line and no pause."""
    rig.holds(USER, [article(n) for n in range(200)])

    with rig.connected():
        items = zotero.fetch_library(progress=True)

    assert items == [article_read(n) for n in range(200)]
    assert rig.log == [
        page(USER, 0),
        progress(100),
        PAUSE,
        page(USER, 100),
        progress(200),
        PAUSE,
        page(USER, 200),
    ]
    assert rig.unflushed == ""


# -------------------------------------------------------------------- items


def test_each_item_is_read_whole_and_one_without_a_title_is_skipped(rig):
    """The three routes to a DOI, read field by field: the DOI field, a
    doi.org link in the URL field (a clipped landing page: `webpage` has no
    DOI field), and neither. Each creator is a last name, or an institution's
    name when Zotero holds it as one field. A field Zotero sends empty stays
    empty.

    The untitled item comes first, so skipping it must not end the page. And
    `progress` is left at its default: nothing is printed.
    """
    rig.holds(
        USER,
        [
            zotero_item(
                "UNTITLED",
                itemType="journalArticle",
                title="",
                creators=[{"creatorType": "author", "firstName": "Ada", "lastName": "Okada"}],
                date="2019",
                DOI="10.5555/untitled.1",
                url="https://journal.example.org/untitled",
            ),
            zotero_item(
                "QG8VXJ4P",
                itemType="journalArticle",
                title="Pollen tube guidance by a peptide gradient",
                creators=[
                    {"creatorType": "author", "firstName": "Mei", "lastName": "Okada"},
                    {"creatorType": "author", "name": "The Pollen Consortium"},
                ],
                publicationTitle="Journal of Examples",
                date="2021-03-04",
                DOI="10.5555/pollen.2021.7",
                url="https://journal.example.org/articles/pollen-7",
                tags=[{"tag": "pollen"}],
            ),
            zotero_item(
                "7RZK2M3D",
                itemType="webpage",
                title="Root hair patterning in a model cress",
                creators=[],
                websiteTitle="Example Press",
                date="",
                url="https://doi.org/10.5555/roots.88",
            ),
            zotero_item(
                "B4N8TQ2W",
                itemType="book",
                title="A Field Guide to Imaginary Plants",
                creators=[{"creatorType": "editor", "firstName": "J.", "lastName": "Smith"}],
                publisher="Example Press",
                date="2009",
                ISBN="978-0-00-000000-2",
                url="",
            ),
        ],
    )

    with rig.connected():
        items = zotero.fetch_library()

    assert items == [
        {
            "key": "QG8VXJ4P",
            "title": "Pollen tube guidance by a peptide gradient",
            "doi": "10.5555/pollen.2021.7",
            "doi_source": "doi-field",
            "url": "https://journal.example.org/articles/pollen-7",
            "date": "2021-03-04",
            "itemType": "journalArticle",
            "creators": ["Okada", "The Pollen Consortium"],
        },
        {
            "key": "7RZK2M3D",
            "title": "Root hair patterning in a model cress",
            "doi": "10.5555/roots.88",
            "doi_source": "url",
            "url": "https://doi.org/10.5555/roots.88",
            "date": "",
            "itemType": "webpage",
            "creators": [],
        },
        {
            "key": "B4N8TQ2W",
            "title": "A Field Guide to Imaginary Plants",
            "doi": "",
            "doi_source": "",
            "url": "",
            "date": "2009",
            "itemType": "book",
            "creators": ["Smith"],
        },
    ]
    assert rig.log == [page(USER, 0)]
    assert rig.unflushed == ""


def test_a_field_the_reply_leaves_out_is_read_as_empty(rig):
    """Zotero sends every item with its key and its type. The first item here
    has neither, nor anything else but a title, and the second names a
    creator with neither a last name nor a name: what the function makes of
    a field it does not get is its own contract, since `sync` writes these
    items to the snapshot that every resolution reads. It is an empty string,
    or an empty list of creators, never None or a stand-in.

    The second item's other creator, and its other fields, are read as ever.
    """
    rig.holds(
        USER,
        [
            {"data": {"title": "A title and nothing else"}},
            zotero_item(
                "9WQX5H2C",
                itemType="journalArticle",
                title="Two authors, one known by a first name",
                creators=[
                    {"creatorType": "author", "firstName": "Aristotle"},
                    {"creatorType": "author", "firstName": "Ada", "lastName": "Lovelace"},
                ],
                date="1843",
                url="https://journal.example.org/notes",
            ),
        ],
    )

    with rig.connected():
        items = zotero.fetch_library()

    assert items == [
        {
            "key": "",
            "title": "A title and nothing else",
            "doi": "",
            "doi_source": "",
            "url": "",
            "date": "",
            "itemType": "",
            "creators": [],
        },
        {
            "key": "9WQX5H2C",
            "title": "Two authors, one known by a first name",
            "doi": "",
            "doi_source": "",
            "url": "https://journal.example.org/notes",
            "date": "1843",
            "itemType": "journalArticle",
            "creators": ["", "Lovelace"],
        },
    ]
    assert rig.log == [page(USER, 0)]
    assert rig.unflushed == ""
