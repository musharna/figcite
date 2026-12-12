"""`crossref.fetch_work`, compared whole: what it asks CrossRef, what it answers, what it caches.

Issue #19: the nightly mutation run left 20 of this function's 44 mutants
alive. Its tests replaced `throttled_get` with a stand-in that accepted any
arguments, and read one key of the answer. So nothing looked at the
User-Agent or the timeout a lookup is sent with, the wording of a failed
lookup, or the cache file: a cache of `null` (every later lookup of that DOI
answering "no such work"), a cache directory that could not be made on a
fresh install, and a cache written or read in the platform's encoding instead
of UTF-8 all passed.

So the network is replaced at the transport adapter, one layer below
`requests.get`, as in `test_search_bibliographic_contract.py`. The real
`requests` stack and the real `throttled_get` build each request and read each
reply, and the tests compare the request as it would leave this machine, the
function's answer, and the bytes of the cache file, each whole. Nothing
leaves: the adapter answers from a queue, and conftest blocks sockets besides.

The encoding tests run a second Python under a real non-UTF-8 locale (C, with
locale coercion and UTF-8 mode off: ASCII), because this process runs in
UTF-8 mode and cannot show the difference. On Windows, where figcite's users
are, the locale encoding is a code page such as cp1252, and a cache written in
it cannot hold a Greek letter at all.

What CrossRef itself returns is checked by the live test in `test_live.py`
(`test_crossref_live_returns_the_real_byline`, which goes through
`fetch_work`). The replies here are written by hand in the shape of a CrossRef
work; the work does not exist (10.5555 is CrossRef's example prefix).
"""

from __future__ import annotations

import http
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, NamedTuple

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import crossref as C

# As a reader pastes it: a `doi:` prefix, surrounding space, mixed case. The
# request carries it normalised but with its case kept; the cache file name
# is lower-cased by `_cache_file`.
GIVEN = "  doi:10.5555/Badger.2021 "
DOI = "10.5555/Badger.2021"
ENDPOINT = "https://api.crossref.org/works/10.5555/Badger.2021"

# Not ASCII, and the Greek letter is not in cp1252 either.
WORK = {
    "DOI": "10.5555/badger.2021",
    "title": ["Größe der Dachse: α-Varianten"],
    "author": [{"given": "Meles", "family": "Brock"}],
    "issued": {"date-parts": [[2021, 3, 4]]},
}
# The cache file, byte for byte: JSON with the text as it is, in UTF-8. Not
# `null`, and not `ß`-escaped.
CACHED_TEXT = (
    '{"DOI": "10.5555/badger.2021", "title": ["Größe der Dachse: α-Varianten"], '
    '"author": [{"given": "Meles", "family": "Brock"}], '
    '"issued": {"date-parts": [[2021, 3, 4]]}}'
)
CACHED_BYTES = CACHED_TEXT.encode("utf-8")


def envelope(work: dict[str, Any]) -> dict[str, Any]:
    """CrossRef's reply to `/works/{doi}`: the work, inside its envelope."""
    return {"status": "ok", "message-type": "work", "message-version": "1.0.0", "message": work}


class Sent(NamedTuple):
    """One request, as it would go out."""

    method: str
    url: str
    user_agent: str | None
    timeout: Any


LOOKUP = Sent("GET", ENDPOINT, C.UA, C.TIMEOUT)


class Unexpected(BaseException):
    """A request no test queued a reply for. A BaseException, so
    `fetch_work`'s `except Exception` cannot turn it into a failed lookup."""


class Wire:
    """The network, as `requests`' transport adapter meets it.

    Each request is recorded as it would go out, then answered with the next
    queued reply: `(status, body)` sent as JSON in UTF-8, or an exception to
    raise.
    """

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
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(body, ensure_ascii=False).encode("utf-8")
        response.encoding = "utf-8"
        response.url = request.url or ""
        response.request = request
        return response


