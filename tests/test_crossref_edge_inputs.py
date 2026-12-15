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
