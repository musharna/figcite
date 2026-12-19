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
        "by-hand": "<p>Enter a DOI by hand below.</p>" in out,
        "grounded": 'data-grounded="1"' in out,
        "unconfirmed": '<span class="fail">(unconfirmed)</span>' in out,
        "candidates": 'class="pick"' in out,
        "nothing": '<p class="nosrc">no source inferred</p>' in out,
    }
    assert [k for k, v in seen.items() if v] == [state], (state, out)

    assert ('<p class="fail">LOOKUP FAILED: ' in out) == bool(error)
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
        "match": '<p class="nosrc">found in your corpus</p>' in out,
        "no-match": '<p class="nosrc">searched: this figure is not in your corpus</p>' in out,
        "could-not-decide": '<p class="fail">COULD NOT DECIDE: ' in out,
    }
    expected = verdict if verdict in ("match", "no-match") else "could-not-decide"
    assert [k for k, v in heads.items() if v] == [expected], out
    if expected == "could-not-decide":
        assert f'<p class="fail">COULD NOT DECIDE: {_esc(reason)}</p>' in out, out

    evidence = [m for m in ms if m["evidence"]]
    leads = [m for m in ms if not m["evidence"]]
    accept = "<code>figcite confirm &lt;ref&gt;"
    assert (accept in out) == bool(evidence), f"accept-one line vs evidence: {out}"
    heading = '<p class="note">leads from your open tabs'
    assert (heading in out) == bool(leads)
    # Where each DOI sits in the markup, so a title that says "E0/doi" is not it.
    shown = {m["doi"]: f"<strong>{m['doi']}</strong>" for m in evidence}
    shown |= {m["doi"]: f'</span>{m["doi"]} <span class="ctx">' for m in leads}
    for m in ms:
        assert shown[m["doi"]] in out, (m, out)
    if leads:
        cut = out.index(heading)
        assert all(out.index(shown[m["doi"]]) < cut for m in evidence), out
        assert all(out.index(shown[m["doi"]]) > cut for m in leads), out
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
        assert out.index('role="alert"') < out.index("<strong>confirmed:</strong>")
    unchanged = '<p class="ctx">the image file itself is unchanged'
    assert (unchanged in out) == (not res["path"])
    assert ("<p>licence: not stated by publisher (" in out) == (not res["license_url"])
    assert "<a " not in out, "a licence URL became a link"
    if res["sha256"]:
        assert f"<p>sha256: <code>{res['sha256'][:16]}…</code>" in out
    else:
        assert "<p>sha256: " not in out, out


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


# Inherited by every plain JS object. Hypothesis's own string constants include
# "__proto__", so the property above drew one only on a lucky seed: it failed
# one CI run (inside the equivalence registry) and passed when re-run alone.
PROTOTYPE_NAMES = [
    "__proto__",
    "constructor",
    "toString",
    "valueOf",
    "hasOwnProperty",
    "isPrototypeOf",
    "propertyIsEnumerable",
    "toLocaleString",
]


@pytest.mark.parametrize("name", PROTOTYPE_NAMES)
def test_a_verdict_named_like_an_object_member_renders_as_itself(page, name):
    # Positive control: a mapped verdict still gets its friendly label.
    check_deck_row(page, {**ROW, "reuse": "reuse-ok-attribution-required"})
    assert '<span class="badge ">CC-BY: cite it</span>' in page(
        "deckRow", {**ROW, "reuse": "reuse-ok-attribution-required"}
    )

    r = {**ROW, "reuse": name}
    check_deck_row(page, r)
    assert f'<span class="badge warn">{name}</span>' in page("deckRow", r)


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
    assert ('<span class="ctx">(decorative)</span>' in out) == r["decorative"]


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


# ------------------------------------------- a field holding the page's words

