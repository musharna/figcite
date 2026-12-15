"""`figcite.crossref` on the inputs its other tests never sent.

Each test here was seen to fail on the code before its fix, for the reason
its docstring gives, and carries a positive control: the ordinary input
beside the edge one, through the same call, still answered as before.

The network is replaced at `requests`' transport adapter, as in
`test_fetch_work_contract.py`, so the real `requests` stack builds every URL
and the test reads it as it would leave this machine. Nothing leaves:
conftest refuses sockets besides. The works are written by hand in the shape
of a CrossRef work; 10.5555 is CrossRef's example prefix.
"""

from __future__ import annotations

import http
import json
from typing import Any

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import crossref as C


class Unexpected(BaseException):
    """A request no test queued a reply for. A BaseException, so no
    `except Exception` in the code under test can turn it into an answer."""


class Wire:
    """The network as `requests`' transport adapter meets it: each request's
    URL is recorded, then answered with the next queued reply, either
    `(status, body, headers)` or an exception to raise. A `body` that is
    `bytes` is sent as it is; anything else is sent as JSON."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.replies: list[Any] = []

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        self.sent.append(request.url or "")
        if not self.replies:
            raise Unexpected(f"no reply queued for {request.method} {request.url}")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        status, body, headers = reply
        response = requests.Response()
        response.status_code = status
        response.reason = http.HTTPStatus(status).phrase
        response.headers.update(headers)
        if isinstance(body, bytes):
            response._content = body
        else:
            response.headers["Content-Type"] = "application/json"
            response._content = json.dumps(body, ensure_ascii=False).encode("utf-8")
        response.encoding = "utf-8"
        response.url = request.url or ""
        response.request = request
        return response


@pytest.fixture
def wire(monkeypatch, tmp_path):
    """A network that answers only what the test queued, an empty cache of
    the test's own, and no spacing between requests (`throttled_get`'s
    spacing is tested below on a stand-in clock)."""
    w = Wire()

    def send(adapter, request, **kwargs):
        return w.send(request, **kwargs)

    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setattr(C, "CACHE", tmp_path / "crossref")
    monkeypatch.setattr(C, "_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(C, "_last_call", 0.0)
    return w


class Clock:
    """`crossref.time`: a monotonic clock that moves only when something
    sleeps, so every wait is an exact number. `time.sleep` itself refuses a
    NaN, and so does this one, with the same error."""

    def __init__(self, now: float) -> None:
        self.now = now
        self.naps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        if seconds != seconds:
            raise ValueError("Invalid value NaN (not a number)")
        self.naps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    c = Clock(100.0)
    monkeypatch.setattr(C, "time", c)
    monkeypatch.setattr(C, "_MIN_INTERVAL", 1.05)
    monkeypatch.setattr(C, "_last_call", 0.0)
    return c


WORKS = "https://api.crossref.org/works"


def work(doi: str, title: str = "Badgers") -> dict[str, Any]:
    return {"DOI": doi.lower(), "title": [title], "type": "journal-article"}


def envelope(message: Any) -> dict[str, Any]:
    return {"status": "ok", "message-type": "work", "message": message}


# ------------------------------------------------------------ throttled_get


@pytest.mark.parametrize("retry_after", ["nan", "NaN", "-nan"])
def test_a_retry_after_that_is_not_a_number_backs_off_the_default_two_seconds(
    wire, clock, retry_after
):
    """`float("nan")` parses, so a `Retry-After: nan` passed the ValueError
    guard meant for a header that is not a number, and `min(max(nan, 1.0),
    15.0)` is still nan: `time.sleep(nan)` raised ValueError out of
    `throttled_get`, and every lookup behind a proxy that sends it failed
    with "Invalid value NaN (not a number)".

    It is a header that is not a number, and backs off the 2 s the code
    gives any such header. Positive control in the same test: `Retry-After:
    3` still backs off 3 s.
    """
    wire.replies = [
        (429, b"{}", {"retry-after": retry_after}),
        (200, b"{}", {}),
        (429, b"{}", {"retry-after": "3"}),
        (200, b"{}", {}),
    ]

    assert C.throttled_get(f"{WORKS}/10.5555/a").status_code == 200
    assert clock.naps == [2.0]

    clock.now += 10  # past the spacing, so the only nap is the back-off
    assert C.throttled_get(f"{WORKS}/10.5555/a").status_code == 200
    assert clock.naps == [2.0, 3.0]
    assert wire.sent == [f"{WORKS}/10.5555/a"] * 4


def test_two_threads_asking_at_once_are_still_spaced_by_the_minimum_interval(monkeypatch):
    """`figcite ui` serves on a `ThreadingHTTPServer`, and its confirm route
    reaches CrossRef with no lock (web.py, round-4 I1), so two lookups can
    run at once. `throttled_get` read `_last_call`, slept, sent, and only
    then wrote `_last_call`: a check-then-act on a module global. Both
    threads read the old value, neither slept, and the two requests left
    together, the burst the spacing exists to prevent ("every 429 would read
    as 'no DOI'").

    Real threads, the real clock, and a request that takes 50 ms to answer:
    the assertion is only a lower bound on the gap between the two sends,
    which no slow host can break. Positive control in the same test: both
    requests are sent and both answered.
    """
    import threading
    import time

    interval = 0.3
    monkeypatch.setattr(C, "_MIN_INTERVAL", interval)
    monkeypatch.setattr(C, "_last_call", 0.0)
    sent_at: list[float] = []

    def send(adapter, request, **kwargs):
        sent_at.append(time.monotonic())
        time.sleep(0.05)  # the request's own round trip, not a wait for state
        response = requests.Response()
        response.status_code = 200
        response._content = b"{}"
        response.request = request
        return response

    monkeypatch.setattr(HTTPAdapter, "send", send)
    start = threading.Barrier(2)
    codes: list[int] = []

    def ask() -> None:
        start.wait()
        codes.append(C.throttled_get(f"{WORKS}/10.5555/a").status_code)

    threads = [threading.Thread(target=ask) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert codes == [200, 200]
    assert len(sent_at) == 2
    assert sent_at[1] - sent_at[0] >= interval, (
        f"two requests left {sent_at[1] - sent_at[0]:.3f}s apart"
    )


def test_a_request_that_raised_still_counts_toward_the_spacing(wire, clock):
    """`_last_call` was written only after `requests.get` returned, so a
    request that timed out (which CrossRef may well have received) left the
    clock where it was, and the next call went out at once. `url_to_doi`
    tries its candidates back to back, so a timeout on one sent the next
    with no spacing at all.

    The stand-in clock does not move during the failed request, so the next
    call must nap the whole interval. Positive control in the same test: a
    call made after the interval has passed naps nothing.
    """
    wire.replies = [requests.ConnectTimeout("timed out"), (200, b"{}", {}), (200, b"{}", {})]

    with pytest.raises(requests.ConnectTimeout):
        C.throttled_get(f"{WORKS}/10.5555/a")
    assert clock.naps == []

    assert C.throttled_get(f"{WORKS}/10.5555/b").status_code == 200
    assert clock.naps == [1.05]

    clock.now += 5
    assert C.throttled_get(f"{WORKS}/10.5555/c").status_code == 200
    assert clock.naps == [1.05]
    assert wire.sent == [f"{WORKS}/10.5555/{x}" for x in "abc"]
