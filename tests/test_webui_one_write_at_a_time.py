"""One click is one write: a second click while the first is out sends nothing.

`/api/confirm` reaches CrossRef and can take a minute (a 25s timeout plus a
429 retry), and nothing on the card changed while it did: the buttons stayed
live. A second click -- the natural response to a button that seems to do
nothing -- sent a second confirm. The first filed the capture; the second, a
minute later, was told "no pending item", and the page put that up as an
alert, so the user was told their confirm had failed when it had worked. Apply
with "overwrite" ticked did the same with two writers at one output file.

The positive controls are in the same checks: the first click is sent, and
after an answer -- success or failure -- the next click is sent again, so a
failed confirm can be retried without reloading the page.
"""

from __future__ import annotations

import threading

import pytest

from figcite import service, web
from tests.webui_js import NODE, run_checks

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

CONFIRMED = {
    "ok": True,
    "citation": "This work",
    "retracted": False,
    "license_url": "",
    "reuse": "unknown",
    "path": "/lib/fig.png",
    "sha256": "ab" * 32,
}

NODE_CHECKS = r"""
// A card as the delegated listeners see one: its ref, its DOI box, and its
// three buttons, whose `disabled` the page may set.
function fakeCard(ref, typed = "") {
  const buttons = ["ok-btn", "own-work-btn", "skip-btn"].map((cls) => ({cls, disabled: false}));
  return {
    dataset: {ref, grounded: "0"},
    buttons,
    querySelector(sel) {
      if (sel === ".doi-input") return {value: typed};
      if (sel === ".ok-btn") return buttons[0];
      return null;
    },
    querySelectorAll(sel) { return sel === "button" ? buttons : []; },
  };
}
const clickOn = (card, cls) => Promise.all(__el("#pending").listeners.click.map(
  (fn) => fn({target: {classList: {contains: (c) => c === cls}, closest: () => card}})));
const sent = (url) => __requests.filter((r) => r.url === url).length;

__reply(__open("/api/pending")[0], 200, {items: []});
await __settle();

for (const [cls, url, typed, ok] of [
  ["own-work-btn", "/api/confirm", "", CONFIRMED],
  ["ok-btn", "/api/confirm", "10.1/typed", CONFIRMED],
  ["skip-btn", "/api/skip", "", {ok: true}],
]) {
  const before = sent(url);
  const c = fakeCard(`staged:${cls}.png`, typed);
  const first = clickOn(c, cls);
  await __settle();
  check(`${cls}: positive control, the first click is sent`, sent(url) === before + 1,
    sent(url) - before);
  check(`${cls}: the card's buttons are disabled while its write is out`,
    c.buttons.every((b) => b.disabled), JSON.stringify(c.buttons));
  const second = clickOn(c, cls);
  await __settle();
  check(`${cls}: a second click while the first is out sends nothing`,
    sent(url) === before + 1, `${sent(url) - before} requests`);

  __reply(__open(url)[0], 200, ok);
  await __settle();
  __reply(__open("/api/pending")[0], 200, {items: []});
  await __settle(); await first; await second;
  check(`${cls}: the answered write leaves no alert`, __alerts.length === 0,
    JSON.stringify(__alerts));
  check(`${cls}: once answered, the buttons are live again`,
    c.buttons.every((b) => !b.disabled), JSON.stringify(c.buttons));
}

// A failed write releases the item: the user can read the reason and retry.
const retryCard = fakeCard("staged:retry.png");
const before = sent("/api/confirm");
const failed = clickOn(retryCard, "own-work-btn");
await __settle();
__reply(__open("/api/confirm")[0], 502, {error: "CrossRef unreachable"});
await __settle(); await failed;
check("a failed write is shown to the user",
  __alerts.at(-1) === "CrossRef unreachable", JSON.stringify(__alerts));
check("a failed write leaves the buttons as they were",
  retryCard.buttons.every((b) => !b.disabled), JSON.stringify(retryCard.buttons));
const retry = clickOn(retryCard, "own-work-btn");
await __settle();
check("after a failed write, the next click is sent", sent("/api/confirm") === before + 2,
  sent("/api/confirm") - before);
__reply(__open("/api/confirm")[0], 200, CONFIRMED);
await __settle();
__reply(__open("/api/pending")[0], 200, {items: []});
await __settle(); await retry;

// A request that never reached the server is not an HTTP error, so post() has
// not alerted it; it must still be shown, not left for the console.
const unreachable = fakeCard("staged:offline.png");
const alerts = __alerts.length;
const lost = clickOn(unreachable, "skip-btn");
await __settle();
__open("/api/skip")[0].resolve(Promise.reject(new TypeError("Failed to fetch")));
__open("/api/skip")[0].done = true;
await __settle(); await lost;
check("a request that never reached the server is shown",
  __alerts.length === alerts + 1 && __alerts.at(-1).includes("Failed to fetch"),
  JSON.stringify(__alerts));

// Apply: one writer at the output file.
__el("#deckpath").value = "talk.pptx";
__el("#deckforce").checked = true;
const deckClick = (id) => Promise.all(__el("#deck").listeners.click.map(
  (fn) => fn({target: {id}})));
const a1 = deckClick("deck-apply-btn");
await __settle();
const a2 = deckClick("deck-apply-btn");
await __settle();
check("positive control: Apply is sent", sent("/api/apply") >= 1, sent("/api/apply"));
check("a second Apply while the first is out sends nothing", sent("/api/apply") === 1,
  `${sent("/api/apply")} requests`);
check("Apply's button is disabled while it is out", __el("#deck-apply-btn").disabled === true);
__reply(__open("/api/apply")[0], 200, {out: "talk.cited.pptx"});
await __settle(); await a1; await a2;
check("once answered, Apply is live again", __el("#deck-apply-btn").disabled === false);
const a3 = deckClick("deck-apply-btn");
await __settle();
check("once answered, the next Apply is sent", sent("/api/apply") === 2, sent("/api/apply"));
__reply(__open("/api/apply")[0], 200, {out: "talk.cited.pptx"});
await __settle(); await a3;

// Apply catches its own post() failures (post() alerted them already), and
// that catch must not also swallow a request that never reached the server:
// with nothing shown, a dropped connection reads as an Apply that did nothing.
const applyAlerts = __alerts.length;
const a4 = deckClick("deck-apply-btn");
await __settle();
__open("/api/apply")[0].resolve(Promise.reject(new TypeError("Failed to fetch")));
__open("/api/apply")[0].done = true;
await __settle(); await a4;
check("an Apply that never reached the server is shown",
  __alerts.length === applyAlerts + 1 && __alerts.at(-1).includes("Failed to fetch"),
  JSON.stringify(__alerts.slice(applyAlerts)));
check("after an Apply that never reached the server, Apply is live again",
  __el("#deck-apply-btn").disabled === false);
// Positive control: a refused Apply is alerted once, by post(), not twice.
const refusedAlerts = __alerts.length;
const a5 = deckClick("deck-apply-btn");
await __settle();
__reply(__open("/api/apply")[0], 400, {error: "talk.cited.pptx already exists"});
await __settle(); await a5;
check("a refused Apply is alerted exactly once, with the server's reason",
  JSON.stringify(__alerts.slice(refusedAlerts)) === '["talk.cited.pptx already exists"]',
  JSON.stringify(__alerts.slice(refusedAlerts)));
"""


