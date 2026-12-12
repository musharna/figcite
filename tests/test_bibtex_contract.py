"""`figcite.bibtex`, compared whole.

tests/test_bibtex.py asks whether a field or a word is somewhere in the output
("RETRACTED" in the .bib, `included == 1`), so the nightly mutation run (issue
#19) left 47 of the module's 202 mutants alive: the journal and url fields'
names, the retraction note's wording, the separator between notes and between
fields, the file's header, what follows the last entry, a skip that ended the
loop instead of moving past one record, the cite key of a surname holding a
space or an apostrophe, and the arguments `run_ghostcite` hands `subprocess`.

Here each function's answer is compared with the exact value it must have.
`run_ghostcite` runs a real `ghostcite` executable on PATH through the real
`subprocess`, and the call it makes is recorded on its way through.
"""

from __future__ import annotations

import json
import stat
import subprocess
import sys

import pytest

from figcite import bibtex
from figcite.provenance import Record

# ------------------------------------------------------------------ escape


def test_escape_maps_every_bibtex_special_and_nothing_else():
    """All ten specials in one string, between plain and non-ASCII text that
    must come through untouched."""
    raw = "Müller \\ & % $ # _ { } ~ ^ plain"
    assert bibtex.escape(raw) == (
        "Müller \\textbackslash{} \\& \\% \\$ \\# \\_ \\{ \\} "
        "\\textasciitilde{} \\textasciicircum{} plain"
    )


def test_escape_of_nothing_is_nothing():
    """An empty or absent value escapes to the empty string, not to text a
    reader of the .bib would take for a title."""
    assert bibtex.escape("") == ""
    assert bibtex.escape(None) == ""  # type: ignore[arg-type]
    # Positive control: a value with something in it does come through.
    assert bibtex.escape("A&B") == "A\\&B"


# ---------------------------------------------------------------- cite_key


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


@pytest.mark.parametrize(
    "first_author,year,key",
    [
        ("Harris, Charles R.", 2020, "harris2020"),
        # The family name is everything before the comma, spaces and all.
        ("van der Berg, Anna", 2021, "vanderberg2021"),
        ("Smith,John", 2019, "smith2019"),
        # Anything but an ASCII letter is dropped from the key, not replaced.
        ("O'Brien-Hall, Pat", 2018, "obrienhall2018"),
        ("Smith", None, "smithnd"),
        ("", 2017, "anon2017"),
        ("1234, Five", 2016, "anon2016"),
    ],
)
def test_cite_key_is_the_family_name_letters_and_year(first_author, year, key):
    rec = _rec(authors=[first_author, "Second, Author"], year=year)
    assert bibtex.cite_key(rec) == key


class _Probed(set):
    """A `taken` set that records every key it is asked about, and stops a
    search that has asked about more keys than any answer here needs."""

    def __init__(self, *a):
        super().__init__(*a)
        self.asked: list = []

    def __contains__(self, key):
        self.asked.append(key)
        if len(self.asked) > 10:
            raise AssertionError(f"cite_key kept searching: {self.asked}")
        return super().__contains__(key)


def test_cite_key_tries_each_suffix_once_in_order_and_claims_the_first_free():
    taken = _Probed({"harris2020", "harris2020a", "harris2020b"})
    assert bibtex.cite_key(_rec(), taken) == "harris2020c"
    assert taken.asked == ["harris2020", "harris2020a", "harris2020b", "harris2020c"]
    assert set(taken) == {"harris2020", "harris2020a", "harris2020b", "harris2020c"}

    # A free key is claimed as it is, after one look.
    fresh = _Probed()
    assert bibtex.cite_key(_rec(), fresh) == "harris2020"
    assert fresh.asked == ["harris2020"]
    assert set(fresh) == {"harris2020"}


def test_cite_key_without_a_taken_set_gives_the_bare_key_every_time():
    assert [bibtex.cite_key(_rec()) for _ in range(3)] == ["harris2020"] * 3


