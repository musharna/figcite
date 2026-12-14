"""Once a response is on the wire, a failure does not send a second one.

`end_headers()` flushes the status line and headers to the socket; the body
goes in a separate `wfile.write`. A browser that drops a thumbnail request
mid-load (it does, on every page of cards it leaves) makes that second write
raise. Both handlers put their writes inside the `try` whose
`except Exception` answers 500, so the 500's status line was written onto a
connection that had already committed a 200: corrupt framing for any reader
still there, and a second exception out of the handler when the socket is
gone. Found by review of PR #111, whose `do_GET` catch-all copied `do_POST`'s.

Each test drives the real server and swaps the socket's writer for one that
refuses everything right after the first `end_headers()`, then reads what the
handler TRIED to write after the response was committed. The positive
controls in the same file are the case the catch-all exists for: a service
that fails before any byte is sent still gets a whole JSON 500.
"""

from __future__ import annotations

import json
import socket
import threading
from contextlib import contextmanager

import pytest

from figcite import service, web

PNG = b"\x89PNG\r\n\x1a\nnot-really-an-image"


class _GoneAfterHeaders:
    """What `wfile` becomes once the headers are out: every write fails, as it
    does when the peer has closed, and each attempt is recorded."""

    closed = False

    def __init__(self):
        self.attempts: list[bytes] = []

    def write(self, data):
        self.attempts.append(bytes(data))
        raise BrokenPipeError(32, "Broken pipe")

    def flush(self):
        pass

    def close(self):
        pass


@pytest.fixture
def client_leaves_after_headers(monkeypatch):
    """Patch the handler so the client is gone the moment headers are sent."""
    gone: list[_GoneAfterHeaders] = []
    real = web._Handler.end_headers

    def end_headers(self):
        real(self)  # the status line and headers reach the real socket
        if not isinstance(self.wfile, _GoneAfterHeaders):
            self.wfile = _GoneAfterHeaders()
            gone.append(self.wfile)

    monkeypatch.setattr(web._Handler, "end_headers", end_headers)
    return gone


@contextmanager
def _serving():
    srv = web.make_server(0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()


def _exchange(port, method, path, body=b""):
    """Every byte the server sent, until it closed the connection."""
    head = (
        f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n"
        f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
    )
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(head.encode() + body)
        data = b""
        try:
            while chunk := s.recv(65536):
                data += chunk
        except ConnectionResetError:
            pass
    return data


def test_get_writes_nothing_after_a_committed_200(monkeypatch, client_leaves_after_headers):
    monkeypatch.setattr(service, "thumbnail", lambda ref, max_px=480: (PNG, "image/png"))
    with _serving() as port:
        sent = _exchange(port, "GET", "/api/thumb?ref=staged:clip-1.png")

    assert sent.count(b"HTTP/1.0 ") == 1 and sent.startswith(b"HTTP/1.0 200 OK\r\n"), sent
    (gone,) = client_leaves_after_headers
    # The body was tried once, and nothing else: no 500 behind the 200.
    assert gone.attempts == [PNG]


def test_post_writes_nothing_after_a_committed_200(monkeypatch, client_leaves_after_headers):
    monkeypatch.setattr(service, "skip", lambda ref: None)
    with _serving() as port:
        sent = _exchange(port, "POST", "/api/skip", json.dumps({"ref": "staged:a.png"}).encode())

    assert sent.count(b"HTTP/1.0 ") == 1 and sent.startswith(b"HTTP/1.0 200 OK\r\n"), sent
    (gone,) = client_leaves_after_headers
    assert gone.attempts == [b'{"ok": true}']


def _answer(sent: bytes):
    head, _, body = sent.partition(b"\r\n\r\n")
    assert sent.count(b"HTTP/1.0 ") == 1, sent
    length = [h for h in head.split(b"\r\n") if h.lower().startswith(b"content-length:")]
    assert int(length[0].split(b":")[1]) == len(body), head
    return head.split(b"\r\n", 1)[0].decode(), json.loads(body)


def test_get_still_answers_a_service_failure_before_any_write(monkeypatch):
    """Positive control: the catch-all's own case, kept."""

    def broken(ref, max_px=480):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(service, "thumbnail", broken)
    with _serving() as port:
        sent = _exchange(port, "GET", "/api/thumb?ref=staged:clip-1.png")
    assert _answer(sent) == (
        "HTTP/1.0 500 Internal Server Error",
        {"error": "RuntimeError: disk on fire"},
    )


def test_post_still_answers_a_service_failure_before_any_write(monkeypatch):
    def broken(ref):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(service, "skip", broken)
    with _serving() as port:
        sent = _exchange(port, "POST", "/api/skip", json.dumps({"ref": "x"}).encode())
    assert _answer(sent) == (
        "HTTP/1.0 500 Internal Server Error",
        {"error": "RuntimeError: disk on fire"},
    )
