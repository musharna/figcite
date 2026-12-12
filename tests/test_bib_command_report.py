"""`figcite bib`, asserted whole: what it writes, on which stream, with what exit code.

Issue #19 (the nightly mutation run) left 93 of `cmd_bib`'s 168 mutants alive.
This command's whole product is text -- a .bib, a report of every record it
left out, a ghostcite verdict, an exit code -- and the suite checked that text
by substring, by `rc == 1`, or by "some file exists". So a report line could
move to the wrong stream, print `None`, lose its count, or cut a finding at
the wrong length, and no test could tell. Every assertion here on the
command's output is on the whole value.

The .bib body is compared with `bibtex.records_to_bibtex` over the same
records. The command's contract is to emit exactly what the renderer produced
for the records behind its source, so the renderer is the oracle and this file
does not restate its formatting. The report and ghostcite lines ARE this
command's own text, and are spelled out literally.

Sources are real files: an apply-manifest in the shape `deck._write_manifest`
writes, and a real .pptx read back through `deck.audit`. A stubbed
`_records_for_bib` returns the same records whatever it is handed, which is
the very mistake (`_records_for_bib(None)`, the whole store instead of the
deck) a bib test has to be able to see.

The ghostcite results are RECORDINGS, not guesses: each dict is what ghostcite
0.6.5's own `report.render_json` printed for real `Finding` objects, in
ghostcite's own message wording. Every release from 0.1.0 to 0.6.5 emits
`summary` {total, with_doi, findings} and `findings` [{tier, doi, message,
...}], and none emits a `key`. So the fallbacks `cmd_bib` reads those keys
with -- `.get(.., {})`, `.get(.., [])`, `0`, `'?'`, `''`, and the
`f.get('key')` lookup -- differ only on JSON no ghostcite has ever printed.
They are not exercised here. That guess -- for a missing `findings`, that an
unreadable answer is a clean one -- was the defect: tests/test_bib_ghostcite_answer.py
now feeds the real `run_ghostcite` answers without them, and pins that such
an answer is an error and that a value it leaves out shows as unknown. A JSON
`null` doi is different: that is a value ghostcite does emit, for an entry
whose DOI it could not read.
"""

from __future__ import annotations

import copy
import io
import json
from dataclasses import asdict
from pathlib import Path

import pytest
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from figcite import bibtex, cli, store
from figcite.provenance import Record, embed


def _rec(**kw) -> Record:
    """A confirmed, citable record with a non-ASCII byline; callers override."""
    base = dict(
        doi="10.1/aaa",
        citation="Müller, Anna (2020). Écologie des figures. Nature.",
        short_cite="Müller 2020",
        authors=["Müller, Anna"],
        year=2020,
        title="Écologie des figures",
        container="Nature",
        source_kind="pdf-crop",
        confirmed=True,
    )
    base.update(kw)
    return Record(**base)


def _okafor(**kw) -> Record:
    return _rec(
        doi="10.1/bbb",
        citation="Okafor, Chidi (2019). A second work.",
        short_cite="Okafor 2019",
        authors=["Okafor, Chidi"],
        year=2019,
        title="A second work",
        **kw,
    )


def _skipped_only() -> list[Record]:
    """3 unconfirmed, 4 with no DOI, 1 own work: nothing a bibliography may cite."""
    return [
        *[
            _rec(
                doi=f"10.1/guess{i}",
                confirmed=False,
                authors=["Guess, Machine"],
                year=2021,
                title=f"Guessed {i}",
            )
            for i in range(3)
        ],
        *[_rec(doi=None, confirmed=False, source_kind="clipboard") for _ in range(4)],
        _rec(doi="10.1/own", source_kind="generated"),
    ]


def _mixed() -> list[Record]:
    """Every kind of record `bib` handles, in counts that all differ: 2 cited,
    3 unconfirmed, 4 with no DOI, 1 own work. A fixture with one of each
    cannot tell one report line's number from another's."""
    return [_rec(), _okafor(), *_skipped_only()]


