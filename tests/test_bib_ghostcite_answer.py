"""`figcite bib --check` reading what the real `ghostcite` executable prints.

tests/test_bib_command_report.py stands in for `bibtex.run_ghostcite` with
recordings of ghostcite 0.6.5's JSON, and deliberately did not feed `cmd_bib`
anything else. That left `cmd_bib`'s fallbacks for the keys it reads
(`.get("summary", {})`, `.get("findings", [])`, the counts' `0`, a finding's
`'?'` tier and `''` message, and its `key`-before-`doi` order) alive in the
mutation run (issue #19), and one of them was the defect: an answer with no
`findings` list in it read as an empty one, so a checker that checked nothing
-- an error object, a different tool of the same name, a future schema --
made `--check` print "0 finding(s)" and exit 0. `run_ghostcite`'s own rule is
that "no findings" and "the checker never ran" must not look the same.

So here the boundary is real: a `ghostcite` executable on PATH, run by the
real `run_ghostcite` through `subprocess`, printing a fixed answer. It stands
in for the checker only in what it prints; the .bib is written by the real
command, and the fake records the path and flags it was given.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from figcite import bibtex, cli
from figcite.provenance import Record

RECORD = Record(
    doi="10.1/aaa",
    citation="Müller, Anna (2020). Écologie des figures. Nature.",
    short_cite="Müller 2020",
    authors=["Müller, Anna"],
    year=2020,
    title="Écologie des figures",
    container="Nature",
    source_kind="download",
    confirmed=True,
)

# ghostcite 0.6.5's shape (see tests/test_bib_command_report.py).
CLEAN = {
    "schema_version": 1,
    "summary": {"total": 1, "with_doi": 1, "findings": 0, "retraction_source": "CrossRef live"},
    "findings": [],
}
FOUND = {
    "schema_version": 1,
    "summary": {"total": 1, "with_doi": 1, "findings": 1, "retraction_source": "CrossRef live"},
    "findings": [
        {
            "tier": "A",
            "line": 3,
            "doi": "10.1/aaa",
            "message": "CrossRef first author is Schmidt",
        }
    ],
}


@pytest.fixture
def checker(tmp_path, monkeypatch):
    """Put a `ghostcite` on PATH that prints `answer` and logs its argv."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "ghostcite-argv.jsonl"
    exe = bin_dir / "ghostcite"

    def answer(reply: dict) -> list:
        exe.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
            f"sys.stdout.write({json.dumps(reply)!r})\n",
            encoding="utf-8",
        )
        exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
        return asked

    asked: list = []
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    def calls():
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    answer.calls = calls  # type: ignore[attr-defined]
    return answer


@pytest.fixture
def manifest(tmp_path, monkeypatch):
    """An apply-manifest holding one citable record, in a cwd of its own."""
    from dataclasses import asdict

    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    p = work / "applied.json"
    p.write_text(json.dumps([{"record": asdict(RECORD)}]), encoding="utf-8")
    return p


def _check(capsys, source):
    rc = cli.main(["bib", str(source), "-o", "refs.bib", "--check"])
    got = capsys.readouterr()
    return rc, got.out, got.err


def test_an_answer_with_no_verdict_in_it_is_not_a_clean_bibliography(checker, manifest, capsys):
    unreadable = {"error": "CrossRef rate limit exceeded; no entries were checked"}
    checker(unreadable)

    rc, out, err = _check(capsys, manifest)

    assert checker.calls() == [["--json", "refs.bib"]]
    assert (rc, out) == (1, "wrote refs.bib\n"), out
    assert err == (
        "  1 entr(ies) written\n"
        "error: could not read a verdict in ghostcite's answer (it has no summary "
        f"and findings): {json.dumps(unreadable)}\n"
        "  (FIGCITE_TRACEBACK=1 for the full traceback)\n"
    ), err

    # Positive controls: ghostcite's own clean answer passes, and its answer
    # with a finding fails, both through the same executable and file.
    checker(CLEAN)
    assert _check(capsys, manifest) == (
        0,
        "wrote refs.bib\n\nghostcite: 1 entr(ies), 1 with a DOI, 0 finding(s)\n",
        "  1 entr(ies) written\n",
    )
    checker(FOUND)
    assert _check(capsys, manifest) == (
        1,
        "wrote refs.bib\n\nghostcite: 1 entr(ies), 1 with a DOI, 1 finding(s)\n"
        "  [A] 10.1/aaa\n"
        "      CrossRef first author is Schmidt\n",
        "  1 entr(ies) written\n",
    )
    # ...and the file it checked is the one the renderer made of the record.
    assert (
        Path("refs.bib").read_text(encoding="utf-8")
        == (bibtex.records_to_bibtex([RECORD])["bibtex"])
    )


@pytest.mark.parametrize(
    "reply",
    [
        {"summary": {"total": 1, "with_doi": 1, "findings": 0}},
        {"findings": []},
        {"summary": None, "findings": []},
        {"summary": {"total": 1}, "findings": None},
        # Quoted up to 300 characters, so a long one cannot flood the terminal.
        {"error": "upstream said: " + "x" * 400},
    ],
    ids=["no-findings", "no-summary", "null-summary", "null-findings", "long"],
)
def test_either_half_of_the_verdict_missing_is_an_error(checker, manifest, capsys, reply):
    checker(reply)

    rc, out, err = _check(capsys, manifest)

    assert (rc, out) == (1, "wrote refs.bib\n"), out
    assert err.splitlines()[1] == (
        "error: could not read a verdict in ghostcite's answer (it has no summary "
        f"and findings): {json.dumps(reply)[:300]}"
    ), err


def test_what_a_verdict_leaves_out_is_shown_as_unknown(checker, manifest, capsys):
    """A summary without its counts, and findings without a tier or message,
    one naming its entry by `key` as well as its DOI. ghostcite 0.6.5 prints
    all of these; what `cmd_bib` shows for one that does not is `?` for an
    unknown count or tier, nothing for a missing message, and the entry's key
    before its DOI, never `None` and never a 0 that reads as "none found"."""
    checker(
        {
            "summary": {},
            "findings": [
                {"key": "mueller2020", "doi": "10.1/aaa"},
                {"tier": "U", "doi": None, "message": "no confident CrossRef match"},
            ],
        }
    )

    assert _check(capsys, manifest) == (
        1,
        "wrote refs.bib\n\nghostcite: ? entr(ies), ? with a DOI, ? finding(s)\n"
        "  [?] mueller2020\n"
        "      \n"
        "  [U] \n"
        "      no confident CrossRef match\n",
        "  1 entr(ies) written\n",
    )
