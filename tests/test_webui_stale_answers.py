"""A slow answer to an older question must never land under a newer one.

The Where-is and Deck screens each send one POST per click and paint whatever
comes back into one shared box. Two clicks with two different inputs put two
requests in flight, and nothing made the page drop the first one's answer when
it arrived second. On the Where-is screen that is the commonest case there is:
a crop takes ORB ~9s over the corpus while a whole figure answers from dhash
at once, so search the crop, change your mind, search the figure, and the
crop's "found in your corpus" is painted under the figure's path. The Deck
screen did the same with its headline counts and its table, and Apply then
writes the deck in the box, not the one the table described.

Two layers, as the rest of the webui tests: node runs the shipped script with
the answers delivered in an order the test writes down (CI runs it), and a
real Chromium drives the real server, whose slow route waits on an Event the
test releases only after the fast one has painted.
"""

from __future__ import annotations

import json
import threading

import pytest

from figcite import service, web
from tests.webui_js import NODE, run_checks

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

SLOW_MATCH = {
    "verdict": "match",
    "reason": "",
    "matches": [{"evidence": True, "source": "orb", "doi": "10.9/slow-crop", "score": 125}],
}
FAST_MISS = {"verdict": "no-match", "reason": "", "matches": []}


def _audit(path, pictures):
    return {
        "path": path,
        "kind": "pptx",
        "pictures": pictures,
        "tagged": 0,
        "unconfirmed": 0,
        "untagged_substantive": pictures,
        "rows": [
            {
                "ref": "",
                "location": f"{path} slide {i + 1}",
                "status": "no-source",
                "matched_by": "",
                "decorative": False,
                "citation": "",
                "reuse": "",
                "retracted": False,
                "source_kind": "",
                "duplicate_of": [],
            }
            for i in range(pictures)
        ],
    }


NODE_CHECKS = f"""
const SLOW_MATCH = {json.dumps(SLOW_MATCH)};
const FAST_MISS = {json.dumps(FAST_MISS)};
const AUDIT_SLOW = {json.dumps(_audit("slow.pptx", 7))};
const AUDIT_FAST = {json.dumps(_audit("fast.pptx", 1))};
__reply(__open("/api/pending")[0], 200, {{items: []}});
await __settle();

// ---- Where is: older search answered last
__el("#whereisref").value = "crop.png";
const w1 = lookupWhereis();
__el("#whereisref").value = "figure.png";
const w2 = lookupWhereis();
const [crop, figure] = __open("/api/whereis");
check("premise: both searches were sent, in click order",
  crop && figure && crop.body.ref === "crop.png" && figure.body.ref === "figure.png",
  JSON.stringify(__requests.map((r) => r.body)));
__reply(figure, 200, FAST_MISS);
await __settle();
check("positive control: the newer search's answer is painted",
  __el("#whereisresult").innerHTML.includes("not in your corpus"),
  __el("#whereisresult").innerHTML);
__reply(crop, 200, SLOW_MATCH);
await __settle(); await w1; await w2;
const shown = __el("#whereisresult").innerHTML;
check("a superseded search's answer is not painted over the newer one",
  !shown.includes("10.9/slow-crop") && shown.includes("not in your corpus"), shown);

// ---- Where is: an older search that FAILS last does not replace a newer answer
__el("#whereisref").value = "gone.png";
const w3 = lookupWhereis();
__el("#whereisref").value = "figure.png";
const w4 = lookupWhereis();
const [gone, again] = __open("/api/whereis");
__reply(again, 200, FAST_MISS);
await __settle();
__reply(gone, 400, {{error: "no such file gone.png"}});
await __settle(); await w3; await w4;
check("a superseded search's failure is not painted over the newer answer",
  !__el("#whereisresult").innerHTML.includes("COULD NOT SEARCH"),
  __el("#whereisresult").innerHTML);

// ---- Deck: older audit answered last
__el("#deckpath").value = "slow.pptx";
const a1 = auditDeck();
__el("#deckpath").value = "fast.pptx";
const a2 = auditDeck();
const [slow, fast] = __open("/api/audit");
__reply(fast, 200, AUDIT_FAST);
await __settle();
check("positive control: the newer audit's counts are painted",
  __el("#decksummary").textContent.startsWith("1 picture(s)"),
  __el("#decksummary").textContent);
__reply(slow, 200, AUDIT_SLOW);
await __settle(); await a1; await a2;
check("a superseded audit's counts are not painted over the newer one",
  __el("#decksummary").textContent.startsWith("1 picture(s)"),
  __el("#decksummary").textContent);
check("a superseded audit's rows are not painted over the newer table",
  __el("#deckrows").innerHTML.includes("fast.pptx slide 1")
    && !__el("#deckrows").innerHTML.includes("slow.pptx"),
  __el("#deckrows").innerHTML);

// ---- In order, one at a time: every answer still lands (nothing is dropped)
__el("#whereisref").value = "one.png";
const w5 = lookupWhereis();
__reply(__open("/api/whereis")[0], 200, SLOW_MATCH);
await __settle(); await w5;
check("a search that is the only one in flight is painted",
  __el("#whereisresult").innerHTML.includes("10.9/slow-crop"),
  __el("#whereisresult").innerHTML);
"""


