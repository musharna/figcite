"""Hypothesis over the page's renderers: what each one promises, for any input.

The example tests beside this file pin the cases someone thought of. These
state the invariants the comments in `webui.py` claim and let Hypothesis look
for the input that breaks one:

  esc            escapes every character that can end a text node or a
                 double-quoted attribute, and nothing is lost doing it.
  card           exactly one body per item state; Confirm is live iff there is
                 a DOI; no radio is pre-checked; every number it shows, 0
                 included, is shown; the ref survives the attribute and the
                 thumbnail URL; no field can inject markup.
  cardOrFailure  never throws, whatever JSON the server sends as an item.
  whereisHtml    one headline per verdict; evidence before leads; the
                 accept-one line iff there is evidence.
  confirmedHtml  the retraction banner iff retracted, and first.
  deckRow        a badge iff a verdict, never a blank one; a thumbnail iff a
                 ref; the duplicate line iff duplicates.

Every example runs the shipped functions, cut out of the real `PAGE`, in one
long-lived node process (one process per module, one line of JSON per call).
"""

from __future__ import annotations

import html
import json
import re
import subprocess
from urllib.parse import unquote

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tests.webui_js import DOM, NODE, page_script

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

# Calls by name into the page's own functions, one JSON line in, one out.
SERVE = r"""
const __fns = {esc, card, cardOrFailure, whereisHtml, confirmedHtml, deckRow, badgeFor};
const __rl = (await import("node:readline")).createInterface({input: process.stdin});
for await (const line of __rl) {
  const {fn, args} = JSON.parse(line);
  let out;
  try {
    out = {ok: __fns[fn](...args)};
  } catch (e) {
    out = {err: `${e.name}: ${e.message}`};
  }
  process.stdout.write(JSON.stringify(out) + "\n");
}
"""


class _Page:
    def __init__(self, proc):
        self.proc = proc

    def __call__(self, fn, *args):
        self.proc.stdin.write(json.dumps({"fn": fn, "args": list(args)}) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        assert line, f"node exited: {self.proc.stderr.read()}"
        reply = json.loads(line)
        if "err" in reply:
            raise AssertionError(f"{fn} threw {reply['err']} for {args!r}")
        return reply["ok"]


def _start(directory, script):
    bundle = directory / "serve.mjs"
    bundle.write_text(DOM + script + "\n" + SERVE, encoding="utf-8")
    proc = subprocess.Popen(
        [NODE, str(bundle)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    return _Page(proc)


def _stop(page):
    page.proc.stdin.close()
    page.proc.wait(timeout=10)


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    p = _start(tmp_path_factory.mktemp("webui"), page_script())
    yield p
    _stop(p)


def _esc(s) -> str:
    """What the page's esc() should produce, written out independently."""
    s = "" if s is None else str(s)
    for a, b in (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ('"', "&quot;")):
        s = s.replace(a, b)
    return s


SETTINGS = settings(
    max_examples=150,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)

# Text a field might hold: anything, plus markup and the characters that end
# an attribute, so injection is tried on every example, not hoped for.
MARK = "<zq onerror=x>"
text = st.text(max_size=30) | st.text(max_size=10).map(lambda s: s + MARK + '"&')
maybe_text = st.none() | text
nonempty = st.text(min_size=1, max_size=30).filter(str.strip)
# JS prints an integer the way Python does, so the expected text is str(n).
number = st.integers(min_value=0, max_value=10_000)


def _unmarked(out: str) -> None:
    assert "<zq" not in out, out


# ---------------------------------------------------------------- esc


@SETTINGS
@given(s=st.text())
def test_esc_escapes_markup_and_loses_nothing(page, s):
    check_esc(page, s)


def check_esc(page, s):
    out = page("esc", s)
    assert out == _esc(s), f"esc left markup or lost text: {out!r}"
    assert not set(out) & set('<>"'), out
    assert html.unescape(out) == s
    assert page("esc", None) == ""


# ---------------------------------------------------------------- card

candidate = st.fixed_dictionaries(
    {"title": maybe_text},
    optional={
        "source": maybe_text,
        "score": st.none() | number | text,
        "container": maybe_text,
        "year": st.none() | st.integers(1900, 2100) | text,
        "doi": maybe_text,
    },
)
item = st.fixed_dictionaries(
    {
        "ref": nonempty,
        "context": text,
        "doi": st.none() | st.just("") | text,
        "doi_evidence": text,
        "grounded": st.booleans(),
        "candidates": st.lists(candidate, max_size=4),
        "error": st.none() | st.just("") | text,
        "note": text,
        "cli_ref": text,
    }
)


@SETTINGS
@given(it=item)
def test_card_renders_exactly_the_state_the_item_is_in(page, it):
    check_card(page, it)


def check_card(page, it):
    out = page("card", it)
    _unmarked(out)
    doi, cands, error = it["doi"], it["candidates"], it["error"]

    if error and not cands and not doi:
        state = "by-hand"
    elif doi and it["grounded"]:
        state = "grounded"
    elif doi:
        state = "unconfirmed"
    elif cands:
        state = "candidates"
    else:
        state = "nothing"
    seen = {
        "by-hand": "Enter a DOI by hand" in out,
        "grounded": 'data-grounded="1"' in out,
        "unconfirmed": "(unconfirmed)" in out,
        "candidates": 'class="pick"' in out,
        "nothing": "no source inferred" in out,
    }
    assert [k for k, v in seen.items() if v] == [state], (state, out)

    assert ("LOOKUP FAILED" in out) == bool(error)
    assert out.count('class="pick"') == (len(cands) if state == "candidates" else 0)
    assert not re.search(r"<input[^>]*\bchecked\b", out), "a candidate was pre-selected"
    confirm = re.search(r'<button class="ok-btn"[^>]*>', out).group(0)
    assert ("disabled" in confirm) == (not doi), confirm

    ref_attr = re.search(r'data-ref="([^"]*)"', out).group(1)
    assert html.unescape(ref_attr) == it["ref"]
    src = re.search(r'src="/api/thumb\?ref=([^"]*)"', out).group(1)
    assert unquote(src) == it["ref"]

    if state == "candidates":
        for c in cands:
            if isinstance(c.get("score"), int):
                # 0 is a score (the bug `||` had), and so is every other number.
                assert re.search(rf"</span> {c['score']} &mdash;", out), f"score not shown: {c}"


json_value = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=8),
    lambda inner: (
        st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=8), inner, max_size=3)
    ),
    max_leaves=12,
)
damaged_item = json_value | st.fixed_dictionaries(
    {"ref": nonempty, "cli_ref": text},
    optional={
        "candidates": json_value,
        "doi": json_value,
        "grounded": json_value,
        "error": json_value,
        "context": json_value,
    },
)


