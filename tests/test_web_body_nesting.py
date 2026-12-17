"""A request body nested past the parser's depth limit is the client's 400.

`json.loads` reports almost every malformed body as a ValueError
(`JSONDecodeError`, `UnicodeDecodeError`), which `do_POST` answers 400. Its
one other failure is RecursionError, for arrays or objects nested past the
interpreter's recursion limit, and a body far inside MAX_BODY reaches it. That
was answered 500 "RecursionError: maximum recursion depth exceeded ...": the
server's fault, for a request no route could ever have accepted.
"""

from __future__ import annotations

import http.client
import json
import socket
import threading

import pytest

from figcite import service, web


@pytest.fixture
def port():
    srv = web.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


def post_raw(port: int, path: str, body: bytes):
    head = (
        f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        f"Content-Type: application/json\r\nConnection: close\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    ).encode()
    with socket.create_connection(("127.0.0.1", port), timeout=30) as sock:
        sock.sendall(head + body)
        resp = http.client.HTTPResponse(sock, method="POST")
        resp.begin()
        return resp.status, json.loads(resp.read())


@pytest.mark.parametrize("brackets", [(b"[", b"]"), (b'{"a":', b"}")])
def test_a_body_nested_too_deeply_to_parse_is_a_400_not_a_500(port, monkeypatch, brackets):
    """Arrays or objects, 200,000 deep: refused as malformed, and the service
    is never called. The same field nested three levels is parsed, and
    refused for its type; the field as a string is skipped."""
    calls: list[str] = []
    monkeypatch.setattr(service, "skip", calls.append)
    depth = 200_000
    deep = b'{"ref": ' + brackets[0] * depth + b"0" + brackets[1] * depth + b"}"
    assert len(deep) < web.MAX_BODY

    assert post_raw(port, "/api/skip", deep) == (
        400,
        {"error": "request body is nested too deeply to parse"},
    )
    assert post_raw(port, "/api/skip", b'{"ref": [[[]]]}') == (
        400,
        {"error": "field 'ref' must be a string, not array"},
    )
    assert calls == []
    assert post_raw(port, "/api/skip", b'{"ref": "r"}') == (200, {"ok": True})
    assert calls == ["r"]
