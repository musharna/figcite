"""`web._Handler._host_ok` and `do_GET`, compared whole over a real socket.

Issue #19: the nightly mutation run left 22 of `do_GET`'s 101 mutants alive
and 5 of `_host_ok`'s 10. Their tests read a status code, a substring of the
error or one header by a case-insensitive lookup, so the refusal of a forged
Host could lose its `error` key, the root page could go out with no
Content-Type, and a thumbnail's error could read "XXunknown refXX", with the
suite green. No test sent a request with no Host header at all, which is what
`_host_ok`'s "" default is for.

Every exchange here is raw bytes over a real socket to a real server, read
back with the standard library's own HTTP parser. Each reply is compared
whole: status, reason, the headers this module writes, as written (only the
standard library's `Server` and `Date` are left out), and the body byte for
byte. Where a route hands off to the service, the stand-in records what it was
handed.

Every test that expects a refusal also makes, in the same test and to the same
server, a request that succeeds.
"""

from __future__ import annotations

import http
import http.client
import json
import socket
import threading
from typing import Any, NamedTuple

import pytest

from figcite import service, web


class Reply(NamedTuple):
    status: int
    reason: str
    headers: list[tuple[str, str]]  # in order and as written, without Server and Date
    body: bytes


def answer(status: int, obj: Any) -> Reply:
    """The reply `_Handler._json(obj, status)` writes."""
    body = json.dumps(obj).encode()
    return Reply(
        status,
        http.HTTPStatus(status).phrase,
        [("Content-Type", "application/json"), ("Content-Length", str(len(body)))],
        body,
    )


FORGED = answer(403, {"error": "unrecognized Host"})


def exchange(port: int, raw: bytes, method: str = "GET") -> Reply:
    with socket.create_connection(("127.0.0.1", port), timeout=15) as sock:
        sock.sendall(raw)
        resp = http.client.HTTPResponse(sock, method=method)
        try:
            resp.begin()
        except http.client.RemoteDisconnected:
            pytest.fail("the server closed the connection without a reply")
        body = resp.read()
        headers = [(k, v) for k, v in resp.getheaders() if k not in ("Server", "Date")]
        return Reply(resp.status, resp.reason, headers, body)


def get(port: int, path: str, host: str | None = "", version: str = "1.1") -> Reply:
    """A GET, byte for byte. `host=""` is this server's own; None sends none."""
    lines = [f"GET {path} HTTP/{version}"]
    if host is not None:
        lines.append(f"Host: {host or f'127.0.0.1:{port}'}")
    lines.append("Connection: close")
    return exchange(port, ("\r\n".join(lines) + "\r\n\r\n").encode())


def post_without_host(port: int, path: str, body: bytes) -> Reply:
    raw = (
        f"POST {path} HTTP/1.0\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    ).encode() + body
    return exchange(port, raw, method="POST")


@pytest.fixture
def port():
    srv = web.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


# --- _host_ok ----------------------------------------------------------------


def test_a_request_with_no_host_header_is_refused_whole(port, monkeypatch):
    """HTTP/1.0 lets a client leave Host out. No Host names neither of this
    server's own spellings, so it is refused like a forged one, with an
    answer rather than a dropped connection, on GET and on POST. The same
    requests with this server's Host go through."""
    skipped = []
    monkeypatch.setattr(service, "skip", lambda ref: skipped.append(ref))
    monkeypatch.setattr(service, "pending_items", lambda: [])

    assert get(port, "/api/pending", host=None, version="1.0") == FORGED
    assert post_without_host(port, "/api/skip", b'{"ref": "r"}') == FORGED
    assert skipped == []

    assert get(port, "/api/pending") == answer(200, {"items": []})
    assert get(port, "/api/pending", host=f"LocalHost:{port}", version="1.0") == answer(
        200, {"items": []}
    )
