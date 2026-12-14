"""The UI page refuses to be framed by another site, driven by a real browser.

`figcite ui` serves a page whose buttons write to the library and the
manifest with one click ("Confirm", "This is mine", "Skip", "Apply"). The
server's `Origin` check stops a foreign page from POSTing to it directly, but
a foreign page could still load the UI inside an `<iframe>`: the requests the
framed page makes are then same-origin, so that check passes, and a click the
user believes lands on the foreign page can land on a button underneath.

The browser is what enforces `X-Frame-Options` and `frame-ancestors`, so the
check here is a real Chromium loading a page from a second origin that frames
the UI. Skipped when playwright or its browser is not installed, as in
`test_webui_whereis_browser.py`. The header contract itself is pinned without
a browser in `test_web_get_contract.py`.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from figcite import service, web

pytest.importorskip("playwright", reason="playwright is not installed")

from playwright.sync_api import Error as PlaywrightError  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402


def _serve(server: ThreadingHTTPServer):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


def _framing_site(target: str) -> ThreadingHTTPServer:
    """A server on another port (so another origin) whose page frames `target`.

    The iframe's `load` event is recorded on the parent, so the test waits for
    the frame to have finished loading, whatever it ended up showing.
    """
    html = (
        "<!doctype html><title>elsewhere</title>"
        f'<iframe id="f" src="{target}" width="800" height="600"'
        ' onload="window.__frameLoaded = true"></iframe>'
    ).encode()

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

        def log_message(self, format, *args):  # noqa: A002 - matches base signature
            pass

    return ThreadingHTTPServer(("127.0.0.1", 0), Page)


@pytest.fixture
def browser():
    with sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except PlaywrightError as e:  # pragma: no cover - env-dependent
            pytest.skip(f"chromium is not installed: {e}")
        yield b
        b.close()


def test_another_site_cannot_frame_the_ui_and_the_ui_still_opens_on_its_own(browser, monkeypatch):
    """Framed by a page from another origin, the UI does not render: the
    frame holds no `#pending` section to click. Opened directly, the same
    server's page renders that section and is visible."""
    monkeypatch.setattr(service, "pending_items", lambda: [])
    ui = web.make_server(0)
    ui_port = _serve(ui)
    ui_url = f"http://127.0.0.1:{ui_port}/"
    other = _framing_site(ui_url)
    other_port = _serve(other)
    assert other_port != ui_port  # premise: two origins
    try:
        pg = browser.new_page()

        # Positive control: the UI itself, as the user opens it.
        pg.goto(ui_url, wait_until="load")
        pg.wait_for_selector("#pending", state="visible", timeout=30_000)

        # The same UI, framed by another origin.
        pg.goto(f"http://127.0.0.1:{other_port}/", wait_until="load")
        pg.wait_for_function("() => window.__frameLoaded === true", timeout=30_000)
        (frame,) = pg.main_frame.child_frames
        rendered = frame.evaluate("() => document.getElementById('pending') !== null")
        assert not rendered, f"the UI rendered inside a foreign frame ({frame.url})"
    finally:
        other.shutdown()
        other.server_close()
        ui.shutdown()
        ui.server_close()