@pytest.fixture
def cache(tmp_path, monkeypatch):
    """A cache directory whose parents do not exist yet either, as on a
    first run, where `~/.cache/figcite` has never been made."""
    d = tmp_path / "home" / ".cache" / "figcite" / "crossref"
    monkeypatch.setattr(C, "CACHE", d)
    return d


@pytest.fixture
def wire(monkeypatch):
    """A network that answers only what the test queued. `throttled_get`'s
    spacing has tests of its own; here it is zero."""
    w = Wire()

    def send(adapter, request, **kwargs):
        return w.send(request, **kwargs)

    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setattr(C, "_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(C, "_last_call", 0.0)
    return w


def cache_files(cache: Path) -> list[Path]:
    return sorted(cache.iterdir()) if cache.exists() else []


# ------------------------------------------------- what it asks, answers, keeps


def test_a_lookup_is_one_request_its_answer_is_the_work_and_the_work_is_cached_whole(cache, wire):
    """The request: GET to CrossRef's works endpoint for the normalised DOI,
    with figcite's User-Agent and a timeout. A lookup sent with no headers
    (requests' own User-Agent), with the field misspelt, or with no timeout
    survived.

    The cache: one file, holding the work as UTF-8 JSON with its text as it
    is, made even though its directory's parents did not exist. A cache of
    `null`, an ASCII-escaped one and a `mkdir` without `parents` survived;
    the first answers every later lookup of the DOI with None, "no such work",
    and the last fails every lookup on a fresh install.

    The second lookup is answered from that file, with nothing sent.
    """
    wire.replies = [(200, envelope(WORK))]

    assert C.fetch_work(GIVEN) == WORK
    assert wire.sent == [LOOKUP]
    assert cache_files(cache) == [C._cache_file(DOI)]
    assert C._cache_file(DOI).read_bytes() == CACHED_BYTES

    assert C.fetch_work(GIVEN) == WORK
    assert wire.sent == [LOOKUP], "a warm cache was not used"


def test_a_lookup_that_cannot_be_sent_is_an_error_naming_the_doi_and_its_cause(cache, wire):
    """A connection that fails is a RuntimeError naming the DOI and saying
    why, with the transport's error as its cause, and nothing is cached. A
    RuntimeError with no message survived: `figcite` printed "error: None".

    Positive control in the same test: the same DOI then looks up and caches.
    """
    refused = requests.ConnectionError("connection refused")
    wire.replies = [refused, (200, envelope(WORK))]

    with pytest.raises(RuntimeError) as failed:
        C.fetch_work(GIVEN)
    assert (
        str(failed.value) == "CrossRef request failed for 10.5555/Badger.2021: connection refused"
    )
    assert failed.value.__cause__ is refused
    assert cache_files(cache) == []

    assert C.fetch_work(GIVEN) == WORK
    assert wire.sent == [LOOKUP, LOOKUP]
    assert C._cache_file(DOI).read_bytes() == CACHED_BYTES


def test_a_404_is_no_such_work_any_other_status_is_an_error_and_neither_is_cached(cache, wire):
    """404 is CrossRef's answer "no such work": None. Any other failure
    status is no answer at all and raises `requests`' own HTTPError. Neither
    leaves a cache file, so the next lookup asks again.

    Positive control in the same test: a 200 then looks up and caches.
    """
    wire.replies = [(404, {"status": "error"}), (503, {"status": "error"}), (200, envelope(WORK))]

    assert C.fetch_work(GIVEN) is None
    assert cache_files(cache) == []

    with pytest.raises(requests.HTTPError) as failed:
        C.fetch_work(GIVEN)
    assert str(failed.value) == f"503 Server Error: Service Unavailable for url: {ENDPOINT}"
    assert cache_files(cache) == []

    assert C.fetch_work(GIVEN) == WORK
    assert wire.sent == [LOOKUP, LOOKUP, LOOKUP]
    assert C._cache_file(DOI).read_bytes() == CACHED_BYTES


# ------------------------------------------------- the cache is UTF-8 everywhere

# Run in a second Python under a non-UTF-8 locale. It looks up DOI with the
# network replaced at the transport adapter (and sockets refused), answering
# from argv[3] if given, and prints, in ASCII-only JSON, the locale's encoding,
# the URLs it was asked for and the answer.
DRIVER = r"""
import json, locale, socket, sys
from pathlib import Path
import requests
from requests.adapters import HTTPAdapter

def no_socket(*a, **kw):
    raise SystemExit("a socket was opened")

socket.socket.connect = no_socket
from figcite import crossref as C

C.CACHE = Path(sys.argv[1])
C._MIN_INTERVAL = 0.0
reply = json.loads(sys.argv[3]) if len(sys.argv) > 3 else None
sent = []

def send(adapter, request, **kw):
    sent.append(request.url)
    if reply is None:
        raise SystemExit("no reply queued for " + request.url)
    r = requests.Response()
    r.status_code = 200
    r._content = json.dumps(reply, ensure_ascii=False).encode("utf-8")
    r.encoding = "utf-8"
    r.url = request.url
    r.request = request
    return r

HTTPAdapter.send = send
work = C.fetch_work(%(doi)r, use_cache=(sys.argv[2] == "cache"))
print(json.dumps({
    "encoding": locale.getpreferredencoding(False),
    "utf8_mode": sys.flags.utf8_mode,
    "sent": sent,
    "work": work,
}))
""" % {"doi": GIVEN}


def run_under_ascii_locale(cache: Path, mode: str, reply: dict | None = None) -> dict:
    """Run DRIVER against this checkout's `figcite` (under mutmut, the mutated
    copy, with the same mutant active) in a C locale, UTF-8 mode off."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LC_", "PYTHON"))}
    env.update(
        LANG="C",
        LC_ALL="C",
        PYTHONUTF8="0",
        PYTHONCOERCECLOCALE="0",
        PYTHONPATH=str(Path(C.__file__).resolve().parents[1]),
    )
    argv = [sys.executable, "-c", DRIVER, str(cache), mode]
    if reply is not None:
        argv.append(json.dumps(reply))  # ASCII-escaped: argv is read in the C locale
    # The timeout is only a hang guard; nothing here waits on the network.
    done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, f"the driver failed:\n{done.stderr}"
    out = json.loads(done.stdout)
    # The control that this ran where it matters: not in UTF-8 mode, and
    # under a locale encoding that is not UTF-8.
    assert out["utf8_mode"] == 0
    assert "utf" not in out["encoding"].lower().replace("-", ""), out["encoding"]
    return out


def test_a_work_cached_under_a_non_utf8_locale_is_utf8_and_reads_back_here(cache, wire):
    """Written in the locale's encoding, the cache could not hold this title
    at all: the lookup raised UnicodeEncodeError (ASCII; cp1252 has no `α`).
    `encoding=None` and no encoding both survived.

    Then this process, in UTF-8 mode, reads that file back with nothing sent.
    """
    out = run_under_ascii_locale(cache, "refresh", envelope(WORK))
    assert out["sent"] == [ENDPOINT]
    assert out["work"] == WORK
    assert cache_files(cache) == [C._cache_file(DOI)]
    assert C._cache_file(DOI).read_bytes() == CACHED_BYTES

    assert C.fetch_work(GIVEN) == WORK
    assert wire.sent == []


def test_a_work_cached_here_reads_back_whole_under_a_non_utf8_locale(cache, wire):
    """Read in the locale's encoding, a UTF-8 cache fails to decode (ASCII)
    or decodes to mojibake (cp1252: "GrÃ¶ÃŸe"). The first is swallowed and
    becomes a network lookup the cache was there to save, which here has no
    reply and exits the driver. `encoding=None` survived.

    This process writes the cache through a real lookup first.
    """
    wire.replies = [(200, envelope(WORK))]
    assert C.fetch_work(GIVEN) == WORK
    assert wire.sent == [LOOKUP]

    out = run_under_ascii_locale(cache, "cache")
    assert out["sent"] == []
    assert out["work"] == WORK