def _manifest(path: Path, records: list[Record]) -> Path:
    """An apply-manifest, in the shape `deck._write_manifest` writes: one row
    per picture, the record inlined, and a picture with no source as `null`."""
    rows = [
        {"n": i, "slide": i, "shape": f"Picture {i}", "matched_by": "sha256", "record": asdict(r)}
        for i, r in enumerate(records, 1)
    ]
    rows.append({"n": 0, "slide": 9, "shape": "Unsourced", "matched_by": "none", "record": None})
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _bib(records: list[Record], **kw) -> str:
    return bibtex.records_to_bibtex(records, **kw)["bibtex"]


UNCONFIRMED_3 = (
    "  3 skipped as UNCONFIRMED -- a machine guessed which paper those figures "
    "came from. ghostcite cannot catch that error (the byline would match the "
    "DOI perfectly), so resolve them with `figcite pending` or pass "
    "--include-unconfirmed.\n"
)
NO_DOI_4 = "  4 skipped with no DOI (context only)\n"
OWN_WORK_1 = "  1 skipped as your own work\n"
MIXED_REPORT = "  2 entr(ies) written\n" + UNCONFIRMED_3 + NO_DOI_4 + OWN_WORK_1

# ghostcite 0.6.5: report.render_json([author, unresolved], 3, 2,
# retraction_source="CrossRef live"). `author` carries compare.py's wording for
# a wrong first author; `unresolved` carries api.py's wording for an entry it
# could not match, on an entry whose DOI it could not read (doi is null).
# The three summary numbers differ, so a count read from the wrong key, or
# defaulted, prints a wrong number rather than a coincidentally right one.
LONG_MESSAGE = (
    "no confident CrossRef match for this entry (closest: Smith 2019, "
    '"Phylogenomic resolution of a rapid radiation in Capsicum and the origin '
    'of pungency acros…")'
)
GHOSTCITE_FINDINGS = {
    "schema_version": 1,
    "summary": {"total": 3, "with_doi": 2, "findings": 2, "retraction_source": "CrossRef live"},
    "findings": [
        {
            "tier": "A",
            "deterministic": True,
            "file": None,
            "line": 3,
            "claimed_author": "Müller",
            "claimed_year": 2020,
            "doi": "10.1/aaa",
            "message": "CrossRef first author is Schmidt",
            "cross_check": None,
            "canonical_authors": ["Schmidt", "Müller"],
            "canonical_year": 2020,
        },
        {
            "tier": "U",
            "deterministic": True,
            "file": None,
            "line": 11,
            "claimed_author": "Guess",
            "claimed_year": 2021,
            "doi": None,
            "message": LONG_MESSAGE,
            "cross_check": None,
            "canonical_authors": None,
            "canonical_year": None,
        },
    ],
}
# ghostcite 0.6.5: report.render_json([], 2, 2, retraction_source="CrossRef live").
GHOSTCITE_CLEAN = {
    "schema_version": 1,
    "summary": {"total": 2, "with_doi": 2, "findings": 0, "retraction_source": "CrossRef live"},
    "findings": [],
}


class _Ghostcite:
    """Stands in for `bibtex.run_ghostcite` and records every path it is handed.

    The real one calls CrossRef. `answer = None` means "must not be run": the
    call is still recorded, and it raises so the command cannot carry on as if
    it had a verdict.
    """

    def __init__(self) -> None:
        self.calls: list = []
        self.answer: dict | None = None

    def __call__(self, bib_path, timeout=600):
        self.calls.append(bib_path)
        if self.answer is None:
            raise AssertionError("ghostcite was run where this test says it must not be")
        return copy.deepcopy(self.answer)


@pytest.fixture
def ghostcite(monkeypatch):
    fake = _Ghostcite()
    monkeypatch.setattr(bibtex, "run_ghostcite", fake)
    return fake


@pytest.fixture
def work(tmp_path, monkeypatch):
    """An empty directory that is also the cwd, so a relative path a broken
    command writes (`None.bib`) lands where a listing will show it."""
    d = tmp_path / "work"
    d.mkdir()
    monkeypatch.chdir(d)
    return d


def _listing(d: Path) -> list[str]:
    return sorted(p.name for p in d.iterdir())


