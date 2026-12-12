"""The Zotero snapshot, compared whole: what `sync` asks for and writes, what
`library` reads back, and what `_get` says when the key is refused.

Issue #19: the nightly mutation run left 29 mutants alive across `_get`,
`sync` and `library`. Their tests replaced `requests.get` with a stand-in and
read one or two keys of what `sync` wrote and returned, always in a UTF-8
process over ASCII titles, with a cache folder that already existed. So
nothing looked at the snapshot's `fetched_utc` or `library` fields, the time
zone of the stamp, whether a title is written as UTF-8 text or as `\\u`
escapes, the path `sync` reports, the progress lines it prints by default, a
cache folder whose parents do not exist yet, the encoding the snapshot is
written and read in, or the wording of a refused key.

So the network is replaced at `requests`' transport adapter, one layer below
`requests.get`: the real `requests` stack builds each request from what `_get`
hands it, and the tests compare the request as it would leave this machine,
the bytes of the snapshot file and every return value, each whole. Nothing
leaves: the adapter answers from a queue, and conftest blocks sockets besides.

The encoding tests run a second Python under a real non-UTF-8 locale (C, with
locale coercion and UTF-8 mode off: ASCII), because this process runs in
UTF-8 mode and cannot show the difference. On Windows, where figcite's
clipboard watcher runs, the locale encoding is a code page such as cp1252,
which has no Greek letter at all.

What Zotero itself returns is checked by the live tests in `test_live.py`.
The replies here are written by hand in the shape of the Zotero web API's
`format=json&include=data` items; the library does not exist.
"""

from __future__ import annotations

import http
import json
import time
from pathlib import Path
from typing import Any, NamedTuple

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import zotero
from figcite.crossref import LookupUnavailable

KEY, LIB, TYP = "not-a-real-key", "6532713", "group"
PAGE_URL = (
    "https://api.zotero.org/groups/6532713/items?format=json&include=data"
    "&itemType=-attachment+%7C%7C+note&limit=100&start=0"
)
# Not ASCII, and the Greek letter is not in cp1252 either.
TITLE = "Größe der Dachse: α-Varianten im Wurzelraum"
RAW = [
    {
        "key": "AAAA1111",
        "data": {
            "key": "AAAA1111",
            "itemType": "journalArticle",
            "title": TITLE,
            "DOI": "10.5555/Badger.2021",
            "url": "",
            "date": "2021-03-04",
            "creators": [{"lastName": "Brock"}, {"name": "Dachs Konsortium"}],
        },
    },
    {
        "key": "BBBB2222",
        "data": {
            "key": "BBBB2222",
            "itemType": "webpage",
            "title": "A clipped landing page",
            "url": "https://example.org/landing",
            "date": "",
            "creators": [],
        },
    },
]
ITEMS = [
    {
        "key": "AAAA1111",
        "title": TITLE,
        "doi": "10.5555/Badger.2021",
        "doi_source": "doi-field",
        "url": "",
        "date": "2021-03-04",
        "itemType": "journalArticle",
        "creators": ["Brock", "Dachs Konsortium"],
    },
    {
        "key": "BBBB2222",
        "title": "A clipped landing page",
        "doi": "",
        "doi_source": "",
        "url": "https://example.org/landing",
        "date": "",
        "itemType": "webpage",
        "creators": [],
    },
]
# 2026-01-02 03:04:05 UTC, a Friday, the second day of the year.
STAMP = time.struct_time((2026, 1, 2, 3, 4, 5, 4, 2, 0))


def snapshot_text(items: list[dict], stamp: str = "2026-01-02T03:04:05Z") -> str:
    """The snapshot file, as text: JSON with the text as it is, not escaped."""
    return json.dumps(
        {"fetched_utc": stamp, "library": "groups/6532713", "items": items}, ensure_ascii=False
    )


class Sent(NamedTuple):
    """One request, as it would go out."""

    method: str
    url: str
    key: str | None
    version: str | None
    timeout: Any


PAGE = Sent("GET", PAGE_URL, KEY, "3", 30)


class Unexpected(BaseException):
    """A request no test queued a reply for. A BaseException, so `_get`'s
    `except Exception` cannot turn it into an outage."""


class Wire:
    """The network, as `requests`' transport adapter meets it: each request
    recorded as it would go out, then answered with the next queued
    `(status, body)`, the body sent as JSON in UTF-8."""

    def __init__(self) -> None:
        self.sent: list[Sent] = []
        self.replies: list[tuple[int, Any]] = []

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        self.sent.append(
            Sent(
                request.method or "",
                request.url or "",
                request.headers.get("Zotero-API-Key"),
                request.headers.get("Zotero-API-Version"),
                kwargs.get("timeout"),
            )
        )
        if not self.replies:
            raise Unexpected(f"no reply queued for {request.method} {request.url}")
        status, body = self.replies.pop(0)
        response = requests.Response()
        response.status_code = status
        response.reason = http.HTTPStatus(status).phrase
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(body, ensure_ascii=False).encode("utf-8")
        response.encoding = "utf-8"
        response.url = request.url or ""
        response.request = request
        return response


@pytest.fixture
def wire(monkeypatch):
    w = Wire()
    monkeypatch.setattr(HTTPAdapter, "send", lambda adapter, request, **kw: w.send(request, **kw))
    return w


@pytest.fixture
def cache(monkeypatch, tmp_path):
    """Credentials from the environment, and a cache folder whose parents do
    not exist yet either, as on a first run, where `~/.cache/figcite` has
    never been made."""
    for var in ("ZOTERO_API_KEY", "ZOTERO_LIBRARY_ID", "ZOTERO_LIBRARY_TYPE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", KEY)
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", LIB)
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_TYPE", TYP)
    d = tmp_path / "home" / ".cache" / "figcite" / "zotero"
    monkeypatch.setattr(zotero, "CACHE_DIR", d)
    return d


@pytest.fixture
def stamp(monkeypatch):
    """UTC fixed at STAMP. `time.strftime` with no time reads the LOCAL
    clock, which this does not touch, so a stamp taken that way is today's."""
    monkeypatch.setattr(zotero.time, "gmtime", lambda *a: STAMP)


def snapshot_file(cache: Path) -> Path:
    return cache / "group-6532713.json"


# ------------------------------------------------------------------------ _get


def test_a_refused_key_is_reported_in_its_own_words(cache, wire):
    """403 is the one status a user can act on, and what to do is check the
    key. The control: the same request answered 200 is handed back."""
    wire.replies = [(403, {}), (200, RAW)]

    with pytest.raises(LookupUnavailable) as e:
        zotero._get("/groups/6532713/items", KEY)
    assert str(e.value) == (
        "Zotero refused the API key (403). The key may lack access to this library."
    )

    assert zotero._get("/groups/6532713/items", KEY).json() == RAW
    assert (
        wire.sent == [Sent("GET", "https://api.zotero.org/groups/6532713/items", KEY, "3", 30)] * 2
    )
