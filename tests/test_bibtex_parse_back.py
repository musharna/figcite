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
from dataclasses import replace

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


# ------------------------------------------------------- unmatched braces


@pytest.mark.parametrize(
    "value",
    ["a { b", "a } b", "} a {", "{{x}", "{x}}", "x}{y", "\\{", "{\\}", "}" * 5],
)
@pytest.mark.parametrize("field", ["title", "container", "authors"])
def test_a_brace_without_a_partner_stays_inside_its_own_entry(field, value):
    """One record's stray brace took the entry after it (or the rest of the
    file) with it. Each entry now reads back with its own DOI, next to an
    ordinary one."""
    v = [value + ", X"] if field == "authors" else value
    recs = [_rec(doi="10.1/before"), _rec(doi="10.1/odd", **{field: v}), _rec(doi="10.1/after")]
    got = read_bib(bibtex.records_to_bibtex(recs)["bibtex"])
    assert [e["doi"] for e in got] == ["10.1/before", "10.1/odd", "10.1/after"]
    assert got[2].pop("key").startswith("harris2020")
    assert got[2] == {
        "type": "article",
        "author": "Harris, Charles R.",
        "title": "T",
        "year": "2020",
        "journal": "Nature",
        "doi": "10.1/after",
    }


@pytest.mark.parametrize(
    "raw,escaped",
    [
        # Positive control: braces that pair keep the escape they always had.
        ("{x}", "\\{x\\}"),
        ("a {b {c}} d", "a \\{b \\{c\\}\\} d"),
        ("f(x) = {y : y \\in S}", "f(x) = \\{y : y \\textbackslash{}in S\\}"),
        # One without a partner is written as the brace's text command,
        # which LaTeX prints as the same brace and BibTeX does not count.
        ("a { b", "a \\textbraceleft{} b"),
        ("a } b", "a \\textbraceright{} b"),
        ("} {x} {", "\\textbraceright{} \\{x\\} \\textbraceleft{}"),
        ("{{x}", "\\textbraceleft{}\\{x\\}"),
    ],
)
def test_escape_keeps_paired_braces_and_neutralises_lone_ones(raw, escaped):
    assert bibtex.escape(raw) == escaped


@pytest.mark.parametrize("field", ["doi", "url"])
@pytest.mark.parametrize(
    "value,written",
    [
        ("https://x.org/?q={", "https://x.org/?q=%7B"),
        ("https://x.org/}a{b}", "https://x.org/%7Da{b}"),
        # Positive control: a link whose braces pair is written as it is.
        ("https://x.org/?q={a}", "https://x.org/?q={a}"),
        ("https://x.org/a_b?x=1&y=2%20", "https://x.org/a_b?x=1&y=2%20"),
    ],
)
def test_a_link_with_a_lone_brace_is_percent_encoded_not_left_to_break_the_file(
    field, value, written
):
    """A DOI and a url are written as they are (a link is not prose), so a
    lone brace in one went into the file raw. `%7B`/`%7D` are the same
    character in a link, and BibTeX does not count them."""
    kw = {"url": value} if field == "url" else {"doi": "10.1/odd" + value[len("https://x.org/") :]}
    recs = [_rec(**kw), _rec(doi="10.1/after")]
    got = read_bib(bibtex.records_to_bibtex(recs)["bibtex"])
    want = written if field == "url" else "10.1/odd" + written[len("https://x.org/") :]
    assert got[0][field] == want
    assert got[1]["doi"] == "10.1/after"


# --------------------------------------------- "and" inside one author's name


@pytest.mark.parametrize("word", ["and", "AND", "And"])
def test_an_and_inside_one_authors_name_does_not_split_it(word):
    """CrossRef lists group authors by name alone, e.g. Tabula Muris
    (10.1038/s41586-018-0590-4) credits "Logistical coordination and
    management". BibTeX split that one author into two, at the word `and`."""
    name = f"Logistical coordination {word} management"
    rec = _rec(authors=["Tabula Muris Consortium", name, "Quake, Stephen R."])
    got = read_bib(bibtex.records_to_bibtex([rec])["bibtex"])
    names = split_authors(got[0]["author"])
    assert len(names) == 3, names
    assert names[0] == "Tabula Muris Consortium"
    assert names[1] == f"Logistical coordination {{{word}}} management"
    assert names[2] == "Quake, Stephen R."


