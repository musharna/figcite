"""`figcite tag`, asserted whole: the record it files, the file it writes, what it prints.

Issue #19 (the nightly mutation run) counted 32 of `cmd_tag`'s mutants alive,
and mutmut 3.8.1 run on `figcite.cli`, before this file, left the same 32 of
its 48. Every one of them sits after the two refusals: the suite checked
that `tag` refuses a missing image and a call with no source, and the one
test that went further (`test_not_guards.py::test_tag_accepts_a_doi`) stood
in for `_finalize` and read only that the exit code was not 2. So the record
`tag` builds -- its DOI, citation or URL, `confirmed`, the source kind, the
original file, the upstream source, the note -- where it is written, and what
the command prints were never compared, and an image tagged with only
`--url` or only `--cite` was never tried.

So every test here compares the whole manifest line the command appends, the
file it writes, its whole stdout and stderr, and the exit code. What is
replaced is what would leave this process or depend on the hour: CrossRef,
at `requests`' transport adapter (the same seam as
tests/test_fetch_work_contract.py), and the clock. The rest is the real
code: `record_for`, `record_from_doi` reading the reply, `finalize`, the
embedding and the manifest.
"""

from __future__ import annotations

import dataclasses
import hashlib
import http
import io
import json
import random
from pathlib import Path
from typing import Any

import pytest
import requests
from PIL import Image
from requests.adapters import HTTPAdapter

from figcite import _actions, cli, crossref, store
from figcite.provenance import Record, dhash_bytes, read_embedded, read_sidecar

UTC = "2026-12-09T15:04:05+00:00"
LOCAL = "2026-12-09T10:04:05-05:00"
STAMP = "20261209T100405"  # LOCAL's first 19 characters, without ':' or '-'

DOI = "10.5555/figcite-tag"
WORK = {
    "DOI": DOI,
    "type": "journal-article",
    "title": ["Figures that keep their sources"],
    "author": [{"given": "Ada", "family": "Okafor"}, {"given": "Lin", "family": "Moreau"}],
    "issued": {"date-parts": [[2024, 5, 2]]},
    "container-title": ["Journal of Provenance"],
    "volume": "12",
    "page": "34-56",
    "license": [{"URL": "http://creativecommons.org/licenses/by/4.0/"}],
}
CITATION = (
    "Okafor, Ada & Moreau, Lin (2024). Figures that keep their sources. "
    "Journal of Provenance 12: 34-56."
)
# What CrossRef's reply makes of a record, before `tag` adds its own fields.
FROM_CROSSREF = dict(
    doi=DOI,
    url=f"https://doi.org/{DOI}",
    citation=CITATION,
    short_cite="Okafor & Moreau 2024",
    authors=["Okafor, Ada", "Moreau, Lin"],
    year=2024,
    title="Figures that keep their sources",
    container="Journal of Provenance",
    license_url="http://creativecommons.org/licenses/by/4.0/",
    reuse="reuse-ok-attribution-required",
)
# A typed citation longer than the 40 characters its short form keeps.
CITE = "Example Field Station, annual report 2025, figure 4"
assert len(CITE) > 40


class Unexpected(BaseException):
    """A request no test planned for; `fetch_work`'s `except Exception`
    cannot swallow it."""


@pytest.fixture
def wire(tmp_path, monkeypatch):
    """CrossRef at the transport adapter, answering `/works/{DOI}` only, and
    one fixed moment for every module that stamps a record."""
    asked: list[str] = []

    def send(adapter, request, **_kw: Any) -> requests.Response:
        asked.append(request.url)
        if request.url != f"https://api.crossref.org/works/{DOI}":
            raise Unexpected(request.url)
        response = requests.Response()
        response.status_code = 200
        response.reason = http.HTTPStatus(200).phrase
        response._content = json.dumps({"status": "ok", "message": WORK}).encode()
        response.encoding = "utf-8"
        response.url = request.url
        response.request = request
        return response

    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "crossref-cache")
    monkeypatch.setattr(crossref, "_MIN_INTERVAL", 0.0)
    for module in (_actions, crossref):
        monkeypatch.setattr(module, "now_stamps", lambda: (UTC, LOCAL))
    monkeypatch.chdir(tmp_path)
    return asked


def _figure(path: Path, seed: int) -> bytes:
    """Seeded noise, so no two figures share a dhash."""
    rnd = random.Random(seed)
    im = Image.new("RGB", (36, 24))
    im.putdata([tuple(rnd.randrange(256) for _ in range(3)) for _ in range(36 * 24)])
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(buf.getvalue())
    return buf.getvalue()


def _filed() -> list[dict]:
    if not store.MANIFEST.exists():
        return []
    return [json.loads(line) for line in store.MANIFEST.read_text(encoding="utf-8").splitlines()]


