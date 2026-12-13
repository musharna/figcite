"""`crossref.throttled_get`, compared whole: each request it sends, each wait, each answer.

Issue #19: the nightly mutation run left 12 of this function's 51 mutants
alive. Its tests (`test_outage_and_format_dispatch.py`,
`test_citation_formatting.py`) replaced `requests.get` with a stand-in that
took any arguments and counted calls, and asked whether a 429 was retried and
whether some nap happened. So nothing read:

- the timeout a call that names none is sent with (a default of None, which
  lets a hung CrossRef socket hang the watcher, survived);
- the retry itself: its address, its timeout, its headers and parameters all
  survived being dropped, so the second request after a 429 could go out as
  a bare `python-requests` call to nowhere;
- the back-off when CrossRef sends no `retry-after` (a default of None made
  every such 429 a TypeError) or one that is not a number (the 2 s fallback);
- the floor and the ceiling on the back-off (1 s and 15 s);
- the time of the retry being recorded, so the next call keeps its distance
  (recording None made the next call a TypeError).

So the network is replaced at `requests`' transport adapter, one layer below
`requests.get`, as in `test_fetch_work_contract.py`: the real `requests`
stack builds each request from what `throttled_get` hands it. The clock is a
stand-in for `crossref.time` alone, which moves only when the function sleeps
or a request is sent, so every wait is an exact number. Nothing leaves: the
adapter answers from a queue, and conftest blocks sockets besides.
"""

from __future__ import annotations

import http
from typing import Any, NamedTuple
from urllib.parse import parse_qsl, urlsplit

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import crossref as C

WORK_URL = "https://api.crossref.org/works/10.5555/badger.2021"
SEARCH_URL = "https://api.crossref.org/works"
# Each request takes this long on the stand-in clock. A quarter is exact in
# binary, so every sum below is exact too.
TRIP = 0.25
START = 100.0


class Sent(NamedTuple):
    """One request, as it would go out, and when."""

    at: float
    method: str
    endpoint: str
    query: dict[str, str]
    user_agent: str | None
    timeout: Any


class Unexpected(BaseException):
    """A request no test queued a reply for."""


class Clock:
    """`crossref.time`: a monotonic clock that moves only when something waits."""

    def __init__(self, now: float) -> None:
        self.now = now
        self.naps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.naps.append(seconds)
        self.now += seconds