# ----------------------------------------------------------- _authors_field


def test_authors_field_joins_escaped_names_with_and_and_is_empty_without_any():
    rec = _rec(authors=["Harris, Charles R.", "O'Neil & Sons, Ltd_", "van der Waals, J."])
    assert bibtex._authors_field(rec) == (
        "Harris, Charles R. and O'Neil \\& Sons, Ltd\\_ and van der Waals, J."
    )
    assert bibtex._authors_field(_rec(authors=["Solo, Han"])) == "Solo, Han"
    assert bibtex._authors_field(_rec(authors=[])) == ""


# ------------------------------------------------------------------- entry


def test_entry_with_every_field_and_every_note():
    rec = _rec(
        authors=["Harris, Charles R.", "Millman, K. Jarrod"],
        title="Arrays & 50% of #things",
        year=2020,
        container="Genes & Development",
        doi="10.1038/s41586-020-2649-2",
        url="https://example.org/a_b?x=1&y=2",
        confirmed=False,
        retracted=True,
        reuse="CC-BY",
    )
    assert bibtex.entry(rec, "harris2020") == (
        "@article{harris2020,\n"
        "  author = {Harris, Charles R. and Millman, K. Jarrod},\n"
        "  title = {Arrays \\& 50\\% of \\#things},\n"
        "  year = {2020},\n"
        "  journal = {Genes \\& Development},\n"
        "  doi = {10.1038/s41586-020-2649-2},\n"
        # The DOI and url are written as they are: a link is not prose.
        "  url = {https://example.org/a_b?x=1&y=2},\n"
        "  note = {UNCONFIRMED figure-to-DOI link; "
        "CrossRef flags this work as RETRACTED; reuse: CC-BY}\n"
        "}"
    )


@pytest.mark.parametrize(
    "kw,note",
    [
        (dict(confirmed=False), "UNCONFIRMED figure-to-DOI link"),
        (dict(retracted=True), "CrossRef flags this work as RETRACTED"),
        (dict(reuse="open_with_attribution"), "reuse: open\\_with\\_attribution"),
        (
            dict(confirmed=False, retracted=True),
            "UNCONFIRMED figure-to-DOI link; CrossRef flags this work as RETRACTED",
        ),
    ],
)
def test_entry_note_holds_each_note_alone_and_joined(kw, note):
    assert bibtex.entry(_rec(**kw), "k") == (
        "@article{k,\n"
        "  author = {Harris, Charles R.},\n"
        "  title = {T},\n"
        "  year = {2020},\n"
        "  journal = {Nature},\n"
        "  doi = {10.1/a},\n"
        f"  note = {{{note}}}\n"
        "}"
    )


def test_entry_writes_only_the_fields_it_has():
    """A confirmed record of unknown reuse carries no note, and a field the
    record lacks is left out rather than written empty."""
    bare = _rec(authors=[], title="", year=None, container="", url=None, reuse="unknown")
    assert bibtex.entry(bare, "anonnd") == "@article{anonnd,\n  doi = {10.1/a}\n}"
    assert bibtex.entry(_rec(reuse="", container="", title=""), "k") == (
        "@article{k,\n  author = {Harris, Charles R.},\n  year = {2020},\n  doi = {10.1/a}\n}"
    )


# ------------------------------------------------------- records_to_bibtex

HEADER = (
    "% Generated by `figcite bib`. Every entry is a work a figure in this\n"
    "% deck was taken from. Author/year/title come from CrossRef, not from\n"
    "% recall, so they can be cross-checked -- run `ghostcite <this file>`.\n"
)


def test_no_records_gives_the_header_alone():
    assert bibtex.records_to_bibtex([]) == {
        "bibtex": HEADER + "\n",
        "included": 0,
        "skipped_unconfirmed": 0,
        "skipped_no_doi": 0,
        "skipped_own_work": 0,
    }