@pytest.fixture
def deck(tmp_path, work):
    """A real .pptx whose one figure's provenance is in the store."""
    art = tmp_path / "art"
    art.mkdir()
    raw = art / "raw.png"
    Image.new("RGB", (60, 45), (20, 80, 120)).save(raw)
    img = art / "fig.png"
    rec = embed(raw, img, _rec())
    store.put(rec)

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(str(img), Inches(0.5), Inches(0.5), width=Inches(3))
    path = work / "talk.pptx"
    prs.save(str(path))
    return path, rec


# ------------------------------------------------------------ the report


def test_a_manifest_prints_its_bib_and_reports_every_skip_on_stderr(work, capsys):
    """Each report line survived being printed as `None`, printed blank, sent
    to stdout (where it lands inside the BibTeX a user may redirect), or read
    from a mutated key.

    The report is the user's only sign that a bibliography is short because
    entries were left out rather than because the deck was small, so its
    numbers and its stream are the product."""
    expected = _bib(_mixed())
    # Premise: the oracle renders the two cited works and nothing skipped, so
    # equality below is a comparison of something, not of two headers.
    assert "doi = {10.1/aaa}" in expected and "doi = {10.1/bbb}" in expected, expected
    assert "10.1/guess" not in expected and "10.1/own" not in expected, expected

    src = _manifest(work / "applied.json", _mixed())
    rc = cli.main(["bib", str(src)])
    out, err = capsys.readouterr()

    assert rc == 0, err
    assert out == expected + "\n"
    assert err == MIXED_REPORT
    assert _listing(work) == ["applied.json"], "a manifest source must print, not write"

    # A kind that was not skipped is not mentioned: the lines are conditional,
    # and a report that always printed all four would pass the check above.
    only_cited = _manifest(work / "cited.json", [_rec(), _okafor()])
    assert cli.main(["bib", str(only_cited)]) == 0
    out, err = capsys.readouterr()
    assert out == _bib([_rec(), _okafor()]) + "\n"
    assert err == "  2 entr(ies) written\n"


def test_dash_o_writes_exactly_the_rendered_bib_and_says_where(work, capsys):
    """`print(f"wrote {out}")` -> `print(None)` survived.

    "wrote <path>" is how a user finds the file, and the only stdout line
    when one is written."""
    target = work / "refs.bib"

    rc = cli.main(["bib", str(_manifest(work / "applied.json", _mixed())), "-o", str(target)])
    out, err = capsys.readouterr()

    assert rc == 0, err
    assert out == f"wrote {target}\n"
    assert err == MIXED_REPORT
    assert target.read_bytes() == _bib(_mixed()).encode("utf-8")


def test_include_unconfirmed_reaches_the_renderer(work, capsys):
    """`include_unconfirmed=a.include_unconfirmed` survived being replaced by
    None and being dropped -- both behave as the renderer's default of False,
    so the flag parses and then does nothing. No test passed it.

    Both directions in one test: without the flag the guesses stay out, with
    it they go in, labelled."""
    src = _manifest(work / "applied.json", _mixed())
    target = work / "refs.bib"

    assert cli.main(["bib", str(src), "-o", str(target)]) == 0
    out, err = capsys.readouterr()
    assert target.read_bytes() == _bib(_mixed()).encode("utf-8")
    assert err == MIXED_REPORT

    expected = _bib(_mixed(), include_unconfirmed=True)
    # Premise: the flag changes the rendering, and the guesses are labelled.
    assert expected.count("note = {UNCONFIRMED figure-to-DOI link}") == 3, expected

    rc = cli.main(["bib", str(src), "-o", str(target), "--include-unconfirmed"])
    out, err = capsys.readouterr()

    assert rc == 0, err
    assert target.read_bytes() == expected.encode("utf-8")
    assert err == "  5 entr(ies) written\n" + NO_DOI_4 + OWN_WORK_1


# ------------------------------------------------------------ where the .bib goes


