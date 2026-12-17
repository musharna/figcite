"""`figcite ui --port 80`: a browser names the default port by leaving it out.

RFC 9110 section 7.2 and RFC 6454 section 6.2 both drop the scheme's default
port, so a browser at `http://127.0.0.1:80/` sends `Host: 127.0.0.1` and
`Origin: http://127.0.0.1`. `_own_origins` only ever built `<name>:<port>`,
so on port 80 the page itself and every request from it were refused as a
forged Host: the UI could not be used at all. (Checked by hand in Chromium
against a server bound to port 80: `GET /` 403, `POST /api/skip` 403
"unrecognized Host".) On Windows, which figcite targets, any user may bind
port 80.

The bare spellings mean port 80 and nothing else: on any other port a Host
with no port names a different server, and is still refused.

The first test re-labels a server bound to a free port as port 80, which is
what `_own_origins` reads; the second binds port 80 for real where the host
allows it, and skips where it does not.
"""

from __future__ import annotations

import http.client
import json
import socket
import threading
from contextlib import contextmanager

import pytest

from figcite import service, web


@contextmanager
def serving(srv):
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


def exchange(port: int, method: str, path: str, host: str, origin: str | None = None):
    """One request with exactly this Host (and Origin); status and JSON or text back."""
    body = json.dumps({"ref": "r"}).encode() if method == "POST" else b""
    lines = [f"{method} {path} HTTP/1.1", f"Host: {host}", "Connection: close"]
    if origin is not None:
        lines.append(f"Origin: {origin}")
    if body:
        lines += ["Content-Type: application/json", f"Content-Length: {len(body)}"]
    with socket.create_connection(("127.0.0.1", port), timeout=15) as sock:
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode() + body)
        resp = http.client.HTTPResponse(sock, method=method)
        resp.begin()
        return resp.status, resp.read()


@pytest.fixture
def skips(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(service, "skip", calls.append)
    return calls


def _browser_at_port_80_is_served(port: int, skips: list[str]) -> None:
    """What a browser sends to `http://<name>:80/` and `http://<name>/`."""
    for name in ("127.0.0.1", "localhost", "LOCALHOST"):
        status, body = exchange(port, "GET", "/", host=name)
        assert status == 200, (name, body)
        assert body.startswith(b"<!doctype html>") or b"<html" in body[:200], name
        assert exchange(port, "POST", "/api/skip", host=name, origin=f"http://{name.lower()}") == (
            200,
            b'{"ok": true}',
        ), name
        # A client that writes the port out (curl, a typed Host) is still served.
        assert exchange(port, "POST", "/api/skip", host=f"{name}:80") == (200, b'{"ok": true}')
    assert skips == ["r"] * 6

    # Still refused: another name, another site's origin, and a different port
    # written out.
    forged = (403, b'{"error": "unrecognized Host"}')
    assert exchange(port, "GET", "/", host="evil.example") == forged
    assert exchange(port, "GET", "/", host="127.0.0.1:8080") == forged
    assert exchange(port, "POST", "/api/skip", host="127.0.0.1", origin="http://evil.example") == (
        403,
        b'{"error": "cross-origin request refused"}',
    )
    assert exchange(
        port, "POST", "/api/skip", host="127.0.0.1", origin="http://127.0.0.1:8080"
    ) == (
        403,
        b'{"error": "cross-origin request refused"}',
    )
    assert skips == ["r"] * 6


def test_on_port_80_the_spellings_without_a_port_are_this_server(skips):
    srv = web.make_server(0)
    srv.server_port = 80  # what _own_origins reads; the socket stays where it is
    with serving(srv) as port:
        _browser_at_port_80_is_served(port, skips)


def test_on_any_other_port_a_host_without_one_is_refused(skips):
    """A bare `127.0.0.1` means port 80: on this server's port it is another
    server's name, for the page and for a POST, and its Origin is foreign."""
    with serving(web.make_server(0)) as port:
        forged = (403, b'{"error": "unrecognized Host"}')
        for name in ("127.0.0.1", "localhost"):
            assert exchange(port, "GET", "/", host=name) == forged
            assert exchange(port, "POST", "/api/skip", host=name) == forged
            assert exchange(
                port, "POST", "/api/skip", host=f"{name}:{port}", origin=f"http://{name}"
            ) == (403, b'{"error": "cross-origin request refused"}')
        assert skips == []
        assert exchange(port, "POST", "/api/skip", host=f"127.0.0.1:{port}") == (
            200,
            b'{"ok": true}',
        )
        assert skips == ["r"]


def test_a_server_really_bound_to_port_80_serves_a_browser(skips):
    """The same, on the real port, where this host lets the test bind it."""
    try:
        srv = web.make_server(80)
    except OSError as e:  # unprivileged on Linux, or port 80 already taken
        pytest.skip(f"cannot bind port 80 here: {e}")
    with serving(srv) as port:
        assert port == 80
        _browser_at_port_80_is_served(port, skips)
