"""Hand a deck's figure sources to ghostcite at manuscript time.

**Why BibTeX and not a DOI list.** ghostcite catches ghost citations by
comparing the byline you CLAIM against the byline CrossRef reports. A bare DOI
list claims nothing, so there is nothing to disagree with. Measured 2026-08-16
against ghostcite: a file of two real DOIs produced 0 findings, while the same
two as BibTeX entries -- one with a fabricated author -- produced exactly 1, on
the fabricated one. So the handoff has to emit author/year/title, not just the
identifier, or the check is inert while looking like it ran.

**Why unconfirmed records are excluded by default.** An unconfirmed record is a
machine's guess about which paper a figure came from. Emitting those into a
manuscript bibliography is precisely the ghost-citation failure this is meant to
prevent, and ghostcite would not catch it: the byline would match the DOI
perfectly, because both came from CrossRef. It is the DOI-to-FIGURE link that is
unverified, and no bibliography checker can see that. They are counted and
reported instead, and `include_unconfirmed=True` is available for someone who
knows what they are asking for.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Iterable, Optional

from .provenance import Record

GHOSTCITE = "ghostcite"

# BibTeX special characters. A title containing a bare & or % silently breaks
# the .bib for whatever reads it next, which usually surfaces as a missing
# reference rather than an error.
_TEX_ESCAPES = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}


# A brace with no partner in the value. BibTeX finds where a field, and the
# entry around it, ends by counting braces, ALL of them: it does not read `\{`
# as an escape. So `\{` and `\}` are safe only in pairs; a lone one moved the
# end of its entry onto the next and the file lost an entry while looking
# whole. A lone brace is written as the text command LaTeX prints as that same
# brace, which holds no brace of its own that BibTeX could miscount.
_LONE_BRACE = {"{": r"\textbraceleft{}", "}": r"\textbraceright{}"}
# In a DOI or URL, which are written as they are, the same brace percent-encoded.
_LONE_BRACE_IN_LINK = {"{": "%7B", "}": "%7D"}


def _lone_braces(s: str) -> set[int]:
    """Positions of the braces in `s` that have no partner."""
    opened: list[int] = []
    lone: set[int] = set()
    for i, ch in enumerate(s):
        if ch == "{":
            opened.append(i)
        elif ch == "}":
            if opened:
                opened.pop()
            else:
                lone.add(i)
    return lone | set(opened)


def escape(s: str) -> str:
    s = s or ""
    lone = _lone_braces(s)
    out = []
    for i, ch in enumerate(s):
        out.append(_LONE_BRACE[ch] if i in lone else _TEX_ESCAPES.get(ch, ch))
    return "".join(out)


def _link(s: str) -> str:
    """A DOI or URL as it is, but for a lone brace, which is percent-encoded."""
    lone = _lone_braces(s)
    return "".join(_LONE_BRACE_IN_LINK[ch] if i in lone else ch for i, ch in enumerate(s))


def cite_key(rec: Record, taken: Optional[set[str]] = None) -> str:
    """A stable, unique key: firstauthor + year, disambiguated by suffix.

    Keyed off the author and year rather than a hash so the .bib stays readable
    and diffable across runs; collisions get a, b, c the way BibTeX users
    already expect.
    """
    who = ""
    if rec.authors:
        who = rec.authors[0].split(",")[0]
    who = re.sub(r"[^A-Za-z]", "", who) or "anon"
    base = f"{who.lower()}{rec.year or 'nd'}"
    if taken is None:
        return base
    key, n = base, 0
    while key in taken:
        key = f"{base}{_suffix(n)}"
        n += 1
    taken.add(key)
    return key


def _suffix(n: int) -> str:
    """The n-th disambiguating suffix: a..z, then aa, ab, .. az, ba, ..

    Letters only, the way spreadsheet columns count. `chr(ord('a') + n)` ran
    past `z` into `{`, a brace BibTeX counts, so a 27th work by one author in
    one year (or a 27th with no author and no year, all `anonnd`) wrote a key
    that ended its entry on the next one.
    """
    out = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(ord("a") + r) + out
    return out


def _authors_field(rec: Record) -> str:
    """BibTeX 'and'-joined authors, in the 'Family, Given' form CrossRef gave us.

    Passed through verbatim rather than reformatted: ghostcite compares the
    first author's surname, and every reformat is a chance to corrupt exactly
    the field being checked.
    """
    return " and ".join(_one_name(escape(a)) for a in rec.authors) if rec.authors else ""


# BibTeX splits a name list at the word `and`, in any letter case, wherever it
# stands between spaces outside braces. CrossRef credits group authors by name
# alone ("Logistical coordination and management", Tabula Muris), so one such
# author became two. Braced, the word stays inside its name and nothing else
# about the name changes.
_AND_WORD = re.compile(r"(?<!\S)(and)(?!\S)", re.IGNORECASE)


def _one_name(name: str) -> str:
    return _AND_WORD.sub(r"{\1}", name)


def entry(rec: Record, key: str) -> str:
    """One @article entry. Only fields we actually have are emitted."""
    fields: list[tuple[str, str]] = []
    if rec.authors:
        fields.append(("author", _authors_field(rec)))
    if rec.title:
        fields.append(("title", escape(rec.title)))
    if rec.year:
        fields.append(("year", str(rec.year)))
    if rec.container:
        fields.append(("journal", escape(rec.container)))
    if rec.doi:
        fields.append(("doi", _link(rec.doi)))
    if rec.url:
        fields.append(("url", _link(rec.url)))
    # Carried so a human reading the .bib can see what the machine believed.
    notes = []
    if not rec.confirmed:
        notes.append("UNCONFIRMED figure-to-DOI link")
    if rec.retracted:
        notes.append("CrossRef flags this work as RETRACTED")
    if rec.reuse and rec.reuse != "unknown":
        notes.append(f"reuse: {rec.reuse}")
    if notes:
        fields.append(("note", escape("; ".join(notes))))
    body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields)
    return f"@article{{{key},\n{body}\n}}"


def records_to_bibtex(records: Iterable[Record], *, include_unconfirmed: bool = False) -> dict:
    """Render records as BibTeX. Returns {bibtex, included, skipped_*}.

    Skips are counted and returned rather than dropped quietly -- a bibliography
    that is short because entries vanished looks identical to one that is short
    because the deck was small.
    """
    taken: set[str] = set()
    entries: list[str] = []
    seen_doi: set[str] = set()
    no_doi = 0
    unconfirmed = 0
    own_work = 0

    records = [r for r in records if r is not None]
    # Whether CrossRef flags a work as retracted, and whether a human tied ANY
    # figure to it, are facts about the work, so its one entry carries them
    # whichever of its figures comes first. Written from the first alone, the
    # RETRACTED note (looked up when that figure was captured) and the
    # UNCONFIRMED label changed with the order of the slides.
    cited = [(r.doi.lower(), r) for r in records if r.doi and r.source_kind != "generated"]
    retracted = {doi for doi, r in cited if r.retracted}
    confirmed = {doi for doi, r in cited if r.confirmed}

    for rec in records:
        if rec.source_kind == "generated":
            own_work += 1
            continue
        if not rec.doi:
            no_doi += 1
            continue
        if not rec.confirmed and not include_unconfirmed:
            unconfirmed += 1
            continue
        doi = rec.doi.lower()
        if doi in seen_doi:
            continue  # one entry per work, however many figures came from it
        seen_doi.add(doi)
        rec = replace(rec, confirmed=doi in confirmed, retracted=doi in retracted)
        entries.append(entry(rec, cite_key(rec, taken)))

    header = (
        "% Generated by `figcite bib`. Every entry is a work a figure in this\n"
        "% deck was taken from. Author/year/title come from CrossRef, not from\n"
        "% recall, so they can be cross-checked -- run `ghostcite <this file>`.\n"
    )
    return {
        "bibtex": header + "\n" + "\n\n".join(entries) + ("\n" if entries else ""),
        "included": len(entries),
        "skipped_unconfirmed": unconfirmed,
        "skipped_no_doi": no_doi,
        "skipped_own_work": own_work,
    }


# ------------------------------------------------------------------ ghostcite


def ghostcite_available() -> Optional[str]:
    return shutil.which(GHOSTCITE)


def run_ghostcite(bib_path: str | Path, timeout: int = 600) -> dict:
    """Run ghostcite over the emitted .bib and return its parsed JSON.

    A missing ghostcite raises rather than returning an empty result: "no
    findings" and "the checker never ran" must not look the same.
    """
    exe = ghostcite_available()
    if not exe:
        raise RuntimeError(
            f"{GHOSTCITE} is not on PATH; install it with `pipx install ghostcite` "
            f"(a missing checker is not a clean bibliography)"
        )
    try:
        r = subprocess.run(
            [exe, "--json", str(bib_path)],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except OSError as e:
        # The OS refused to start it. For a script whose #! interpreter is gone
        # (a pipx shim after a Python upgrade) the kernel reports ENOENT against
        # the script itself, so the raw error names a file that does exist.
        raise RuntimeError(
            f"{GHOSTCITE} at {exe} is on PATH but could not be started "
            f"({e.strerror or e}); if it is a script, its #! interpreter may be "
            f"gone (after a Python upgrade, `pipx reinstall ghostcite`)"
        ) from e
    import json

    try:
        return json.loads(r.stdout)
    except Exception as e:
        raise RuntimeError(
            f"could not parse {GHOSTCITE} output (exit {r.returncode}): "
            f"{r.stderr.strip()[:300] or r.stdout[:300]}"
        ) from e