@pytest.mark.parametrize(
    "name",
    ["Anand, R.", "Sandra, Andrews", "Andersen, Hans C.", "Brand-and-Co, Ltd", "Wand,  and"],
)
def test_and_inside_a_word_is_not_touched(name):
    """Positive control: only a whole word `and` splits a BibTeX name list, so
    only that is protected; every other name is passed through as before."""
    got = bibtex._authors_field(_rec(authors=[name, "Smith, J."]))
    if name == "Wand,  and":
        assert got == "Wand,  {and} and Smith, J."
    else:
        assert got == f"{name} and Smith, J."
    assert len(split_authors(got)) == 2


# ------------------------------------------------------ the real reader


PATHOLOGICAL = [
    *[_rec(doi=f"10.1/anon{i}", authors=[], year=None, title=f"T{i}") for i in range(28)],
    _rec(doi="10.1/lone-open", title="a { b"),
    _rec(doi="10.1/close-open", title="a } b {"),
    _rec(doi="10.1/url", url="https://x.org/?q={"),
    _rec(doi="10.1/tm", authors=["Logistical coordination and management", "Quake, Stephen R."]),
    _rec(doi="10.1/last", authors=["Harris, Charles R."]),
]


def test_the_strict_reader_reads_back_every_pathological_entry():
    rep = bibtex.records_to_bibtex(PATHOLOGICAL)
    got = read_bib(rep["bibtex"])
    assert [e["doi"] for e in got] == [r.doi for r in PATHOLOGICAL]


@pytest.mark.live
def test_ghostcite_reads_back_every_entry():
    """The same file through ghostcite's own BibTeX parser, the reader `figcite
    bib --check` hands it to. Offline: parsing touches no network. Marked live
    because ghostcite is not a dependency, so this runs where it is installed.
    """
    parsers = pytest.importorskip("ghostcite.parsers.bibtex")
    cites = parsers.parse_bibtex(bibtex.records_to_bibtex(PATHOLOGICAL)["bibtex"])
    assert [c.doi for c in cites] == [r.doi for r in PATHOLOGICAL]
    by_doi = {c.doi: c for c in cites}
    # The group author is one name, so the first author ghostcite compares is
    # that whole name's last word, not "coordination".
    assert by_doi["10.1/tm"].claimed_first_author == "management"
    assert by_doi["10.1/last"].claimed_first_author == "Harris"
    assert by_doi["10.1/close-open"].claimed_title.startswith("a \\textbraceright{} b")


# ----------------------------------------- one work cited by several figures


def test_a_retraction_on_any_figure_of_a_work_reaches_its_entry():
    """Two figures from one paper, looked up in CrossRef on either side of its
    retraction: the entry was written from whichever came first, so the
    RETRACTED note depended on the order of the slides."""
    before, after = _rec(retracted=False), _rec(retracted=True)
    for recs in ([before, after], [after, before]):
        got = read_bib(bibtex.records_to_bibtex(recs)["bibtex"])
        assert len(got) == 1
        assert got[0]["note"] == "CrossRef flags this work as RETRACTED"
    # Positive control: a work no figure flags carries no note.
    assert "note" not in read_bib(bibtex.records_to_bibtex([before, before])["bibtex"])[0]


def test_a_retraction_seen_only_on_an_unconfirmed_figure_still_reaches_the_entry():
    """Retraction is CrossRef's fact about the DOI; it does not depend on
    whether a human confirmed which figure came from it."""
    rep = bibtex.records_to_bibtex([_rec(), _rec(confirmed=False, retracted=True)])
    assert rep["included"] == 1 and rep["skipped_unconfirmed"] == 1
    assert read_bib(rep["bibtex"])[0]["note"] == "CrossRef flags this work as RETRACTED"