def test_the_bib_goes_beside_the_deck_unless_dash_o_says_where(deck, work, capsys):
    """-o wins over the path derived from a deck. Both `and` -> `or` mutants
    of `not out and a.source and ...` are already killed, but only through
    the manifest branch they also break
    (test_a_json_source_still_prints_rather_than_writing). What the second
    does to a deck -- ignore -o and write `talk.bib` instead -- nothing
    pinned: the one test giving -o with a deck stubs `_records_for_bib` and
    ghostcite with lambdas that ignore what they are handed.

    The derived name is checked by listing, not `exists()`: `talk.BIB` passes
    `exists()` on a case-insensitive file system.

    -o first, then the default, because the default leaves `talk.bib`
    behind and the -o assertion is that it was never made."""
    path, rec = deck
    expected = _bib([rec]).encode("utf-8")
    custom = work / "elsewhere" / "custom.bib"

    rc = cli.main(["bib", str(path), "-o", str(custom)])
    out, err = capsys.readouterr()

    assert rc == 0, err
    assert out == f"wrote {custom}\n"
    assert custom.read_bytes() == expected
    assert _listing(work) == ["elsewhere", "talk.pptx"], "-o was given; nothing else is written"

    # Positive control: without -o the path is derived from the deck's.
    rc = cli.main(["bib", str(path)])
    out, err = capsys.readouterr()

    derived = work / "talk.bib"
    assert rc == 0, err
    assert out == f"wrote {derived}\n"
    assert err == "  1 entr(ies) written\n"
    assert derived.read_bytes() == expected
    assert _listing(work) == ["elsewhere", "talk.bib", "talk.pptx"]


def test_no_source_prints_the_whole_store(work, capsys):
    """The documented "omit for the whole store" form, which no test ran.
    `not out or a.source ...` breaks it -- with neither a source nor -o it
    derives a path from `Path(None)` and dies -- but that mutant is already
    killed through the manifest branch it also breaks. This pins the form
    itself, and that it writes nothing."""
    first = _rec(sha256="1" * 64)
    second = _okafor(sha256="2" * 64)
    store.put(first)
    store.put(second)

    rc = cli.main(["bib"])
    out, err = capsys.readouterr()

    assert rc == 0, err
    assert out == _bib([first, second]) + "\n"
    assert err == "  2 entr(ies) written\n"
    assert _listing(work) == [], "with no source and no -o, nothing is written"


def test_dash_o_creates_the_directories_it_names(work, capsys):
    """`mkdir(parents=True, ...)` survived parents None, False, and dropped.
    Only a missing directory TWO levels down tells them apart from the
    original: one missing level is created without `parents`."""
    target = work / "build" / "refs" / "talk.bib"
    assert not (work / "build").exists()

    rc = cli.main(["bib", str(_manifest(work / "applied.json", _mixed())), "-o", str(target)])
    out, err = capsys.readouterr()

    assert rc == 0, err
    assert out == f"wrote {target}\n"
    assert target.read_bytes() == _bib(_mixed()).encode("utf-8")


def test_the_bib_is_utf8_whatever_the_platform_default_encoding(work, capsys, monkeypatch):
    """`encoding="utf-8"` survived being replaced by None and being dropped,
    which write the .bib in the platform's default encoding instead.

    On Linux that default is UTF-8 and the mutants are invisible; on Windows
    -- where the README says everything but the clipboard watcher runs -- it
    is the ANSI code page, and "Müller" is written as cp1252 bytes that
    ghostcite and biber then read as UTF-8. `Path.write_text` takes its
    default from `io.text_encoding`, so that is where the platform is modelled.
    """
    monkeypatch.setattr(io, "text_encoding", lambda encoding, stacklevel=2: encoding or "cp1252")
    # Premise, checked rather than assumed: the model reaches Path.write_text,
    # and the byline is one the two encodings write differently.
    probe = work.parent / "probe.txt"
    probe.write_text("Müller")
    assert probe.read_bytes() == b"M\xfcller", "the cp1252 model no longer reaches Path.write_text"
    expected = _bib(_mixed())
    assert "Müller" in expected and expected.encode("utf-8") != expected.encode("cp1252")

    target = work / "refs.bib"
    rc = cli.main(["bib", str(_manifest(work / "applied.json", _mixed())), "-o", str(target)])
    out, err = capsys.readouterr()

    assert rc == 0, err
    assert target.read_bytes() == expected.encode("utf-8")


# ------------------------------------------------------------ --check