class Wire:
    """The network, as `requests`' transport adapter meets it."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.sent: list[Sent] = []
        self.replies: list[tuple[int, dict[str, str]]] = []

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        parts = urlsplit(request.url or "")
        self.sent.append(
            Sent(
                self.clock.now,
                request.method or "",
                f"{parts.scheme}://{parts.netloc}{parts.path}",
                dict(parse_qsl(parts.query, keep_blank_values=True)),
                request.headers.get("User-Agent"),
                kwargs.get("timeout"),
            )
        )
        self.clock.now += TRIP
        if not self.replies:
            raise Unexpected(f"no reply queued for {request.method} {request.url}")
        status, headers = self.replies.pop(0)
        response = requests.Response()
        response.status_code = status
        response.reason = http.HTTPStatus(status).phrase
        response.headers.update(headers)
        response._content = b"{}"
        response.url = request.url or ""
        response.request = request
        return response


@pytest.fixture
def clock(monkeypatch):
    c = Clock(START)
    monkeypatch.setattr(C, "time", c)
    # The last call was long ago: the first request goes out at once.
    monkeypatch.setattr(C, "_last_call", 0.0)
    monkeypatch.setattr(C, "_MIN_INTERVAL", 1.05)
    return c


@pytest.fixture
def wire(monkeypatch, clock):
    w = Wire(clock)

    def send(adapter, request, **kwargs):
        return w.send(request, **kwargs)

    monkeypatch.setattr(HTTPAdapter, "send", send)
    return w


def lookup(at: float, *, timeout: Any = C.TIMEOUT, ua: str | None = C.UA) -> Sent:
    return Sent(at, "GET", WORK_URL, {}, ua, timeout)


def default_ua() -> str:
    return requests.utils.default_user_agent()


# ---------------------------------------------------------------- one request


def test_a_call_that_names_no_timeout_is_sent_with_figcites_timeout(wire, clock):
    """A hung CrossRef socket must not hang the watcher, so a caller that
    names no timeout gets `TIMEOUT` (25 s), not requests' "wait forever".
    And one that names its own gets its own."""
    wire.replies = [(200, {}), (200, {})]

    assert C.throttled_get(WORK_URL).status_code == 200
    assert C.throttled_get(WORK_URL, timeout=3).status_code == 200

    assert wire.sent == [
        lookup(START, timeout=25, ua=default_ua()),
        # 1.05 s after the first came back, not after it was sent.
        lookup(START + TRIP + 1.05, timeout=3, ua=default_ua()),
    ]
    assert clock.naps == [1.05]
    assert C._last_call == START + TRIP + 1.05 + TRIP


# ---------------------------------------------------------------- the retry


def test_a_429_is_retried_once_as_the_same_request_after_the_wait_it_asks_for(wire, clock):
    """The retry is the request that was throttled, sent again whole: the
    same address, query, headers and timeout. Each of those survived being
    dropped from the second `requests.get`, so a throttled search came back
    as a 404 from `None` or as a bare `python-requests` call that CrossRef
    files in its anonymous pool."""
    wire.replies = [(429, {"retry-after": "3"}), (200, {})]

    r = C.throttled_get(
        SEARCH_URL,
        params={"query.bibliographic": "badgers", "rows": 5},
        headers={"User-Agent": C.UA},
        timeout=7,
    )

    assert r.status_code == 200
    asked = {"query.bibliographic": "badgers", "rows": "5"}
    assert wire.sent == [
        Sent(START, "GET", SEARCH_URL, asked, C.UA, 7),
        Sent(START + TRIP + 3.0, "GET", SEARCH_URL, asked, C.UA, 7),
    ]
    assert clock.naps == [3.0]


def test_a_retry_with_no_timeout_named_keeps_figcites_timeout(wire, clock):
    """The default timeout reaches the retry too, not only the first try."""
    wire.replies = [(429, {"retry-after": "2"}), (200, {})]

    assert C.throttled_get(WORK_URL, headers={"User-Agent": C.UA}).status_code == 200

    assert wire.sent == [lookup(START), lookup(START + TRIP + 2.0)]


def test_the_retry_is_the_last_call_so_the_next_one_keeps_its_distance(wire, clock):
    """After a retry, the time of the retry is the time of the last call.

    Recording None there made the next call a TypeError; recording the first
    try's time would let the next call go out early. So the next call waits
    the whole interval, counted from the retry's answer.
    """
    wire.replies = [(429, {"retry-after": "3"}), (200, {}), (200, {})]

    C.throttled_get(WORK_URL, headers={"User-Agent": C.UA})
    after_retry = START + TRIP + 3.0 + TRIP
    assert C._last_call == after_retry

    assert C.throttled_get(WORK_URL, headers={"User-Agent": C.UA}).status_code == 200
    assert clock.naps == [3.0, 1.05]
    assert wire.sent == [
        lookup(START),
        lookup(START + TRIP + 3.0),
        lookup(after_retry + 1.05),
    ]


# ---------------------------------------------------------------- the back-off


@pytest.mark.parametrize(
    "headers,nap",
    [
        ({}, 2.0),  # CrossRef sends none: two seconds
        ({"retry-after": "Wed, 21 Oct 2015 07:28:00 GMT"}, 2.0),  # not a number: two seconds
        ({"retry-after": "0"}, 1.0),  # never less than a second
        ({"retry-after": "1"}, 1.0),
        ({"retry-after": "1.5"}, 1.5),
        ({"retry-after": "15"}, 15.0),
        ({"retry-after": "100"}, 15.0),  # never more than fifteen
    ],
    ids=["absent", "http-date", "0", "1", "1.5", "15", "100"],
)
def test_the_back_off_is_what_crossref_asks_for_between_one_and_fifteen_seconds(
    wire, clock, headers, nap
):
    """The wait after a 429, exactly.

    With no `retry-after`, a default of None made the 429 a TypeError, and a
    default of 3 waited a second longer than CrossRef's own one-call-a-second
    limit needs. A header that is not a number (an HTTP date is a legal
    form) falls back to two seconds; a fallback of three survived. A floor of
    two and a ceiling of sixteen survived too. Each row's retry also answers,
    so the function's result is the retry's.
    """
    wire.replies = [(429, headers), (200, {})]

    r = C.throttled_get(WORK_URL, headers={"User-Agent": C.UA})

    assert r.status_code == 200
    assert clock.naps == [nap]
    assert wire.sent == [lookup(START), lookup(START + TRIP + nap)]