@SETTINGS
@given(it=damaged_item)
def test_card_or_failure_never_throws_and_keeps_the_ref(page, it):
    check_card_or_failure(page, it)


def check_card_or_failure(page, it):
    out = page("cardOrFailure", it)
    assert 'class="card"' in out, out
    if isinstance(it, dict) and isinstance(it.get("ref"), str):
        ref_attr = re.search(r'data-ref="([^"]*)"', out).group(1)
        assert html.unescape(ref_attr) == it["ref"]


# ---------------------------------------------------------------- whereisHtml

match = st.fixed_dictionaries(
    {"evidence": st.booleans(), "source": maybe_text, "title": maybe_text},
    optional={"score": st.none() | number, "score_label": st.just("") | text},
)


@SETTINGS
@given(
    verdict=st.sampled_from(["match", "no-match", "could-not-decide"]) | text,
    reason=text,
    ms=st.lists(match, max_size=5),
)
def test_whereis_keeps_evidence_and_leads_apart(page, verdict, reason, ms):
    check_whereis(page, verdict, reason, ms)


def check_whereis(page, verdict, reason, ms):
    # A DOI per match that names its kind and position, so order can be read.
    for i, m in enumerate(ms):
        m["doi"] = f"{'E' if m['evidence'] else 'L'}{i}/doi"
    out = page("whereisHtml", {"verdict": verdict, "reason": reason, "matches": ms})
    _unmarked(out)

    heads = {
        "match": "found in your corpus" in out,
        "no-match": "this figure is not in your corpus" in out,
        "could-not-decide": "COULD NOT DECIDE" in out,
    }
    expected = verdict if verdict in ("match", "no-match") else "could-not-decide"
    assert [k for k, v in heads.items() if v] == [expected], out
    if expected == "could-not-decide":
        assert f"COULD NOT DECIDE: {_esc(reason)}</p>" in out, out

    evidence = [m for m in ms if m["evidence"]]
    leads = [m for m in ms if not m["evidence"]]
    assert ("figcite confirm" in out) == bool(evidence), f"accept-one line vs evidence: {out}"
    heading = "leads from your open tabs"
    assert (heading in out) == bool(leads)
    for m in ms:
        assert m["doi"] in out
    if leads:
        cut = out.index(heading)
        assert all(out.index(m["doi"]) < cut for m in evidence), out
        assert all(out.index(m["doi"]) > cut for m in leads), out
    for m in evidence:
        if not m.get("score_label") and isinstance(m.get("score"), int):
            assert f'<span class="ev">{m["score"]}</span>' in out, (m, out)


# ---------------------------------------------------------------- confirmedHtml


@SETTINGS
@given(
    res=st.fixed_dictionaries(
        {
            "citation": text,
            "retracted": st.booleans(),
            "license_url": st.just("") | text,
            "reuse": st.just("") | text,
            "path": st.just("") | text,
            "sha256": st.just("") | st.text("0123456789abcdef", min_size=16, max_size=64),
        }
    )
)
def test_confirmed_puts_a_retraction_first_and_only_then(page, res):
    check_confirmed(page, res)