def test_one_record_gives_the_header_a_blank_line_and_the_entry():
    rec = _rec()
    assert bibtex.records_to_bibtex([rec]) == {
        "bibtex": HEADER + "\n" + bibtex.entry(rec, "harris2020") + "\n",
        "included": 1,
        "skipped_unconfirmed": 0,
        "skipped_no_doi": 0,
        "skipped_own_work": 0,
    }


def test_each_skip_passes_over_one_record_and_the_rest_are_still_read():
    """Every kind of skip, each followed by a record that must still be
    written; two works whose first author and year agree get distinct keys."""
    a = _rec(doi="10.1/A", title="First")
    b = _rec(doi="10.1/b", title="Second")  # same author and year as `a`
    c = _rec(doi="10.1/c", authors=["Okafor, Ngozi"], year=2021, title="Third")
    d = _rec(doi="10.1/d", authors=["Lee, Min"], year=2022, title="Fourth")
    records = [
        None,
        a,
        _rec(source_kind="generated", doi="10.1/own1"),
        _rec(source_kind="generated", doi=None),
        b,
        _rec(doi=None, title="no doi"),
        c,
        _rec(doi="10.1/a", title="the same work as `a`, DOI in another case"),
        _rec(doi="10.1/u", confirmed=False),
        d,
        _rec(doi="", title="empty doi"),
        None,
    ]
    rep = bibtex.records_to_bibtex(records)
    assert rep == {
        "bibtex": HEADER
        + "\n"
        + "\n\n".join(
            [
                bibtex.entry(a, "harris2020"),
                bibtex.entry(b, "harris2020a"),
                bibtex.entry(c, "okafor2021"),
                bibtex.entry(d, "lee2022"),
            ]
        )
        + "\n",
        "included": 4,
        "skipped_unconfirmed": 1,
        "skipped_no_doi": 2,
        "skipped_own_work": 2,
    }


def test_include_unconfirmed_writes_them_labelled_and_counts_none_skipped():
    u = _rec(doi="10.1/u", confirmed=False)
    rep = bibtex.records_to_bibtex([u, _rec(doi="10.1/v")], include_unconfirmed=True)
    assert rep == {
        "bibtex": HEADER
        + "\n"
        + bibtex.entry(u, "harris2020")
        + "\n\n"
        + bibtex.entry(_rec(doi="10.1/v"), "harris2020a")
        + "\n",
        "included": 2,
        "skipped_unconfirmed": 0,
        "skipped_no_doi": 0,
        "skipped_own_work": 0,
    }
    assert "note = {UNCONFIRMED figure-to-DOI link}" in rep["bibtex"]


# ------------------------------------------- ghostcite_available, run_ghostcite