def _line(dest: Path, **fields) -> dict:
    """A manifest line for the file `tag` wrote: Record's defaults, the
    hashes of the bytes at `dest`, the fixed clock, and `fields`."""
    blob = dest.read_bytes()
    line = dataclasses.asdict(Record())
    line.update(
        sha256=hashlib.sha256(blob).hexdigest(),
        dhash=dhash_bytes(blob),
        captured_utc=UTC,
        captured_local=LOCAL,
    )
    line.update(fields)
    return line


def _report(dest: Path, display: str, license_line: str) -> str:
    sha = hashlib.sha256(dest.read_bytes()).hexdigest()
    return (
        f"tagged -> {dest}\n"
        f"  {display}\n"
        f"  {license_line}\n"
        f"  sha256: {sha[:16]}...  (insert THIS file into your deck)\n"
    )


def _run(capsys, *argv):
    rc = cli.main(["tag", *argv])
    got = capsys.readouterr()
    return rc, got.out, got.err


def test_a_doi_with_every_option_is_filed_into_the_library(wire, tmp_path, capsys):
    blob = _figure(tmp_path / "figs" / "plot.png", 1)

    rc, out, err = _run(
        capsys,
        "figs/plot.png",
        "--doi",
        DOI,
        "--adapted-from",
        "https://doi.org/10.1000/ORIG.7",
        "--source-kind",
        "screenshot",
        "--note",
        "panel B only",
    )

    dest = store.LIBRARY / f"10.5555-figcite-tag--{STAMP}.png"
    assert wire == [f"https://api.crossref.org/works/{DOI}"]
    assert (rc, err) == (0, ""), err
    assert out == _report(
        dest,
        f"{CITATION} https://doi.org/{DOI} [figure adapted from https://doi.org/10.1000/ORIG.7]",
        "license: http://creativecommons.org/licenses/by/4.0/  (reuse-ok-attribution-required)",
    ), out
    expected = _line(
        dest,
        **FROM_CROSSREF,
        adapted_from="10.1000/ORIG.7",
        source_kind="screenshot",
        source_detail={"original_file": str(tmp_path / "figs" / "plot.png")},
        confirmed=True,
        note="panel B only",
    )
    assert _filed() == [expected]
    assert dataclasses.asdict(read_sidecar(dest)) == expected
    assert dataclasses.asdict(read_embedded(dest.read_bytes())) == expected
    assert (tmp_path / "figs" / "plot.png").read_bytes() == blob, "tag changed the original"
    assert sorted(p.name for p in store.LIBRARY.iterdir()) == [
        dest.name,
        dest.name + ".figcite.json",
    ]


def test_a_typed_citation_is_written_where_o_says(wire, tmp_path, capsys):
    """No DOI: the citation as typed, its first 40 characters as the short
    form, confirmed because a person typed it, the default source kind, no
    note, and the file at `-o` rather than in the library."""
    _figure(tmp_path / "plot.png", 2)
    (tmp_path / "out").mkdir()

    rc, out, err = _run(capsys, "plot.png", "--cite", CITE, "-o", "out/tagged.png")

    dest = Path("out/tagged.png")
    assert wire == []
    assert (rc, err) == (0, ""), err
    assert out == _report(dest, CITE, "license: not stated by publisher (unknown)"), out
    assert _filed() == [
        _line(
            dest,
            citation=CITE,
            short_cite=CITE[:40],
            source_kind="download",
            source_detail={"original_file": str(tmp_path / "plot.png")},
            confirmed=True,
        )
    ]
    assert not store.LIBRARY.exists() or list(store.LIBRARY.iterdir()) == []


def test_a_url_alone_is_enough(wire, tmp_path, capsys):
    """`--url` alone is one of the three sources the refusal names."""
    _figure(tmp_path / "plot.png", 3)
    url = "https://example.org/field-notes/figure-4"

    rc, out, err = _run(capsys, "plot.png", "--url", url)

    dest = store.LIBRARY / f"plot--{STAMP}.png"
    assert (rc, err) == (0, ""), err
    assert out == _report(dest, url, "license: not stated by publisher (unknown)"), out
    assert _filed() == [
        _line(
            dest,
            url=url,
            source_kind="download",
            source_detail={"original_file": str(tmp_path / "plot.png")},
            confirmed=True,
        )
    ]


def test_no_source_is_refused_and_any_one_source_is_accepted(wire, tmp_path, capsys):
    _figure(tmp_path / "plot.png", 4)

    assert _run(capsys, "plot.png", "--note", "n") == (
        2,
        "",
        "need at least one of --doi, --cite, --url\n",
    )
    assert _filed() == []

    for source in (["--doi", DOI], ["--cite", CITE], ["--url", "https://example.org/f"]):
        rc, out, err = _run(capsys, "plot.png", *source, "-o", f"out-{source[0][2:]}.png")
        assert (rc, err) == (0, ""), (source, err)
        assert out.startswith(f"tagged -> out-{source[0][2:]}.png\n"), out
    assert [line["note"] for line in _filed()] == [""] * 3