# Every field the page shows goes through esc(), so a field's text can never
# hold `<` or `"`; the page's own words can. A property that looks for a bare
# phrase over the whole output ("sha256", "found in your corpus") also finds it
# in a citation or a title that happens to say it, and Hypothesis does feed
# such text: st.text() draws from the string constants of every local module
# imported (`figcite.*`), and "sha256" is one. That failed
# test_confirmed_puts_a_retraction_first_and_only_then once in the equivalence
# registry's runs on CI for a page that was right. So each needle a property
# reads carries markup, and these feed every phrase the page prints, and every
# constant Hypothesis would, into every text field of a valid input.
PAGE_WORDS = [
    "sha256",
    "sha256: ",
    "RETRACTED",
    "confirmed:",
    "the image file itself is unchanged",
    "not stated by publisher",
    "Enter a DOI by hand below.",
    "(unconfirmed)",
    "no source inferred",
    "LOOKUP FAILED: x",
    "found in your corpus",
    "searched: this figure is not in your corpus",
    "COULD NOT DECIDE: ",
    "figcite confirm",
    "leads from your open tabs",
    "(decorative)",
    "E0/doi",
    "L1/doi",
]
_CAND = {"title": "t", "source": "s", "score": 0, "container": "c", "year": 2001, "doi": "d"}
_MATCH_E = {"evidence": True, "source": "s", "title": "t", "score": 3, "score_label": ""}
_MATCH_L = {"evidence": False, "source": "s", "title": "t"}
_RES = {"citation": "c", "license_url": "", "reuse": "", "path": "", "sha256": ""}
# (checker, inputs it accepts, keys outside a text strategy's domain).
VALID = [
    (
        check_card,
        [
            ({**ITEM, "candidates": [], "doi": None, "error": None},),
            ({**ITEM, "candidates": [_CAND]},),
            ({**ITEM, "candidates": [], "doi": "10.1/x"},),
            ({**ITEM, "candidates": [], "doi": "10.1/x", "grounded": True},),
            ({**ITEM, "candidates": [], "doi": None, "error": "e"},),
        ],
        (),
    ),
    (check_card_or_failure, [({"ref": "r", "cli_ref": "0", "candidates": [None]},)], ()),
    (
        check_whereis,
        [
            (v, "r", [dict(_MATCH_E), dict(_MATCH_L)])
            for v in ("match", "no-match", "could-not-decide")
        ],
        (),
    ),
    (
        check_confirmed,
        [
            ({**_RES, "retracted": False},),
            ({**_RES, "retracted": True, "license_url": "l", "path": "p", "sha256": "ab" * 10},),
        ],
        ("sha256",),
    ),
    (
        check_deck_row,
        [
            (ROW,),
            ({**ROW, "ref": "r", "retracted": True, "decorative": True, "duplicate_of": ["x"]},),
        ],
        ("source_kind",),
    ),
]


def _with_text(value, word, skip, only=None, at=()):
    """`value` with its string leaves set to `word`: every leaf, or only the
    one at path `only`. Keys in `skip` keep their value."""
    if isinstance(value, str):
        return word if only is None or only == at else value
    if isinstance(value, dict):
        return {
            k: v if k in skip else _with_text(v, word, skip, only, (*at, k))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        out = [_with_text(v, word, skip, only, (*at, i)) for i, v in enumerate(value)]
        return type(value)(out)
    return value


def _leaves(value, skip, at=()):
    if isinstance(value, str):
        yield at
    elif isinstance(value, dict):
        for k, v in value.items():
            if k not in skip:
                yield from _leaves(v, skip, (*at, k))
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            yield from _leaves(v, skip, (*at, i))


def _copy(args):
    return json.loads(json.dumps(args))


@pytest.mark.parametrize("checker,inputs,skip", VALID, ids=[v[0].__name__ for v in VALID])
def test_a_field_holding_the_pages_own_words_is_not_taken_for_them(page, checker, inputs, skip):
    # Positive control first: every base input is one the page renders right.
    for args in inputs:
        checker(page, *_copy(args))
    tried = 0
    for args in inputs:
        for leaf in _leaves(args, skip):
            for word in PAGE_WORDS:
                changed = _with_text(_copy(args), word, skip, only=leaf)
                try:
                    checker(page, *changed)
                except AssertionError as e:
                    raise AssertionError(f"{leaf} = {word!r} in {changed!r}: {e}") from e
                tried += 1
    assert tried > len(PAGE_WORDS), "no text field was reached"


def _hypothesis_constant_pool():
    """The strings Hypothesis's st.text() mixes in, from its own collector.

    Only those st.text() can draw: its default alphabet leaves out the
    surrogate category, so a constant holding a lone surrogate is never fed
    to these properties. (One such constant, a regex range in `figcite`, does
    make card() throw URIError from encodeURIComponent; that is recorded in
    the PR as an open finding, not covered here.)

    Hypothesis's own built-in strings are in the pool too: "__proto__" is one
    of them, and deckRow() threw for it, but the property only drew it on a
    lucky seed, so it failed one CI run and passed when re-run alone."""
    import importlib
    import pkgutil

    import figcite
    from hypothesis.internal.conjecture.providers import GLOBAL_CONSTANTS
    from hypothesis.internal.constants_ast import constants_from_module

    pool = set(GLOBAL_CONSTANTS.strings)
    assert "__proto__" in pool, "Hypothesis's built-in strings moved"
    for m in pkgutil.iter_modules(figcite.__path__):
        try:
            mod = importlib.import_module(f"figcite.{m.name}")
        except ImportError:  # an optional extra this environment lacks
            continue
        pool |= set(constants_from_module(mod, limit=False).strings)
    return sorted(s for s in pool if not any(0xD800 <= ord(c) <= 0xDFFF for c in s))


def test_hypothesis_own_constants_are_not_taken_for_the_pages_words(page):
    pool = _hypothesis_constant_pool()
    assert "sha256" in pool, "the collision this test was written for left the pool"
    for checker, inputs, skip in VALID:
        for args in inputs:
            for word in pool:
                changed = _with_text(_copy(args), word, skip)
                try:
                    checker(page, *changed)
                except AssertionError as e:
                    raise AssertionError(
                        f"{checker.__name__} with every field {word!r}: {e}"
                    ) from e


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
