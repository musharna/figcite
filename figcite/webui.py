"""The whole front end: one HTML string, no build step, no assets.

Kept in Python rather than a data file so packaging needs no new
package-data entry and the server does no filesystem lookup per request.
"""

PAGE = r"""<!doctype html>
<meta charset="utf-8">
<title>figcite</title>
<style>
  :root { color-scheme: light dark; --bg:#fff; --fg:#111; --mut:#666;
          --line:#8a8a8a; --warn:#a40000; --warnbg:#a40000; --warnfg:#fff; }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#151515; --fg:#eee; --mut:#999; --line:#6b6b6b; --warn:#ff8a80;
            --warnbg:#ff8a80; --warnfg:#1a0000; }
  }
  body { background:var(--bg); color:var(--fg); font:14px/1.5 system-ui, sans-serif;
         margin:0; padding:1.5rem; }
  nav button { font:inherit; padding:.4rem .9rem; border:1px solid var(--line);
               background:transparent; color:inherit; cursor:pointer; }
  nav button[aria-selected=true] { border-bottom:2px solid var(--fg); font-weight:600; }
  .card { display:flex; gap:1rem; border:1px solid var(--line); padding:1rem;
          margin:1rem 0; align-items:flex-start; }
  /* Deciding by looking is the whole point of this screen, and at 260px a
     figure's own caption is unreadable -- /api/thumb already serves 480, so
     the cap was discarding pixels we had paid for. Click opens the full one. */
  .card img { max-width:460px; max-height:460px; border:1px solid var(--line);
              cursor:zoom-in; }
  .info { min-width:0; }
  /* The context line, the reason nothing resolved, and what to do about it
     rendered at identical size, weight and colour -- no hierarchy at all
     between what happened and what the reader is being asked to decide. */
  .ctx { color:var(--mut); font-size:.9em; margin:.1rem 0; }
  .note { color:var(--mut); font-size:.9em; margin:.1rem 0; }
  .nosrc { font-weight:600; margin:.5rem 0 .1rem; }
  /* Deliberately NOT .src: that style uppercases, and this is a name the user
     is meant to RETYPE (`figcite confirm m0`). Rendering it as M0 shows a
     label that does not match the one the CLI prints. */
  .ref { display:inline-block; font-family:ui-monospace, monospace;
         font-size:.8em; padding:.05rem .4rem; margin-right:.4em;
         border:1px solid var(--line); border-radius:.25rem; color:var(--mut); }
  .fail { color:var(--warn); font-weight:600; }
  .ev { color:var(--mut); font-style:italic; }
  label { display:block; margin:.2rem 0; }
  .src { display:inline-block; font-size:.75em; text-transform:uppercase;
         letter-spacing:.03em; padding:.05rem .4rem; margin-right:.4em;
         border:1px solid var(--line); border-radius:.25rem; color:var(--mut); }
  .badge { display:inline-block; padding:0 .4rem; border:1px solid var(--line);
           border-radius:3px; font-size:12px; }
  .badge.warn { color:var(--warn); border-color:var(--warn); }
  .retracted { color:var(--warn); font-weight:700; }
  .dup { display:block; margin-top:2px; font-size:12px; color:var(--warn); }
  /* I5: the deck screen's inline RETRACTED flag is a table cell, read only
     if you go looking. This one fires at the moment the citation is
     attached, so it is sized to be impossible to skim past. */
  .retracted-banner { background:var(--warnbg); color:var(--warnfg);
                      border:2px solid var(--warnfg); font-weight:700;
                      font-size:1.15rem; letter-spacing:.02em;
                      padding:.6rem .8rem; margin:0 0 .6rem; }
  .confirmed { border:1px solid var(--line); padding:.75rem 1rem; margin:1rem 0; }
  .confirmed p { margin:.3rem 0; }
  table { border-collapse:collapse; width:100%; }
  td, th { border-bottom:1px solid var(--line); padding:.4rem; text-align:left;
           vertical-align:top; }
</style>
<nav>
  <button id="tab-pending" data-tab="pending" aria-selected="true">Pending</button>
  <button id="tab-deck" data-tab="deck" aria-selected="false">Deck</button>
  <button id="tab-whereis" data-tab="whereis" aria-selected="false">Where is</button>
</nav>
<section id="pending">
  <!-- I5: a separate element from the list, because loadPending() replaces
       #pendinglist's innerHTML on every refresh and would otherwise wipe the
       result of the confirm that triggered the refresh. -->
  <div id="lastconfirm"></div>
  <div id="pendinglist"></div>
</section>
<section id="deck" hidden>
  <p>
    <input id="deckpath" size="60" placeholder="/path/to/deck.pptx">
    <button id="deck-audit-btn" type="button">Audit</button>
  </p>
  <p>
    <input id="deckout" size="60" placeholder="output path (default: &lt;name&gt;.cited.ext)">
    <label><input type="checkbox" id="deckforce"> overwrite if it already exists</label>
    <button id="deck-apply-btn" type="button">Apply</button>
  </p>
  <p id="decksummary"></p>
  <table id="deckrows"></table>
</section>
<section id="whereis" hidden>
  <p>
    <input id="whereisref" size="60"
           placeholder="/path/to/figure.png (or a ref like m0)">
    <button id="whereis-btn" type="button">Where is this from?</button>
  </p>
  <p class="note">Searches the local figure corpus &mdash;
    <code>figcite corpus build</code> is what fills it.</p>
  <div id="whereisresult"></div>
</section>
<script>
const $ = (s) => document.querySelector(s);

function show(which) {
  for (const t of ["pending", "deck", "whereis"]) {
    $("#" + t).hidden = (t !== which);
    $("#tab-" + t).setAttribute("aria-selected", String(t === which));
  }
}

// Review fold-in: these two tab buttons used to carry a static inline
// click-handler attribute literal (harmless on its own -- no interpolated
// value ever reached it -- but every OTHER interactive element in this page
// goes through delegation, and this makes that actually true instead of
// true-except-here).
document.querySelector("nav").addEventListener("click", (e) => {
  const tab = e.target.dataset.tab;
  if (tab) show(tab);
});

const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g,
  c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));

// Shared by loadPending() and post(): a non-2xx response from this server is
// always JSON (see web.py's _json()), but a request that never reaches our
// routing -- a malformed request the stdlib itself rejects -- can come back
// as an HTML error page that r.json() cannot parse. Falling back to the raw
// status keeps that case from throwing before the failure is ever shown.
async function errMsg(r) {
  let msg = `${r.status} ${r.statusText}`;
  try {
    const body = await r.json();
    if (body && body.error) msg = body.error;
  } catch {}
  return msg;
}

async function loadPending() {
  const el = $("#pendinglist");
  try {
    const r = await fetch("/api/pending");
    if (!r.ok) throw new Error(await errMsg(r));
    const { items } = await r.json();
    el.innerHTML = (items && items.length)
      ? items.map(cardOrFailure).join("")
      : "<p>nothing pending. Run <code>figcite watch</code>, then snip something.</p>";
  } catch (e) {
    // Rule 2's failure mode again, one level up: a broken loader must not
    // read as "there is nothing pending" -- that's the same lie the
    // per-item LOOKUP FAILED banner exists to prevent, at the list level
    // instead of the item level. Without this, an un-awaited throw here
    // leaves the section blank forever, indistinguishable from empty.
    el.innerHTML = `<p class="fail">COULD NOT LOAD PENDING ITEMS: ${esc(e.message || String(e))}</p>`;
  }
}

function card(item) {
  let body;
  let prefillDoi = "";
  // Controller Ruling 5: the error is a BANNER, not a branch. A failure in one
  // lookup does not invalidate candidates another lookup returned, and hiding
  // usable candidates behind a failure notice would discard real information.
  const banner = item.error
    ? `<p class="fail">LOOKUP FAILED: ${esc(item.error)}</p>`
    : "";
  if (item.error && !item.candidates.length && !item.doi) {
    // A failed lookup and a genuine no-match must never read the same.
    body = `<p>Enter a DOI by hand below.</p>`;
  } else if (item.doi && item.grounded) {
    body = `<p><strong>${esc(item.doi)}</strong>
              <span class="ev">evidence: ${esc(item.doi_evidence)}</span></p>`;
  } else if (item.doi) {
    // grounded === false but a DOI exists: figcite has an unverified
    // SOMETHING, not nothing. Rendering "no source inferred" here would be
    // rule 1's defect, inverted -- claiming absence where there is an
    // unconfirmed guess (this is the normal output of a nearest-visit
    // Firefox match, whose own evidence string says "confirm before
    // citing"). Show it as unconfirmed, pre-fill the box so the reviewer
    // sees exactly what a Confirm click will send, but never submit it
    // without that explicit click.
    body = `<p><strong>${esc(item.doi)}</strong> <span class="fail">(unconfirmed)</span>
              <span class="ev">evidence: ${esc(item.doi_evidence)}</span></p>`;
    prefillDoi = item.doi;
  } else if (item.candidates.length) {
    body = item.candidates.map((c, i) => `
      <label><input type="radio" name="pick" class="pick" value="${i}">
        <span class="src">${esc(c.source || "")}</span> ${esc(c.score ?? "")} &mdash;
        ${esc(c.title)} (${esc(c.container || "")} ${esc(c.year || "")})
      </label>`).join("");
  } else {
    // The state and the reason for it are two different things and the reader
    // needs both, so they get two lines with different weight rather than one
    // muted run-on the eye slides off.
    body = `<p class="nosrc">no source inferred</p>${
      item.doi_evidence ? `<p class="ev">${esc(item.doi_evidence)}</p>` : ""}`;
  }
  // A grounded DOI needs no radio and no typed text: confirmRef() sends
  // {ref} alone, and service.confirm() resolves zero selectors to "use this
  // item's own grounded DOI" -- the NotGrounded check is what refuses to
  // let that same path accept an ungrounded guess, so the safety lives
  // server-side, where it belongs, not in whether this button is enabled.
  const canConfirm = (item.doi && item.grounded) || !!prefillDoi;
  return `<form class="card" data-ref="${esc(item.ref)}"
                data-grounded="${item.doi && item.grounded ? "1" : "0"}"
                onsubmit="return false">
    <a href="/api/thumb?ref=${encodeURIComponent(item.ref)}"
       target="_blank" rel="noopener"
       title="open the full-size capture"><img
       src="/api/thumb?ref=${encodeURIComponent(item.ref)}" alt=""></a>
    <div class="info">
      <p class="ctx"><span class="ref">${esc(item.cli_ref || "")}</span>${esc(item.context)}</p>
      ${item.note ? `<p class="note">${esc(item.note)}</p>` : ""}
      ${banner}
      ${body}
      <p><input class="doi-input" placeholder="10.xxxx/yyyy" value="${esc(prefillDoi)}"></p>
      <p>
        <button class="ok-btn" type="button" ${canConfirm ? "" : "disabled"}>Confirm</button>
        <!-- This was hidden for kind==="filed" because _confirm_filed took only
             a DOI, so a plot of your own snipped with a capture tool had no
             path through either front end. The service does it now; hiding a
             button was the card compensating for a gap one layer down. -->
        <button class="own-work-btn" type="button">This is my own work</button>
        <button class="skip-btn" type="button">Skip</button>
      </p>
    </div></form>`;
}

// One item card() cannot render -- a null among its candidates, say, which
// pending_items passes through from a capture's .pending.json like any list
// -- used to throw out of loadPending()'s map, and its catch replaced EVERY
// card with "COULD NOT LOAD PENDING ITEMS": one bad capture hid all the good
// ones and the buttons that confirm them. The failure now costs that item's
// card alone, which says what went wrong, under the name `figcite pending`
// prints for it, and keeps the item's ref so Skip can move it out of the way.
function cardOrFailure(item) {
  try {
    return card(item);
  } catch (e) {
    const it = item || {};
    const skip = it.ref
      ? `<p><button class="skip-btn" type="button">Skip</button></p>`
      : "";
    return `<div class="card" data-ref="${esc(it.ref)}"><div class="info">
      <p class="fail">COULD NOT SHOW ITEM ${esc(it.cli_ref || it.ref || "")}: ${
        esc(e.message || String(e))}</p>${skip}</div></div>`;
  }
}

function updateConfirm(cardEl) {
  const typed = cardEl.querySelector(".doi-input").value.trim();
  const picked = cardEl.querySelector(".pick:checked");
  const grounded = cardEl.dataset.grounded === "1";
  cardEl.querySelector(".ok-btn").disabled = !(typed || picked || grounded);
}

async function post(url, payload) {
  const r = await fetch(url, {method:"POST",
    headers:{"Content-Type":"application/json"}, body: JSON.stringify(payload)});
  if (!r.ok) {
    const msg = await errMsg(r);
    alert(msg);
    const err = new Error(msg);
    err.shown = true; // so oneAtATime() does not alert it a second time
    throw err;
  }
  return r.json();
}

// One write per item at a time. A confirm reaches CrossRef and can take a
// minute, and nothing on the card changed while it did, so a second click --
// the natural answer to a button that seems dead -- sent a second confirm: the
// first filed the capture and the second was told "no pending item", which
// was put up as an alert saying a confirm that had worked had failed. Apply
// with "overwrite" ticked ran two writers at one output file. Keyed by the
// item's ref (or "apply"), not by the element: loadPending() can rebuild a
// card while its request is still out, and the rebuilt card must not be a
// way round this.
const inFlight = new Set();
async function oneAtATime(key, buttons, action) {
  if (inFlight.has(key)) return;
  inFlight.add(key);
  const was = buttons.map((b) => b.disabled);
  for (const b of buttons) b.disabled = true;
  try {
    await action();
  } catch (e) {
    // post() has alerted an HTTP error already. A request that never reached
    // the server has not, and used to end as an unhandled rejection in the
    // console, which nobody reads.
    if (!e.shown) alert(e.message || String(e));
  } finally {
    buttons.forEach((b, i) => { b.disabled = was[i]; });
    inFlight.delete(key);
  }
}

// The Where-is and Deck screens each paint one answer into one box, and two
// clicks put two requests in flight: search a crop (ORB, ~9s), change your
// mind, search the whole figure (dhash, instant), and the crop's answer
// arrived second and was painted under the figure's path -- a "found in your
// corpus" for a figure the corpus does not hold. Each request takes a ticket
// when it is sent, and only the holder of the latest ticket for its screen may
// paint; an older answer, success or failure, is dropped on arrival.
const latestTicket = {};
const takeTicket = (screen) => (latestTicket[screen] = (latestTicket[screen] || 0) + 1);
const isLatest = (screen, ticket) => latestTicket[screen] === ticket;

// I5. Everything `figcite confirm` prints, on the screen where the decision
// was actually made. `/api/confirm` used to answer {ok, citation} and this
// page discarded even that, so confirming a RETRACTED paper in the browser
// was completely silent -- the deck screen flags retraction, but only after
// the citation is already attached to a slide.
//
// Pure string-building, deliberately: it takes the server's JSON and returns
// HTML, touching no DOM, so tests/test_webui_confirm_result.py can run this
// exact shipped function under node against a real /api/confirm response
// instead of pattern-matching the page's source text.
function confirmedHtml(res) {
  const bits = [];
  if (res.retracted) {
    // First, full width, its own colours, role=alert. Not a line of small
    // print next to the citation: the whole promise of this tool is that it
    // never states a citation it cannot support, and "supported by a paper
    // that has been retracted" is the one case where the citation is
    // perfectly real and still wrong to use.
    bits.push(`<p class="retracted-banner" role="alert">` +
      `** THIS WORK IS FLAGGED AS RETRACTED IN CROSSREF **</p>`);
  }
  bits.push(`<p><strong>confirmed:</strong> ${esc(res.citation)}</p>`);
  if (res.path) {
    bits.push(`<p>filed &rarr; <code>${esc(res.path)}</code></p>`);
  } else {
    // A `filed:` ref: the bytes were already in the library, so there is no
    // destination to name -- what cli.cmd_confirm says in the same case.
    bits.push(`<p class="ctx">the image file itself is unchanged; ` +
      `the manifest now carries the citation</p>`);
  }
  // Rendered as text, never as an <a href>: this URL comes from CrossRef,
  // and a link would make a `javascript:` value in a licence field one
  // click from executing. esc() already stops it breaking out of the
  // attribute; not building the attribute at all stops the rest.
  const lic = res.license_url
    ? `<code>${esc(res.license_url)}</code>`
    : "not stated by publisher";
  bits.push(`<p>licence: ${lic} (${esc(res.reuse || "unknown")})</p>`);
  if (res.sha256) {
    bits.push(`<p>sha256: <code>${esc(String(res.sha256).slice(0, 16))}…</code>` +
      ` (insert THIS file into your deck)</p>`);
  }
  return `<div class="confirmed">${bits.join("")}</div>`;
}

function renderConfirmed(res) {
  $("#lastconfirm").innerHTML = confirmedHtml(res);
}

async function confirmRef(cardEl) {
  const ref = cardEl.dataset.ref;
  const typed = cardEl.querySelector(".doi-input").value.trim();
  const picked = cardEl.querySelector(".pick:checked");
  const grounded = cardEl.dataset.grounded === "1";
  let body;
  if (typed) body = {ref, doi: typed};
  else if (picked) body = {ref, pick: Number(picked.value)};
  else if (grounded) body = {ref};
  else return; // Confirm should not be reachable in this state.
  renderConfirmed(await post("/api/confirm", body));
  await loadPending();
}

// Delegated on the section, not per-card: card() rebuilds #pending's
// innerHTML on every loadPending(), and a listener attached to an element
// that gets thrown away would silently stop firing. Using `dataset.ref`
// (read off the DOM, HTML-entity-decoded by the parser) instead of
// interpolating ref into a JS string literal means no ref value -- however
// it's spelled -- can ever break out of a quoted attribute.
const pendingSection = $("#pending");

pendingSection.addEventListener("input", (e) => {
  const cardEl = e.target.closest("[data-ref]");
  if (!cardEl || !e.target.classList.contains("doi-input")) return;
  // Typing a DOI and a picked radio must never disagree about what gets
  // sent -- clear the radio the instant the box gets text, so the card
  // never shows one decision while sending another.
  const picked = cardEl.querySelector(".pick:checked");
  if (picked) picked.checked = false;
  updateConfirm(cardEl);
});

pendingSection.addEventListener("change", (e) => {
  const cardEl = e.target.closest("[data-ref]");
  if (!cardEl || !e.target.classList.contains("pick")) return;
  cardEl.querySelector(".doi-input").value = "";
  updateConfirm(cardEl);
});

pendingSection.addEventListener("click", async (e) => {
  const cardEl = e.target.closest("[data-ref]");
  if (!cardEl) return;
  const ref = cardEl.dataset.ref;
  let action;
  if (e.target.classList.contains("ok-btn")) {
    action = () => confirmRef(cardEl);
  } else if (e.target.classList.contains("own-work-btn")) {
    action = async () => {
      renderConfirmed(await post("/api/confirm", {ref, own_work: true}));
      await loadPending();
    };
  } else if (e.target.classList.contains("skip-btn")) {
    action = async () => {
      await post("/api/skip", {ref});
      await loadPending();
    };
  } else {
    return;
  }
  // Held until the list has been rebuilt, so the card the write retired is
  // gone before its buttons come back.
  await oneAtATime(ref, [...cardEl.querySelectorAll("button")], action);
});

loadPending();

// --- Deck screen -----------------------------------------------------------

// Friendly labels for the seven verdicts crossref.classify_reuse can
// return. crossref.py's REUSE_VERDICTS frozenset is the actual source of
// truth for what those seven are -- tests/test_webui_deck.py reads that
// constant directly, not this map or classify_reuse's source text, so a
// verdict added there is checked against a real shared value, not a
// re-parsed guess. This map only supplies nicer wording; badgeFor()'s
// fallback below is what makes an unmapped verdict safe to skip here.
const REUSE = {
  "public-domain": ["public domain", ""],
  "reuse-ok-attribution-required": ["CC-BY: cite it", ""],
  "reuse-ok-share-alike-attribution-required": [
    "CC-BY-SA: cite + share alike",
    "",
  ],
  "noncommercial-only": ["noncommercial only", "warn"],
  "restricted-no-derivatives": ["no derivatives", "warn"],
  "publisher-terms-check-required": ["check publisher terms", "warn"],
  "unknown-ask-publisher": ["license unknown: ask", "warn"],
  // Not a classify_reuse verdict -- provenance.Record.reuse's own dataclass
  // default (see provenance.py), for a record built without ever calling
  // classify_reuse at all (an own-work confirmation, a clipboard/matplotlib
  // capture, anything with no DOI). Confirmed live against the demo deck:
  // every one of its "This work" rows carries this exact string. This is
  // now a *friendlier label*, not the only thing standing between this
  // string and a blank badge -- badgeFor()'s fallback covers that even if
  // this entry is deleted.
  unknown: ["no licence recorded", "warn"],
};
// No inherited members: with Object.prototype behind it, REUSE["__proto__"]
// (or "constructor", "toString") is not a miss but a function or an object,
// which badgeFor() returned and deckRow() failed to destructure, so the
// whole deck table threw for one such verdict string.
Object.setPrototypeOf(REUSE, null);

function badgeFor(r) {
  // Own work has no third-party licence to ask about, and a warn-colored
  // badge on every one of a user's own figures trains a user to ignore
  // red -- measured live on this project's own demo deck, where all 15
  // rows are own work and would otherwise show 15 red badges reading
  // "no licence recorded". Neutral styling; bypasses the reuse map.
  if (r.source_kind === "generated") return ["own work", ""];
  // Review fix C2: a verdict this map has never heard of -- a genuinely
  // new classify_reuse verdict before anyone gets around to adding a
  // friendly label, or any other truthy string -- renders AS ITSELF, in
  // warn styling, instead of ["", ""]. A blank badge for a truthy
  // r.reuse is impossible by construction now: there is no path left
  // that can produce an empty label.
  return REUSE[r.reuse] || [r.reuse, "warn"];
}

function deckRow(r) {
  const [text, cls] = badgeFor(r);
  const badge = r.reuse ? `<span class="badge ${cls}">${esc(text)}</span>` : "";
  const flag = r.retracted ? ' <span class="retracted">RETRACTED</span>' : "";
  // decorative rows are excluded from the headline untagged_substantive
  // count (figcite/deck.py) -- marked here too, so a deck with a pile of
  // tiny bullet icons never shows "0 substantive but unsourced" above a
  // table of no-source rows that look identical to the substantive kind.
  const decorative = r.decorative ? ' <span class="ctx">(decorative)</span>' : "";
  // A row's ref can be empty when nothing matched -- an empty ref is not a
  // thumbnail request the /api/thumb route can answer (it 404s "unknown
  // ref"), so skip the <img> entirely rather than send one. A non-empty
  // but unresolvable ref (a record present in the audit but absent from
  // the library manifest, reproduced live with an EXIF-credit JPEG) still
  // 404s at request time -- the capture-phase "error" listener below turns
  // that into a legible placeholder instead of a broken-image icon.
  // "You credited this to A; it also appears in B." A QUESTION, never a
  // correction -- republication, a reused panel and a genuine miscredit look
  // identical from the pixels, and only the user knows which. So it sits
  // under the citation it queries, worded as an observation, and nothing in
  // the UI offers to "fix" it.
  const dup = (r.duplicate_of || []).length
    ? `<span class="dup">also published under ${
        r.duplicate_of.map(esc).join(", ")}</span>`
    : "";
  const thumb = r.ref
    ? `<img src="/api/thumb?ref=${encodeURIComponent(r.ref)}" alt="" height="80">`
    : "";
  return `<tr><td>${esc(r.location)}<td>${thumb}
    <td>${esc(r.status)}${decorative} <span class="ctx">[${esc(r.matched_by)}]</span>
    <td>${esc(r.citation)}${dup}<td>${badge}${flag}</tr>`;
}

// <img> "error" events do not bubble, so this listener must run in the
// capture phase to see one at all. Attached once, to the <table> element
// itself -- auditDeck() only ever rewrites the table's innerHTML (its
// children), never the table element, so this survives every re-render
// without needing to be re-attached per row.
$("#deckrows").addEventListener(
  "error",
  (e) => {
    if (e.target.tagName !== "IMG") return;
    const span = document.createElement("span");
    span.className = "ctx";
    span.textContent = "(image unavailable)";
    e.target.replaceWith(span);
  },
  true,
);

async function auditDeck() {
  const path = $("#deckpath").value.trim();
  const ticket = takeTicket("audit");
  $("#decksummary").textContent = "auditing…";
  $("#deckrows").innerHTML = "";
  let rep;
  try {
    rep = await post("/api/audit", { path });
  } catch (e) {
    if (!isLatest("audit", ticket)) return;
    // post() already alerted; a stale or blank summary after a failed
    // audit would be indistinguishable from "0 pictures, none unsourced"
    // -- the same lie loadPending()'s catch exists to prevent, here for
    // the headline number instead of the item list.
    $("#decksummary").innerHTML =
      `<span class="fail">COULD NOT AUDIT: ${esc(e.message || String(e))}</span>`;
    return;
  }
  if (!isLatest("audit", ticket)) return;
  $("#decksummary").textContent =
    `${rep.pictures} picture(s), ${rep.tagged} with provenance, ` +
    `${rep.unconfirmed} unconfirmed, ${rep.untagged_substantive} substantive but unsourced`;
  $("#deckrows").innerHTML =
    "<tr><th>where<th>figure<th>status<th>citation<th>licence</tr>" +
    rep.rows.map(deckRow).join("");
}

async function applyDeck() {
  const path = $("#deckpath").value.trim();
  const out = $("#deckout").value.trim();
  const force = $("#deckforce").checked;
  // `out` empty string -> service.apply()'s own `out or _default_out(path)`
  // fallback picks "<name>.cited.<ext>", same as leaving the field out
  // entirely -- sending it unconditionally keeps this payload static rather
  // than conditionally shaped.
  //
  // No try/catch of its own: the Apply button runs this through
  // oneAtATime(), which is what stops a rejection here from going unhandled,
  // and which alerts a request that never reached the server. A catch that
  // returned here (as this function once had) swallowed that case too, since
  // post() alerts only an answer it got, so a dropped connection read as an
  // Apply that silently did nothing.
  const result = await post("/api/apply", { path, out, force });
  alert("wrote " + (result.out || result.path || "the cited deck"));
}

// --- Where-is screen -------------------------------------------------------

// `service.whereis()` answers with ONE list holding two different kinds of
// thing, and the difference is the whole point. A pixel match is EVIDENCE:
// the bytes of this figure are in your corpus, under that DOI. An open
// browser tab is a LEAD: it is what you happened to be reading, and the
// service ranks tabs last precisely because they are not evidence of
// anything. Render them as one list and a no-match carrying two tabs looks
// exactly like a hit -- an absence wearing an answer's clothes, which is the
// one failure this whole project exists to prevent.
//
// Which is which comes off `m.evidence`, set by the service. Deriving it here
// from `m.source in ["dhash", "orb"]` would be a list of names standing in
// for an open set: add a third matcher and its every hit silently demotes.
//
// Pure (JSON in, HTML string out), like confirmedHtml above, so
// tests/test_webui_whereis_screen.py runs this exact shipped function under
// node against a real /api/whereis response instead of grepping PAGE.
function whereisHtml(res) {
  const all = res.matches || [];
  const evidence = all.filter((m) => m.evidence);
  const leads = all.filter((m) => !m.evidence);
  const bits = [];

  if (res.verdict === "match") {
    bits.push(`<p class="nosrc">found in your corpus</p>`);
  } else if (res.verdict === "no-match") {
    // A finding, not a shrug: the corpus WAS searched and answered. Worded
    // so it cannot be read as the could-not-decide case below.
    bits.push(`<p class="nosrc">searched: this figure is not in your corpus</p>`);
  } else {
    // "I could not look" -- which licenses a different next action than "I
    // looked and it is absent", so it gets warn styling and the reason.
    bits.push(`<p class="fail">COULD NOT DECIDE: ${esc(res.reason || "")}</p>`);
    bits.push(`<p class="note">nothing was ruled out: this is a failure to ` +
      `look, not a finding about where the figure came from</p>`);
  }

  for (const m of evidence) {
    bits.push(`<p><span class="src">${esc(m.source || "")}</span>` +
      // `?? ""`, not `|| ""`: a dhash score IS a hamming distance, so 0 is
      // the strongest result this screen can report -- and `0 || ""` is the
      // empty string. Caught by running the real corpus through the real
      // route: the best match it has renders its score blank.
      `<strong>${esc(m.doi)}</strong> <span class="ev">${esc(m.score_label || (m.score ?? ""))}</span>` +
      `<br><span class="ctx">${esc(m.title || "")} ` +
      `${esc(m.container || "")}</span></p>`);
  }

  if (leads.length) {
    bits.push(`<p class="note">leads from your open tabs &mdash; what you ` +
      `had on screen, never evidence that the figure came from it:</p>`);
    for (const m of leads) {
      bits.push(`<p><span class="src">${esc(m.source || "")}</span>` +
        `${esc(m.doi)} <span class="ctx">${esc(m.title || "")}</span></p>`);
    }
  }

  if (evidence.length) {
    // Same wording cli.cmd_whereis prints: a match is a candidate you accept,
    // never a citation this screen attaches on your behalf.
    bits.push(`<p class="ctx">accept one with ` +
      `<code>figcite confirm &lt;ref&gt; --doi &lt;the DOI above&gt;</code></p>`);
  }
  return bits.join("");
}

async function lookupWhereis() {
  const ref = $("#whereisref").value.trim();
  const ticket = takeTicket("whereis");
  // ORB over the whole corpus takes ~9s when dhash cannot answer (a crop),
  // so silence here would read as a dead button.
  $("#whereisresult").innerHTML = `<p class="ctx">searching…</p>`;
  let res;
  try {
    res = await post("/api/whereis", { ref });
  } catch (e) {
    if (!isLatest("whereis", ticket)) return;
    // post() already alerted. A blank result box after a failed search is
    // indistinguishable from "nothing found" -- the same lie loadPending()'s
    // catch exists to prevent, on the screen where it matters most.
    $("#whereisresult").innerHTML =
      `<p class="fail">COULD NOT SEARCH: ${esc(e.message || String(e))}</p>`;
    return;
  }
  if (!isLatest("whereis", ticket)) return;
  $("#whereisresult").innerHTML = whereisHtml(res);
}

$("#whereis").addEventListener("click", async (e) => {
  if (e.target.id === "whereis-btn") await lookupWhereis();
});

// Delegated on the section, matching #pending: the buttons carry no
// interpolated value, but routing clicks through one listener instead of
// per-button `onclick="fn()"` keeps every interactive element on this
// screen off the string-built-onclick shape that made a ref-scheme change
// one step from XSS on the pending screen, so a later edit that DOES need
// to interpolate a ref has nowhere on this screen to reach for it.
$("#deck").addEventListener("click", async (e) => {
  if (e.target.id === "deck-audit-btn") await auditDeck();
  else if (e.target.id === "deck-apply-btn") {
    await oneAtATime("apply", [$("#deck-apply-btn")], applyDeck);
  }
});
</script>
"""
