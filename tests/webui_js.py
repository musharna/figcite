"""Run the JavaScript shipped in `figcite/webui.py` under node, against a DOM
stub whose network the test answers by hand.

`test_webui_behaviour.py` runs the page's PURE functions (string in, string
out) against a stub whose every element is one shared object. That cannot see
anything that depends on WHEN an answer arrives: which of two searches lands on
screen, or whether a second click sends a second request. Those need two
things the shared stub does not have -- an element per selector, so a test can
read back what one box holds, and a `fetch` that does not answer until the
test says so, in the order the test chooses.

So `fetch` here records each request and returns a promise; `__reply(req,
status, body)` settles it. Nothing is answered unless a check answers it, so
"the slow one arrives last" is an ordering the test writes down, not a timing
it hopes for.

The script under test is cut out of the real `PAGE` at run time, as in
`test_webui_behaviour.py`, so what runs is what the server sends.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from figcite.webui import PAGE

NODE = shutil.which("node") or shutil.which("nodejs")


def page_script(page: str = PAGE) -> str:
    """The <script> body of `page`."""
    start = page.index("<script")
    body = page.index(">", start) + 1
    end = page.index("</script>", body)
    return page[body:end]


# One object per selector, created on first lookup and kept, so a value a
# check writes into `#whereisref` is the value the page reads back from it.
DOM = r"""
const __els = new Map();
function __el(sel) {
  if (!__els.has(sel)) {
    __els.set(sel, {
      sel, value: "", innerHTML: "", textContent: "", hidden: false,
      checked: false, disabled: false, dataset: {}, listeners: {},
      addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
      setAttribute() {},
    });
  }
  return __els.get(sel);
}
globalThis.document = { querySelector: __el };
globalThis.window = globalThis;

const __alerts = [];
globalThis.alert = (m) => { __alerts.push(String(m)); };

// Every request the page makes, unanswered until a check calls __reply.
const __requests = [];
globalThis.fetch = (url, opts = {}) => new Promise((resolve) => {
  __requests.push({
    url, method: opts.method || "GET",
    body: opts.body ? JSON.parse(opts.body) : null,
    done: false, resolve,
  });
});
function __reply(req, status, body) {
  req.done = true;
  req.resolve({
    ok: status >= 200 && status < 300, status, statusText: "",
    json: async () => body,
  });
}
// Requests to `url` not yet answered, oldest first.
const __open = (url) => __requests.filter((r) => r.url === url && !r.done);
// Let every promise chain the last __reply started run to its end.
const __settle = async () => {
  for (let i = 0; i < 5; i++) await new Promise((r) => setImmediate(r));
};

let __failures = 0;
function check(name, cond, detail) {
  if (!cond) {
    __failures++;
    console.error(`FAIL ${name}${detail === undefined ? "" : ": " + detail}`);
  }
}
"""

FOOTER = r"""
if (__failures) {
  console.error(`\n${__failures} check(s) failed`);
  process.exit(1);
}
console.log("ok");
"""


def run_checks(tmp_path: Path, checks: str, page: str = PAGE) -> subprocess.CompletedProcess:
    """Run `checks` after the page's script, under the stub above.

    `checks` is an ES module body: top-level `await` works, and `check(name,
    cond, detail)` records a failure that makes node exit 1 with `FAIL <name>`
    on stderr.
    """
    bundle = tmp_path / "webui_bundle.mjs"
    bundle.write_text(DOM + page_script(page) + "\n" + checks + FOOTER, encoding="utf-8")
    return subprocess.run([NODE, str(bundle)], capture_output=True, text=True, timeout=120)