@pytest.fixture
def ghostcite(tmp_path, monkeypatch):
    """A real `ghostcite` executable, alone on PATH, that prints what it is
    told to and logs the arguments it was run with."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "ghostcite"
    spec = tmp_path / "spec.json"
    log = tmp_path / "argv.jsonl"
    exe.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        f"s = json.load(open({str(spec)!r}, encoding='utf-8'))\n"
        "sys.stdout.write(s['stdout'])\n"
        "sys.stderr.write(s['stderr'])\n"
        "sys.exit(s['code'])\n",
        encoding="utf-8",
    )
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(bin_dir))

    def prints(stdout: str, stderr: str = "", code: int = 0) -> None:
        spec.write_text(
            json.dumps({"stdout": stdout, "stderr": stderr, "code": code}), encoding="utf-8"
        )

    def argvs() -> list:
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    prints.exe = str(exe)  # type: ignore[attr-defined]
    prints.argvs = argvs  # type: ignore[attr-defined]
    return prints


@pytest.fixture
def runs(monkeypatch):
    """Every `subprocess.run` call, recorded on its way to the real one."""
    calls: list = []
    real = subprocess.run

    def recording(*args, **kwargs):
        calls.append((args, kwargs))
        return real(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", recording)
    return calls


# ghostcite 0.6.5 prints its report with `json.dumps(..., indent=2,
# ensure_ascii=False)`, so a byline outside ASCII arrives as itself.
ANSWER = {
    "schema_version": 1,
    "summary": {"total": 1, "with_doi": 1, "findings": 1, "retraction_source": None},
    "findings": [{"tier": "A", "doi": "10.1/a", "message": "CrossRef first author is Müller"}],
}


def test_ghostcite_available_is_the_executable_on_path_or_none(ghostcite, tmp_path, monkeypatch):
    assert bibtex.ghostcite_available() == ghostcite.exe
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    assert bibtex.ghostcite_available() is None


def test_run_ghostcite_runs_it_once_on_the_file_and_returns_its_answer(ghostcite, runs, tmp_path):
    bib = tmp_path / "refs.bib"
    bib.write_text("@article{a, doi = {10.1/a}}\n", encoding="utf-8")
    ghostcite(json.dumps(ANSWER, indent=2, ensure_ascii=False) + "\n", code=1)

    assert bibtex.run_ghostcite(bib) == ANSWER
    assert runs == [
        (
            ([ghostcite.exe, "--json", str(bib)],),
            {"capture_output": True, "text": True, "timeout": 600},
        )
    ]
    assert ghostcite.argvs() == [["--json", str(bib)]]

    # A path given as text and a timeout of the caller's own go through as given.
    runs.clear()
    assert bibtex.run_ghostcite(str(bib), timeout=7) == ANSWER
    assert runs == [
        (
            ([ghostcite.exe, "--json", str(bib)],),
            {"capture_output": True, "text": True, "timeout": 7},
        )
    ]


def test_a_missing_ghostcite_is_an_error_not_a_clean_answer(ghostcite, runs, tmp_path, monkeypatch):
    bib = tmp_path / "refs.bib"
    bib.write_text("@article{a}\n", encoding="utf-8")
    ghostcite(json.dumps(ANSWER))
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))

    with pytest.raises(RuntimeError) as e:
        bibtex.run_ghostcite(bib)
    assert str(e.value) == (
        "ghostcite is not on PATH; install it with `pipx install ghostcite` "
        "(a missing checker is not a clean bibliography)"
    )
    assert runs == []

    # Positive control: with it on PATH, the same file is checked.
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    assert bibtex.run_ghostcite(bib) == ANSWER


@pytest.mark.parametrize(
    "stdout,stderr,code,shown",
    [
        # What it said on stderr, trimmed, is what the error shows.
        ("not json", "  Traceback: boom  \n", 3, "Traceback: boom"),
        # ...cut at 300 characters.
        ("not json", "e" * 299 + "Ef" + "g" * 50, 2, "e" * 299 + "E"),
        # Nothing on stderr: the first 300 characters of stdout, untrimmed.
        (" " + "s" * 298 + "St" + "u" * 50, " \n ", 0, " " + "s" * 298 + "S"),
        ("", "", 0, ""),
    ],
)
def test_an_answer_that_is_not_json_is_an_error_naming_what_it_said(
    ghostcite, tmp_path, stdout, stderr, code, shown
):
    bib = tmp_path / "refs.bib"
    bib.write_text("@article{a}\n", encoding="utf-8")
    ghostcite(stdout, stderr, code)

    with pytest.raises(RuntimeError) as e:
        bibtex.run_ghostcite(bib)
    assert str(e.value) == f"could not parse ghostcite output (exit {code}): {shown}"
    assert isinstance(e.value.__cause__, json.JSONDecodeError)

    # Positive control: the same executable's JSON answer is returned.
    ghostcite(json.dumps(ANSWER), stderr, code)
    assert bibtex.run_ghostcite(bib) == ANSWER