def test_an_older_answer_never_replaces_a_newer_one(tmp_path):
    r = run_checks(tmp_path, NODE_CHECKS)
    assert r.returncode == 0, f"{r.stdout}\n{r.stderr}"


# ---------------------------------------------------------------- Chromium


def _real_page(monkeypatch):
    pytest.importorskip("playwright", reason="playwright is not installed")
    monkeypatch.setattr(service, "pending_items", lambda: [])


@pytest.fixture
def server():
    srv = web.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/"
    srv.shutdown()


def _browser_page(url):
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    p = sync_playwright().start()
    try:
        browser = p.chromium.launch()
    except PlaywrightError as e:  # pragma: no cover - env-dependent
        p.stop()
        pytest.skip(f"chromium is not installed: {e}")
    pg = browser.new_page()
    pg.goto(url, wait_until="load")
    pg.wait_for_selector("#pending", state="visible")
    return p, browser, pg


def test_in_a_real_browser_the_screen_shows_the_figure_in_the_box(server, monkeypatch):
    """The real server, the real page: the crop's search is held open on the
    server until the figure's answer is on screen, then released."""
    _real_page(monkeypatch)
    release = threading.Event()
    started = threading.Event()

    def whereis(ref):
        if ref == "crop.png":
            started.set()
            assert release.wait(30), "the test never released the slow search"
            return SLOW_MATCH
        return FAST_MISS

    monkeypatch.setattr(service, "whereis", whereis)
    p, browser, pg = _browser_page(server)
    try:
        pg.click("#tab-whereis")
        pg.fill("#whereisref", "crop.png")
        # The first search is started from the page's own function rather than
        # a click only so the test can hold its promise: awaiting it below is
        # what says the page has finished handling the slow answer, where
        # anything else would be a guess at how long that takes.
        pg.evaluate("() => { window.__slow = lookupWhereis(); }")
        assert started.wait(15), "premise: the slow search reached the server"
        pg.fill("#whereisref", "figure.png")
        pg.click("#whereis-btn")
        pg.wait_for_selector("#whereisresult .nosrc")
        assert "not in your corpus" in pg.inner_text("#whereisresult")

        release.set()
        pg.evaluate("() => window.__slow")

        assert pg.input_value("#whereisref") == "figure.png"
        shown = pg.inner_text("#whereisresult")
        assert "10.9/slow-crop" not in shown, shown
        assert "not in your corpus" in shown, shown
    finally:
        release.set()
        browser.close()
        p.stop()


def test_in_a_real_browser_the_audit_shown_is_the_deck_in_the_box(server, monkeypatch):
    _real_page(monkeypatch)
    release = threading.Event()
    started = threading.Event()

    def audit(path):
        if path == "slow.pptx":
            started.set()
            assert release.wait(30), "the test never released the slow audit"
            return _audit(path, 7)
        return _audit(path, 1)

    monkeypatch.setattr(service, "audit", audit)
    p, browser, pg = _browser_page(server)
    try:
        pg.click("#tab-deck")
        pg.fill("#deckpath", "slow.pptx")
        pg.evaluate("() => { window.__slow = auditDeck(); }")
        assert started.wait(15), "premise: the slow audit reached the server"
        pg.fill("#deckpath", "fast.pptx")
        pg.click("#deck-audit-btn")
        pg.wait_for_function(
            "document.querySelector('#decksummary').textContent.startsWith('1 picture')"
        )

        release.set()
        pg.evaluate("() => window.__slow")

        assert pg.inner_text("#decksummary").startswith("1 picture"), pg.inner_text("#decksummary")
        assert "slow.pptx" not in pg.inner_text("#deckrows")
    finally:
        release.set()
        browser.close()
        p.stop()