def test_check_without_a_file_is_refused_before_ghostcite_runs(work, capsys, ghostcite):
    """The refusal survived losing its message, its stream, and its exit
    code (2 -> 3): only "some error happened" was ever observable.

    A manifest source with no -o prints its BibTeX rather than writing it,
    so there is no file for ghostcite to read; exit 2 is "you asked for
    something impossible", distinct from 1, "the check found something"."""
    src = _manifest(work / "applied.json", _mixed())

    rc = cli.main(["bib", str(src), "--check"])
    out, err = capsys.readouterr()

    assert rc == 2, err
    assert ghostcite.calls == []
    assert out == _bib(_mixed()) + "\n"
    assert err == MIXED_REPORT + "error: --check needs -o to write a file first\n"

    # Positive control: the same source with -o is checked.
    target = work / "refs.bib"
    ghostcite.answer = GHOSTCITE_CLEAN
    rc = cli.main(["bib", str(src), "-o", str(target), "--check"])
    out, err = capsys.readouterr()

    assert rc == 0, err
    assert ghostcite.calls == [str(target)]
    assert out == f"wrote {target}\n\nghostcite: 2 entr(ies), 2 with a DOI, 0 finding(s)\n"
    assert err == MIXED_REPORT


def test_check_refuses_an_empty_bib_and_says_why(work, capsys, ghostcite):
    """The refusal's wording was never pinned: uppercasing or garbling either
    half of it survived. Its exit code and stream were; what it says was not,
    and it is the one place the user learns the check did not happen."""
    target = work / "refs.bib"

    rc = cli.main(
        [
            "bib",
            str(_manifest(work / "skipped.json", _skipped_only())),
            "-o",
            str(target),
            "--check",
        ]
    )
    out, err = capsys.readouterr()

    assert rc == 1, err
    assert ghostcite.calls == []
    assert out == f"wrote {target}\n"
    assert err == (
        "  0 entr(ies) written\n"
        + UNCONFIRMED_3
        + NO_DOI_4
        + OWN_WORK_1
        + "\nnot running ghostcite: the bibliography is empty, and a checker "
        "over an empty file reports success.\n"
    )

    # Positive control: two citable records, and the check runs.
    ghostcite.answer = GHOSTCITE_CLEAN
    rc = cli.main(
        ["bib", str(_manifest(work / "applied.json", _mixed())), "-o", str(target), "--check"]
    )
    out, err = capsys.readouterr()

    assert rc == 0, err
    assert ghostcite.calls == [str(target)]


def test_check_prints_ghostcites_verdict_line_by_line(work, capsys, ghostcite):
    """Survivors here: ghostcite handed None instead of the file just written
    (the stub ignored its argument); every summary number read from a mutated
    key or the summary lost whole; the tier replaced and the DOI (the only
    identifier a ghostcite finding carries) lost, or their line printed as
    `None`; a finding with no readable DOI printing invented text; the
    message cut at 151 characters instead of 150.

    The summary and finding lines are the only place a user reads WHAT is
    wrong with the bibliography; the exit code only says that something is.
    """
    records = [_rec(), _okafor(), _rec(doi="10.1/ccc", authors=["Guess, Machine"], year=2021)]
    src = _manifest(work / "applied.json", records)
    target = work / "refs.bib"
    assert len(LONG_MESSAGE) > 150, "premise: the cut at 150 is exercised"

    ghostcite.answer = GHOSTCITE_FINDINGS
    rc = cli.main(["bib", str(src), "-o", str(target), "--check"])
    out, err = capsys.readouterr()

    assert rc == 1, err
    assert ghostcite.calls == [str(target)]
    assert out == (
        f"wrote {target}\n"
        "\n"
        "ghostcite: 3 entr(ies), 2 with a DOI, 2 finding(s)\n"
        "  [A] 10.1/aaa\n"
        "      CrossRef first author is Schmidt\n"
        "  [U] \n"
        f"      {LONG_MESSAGE[:150]}\n"
    )
    assert err == "  3 entr(ies) written\n"

    # Positive control: a clean verdict passes, and says how much was checked.
    ghostcite.answer = GHOSTCITE_CLEAN
    rc = cli.main(
        ["bib", str(_manifest(work / "two.json", _mixed())), "-o", str(target), "--check"]
    )
    out, err = capsys.readouterr()

    assert rc == 0, err
    assert out == f"wrote {target}\n\nghostcite: 2 entr(ies), 2 with a DOI, 0 finding(s)\n"
