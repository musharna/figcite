"""A candidate scored 0 shows its score, not a blank.

The candidate radio rendered `esc(c.score || "")`, and `0 || ""` is the empty
string. CrossRef's `search_bibliographic` stores `round(float(score), 1)`, so a
work CrossRef ranks below 0.05 -- or one its reply carries no score for, which
the client reads as 0 -- reached the card as 0 and was shown with no score at
all, while `figcite pending` printed `score   0.0` for the same candidate. The
Where-is screen had this exact bug and fixed it with `??` (see its comment in
webui.py); the pending card's copy of the expression was missed.

The candidates are built by the real `crossref.search_bibliographic` from a
CrossRef reply (the HTTP call is replaced, nothing else), then rendered by the
page's own `card()` under node.
"""

from __future__ import annotations

import json

import pytest

from figcite import crossref
from tests.webui_js import NODE, run_checks

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


class _Reply:
    def __init__(self, items):
        self._items = items

    def raise_for_status(self):
        return None

    def json(self):
        return {"message": {"items": self._items}}


def _candidates(monkeypatch):
    items = [
        {"DOI": "10.1/unscored", "title": ["No score in the reply"]},
        {"DOI": "10.1/tiny", "title": ["Ranked near zero"], "score": 0.04},
        {"DOI": "10.1/ranked", "title": ["Ranked"], "score": 12.34},
    ]
    monkeypatch.setattr(crossref, "throttled_get", lambda url, **kw: _Reply(items))
    cands = crossref.search_bibliographic("a title long enough to search")
    assert [c["score"] for c in cands] == [0.0, 0.0, 12.3], "premise: CrossRef's own scores"
    return cands


def test_a_zero_score_is_shown_as_zero(tmp_path, monkeypatch):
    cands = _candidates(monkeypatch)
    checks = f"""
const html = card({{ref: "staged:clip-1.png", doi: null, candidates: {json.dumps(cands)}}});
// The score sits between the source badge and the em dash before the title.
const scores = [...html.matchAll(/<\\/span>\\s*([^<]*?)\\s*&mdash;/g)].map((m) => m[1]);
check("positive control: a non-zero score is shown", scores[2] === "12.3", JSON.stringify(scores));
check("an unscored candidate's score is shown as 0", scores[0] === "0", JSON.stringify(scores));
check("a score that rounds to 0 is shown as 0", scores[1] === "0", JSON.stringify(scores));
check("a candidate with no score field at all still renders blank, not 'undefined'",
  !card({{ref: "r", doi: null, candidates: [{{title: "t", source: "zotero"}}]}})
    .includes("undefined"));
"""
    r = run_checks(tmp_path, checks)
    assert r.returncode == 0, f"{r.stdout}\n{r.stderr}"