def test_a_second_click_while_a_write_is_out_sends_nothing(tmp_path):
    import json

    r = run_checks(tmp_path, f"const CONFIRMED = {json.dumps(CONFIRMED)};\n" + NODE_CHECKS)
    assert r.returncode == 0, f"{r.stdout}\n{r.stderr}"


# ---------------------------------------------------------------- Chromium


class _Item:
    """What `/api/pending` serialises: `PendingItem.__dict__`."""

    def __init__(self, ref):
        self.__dict__.update(
            ref=ref,
            kind="staged",
            context="Firefox - a paper",
            width=None,
            height=None,
            doi=None,
            doi_evidence="",
            grounded=False,
            candidates=[],
            error=None,
            note="",
            cli_ref="0",
        )


class _Record:
    retracted = False
    license_url = ""
    reuse = "unknown"
    sha256 = "ab" * 32

    def display(self):
        return "This work"


def test_in_a_real_browser_a_double_click_files_once_and_says_nothing_failed(monkeypatch):
    """The real page and server; `service.confirm` is held open until the
    second click has landed, so the two clicks are certainly concurrent."""
    pytest.importorskip("playwright", reason="playwright is not installed")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    pending = ["staged:clip-1.png"]
    calls = []
    release = threading.Event()

    def confirm(ref, **kw):
        calls.append((ref, kw))
        assert release.wait(30), "the test never released the confirm"
        if ref not in pending:
            raise KeyError(f"no pending item {ref!r}")
        pending.remove(ref)
        return service.ConfirmResult(record=_Record(), path=None)

    monkeypatch.setattr(service, "pending_items", lambda: [_Item(r) for r in pending])
    monkeypatch.setattr(service, "confirm", confirm)
    monkeypatch.setattr(service, "thumbnail", lambda ref: (b"", "image/png"))

    srv = web.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    dialogs = []
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except PlaywrightError as e:  # pragma: no cover - env-dependent
                pytest.skip(f"chromium is not installed: {e}")
            pg = browser.new_page()
            pg.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
            pg.goto(f"http://127.0.0.1:{srv.server_address[1]}/", wait_until="load")
            btn = '[data-ref="staged:clip-1.png"] .own-work-btn'
            pg.wait_for_selector(btn)

            with pg.expect_request("**/api/confirm"):
                pg.click(btn)
            # The second click is dispatched straight to the element: a
            # disabled button is what the fix shows, and Playwright's click
            # would wait for it to be enabled instead of clicking it.
            pg.dispatch_event(btn, "click")
            release.set()
            pg.wait_for_selector(".confirmed")
            pg.wait_for_selector("#pendinglist p:has-text('nothing pending')")
            browser.close()
    finally:
        release.set()
        srv.shutdown()

    assert len(calls) == 1, f"{len(calls)} confirms sent for one capture: {calls}"
    assert dialogs == [], f"a confirm that worked was reported as failing: {dialogs}"
