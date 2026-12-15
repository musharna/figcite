"""The .bib `figcite bib` writes, read back the way BibTeX reads it.

tests/test_bibtex.py and tests/test_bibtex_contract.py compare the text of one
entry at a time. Neither reads the file back, so neither could see an entry
whose text was exactly as written and still took its neighbours down with it.
BibTeX finds where a field and an entry end by counting braces, ALL of them:
it does not know that `\\{` is an escape. So one value with a brace that has no
partner (a title's `{`, a URL's `}`, a 27th cite key's suffix after `z`, which
is `{`) moves the end of its entry onto the next one, and the file loses an
entry while looking whole. And BibTeX splits an author list on the word `and`
wherever it stands at brace depth 0, including inside a single corporate name
CrossRef gave as one author ("Logistical coordination and management").

`read_bib` below is a strict reader with BibTeX's rules: an entry ends at its
own balanced closing brace, a field value is everything to its balanced
closing brace, nothing but whitespace or `%` comment lines may stand between
entries, and `author` splits on a whitespace-delimited `and` at depth 0, in any
letter case. The one real consumer, ghostcite's own BibTeX parser, is driven
in `test_ghostcite_reads_back_every_entry` when ghostcite is installed.
"""

from __future__ import annotations

import re

import pytest

from figcite import bibtex
from figcite.provenance import Record

# ----------------------------------------------------------- a strict reader


def _balanced_end(text: str, open_at: int) -> int:
    """Index just past the brace that closes the one at `open_at`, counting
    every brace as BibTeX does (a backslash escapes nothing here)."""
    depth = 0
    for i in range(open_at, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return i + 1
    raise AssertionError(
        f"unterminated brace opened at {open_at}: {text[open_at : open_at + 80]!r}"
    )


_KEY = re.compile(r"[A-Za-z0-9_:./+-]+")
_FIELD_HEAD = re.compile(r"\s*(\w+)\s*=\s*\{")


def read_bib(text: str) -> list[dict]:
    """Every entry in `text` as {"key", "type", fields...}; raises on anything
    BibTeX would read differently from how it was meant."""
    entries, pos = [], 0
    while True:
        at = text.find("@", pos)
        gap = text[pos:] if at < 0 else text[pos:at]
        stray = [ln for ln in gap.splitlines() if ln.strip() and not ln.lstrip().startswith("%")]
        assert not stray, f"text between entries: {stray!r}"
        if at < 0:
            return entries
        m = re.compile(r"@(\w+)\{").match(text, at)
        assert m, f"not an entry head at {at}: {text[at : at + 40]!r}"
        end = _balanced_end(text, m.end() - 1)
        body = text[m.end() : end - 1]
        key, sep, rest = body.partition(",")
        assert sep, f"entry with no fields: {body[:80]!r}"
        assert _KEY.fullmatch(key), f"not a BibTeX key: {key!r}"
        entry = {"type": m.group(1), "key": key}
        i = 0
        while rest[i:].strip():
            f = _FIELD_HEAD.match(rest, i)
            assert f, f"not a field at {rest[i : i + 60]!r}"
            stop = _balanced_end(rest, f.end() - 1)
            name = f.group(1)
            assert name not in entry, f"field {name} twice in {key}"
            entry[name] = rest[f.end() : stop - 1]
            i = stop
            tail = re.compile(r"\s*,?").match(rest, i)
            i = tail.end() if tail else i
        entries.append(entry)
        pos = end


def split_authors(field: str) -> list[str]:
    """BibTeX's name-list split: a whitespace-delimited `and`, any case, at
    brace depth 0."""
    names, depth, start, i = [], 0, 0, 0
    while i < len(field):
        ch = field[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif depth == 0 and ch.isspace():
            m = re.compile(r"\s+and\s+", re.I).match(field, i)
            if m:
                names.append(field[start:i])
                start = i = m.end()
                continue
        i += 1
    names.append(field[start:])
    return names


def _rec(**kw) -> Record:
    base = dict(
        doi="10.1/a",
        authors=["Harris, Charles R."],
        year=2020,
        title="T",
        container="Nature",
        source_kind="pdf-crop",
        confirmed=True,
    )
    base.update(kw)
    return Record(**base)


def test_the_reader_refuses_what_bibtex_would_misread():
    """Seen to fail, on the reader itself: each malformed file is refused, and
    a well-formed one with the same entries reads back whole."""
    good = "% c\n@article{k1,\n  title = {a \\{b\\} c},\n  doi = {10.1/a}\n}\n\n@article{k2,\n  doi = {10.1/b}\n}\n"
    assert [e["key"] for e in read_bib(good)] == ["k1", "k2"]
    assert read_bib(good)[0]["title"] == "a \\{b\\} c"
    for bad in (
        "@article{k1,\n  title = {a \\{ b},\n  doi = {10.1/a}\n}\n\n@article{k2,\n  doi = {10.1/b}\n}\n",
        "@article{k1,\n  title = {a \\} b},\n  doi = {10.1/a}\n}\n",
        "@article{k{,\n  doi = {10.1/a}\n}\n",
        "@article{k1,\n  doi = {10.1/a}\n}\nstray\n",
    ):
        with pytest.raises(AssertionError):
            read_bib(bad)
    assert split_authors("A, B and {C and D} AND E") == ["A, B", "{C and D}", "E"]


# ----------------------------------------------- cite keys past the alphabet


def test_cite_key_suffixes_go_on_past_z_with_letters():
    """After `z`, `chr(ord('a') + 26)` is `{`: the 27th key was `harris2020{`,
    a brace in the key that BibTeX counts, so that entry ran on into the next."""
    taken: set[str] = set()
    keys = [bibtex.cite_key(_rec(), taken) for _ in range(30)]
    # Positive control: the first 27 keys are the ones figcite always gave.
    assert keys[:27] == ["harris2020"] + [f"harris2020{c}" for c in "abcdefghijklmnopqrstuvwxyz"]
    assert keys[27:] == ["harris2020aa", "harris2020ab", "harris2020ac"]
    assert len(set(keys)) == 30
    assert all(re.fullmatch(r"[a-z0-9]+", k) for k in keys), keys


@pytest.mark.parametrize("n", [3, 30, 60, 800])
def test_every_work_without_author_or_year_reads_back(n):
    """CrossRef gives no author for many datasets and front-matter items, and
    every one of them is `anonnd`. Thirty of them in a deck lost entries."""
    recs = [_rec(doi=f"10.1/{i}", authors=[], year=None, title=f"T{i}") for i in range(n)]
    rep = bibtex.records_to_bibtex(recs)
    got = read_bib(rep["bibtex"])
    assert rep["included"] == n
    assert [e["doi"] for e in got] == [f"10.1/{i}" for i in range(n)]
    assert len({e["key"] for e in got}) == n
