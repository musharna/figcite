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
import os
import subprocess
import sys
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


# ------------------------------------------------------------------------ sync


def test_sync_writes_the_whole_snapshot_and_reports_it(cache, wire, stamp, capsys):
    """The snapshot holds the UTC time of the fetch, the library and every
    item, with its text as UTF-8, not `\\u` escapes; the cache folder and its
    parents are made; the summary names the file; and nothing is printed
    unless asked."""
    assert not cache.parent.exists(), "control: the cache folder's parent is not there yet"
    wire.replies = [(200, RAW)]

    summary = zotero.sync()

    assert summary == {"items": 2, "with_doi": 1, "cache": str(snapshot_file(cache))}
    assert wire.sent == [PAGE]
    assert snapshot_file(cache).read_bytes() == snapshot_text(ITEMS).encode("utf-8")
    assert sorted(p.name for p in cache.iterdir()) == ["group-6532713.json"]
    assert capsys.readouterr() == ("", "")


def test_sync_prints_its_progress_when_asked(cache, wire, stamp, capsys):
    wire.replies = [(200, RAW)]

    zotero.sync(progress=True)

    assert capsys.readouterr() == ("    fetched 2 items...\n", "")


def test_a_failed_sync_writes_nothing_and_reports_the_outage(cache, wire, capsys):
    """The control for the test above it, through the same path: a fetch
    that fails leaves no snapshot behind, not an empty one."""
    wire.replies = [(503, {})]

    with pytest.raises(LookupUnavailable) as e:
        zotero.sync()
    assert str(e.value) == "Zotero returned 503; try again later"
    assert not cache.exists()

    wire.replies = [(200, RAW)]
    assert zotero.sync()["items"] == 2


# --------------------------------------------------------------------- library


def test_a_fresh_snapshot_is_read_back_whole_without_asking(cache, wire):
    cache.mkdir(parents=True)
    snapshot_file(cache).write_bytes(snapshot_text(ITEMS).encode("utf-8"))

    assert zotero.library() == ITEMS
    assert wire.sent == []


def test_with_no_snapshot_the_library_is_synced_and_read_back(cache, wire, stamp):
    wire.replies = [(200, RAW)]

    assert zotero.library() == ITEMS
    assert wire.sent == [PAGE]
    assert snapshot_file(cache).read_bytes() == snapshot_text(ITEMS).encode("utf-8")


# ------------------------------------------- the snapshot under a non-UTF-8 locale

# A second Python with credentials and cache folder from its environment, the
# network answered from argv (ASCII-escaped JSON: argv is read in the C
# locale), and sockets closed. It prints what it sent and what the operation
# returned, ASCII-escaped.
DRIVER = r"""
import json, locale, socket, sys
import requests
from requests.adapters import HTTPAdapter

def no_socket(*a, **kw):
    raise SystemExit("a socket was opened")

socket.socket.connect = no_socket
from figcite import zotero

replies = json.loads(sys.argv[2])
sent = []

def send(adapter, request, **kw):
    sent.append(request.url)
    if not replies:
        raise SystemExit("no reply queued for " + request.url)
    r = requests.Response()
    r.status_code = 200
    r._content = json.dumps(replies.pop(0), ensure_ascii=False).encode("utf-8")
    r.encoding = "utf-8"
    r.url = request.url
    r.request = request
    return r

HTTPAdapter.send = send
result = getattr(zotero, sys.argv[1])()
print(json.dumps({
    "encoding": locale.getpreferredencoding(False),
    "utf8_mode": sys.flags.utf8_mode,
    "sent": sent,
    "result": result,
}))
"""


def run_under_ascii_locale(cache: Path, operation: str, replies: list) -> dict:
    """Run DRIVER against this checkout's `figcite` (under mutmut, the mutated
    copy, with the same mutant active) in a C locale, UTF-8 mode off."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LC_", "PYTHON"))}
    env.update(
        LANG="C",
        LC_ALL="C",
        PYTHONUTF8="0",
        PYTHONCOERCECLOCALE="0",
        PYTHONPATH=str(Path(zotero.__file__).resolve().parents[1]),
        FIGCITE_ZOTERO_CACHE=str(cache),
    )
    argv = [sys.executable, "-c", DRIVER, operation, json.dumps(replies)]
    # The timeout is only a hang guard; nothing here waits on the network.
    done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, f"the driver failed:\n{done.stderr}"
    out = json.loads(done.stdout)
    # The control that this ran where it matters: not in UTF-8 mode, and
    # under a locale encoding that is not UTF-8.
    assert out["utf8_mode"] == 0
    assert "utf" not in out["encoding"].lower().replace("-", ""), out["encoding"]
    return out


def test_a_snapshot_synced_under_a_non_utf8_locale_is_utf8_and_reads_back_here(cache, wire):
    """Written in the locale's encoding, the snapshot could not hold this
    title at all: `sync` raised UnicodeEncodeError (ASCII; cp1252 has no `α`),
    so a library holding one such title could never be synced by the
    watcher. `encoding=None` and no encoding both survived.

    Then this process reads that file back with nothing sent.

    The control first: this process, in UTF-8 mode, syncs the same library
    to the same items. (It also tells mutmut this test covers `sync`; the
    second Python is not traced.)"""
    wire.replies = [(200, RAW)]
    zotero.sync()
    assert json.loads(snapshot_file(cache).read_text(encoding="utf-8"))["items"] == ITEMS
    snapshot_file(cache).unlink()

    out = run_under_ascii_locale(cache, "sync", [RAW])

    assert out["sent"] == [PAGE_URL]
    assert out["result"] == {"items": 2, "with_doi": 1, "cache": str(snapshot_file(cache))}
    stamp = json.loads(snapshot_file(cache).read_text(encoding="utf-8"))["fetched_utc"]
    assert snapshot_file(cache).read_bytes() == snapshot_text(ITEMS, stamp).encode("utf-8")

    assert zotero.library() == ITEMS
    assert wire.sent == [PAGE]


def test_a_snapshot_synced_here_reads_back_whole_under_a_non_utf8_locale(cache, wire, stamp):
    """Read in the locale's encoding, a UTF-8 snapshot fails to decode
    (ASCII) or decodes to mojibake (cp1252: "GrÃ¶ÃŸe"). The first is
    swallowed as a corrupt snapshot and becomes a fresh sync, a network
    request the snapshot was there to save, which here has no reply and ends
    the driver. `encoding=None` survived.

    This process writes the snapshot through a real sync first."""
    wire.replies = [(200, RAW)]
    assert zotero.sync()["items"] == 2
    # The control: this process reads it back with nothing more sent. (It
    # also tells mutmut this test covers `library`; the second Python is not
    # traced.)
    assert zotero.library() == ITEMS
    assert wire.sent == [PAGE]

    out = run_under_ascii_locale(cache, "library", [])

    assert out["sent"] == []
    assert out["result"] == ITEMS


def test_a_library_synced_and_read_under_a_non_utf8_locale_is_whole(cache, wire):
    """With no snapshot yet, `library` syncs and reads back what it wrote.
    Read back in the locale's encoding that raised UnicodeDecodeError out of
    `library`, so the first lookup on a new machine always failed. Here
    `encoding=None` on the read after the sync survived. This process then
    reads the same file with nothing sent."""
    out = run_under_ascii_locale(cache, "library", [RAW])

    assert out["sent"] == [PAGE_URL]
    assert out["result"] == ITEMS

    assert zotero.library() == ITEMS
    assert wire.sent == []