def test_a_work_one_figure_confirmed_is_not_labelled_unconfirmed():
    """With --include-unconfirmed, a work whose first figure was unconfirmed and
    whose second was confirmed was labelled "UNCONFIRMED figure-to-DOI link";
    in the other order it was not."""
    unconf, conf = _rec(confirmed=False), _rec(confirmed=True)
    for recs in ([unconf, conf], [conf, unconf]):
        got = read_bib(bibtex.records_to_bibtex(recs, include_unconfirmed=True)["bibtex"])
        assert len(got) == 1 and "note" not in got[0], got
    # Positive control: a work no figure confirmed keeps its label.
    got = read_bib(bibtex.records_to_bibtex([unconf, unconf], include_unconfirmed=True)["bibtex"])
    assert got[0]["note"] == "UNCONFIRMED figure-to-DOI link"


def test_records_given_as_a_one_shot_iterator_are_all_read():
    """`records` is any iterable; a generator can be read only once."""
    recs = [_rec(doi="10.1/a"), _rec(doi="10.1/b", retracted=True), _rec(doi="10.1/a")]
    rep = bibtex.records_to_bibtex(r for r in recs)
    got = read_bib(rep["bibtex"])
    assert [e["doi"] for e in got] == ["10.1/a", "10.1/b"]
    assert [e.get("note") for e in got] == [None, "CrossRef flags this work as RETRACTED"]


def test_the_records_handed_in_are_not_changed():
    rec = _rec(confirmed=False)
    twin = replace(rec, confirmed=True, retracted=True)
    bibtex.records_to_bibtex([rec, twin], include_unconfirmed=True)
    assert rec.confirmed is False and rec.retracted is False


# ------------------------------------------------------------- properties
#
# The cases above are the ones a review thought of. These run the same reader
# over generated records: text built from BibTeX's specials, lone and paired
# braces, the word `and` in its cases, non-ASCII and line breaks, DOIs that
# collide by case, and every inclusion flag. Deterministic, as in
# tests/test_property_fuzz.py: the same examples every run, no database.

from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

_PROPS = settings(max_examples=300, derandomize=True, database=None, deadline=None)

_TOKENS = [
    *"ab Z,.\\&%$#_~^{}",
    "and",
    " and ",
    " AND ",
    "Anand",
    "é",
    "李",
    "\n",
    "\t",
    "textbackslash",
]
_text = st.lists(st.sampled_from(_TOKENS), max_size=12).map("".join)
_DOIS = ["10.1/a", "10.1/A", "10.2/b{", "10.3/c}d{e}", "", None]


def _reuse_of(doi):
    # Held fixed per work: which of two figures' differing reuse verdicts an
    # entry should carry is listed for the owner, not decided here.
    return "unknown" if not doi else f"reuse-{len(doi)}"


_records = st.lists(
    st.one_of(
        st.none(),
        st.builds(
            lambda doi, **kw: Record(doi=doi, reuse=_reuse_of(doi), **kw),
            doi=st.sampled_from(_DOIS),
            # A blank name makes an empty slot in BibTeX's name list. CrossRef
            # never gives one and figcite never writes one; what a hand-edited
            # record's blank name should become is listed for the owner.
            authors=st.lists(_text.filter(str.strip), max_size=4),
            year=st.none() | st.integers(-50, 3000),
            title=_text,
            container=_text,
            url=st.none() | _text,
            confirmed=st.booleans(),
            retracted=st.booleans(),
            source_kind=st.sampled_from(["pdf-crop", "browser", "generated"]),
        ),
    ),
    max_size=40,
)

_ESCAPES = sorted(
    {*bibtex._TEX_ESCAPES.values(), *bibtex._LONE_BRACE.values()}, key=len, reverse=True
)


def _depths_ok(s: str) -> bool:
    depth = 0
    for ch in s:
        depth += (ch == "{") - (ch == "}")
        if depth < 0:
            return False
    return depth == 0


@_PROPS
@given(_text)
def test_escape_is_balanced_and_leaves_no_bare_special(raw):
    out = bibtex.escape(raw)
    assert _depths_ok(out)
    rest = out
    for esc in _ESCAPES:
        rest = rest.replace(esc, "")
    assert not set(rest) & set("\\&%$#_~^{}"), (raw, out, rest)
    # Positive control: text with no special in it comes through as it is.
    plain = "".join(ch for ch in raw if ch not in "\\&%$#_~^{}")
    assert bibtex.escape(plain) == plain


