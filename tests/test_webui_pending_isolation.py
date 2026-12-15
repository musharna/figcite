"""One malformed pending item costs its own card, never the whole queue.

`loadPending()` built the list with `items.map(card).join("")` inside one
`try`, so anything `card()` could not render -- here a `null` among an item's
candidates, which `service.pending_items` passes through from the capture's
`.pending.json` as it does any list -- threw out of the `map`, and the catch
replaced EVERY card with "COULD NOT LOAD PENDING ITEMS". The loud failure was
right for a list that could not be fetched; for one item it hid every capture
that was fine, and with them the only buttons that could confirm them.

The items are real: three `.pending.json` files in a staging directory, read
by the real `clipboard.list_pending` and `service.pending_items`, served by
the real `/api/pending`. Node renders that reply with the page's own
`loadPending()`, and Chromium drives the same page and server end to end,
including the Skip button on the card that could not be shown.
"""

from __future__ import annotations

import json
import threading
import urllib.request

import pytest
from PIL import Image

from figcite import web
from tests.webui_js import NODE, run_checks

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

GOOD = {
    "kind": "clipboard-from-web",
    "doi": None,
    "doi_evidence": "title-derived candidates only",
    "grounded": False,
    "error": None,
    "candidates": [
        {"doi": "10.1/good", "score": 41.2, "title": "A good paper", "source": "crossref"}
    ],
}


@pytest.fixture
def staging(tmp_path, monkeypatch):
    """Three captures; the middle one's candidates hold a null."""
    d = tmp_path / "staging"
    d.mkdir()
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(d))
    for n, inf in ((1, GOOD), (2, {**GOOD, "candidates": [None]}), (3, GOOD)):
        png = d / f"clip-{n}.png"
        Image.new("RGB", (8, 8), "white").save(png)
        (d / f"clip-{n}.pending.json").write_text(
            json.dumps({"png": str(png), "capture": {"title": f"t{n}"}, "inference": inf}),
            encoding="utf-8",
        )
    return d


@pytest.fixture
def server():
    srv = web.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_one_bad_item_does_not_blank_the_queue(staging, server, tmp_path):
    with urllib.request.urlopen(server + "/api/pending", timeout=10) as r:
        reply = json.loads(r.read())
    assert [i["ref"] for i in reply["items"]] == [
        "staged:clip-1.png",
        "staged:clip-2.png",
        "staged:clip-3.png",
    ], "premise: the real service lists all three"
    assert reply["items"][1]["candidates"] == [None], "premise: the null reaches the page"

    checks = f"""
__reply(__open("/api/pending")[0], 200, {json.dumps(reply)});
await __settle();
const html = __el("#pendinglist").innerHTML;
check("the queue as a whole still loads", !html.includes("COULD NOT LOAD PENDING ITEMS"), html);
check("positive control: the items before the bad one are shown, with their candidates",
  html.includes('data-ref="staged:clip-1.png"') && html.includes("A good paper"), html);
check("the items after the bad one are shown",
  html.includes('data-ref="staged:clip-3.png"'), html);
check("the bad item says it could not be shown, naming it",
  /class="fail"[^>]*>COULD NOT SHOW ITEM 1:/.test(html), html);
check("the bad item keeps its ref, so its Skip button reaches it",
  /data-ref="staged:clip-2.png"[\\s\\S]*?skip-btn/.test(html), html);
check("one card per item", (html.match(/data-ref=/g) || []).length === 3, html);

// The list-level failure is still loud when the LIST cannot be had.
loadPending();
__reply(__open("/api/pending")[0], 500, {{error: "RuntimeError: manifest unreadable"}});
await __settle();
check("a list that cannot be fetched still says so",
  __el("#pendinglist").innerHTML.includes("COULD NOT LOAD PENDING ITEMS: RuntimeError"),
  __el("#pendinglist").innerHTML);
"""
    r = run_checks(tmp_path, checks)
    assert r.returncode == 0, f"{r.stdout}\n{r.stderr}"


def test_in_a_real_browser_the_bad_card_can_be_skipped(staging, server):
    pytest.importorskip("playwright", reason="playwright is not installed")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except PlaywrightError as e:  # pragma: no cover - env-dependent
            pytest.skip(f"chromium is not installed: {e}")
        pg = browser.new_page()
        pg.goto(server + "/", wait_until="load")
        pg.wait_for_selector('[data-ref="staged:clip-3.png"]')
        refs = pg.eval_on_selector_all("[data-ref]", "els => els.map(e => e.dataset.ref)")
        assert refs == ["staged:clip-1.png", "staged:clip-2.png", "staged:clip-3.png"]
        assert pg.is_visible('[data-ref="staged:clip-1.png"] .ok-btn')

        with pg.expect_response("**/api/skip") as skipped:
            pg.click('[data-ref="staged:clip-2.png"] .skip-btn')
        assert skipped.value.ok, skipped.value.text()
        # Skipping moves an item to the back of the queue.
        pg.wait_for_function(
            "[...document.querySelectorAll('[data-ref]')].at(-1).dataset.ref"
            " === 'staged:clip-2.png'"
        )
        browser.close()