def check_confirmed(page, res):
    out = page("confirmedHtml", res)
    _unmarked(out)
    assert ('role="alert"' in out) == res["retracted"], f"retraction banner vs flag: {out}"
    if res["retracted"]:
        assert out.index("RETRACTED") < out.index("confirmed:")
    assert ("the image file itself is unchanged" in out) == (not res["path"])
    assert ("not stated by publisher" in out) == (not res["license_url"])
    assert "<a " not in out, "a licence URL became a link"
    if res["sha256"]:
        assert f"<code>{res['sha256'][:16]}…</code>" in out
    else:
        assert "sha256" not in out


# ---------------------------------------------------------------- deckRow

row = st.fixed_dictionaries(
    {
        "location": text,
        "status": text,
        "matched_by": text,
        "citation": text,
        "ref": st.just("") | nonempty,
        "reuse": st.just("") | st.sampled_from(["unknown", "noncommercial-only"]) | text,
        "retracted": st.booleans(),
        "decorative": st.booleans(),
        "source_kind": st.sampled_from(["", "generated", "clipboard"]),
        "duplicate_of": st.lists(text, max_size=3),
    }
)


@SETTINGS
@given(r=row)
def test_deck_row_shows_a_badge_iff_a_verdict_and_never_a_blank_one(page, r):
    check_deck_row(page, r)


def check_deck_row(page, r):
    out = page("deckRow", r)
    _unmarked(out)
    badge = re.search(r'<span class="badge[^"]*">([^<]*)</span>', out)
    assert bool(badge) == bool(r["reuse"]), out
    if badge:
        assert badge.group(1) != "", f"blank badge: {out}"
        label, _cls = page("badgeFor", r)
        assert label, "a truthy verdict produced a blank label"
    assert ('<img src="/api/thumb?ref=' in out) == bool(r["ref"])
    assert ('class="dup"' in out) == bool(r["duplicate_of"])
    assert ('class="retracted"' in out) == r["retracted"]
    assert ("(decorative)" in out) == r["decorative"]


# ---------------------------------------------------------------- controls

ITEM = {
    "ref": "staged:clip-1.png",
    "context": "",
    "doi": None,
    "doi_evidence": "",
    "grounded": False,
    "candidates": [{"title": "t", "source": "crossref", "score": 0}],
    "error": None,
    "note": "",
    "cli_ref": "0",
}
ROW = {
    "location": "slide 1",
    "status": "ok",
    "matched_by": "",
    "citation": "",
    "ref": "",
    "reuse": "some-new-verdict",
    "retracted": False,
    "decorative": False,
    "source_kind": "",
    "duplicate_of": [],
}

# (what to break, how, and an input the property must then fail on). Each is a
# defect this page has had or was fixed against: the score `||` this PR
# fixed, the per-item isolation it added, and the escapes and orderings the
# comments in webui.py exist to defend.
MUTANTS = [
    ('esc(c.score ?? "")', 'esc(c.score || "")', check_card, (ITEM,), "score not shown"),
    (
        "  } catch (e) {\n    const it = item || {};",
        "  } catch (e) {\n    throw e;\n    const it = item || {};",
        check_card_or_failure,
        ({"ref": "r", "candidates": [None]},),
        "cardOrFailure threw TypeError",
    ),
    (
        '"&":"&amp;","<":"&lt;",">":"&gt;",\'"\':"&quot;"',
        '"&":"&amp;","<":"&lt;",">":"&gt;"',
        check_esc,
        ('a "quoted" word',),
        "esc left markup",
    ),
    (
        "const evidence = all.filter((m) => m.evidence);",
        "const evidence = all.filter((m) => true);",
        check_whereis,
        ("no-match", "", [{"evidence": False, "source": "tab", "title": "t"}]),
        "accept-one line vs evidence",
    ),
    (
        "if (res.retracted) {",
        "if (false) {",
        check_confirmed,
        (
            {
                "citation": "c",
                "retracted": True,
                "license_url": "",
                "reuse": "",
                "path": "p",
                "sha256": "",
            },
        ),
        "retraction banner vs flag",
    ),
    (
        'return REUSE[r.reuse] || [r.reuse, "warn"];',
        'return REUSE[r.reuse] || ["", ""];',
        check_deck_row,
        (ROW,),
        "blank badge",
    ),
]


@pytest.mark.parametrize("original,mutant,checker,example,reason", MUTANTS, ids=range(len(MUTANTS)))
def test_each_property_fails_on_the_defect_it_names(
    tmp_path, original, mutant, checker, example, reason
):
    """The control: a property that passes on a broken page measures nothing,
    and one that fails for another reason (a mutant that does not parse)
    proves nothing either, so each must fail with the message it names."""
    script = page_script()
    assert script.count(original) == 1, f"the mutation target moved: {original!r}"
    broken = _start(tmp_path, script.replace(original, mutant))
    try:
        with pytest.raises(AssertionError, match=re.escape(reason)):
            checker(broken, *example)
    finally:
        _stop(broken)