@_PROPS
@given(_text)
def test_a_link_is_balanced_and_unchanged_when_its_braces_pair(raw):
    out = bibtex._link(raw)
    assert _depths_ok(out)
    assert out.replace("%7B", "{").replace("%7D", "}") == raw.replace("%7B", "{").replace(
        "%7D", "}"
    )
    if _depths_ok(raw):
        assert out == raw


@_PROPS
@given(
    st.lists(
        st.tuples(st.lists(_text, max_size=2), st.none() | st.integers(-50, 3000)), max_size=4
    ),
    # Each work repeated up to 80 times: past the 26th, where `z` ran into `{`.
    st.integers(1, 80),
)
def test_cite_keys_sharing_a_taken_set_are_distinct_bibtex_keys(pairs, times):
    taken: set[str] = set()
    keys = [bibtex.cite_key(Record(authors=a, year=y), taken) for a, y in pairs * times]
    assert len(set(keys)) == len(keys)
    assert all(re.fullmatch(r"[a-z]+(-?[0-9]+|nd)[a-z]*", k) for k in keys), keys
    assert taken == set(keys)


def _model(recs, include_unconfirmed):
    """What records_to_bibtex must report, worked out independently."""
    first, counts, dups = {}, dict(unconfirmed=0, no_doi=0, own_work=0), 0
    for r in recs:
        if r is None:
            continue
        if r.source_kind == "generated":
            counts["own_work"] += 1
        elif not r.doi:
            counts["no_doi"] += 1
        elif not r.confirmed and not include_unconfirmed:
            counts["unconfirmed"] += 1
        elif r.doi.lower() in first:
            dups += 1
        else:
            first[r.doi.lower()] = r
    return first, counts, dups


def _notes(recs, include_unconfirmed):
    got = read_bib(
        bibtex.records_to_bibtex(recs, include_unconfirmed=include_unconfirmed)["bibtex"]
    )
    return {e["doi"].lower(): e.get("note") for e in got}


@_PROPS
@given(_records, st.booleans())
def test_every_bibliography_reads_back_whole_and_accounts_for_every_record(recs, inc):
    rep = bibtex.records_to_bibtex(recs, include_unconfirmed=inc)
    got = read_bib(rep["bibtex"])
    first, counts, dups = _model(recs, inc)

    assert rep["included"] == len(got) == len(first)
    assert rep["skipped_unconfirmed"] == counts["unconfirmed"]
    assert rep["skipped_no_doi"] == counts["no_doi"]
    assert rep["skipped_own_work"] == counts["own_work"]
    assert rep["included"] + sum(counts.values()) + dups == sum(r is not None for r in recs)
    assert len({e["key"] for e in got}) == len(got)

    for e, (doi, rec) in zip(got, first.items()):
        assert e["doi"] == bibtex._link(rec.doi) and e["doi"].lower() == bibtex._link(doi).lower()
        if rec.authors:
            assert len(split_authors(e["author"])) == len(rec.authors), (rec.authors, e)
        assert e.get("title") == (bibtex.escape(rec.title) if rec.title else None)
        assert e.get("journal") == (bibtex.escape(rec.container) if rec.container else None)
        assert e.get("url") == (bibtex._link(rec.url) if rec.url else None)


@_PROPS
@given(_records, st.booleans())
def test_a_works_notes_do_not_depend_on_the_order_of_its_figures(recs, inc):
    assert _notes(recs, inc) == _notes(list(reversed(recs)), inc)


def test_an_entry_has_exactly_the_fields_its_record_has():
    """`entry` is public and is called without `records_to_bibtex`'s DOI
    filter: a field the record lacks is left out, not written empty."""
    full = _rec(url="https://x.org/a", year=2020)
    [with_doi] = read_bib(bibtex.entry(full, "k"))
    [without] = read_bib(bibtex.entry(replace(full, doi=None, url=None), "k"))
    assert with_doi["doi"] == "10.1/a" and with_doi["url"] == "https://x.org/a"
    assert without == {k: v for k, v in with_doi.items() if k not in ("doi", "url")}
