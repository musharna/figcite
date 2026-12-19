"""`web.serve`, compared whole: what it binds, prints, opens and returns.

Issue #19: the nightly mutation run left 24 of `serve`'s 32 mutants alive.
Its tests asked whether the busy-port message contained "8765" and "in use",
whether the return code was non-zero, and whether `serve_forever` ran, so any
other line of the message, the exit code 2, the address printed on a healthy
start, the port handed to `make_server`, both defaults, and the URL handed to
the browser all went unread. (`test_defaults_and_key_lists.py` reads the
defaults from the signature, which mutmut's trampoline copies from the
original, so a mutated default stays invisible to it.)

Nothing here opens a browser: `webbrowser.open` is replaced in every test
by a recorder. The busy-port case binds a real socket and lets the real
`make_server` refuse it.
"""

from __future__ import annotations

import socket
import webbrowser

import pytest

from figcite import web

BUSY = (
    "figcite ui: port {port} is already in use.\n"
    "  Another figcite ui may be running -- or, if you just stopped one, the\n"
    "  socket is still in TIME_WAIT and frees itself within about a minute.\n"
    "  figcite will not quietly move to another port: two servers writing one\n"
    "  manifest would corrupt it. Retry, or pass --port <n>.\n"
)


@pytest.fixture
def opened(monkeypatch):
    """Every URL handed to the browser; none is ever really opened."""
    urls: list[str] = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **kw: urls.append(url))
    return urls


class FakeServer:
    def __init__(self, bound_port: int) -> None:
        self.server_address = ("127.0.0.1", bound_port)
        self.served = 0
        self.closed = 0

    def serve_forever(self) -> None:
        self.served += 1

    def server_close(self) -> None:
        self.closed += 1


def test_serve_with_no_arguments_binds_8765_prints_it_and_opens_nothing(
    monkeypatch, capsys, opened
):
    asked: list[object] = []
    srv = FakeServer(8765)

    def make_server(port):
        asked.append(port)
        return srv

    monkeypatch.setattr(web, "make_server", make_server)

    assert web.serve() == 0
    assert asked == [8765]
    assert srv.served == 1
    assert srv.closed == 1
    assert opened == []
    assert capsys.readouterr() == ("figcite ui: http://127.0.0.1:8765\n", "")


def test_serve_prints_and_opens_the_port_actually_bound(monkeypatch, capsys, opened):
    """Port 0 asks the OS for one; the address printed and opened is the one
    the server got, not the one asked for."""
    asked: list[object] = []
    srv = FakeServer(54321)

    def make_server(port):
        asked.append(port)
        return srv

    monkeypatch.setattr(web, "make_server", make_server)

    assert web.serve(port=0, open_browser=True) == 0
    assert asked == [0]
    assert srv.served == 1
    assert srv.closed == 1
    assert opened == ["http://127.0.0.1:54321"]
    assert capsys.readouterr() == ("figcite ui: http://127.0.0.1:54321\n", "")


def test_a_busy_port_is_refused_with_the_whole_explanation_and_exit_2(monkeypatch, capsys, opened):
    """A port another socket holds is refused by the real `make_server`;
    `serve` says so in full on stderr, prints nothing on stdout, opens no
    browser and returns 2. A free port, through the same real `make_server`,
    is bound and served."""
    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    held.listen(1)
    busy = held.getsockname()[1]
    try:
        assert web.serve(port=busy, open_browser=True) == 2
    finally:
        held.close()
    assert capsys.readouterr() == ("", BUSY.format(port=busy))
    assert opened == []

    real = web.make_server
    made: list = []
    served: list[tuple] = []

    def make_server(port):
        srv = real(port)
        srv.serve_forever = lambda: served.append(srv.server_address)
        made.append(srv)
        return srv

    monkeypatch.setattr(web, "make_server", make_server)
    try:
        assert web.serve(port=0) == 0
    finally:
        for srv in made:
            srv.server_close()
    [(host, port)] = served
    assert host == "127.0.0.1" and port != 0
    assert capsys.readouterr() == (f"figcite ui: http://127.0.0.1:{port}\n", "")
    assert opened == []
