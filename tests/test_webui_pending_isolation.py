"""One malformed pending item costs its own card, never the whole queue.

`loadPending()` built the list with `items.map(card).join("")` inside one
`try`, so anything `card()` could not render threw out of the `map`, and the
catch replaced EVERY card with "COULD NOT LOAD PENDING ITEMS". The loud
failure was right for a list that could not be fetched; for one item it hid
every capture that was fine, and with them the only buttons that could
confirm them.

The damaged item here is a staged capture whose file name holds a byte that
is not UTF-8, which a Linux file system allows. Python reads the name as a
lone surrogate, the real `/api/pending` serves it in the ref as `\\udcff`,
and `card()`'s `encodeURIComponent(item.ref)` throws URIError on it. (This
file first used a `null` among a capture's candidates; `service.pending_items`
has dropped non-dict candidates since a4b3cdd, so that no longer reaches the
page, and the premise check below said so.)

The items are real: three `.pending.json` files in a staging directory, read
by the real `clipboard.list_pending` and `service.pending_items`, served by
the real `/api/pending`. Node renders that reply with the page's own
`loadPending()`, and Chromium drives the same page and server end to end,
including the Skip button on the card that could not be shown.
"""

from __future__ import annotations

import json
import os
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


# The middle capture's name: `clip-2` and the byte 0xFF, as Python reads it.
BAD_STEM = os.fsdecode(b"clip-2\xff")
BAD_REF = f"staged:{BAD_STEM}.png"


@pytest.fixture
def staging(tmp_path, monkeypatch):
    """Three captures; the middle one's file name is not UTF-8."""
    d = tmp_path / "staging"
    d.mkdir()
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(d))
    for n, stem in ((1, "clip-1"), (2, BAD_STEM), (3, "clip-3")):
        png = d / f"{stem}.png"
        Image.new("RGB", (8, 8), "white").save(png)
        (d / f"{stem}.pending.json").write_text(
            json.dumps({"png": str(png), "capture": {"title": f"t{n}"}, "inference": GOOD}),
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
        BAD_REF,
        "staged:clip-3.png",
    ], "premise: the real service lists all three, the bad name as it reads it"
    assert chr(0xDCFF) in reply["items"][1]["ref"], "premise: the lone surrogate reaches the page"

    checks = f"""
__reply(__open("/api/pending")[0], 200, {json.dumps(reply)});
await __settle();
const html = __el("#pendinglist").innerHTML;
check("the queue as a whole still loads", !html.includes("COULD NOT LOAD PENDING ITEMS"), html);
check("positive control: the items before the bad one are shown, with their candidates",
  html.includes('data-ref="staged:clip-1.png"') && html.includes("A good paper"), html);
check("the items after the bad one are shown",
  html.includes('data-ref="staged:clip-3.png"'), html);
// The bad card alone: from its data-ref to the next card's class.
const at = html.indexOf({json.dumps(f'data-ref="{BAD_REF}"')});
const end = html.indexOf('class="card"', at);
const own = at < 0 ? "" : html.slice(at, end < 0 ? undefined : end);
check("the bad item says it could not be shown, naming it and why",
  own.includes("COULD NOT SHOW ITEM 1: URI malformed"), html);
check("the bad item keeps its ref, so its Skip button reaches it",
  own.includes("skip-btn"), html);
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
        # The bad ref is compared inside the page, spelled with a JS escape:
        # a lone surrogate does not survive the trip back to Python as text.
        is_bad = "(r) => r === 'staged:clip-2\\udcff.png'"
        refs = pg.eval_on_selector_all(
            "[data-ref]", f"els => els.map(e => ({is_bad})(e.dataset.ref) ? 'BAD' : e.dataset.ref)"
        )
        assert refs == ["staged:clip-1.png", "BAD", "staged:clip-3.png"]
        assert pg.is_visible('[data-ref="staged:clip-1.png"] .ok-btn')
        assert "COULD NOT SHOW ITEM 1" in pg.locator("#pendinglist .card").nth(1).inner_text()

        with pg.expect_response("**/api/skip") as skipped:
            pg.locator("#pendinglist .card").nth(1).locator(".skip-btn").click()
        assert skipped.value.ok, skipped.value.text()
        # Skipping moves an item to the back of the queue.
        pg.wait_for_function(
            f"({is_bad})([...document.querySelectorAll('[data-ref]')].at(-1).dataset.ref)"
        )
        browser.close()
