"""Documentation drift: what README.md, the `--help` text and the docstrings
say figcite does, run against figcite.

Every test here starts from a sentence, a command line or an output line the
docs show a user, runs the real code on it, and compares what comes back with
exact values. A doc line that has drifted from the code is either a doc bug or
a code bug; this file does not decide which, it only makes the gap visible.
Where the gap is real, the test is kept as a strict xfail that names it, so a
fix to either side turns it into an XPASS that has to be looked at.

Nothing here reaches the network: CrossRef, Zotero and NCBI are answered by
stand-ins at the HTTP seam (`throttled_get`, `zotero._get`), and conftest's
guard refuses any socket that slips past. Nothing opens PowerPoint, the
clipboard or a browser; the clipboard watcher is not started. Each test that
touches the manifest moves it into its own `tmp_path`, so the per-process
store conftest sets up is never read or written here.
"""

from __future__ import annotations

import ast
import copy
import importlib.util
import json
import os
import random
import re
import shlex
import stat
import subprocess
import sys
import time
from pathlib import Path

import fitz  # here, not first inside a test: importing it prints a notice on stdout
import pytest
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches

from figcite import browser, cli, crossref, match, store, zotero
from figcite.provenance import Record, embed, sha256_bytes

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def readme() -> str:
    """README.md's text.

    Read per test, not at import: `tests/test_equivalence_registry.py` runs
    this suite inside a copy of the tree that holds only `figcite/`, `tests/`,
    `pyproject.toml` and `pytest.ini`, and a module that reads the README on
    import is a collection error there that fails every one of its claims.
    Only that copy -- no `.git` beside `tests/` -- may skip; in a checkout a
    missing README is drift like any other, and fails.
    """
    path = REPO / "README.md"
    if not path.exists():
        if (REPO / ".git").exists():
            pytest.fail(f"{path} is missing from a checkout")
        pytest.skip("a copy of figcite/ and tests/ without the docs (equivalence registry)")
    return path.read_text(encoding="utf-8")


# ------------------------------------------------------------------ helpers


def _figure(path: Path, seed: int) -> Path:
    """A structured picture: a flat one has a degenerate dhash and matches anything."""
    rng = random.Random(seed)
    im = Image.new("RGB", (520, 360), (250, 250, 248))
    d = ImageDraw.Draw(im)
    for _ in range(28):
        x0, y0 = rng.randrange(460), rng.randrange(300)
        w, h = rng.randrange(20, 90), rng.randrange(15, 70)
        col = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        shape = d.rectangle if rng.random() < 0.5 else d.ellipse
        shape([x0, y0, x0 + w, y0 + h], fill=col)
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path)
    return path


@pytest.fixture
def own_store(tmp_path, monkeypatch):
    """A manifest, library and staging queue of this test's own."""
    home = tmp_path / "figcite-home"
    monkeypatch.setattr(store, "DATA_DIR", home)
    monkeypatch.setattr(store, "MANIFEST", home / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", home / "staging")
    monkeypatch.setattr(store, "LIBRARY", home / "library")
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(tmp_path / "staging-win"))
    return home


WORK = {
    "DOI": "10.1111/nph.71477",
    "type": "journal-article",
    "title": ["Root hairs under drought"],
    "container-title": ["New Phytologist"],
    "volume": "240",
    "page": "11-19",
    "author": [{"family": "Okafor", "given": "Ada"}, {"family": "Moreau", "given": "Lin"}],
    "issued": {"date-parts": [[2024, 3, 1]]},
    "license": [{"URL": "http://creativecommons.org/licenses/by/4.0/"}],
}
WORK_CITATION = (
    "Okafor, Ada & Moreau, Lin (2024). Root hairs under drought. New Phytologist 240: 11-19."
)


class _Answer:
    """What `fetch_work` reads from a `requests` response, and no more."""

    def __init__(self, message, status_code=200):
        self._message = message
        self.status_code = status_code
        self.headers: dict = {}

    def raise_for_status(self):
        return None

    def json(self):
        return {"status": "ok", "message": copy.deepcopy(self._message)}


@pytest.fixture
def crossref_api(tmp_path, monkeypatch):
    """CrossRef answering every DOI with WORK under that DOI. Returns the URLs asked."""
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "crossref-cache")
    asked: list[str] = []

    def fake_get(url, **kw):
        asked.append(url)
        doi = url.rsplit("/works/", 1)[1]
        return _Answer({**WORK, "DOI": doi})

    monkeypatch.setattr(crossref, "throttled_get", fake_get)
    return asked


def _main(capsys, line: str) -> tuple[int, str, str]:
    rc = cli.main(shlex.split(line))
    out, err = capsys.readouterr()
    return rc, out, err


def _readme_section(readme: str, title: str) -> str:
    start = readme.index(f"## {title}\n")
    end = readme.find("\n## ", start + 1)
    return readme[start : end if end != -1 else None]


# ---------------------------------------------- the command reference table


def _subcommands(parser) -> dict:
    sub = next(a for a in parser._actions if a.__class__.__name__ == "_SubParsersAction")
    return sub.choices


def test_the_command_table_lists_exactly_the_commands_figcite_has(readme, capsys):
    """README's "Command reference" table, one row per command, against the
    parser. A command added without a row, or a row for a command that was
    renamed away, is a reader typing something that does not exist."""
    table = _readme_section(readme, "Command reference")
    documented: dict[str, set[str]] = {}
    for row in re.findall(r"^\| `([^`]+)`", table, flags=re.M):
        name, *rest = row.split(" ", 1)
        subs = set()
        if rest and "/" in rest[0]:
            subs = {s.strip() for s in rest[0].split("/")}
        documented[name] = subs

    top = _subcommands(cli.build_parser())
    actual = {
        name: (
            set(_subcommands(p))
            if any(a.__class__.__name__ == "_SubParsersAction" for a in p._actions)
            else set()
        )
        for name, p in top.items()
    }
    assert documented == {
        "watch": set(),
        "autostart": {"install", "status", "uninstall"},
        "images": set(),
        "grab": set(),
        "tag": set(),
        "register": set(),
        "pending": set(),
        "confirm": set(),
        "dismiss": set(),
        "ui": set(),
        "zotero": {"configure", "sync", "status", "resolve"},
        "resolve": set(),
        "search": set(),
        "corpus": {"build", "status"},
        "whereis": set(),
        "audit": set(),
        "apply": set(),
        "bib": set(),
    }
    assert documented == actual

    # "`figcite <command> --help` for the full options of any of them."
    for name, subs in documented.items():
        for line in [[name]] if not subs else [[name, s] for s in sorted(subs)]:
            with pytest.raises(SystemExit) as done:
                cli.main([*line, "--help"])
            assert done.value.code == 0
            assert capsys.readouterr().out.startswith(f"usage: figcite {' '.join(line)}")
    # ...and a name that is not in the table is turned away.
    with pytest.raises(SystemExit) as done:
        cli.main(["poll", "--help"])
    assert done.value.code == 2


def test_the_flags_the_command_table_names_are_accepted():
    """`confirm <ref>` (`--doi`, `--pick`, `--own-work`), `dismiss <ref>
    --reason` with `--undo`, `images <pdf> --page N`, `apply <deck> -o out`,
    `bib <deck> -o out.bib`, each parsed as the table spells it."""
    p = cli.build_parser()
    assert vars(p.parse_args(["confirm", "m0", "--doi", "10.1/x"]))["doi"] == "10.1/x"
    assert vars(p.parse_args(["confirm", "m0", "--pick", "1"]))["pick"] == 1
    assert vars(p.parse_args(["confirm", "m0", "--own-work"]))["own_work"] is True
    ns = p.parse_args(["dismiss", "m0", "--reason", "blank"])
    assert (ns.index, ns.reason, ns.undo) == ("m0", "blank", False)
    ns = p.parse_args(["dismiss", "--undo", "d0"])
    assert (ns.index, ns.reason, ns.undo) == ("d0", "", True)
    assert p.parse_args(["images", "paper.pdf", "--page", "3"]).page == 3
    assert p.parse_args(["apply", "deck.pptx", "-o", "out"]).out == "out"
    assert p.parse_args(["bib", "deck.pptx", "-o", "out.bib"]).out == "out.bib"
    # Positive above, negative here: `images` without its page is refused.
    with pytest.raises(SystemExit) as done:
        p.parse_args(["images", "paper.pdf"])
    assert done.value.code == 2


# ------------------------------------------------ where the DOI comes from


@pytest.mark.parametrize(
    "url, doi",
    [
        # "The DOI is in the URL (`/doi/10.1111/nph.71477`)"
        ("https://nph.onlinelibrary.wiley.com/doi/10.1111/nph.71477", "10.1111/nph.71477"),
        # "Publisher tails like `/full`, `.pdf`, `/abstract` and `v2` are stripped."
        (
            "https://nph.onlinelibrary.wiley.com/doi/full/10.1111/nph.71477/full",
            "10.1111/nph.71477",
        ),
        ("https://nph.onlinelibrary.wiley.com/doi/pdf/10.1111/nph.71477.pdf", "10.1111/nph.71477"),
        (
            "https://nph.onlinelibrary.wiley.com/doi/abs/10.1111/nph.71477/abstract",
            "10.1111/nph.71477",
        ),
        (
            "https://www.biorxiv.org/content/10.1101/2024.03.01.582911v2",
            "10.1101/2024.03.01.582911",
        ),
        # A journal homepage has no DOI in it: nothing is made up.
        ("https://nph.onlinelibrary.wiley.com/journal/14698137", None),
    ],
)
def test_a_doi_in_the_url_is_read_offline_with_publisher_tails_stripped(url, doi):
    assert browser.doi_from_url_text(url) == doi


def test_a_nature_article_url_maps_to_its_doi_by_publisher_pattern():
    """README: "A known publisher URL pattern (`nature.com/articles/s41598-…` →
    `10.1038/…`)", with or without the `?error=cookies_not_supported` redirect
    or a figure anchor; and not for a URL from another site."""
    for url in (
        "https://www.nature.com/articles/s41598-019-42976-3",
        "https://www.nature.com/articles/s41598-019-42976-3?error=cookies_not_supported",
        "https://www.nature.com/articles/s41598-019-42976-3#Fig1",
    ):
        assert browser.doi_from_publisher_pattern(url) == "10.1038/s41598-019-42976-3"
    assert browser.doi_from_url_text("https://www.nature.com/articles/s41598-019-42976-3") is None
    assert browser.doi_from_publisher_pattern("https://example.org/articles/s41598-019") is None


def test_every_spelling_of_a_pii_asks_crossref_for_the_same_identifier(monkeypatch):
    """README: "Cell Press punctuates the PII (`S1674-2052(18)30156-4`) and Elsevier
    does not; both normalise to the same identifier. A high-resolution figure
    link (`ars.els-cdn.com/…/1-s2.0-<PII>-gr1_lrg.jpg`) carries the PII in its
    filename and resolves the same way." One CrossRef hit is the DOI."""
    asked: list[str] = []

    class _Items:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"message": {"items": [{"DOI": "10.1016/j.molp.2018.06.004"}]}}

    def fake_get(url, **kw):
        asked.append(kw["params"]["filter"])
        return _Items()

    monkeypatch.setattr(browser, "throttled_get", fake_get)
    for url in (
        "https://www.cell.com/molecular-plant/fulltext/S1674-2052(18)30156-4",
        "https://www.sciencedirect.com/science/article/pii/S1674205218301564",
        "https://ars.els-cdn.com/content/image/1-s2.0-S1674205218301564-gr1_lrg.jpg",
    ):
        assert browser.doi_from_alternative_id(url) == "10.1016/j.molp.2018.06.004"
    assert asked == ["alternative-id:S1674205218301564"] * 3

    # A URL with no publisher article ID in it asks CrossRef nothing at all.
    assert browser.doi_from_alternative_id("https://www.nature.com/articles/s41598-019") is None
    assert len(asked) == 3


def test_a_crossref_check_that_fails_reads_lookup_failed_not_no_doi(monkeypatch):
    """README: "A failed lookup is never reported as an absence of provenance ... a
    failure surfaces as `LOOKUP FAILED … retry`"."""
    url = "https://nph.onlinelibrary.wiley.com/doi/10.1111/nph.71477"
    monkeypatch.setattr(browser, "fetch_work", lambda doi: {"DOI": doi})
    assert browser.url_to_doi(url, allow_fetch=False) == (
        "10.1111/nph.71477",
        "the URL itself (verified in CrossRef)",
    )

    def unreachable(doi):
        raise RuntimeError("CrossRef request failed: 429 Too Many Requests")

    monkeypatch.setattr(browser, "fetch_work", unreachable)
    assert browser.url_to_doi(url, allow_fetch=False) == (
        None,
        "LOOKUP FAILED (not an absence of provenance -- retry): CrossRef "
        "verification failed for 10.1111/nph.71477: CrossRef request failed: "
        "429 Too Many Requests",
    )


# ----------------------------------------------------------------- licensing


def test_the_reuse_verdicts_are_the_seven_the_readme_lists(readme):
    """README "Licensing" names seven verdicts; each is one `classify_reuse`
    can give, and "Nothing is assumed reusable by default"."""
    para = _readme_section(readme, "Bibliography and licensing").split("### Licensing", 1)[1]
    para = para.split("Nothing is assumed", 1)[0]
    listed = re.findall(r"`([a-z-]+)`", para)
    assert listed == [
        "public-domain",
        "reuse-ok-attribution-required",
        "reuse-ok-share-alike-attribution-required",
        "noncommercial-only",
        "restricted-no-derivatives",
        "publisher-terms-check-required",
        "unknown-ask-publisher",
    ]
    assert set(listed) == crossref.REUSE_VERDICTS

    reached = {
        crossref.classify_reuse([u])[1]
        for u in (
            "https://creativecommons.org/publicdomain/zero/1.0/",
            "https://creativecommons.org/licenses/by/4.0/",
            "https://creativecommons.org/licenses/by-sa/4.0/",
            "https://creativecommons.org/licenses/by-nc/4.0/",
            "https://creativecommons.org/licenses/by-nd/4.0/",
            "https://www.elsevier.com/tdm/userlicense/1.0/",
        )
    }
    assert reached | {crossref.classify_reuse([])[1]} == set(listed)
    # No license stated is not a license granted.
    assert crossref.classify_reuse([]) == (None, "unknown-ask-publisher")
    assert crossref.classify_reuse(["https://www.elsevier.com/tdm/userlicense/1.0/"]) == (
        "https://www.elsevier.com/tdm/userlicense/1.0/",
        "publisher-terms-check-required",
    )


# ---------------------------------------------------------- perceptual match


def test_the_dhash_threshold_is_six_as_measured(own_store):
    """README: "The threshold of 6 therefore has roughly 3× headroom". A manifest
    record 6 bits away from a picture is that picture's source; 7 bits away is
    not."""
    assert match.DHASH_THRESHOLD == 6
    base = 0x0F0F_3C3C_5A5A_A5A5
    rec = Record(sha256="a" * 64, dhash=f"{base:016x}", citation="Okafor 2024", confirmed=True)
    store.put(rec)

    six = f"{base ^ 0b111111:016x}"
    seven = f"{base ^ 0b1111111:016x}"
    hit = store.find_similar(six)
    assert hit is not None and (hit[0].sha256, hit[1]) == ("a" * 64, 6)
    assert store.find_similar(seven) is None


# ---------------------------------------------------- capturing: tag, grab


def test_the_tag_examples_file_what_the_readme_shows(
    tmp_path, own_store, crossref_api, capsys, monkeypatch
):
    """README "4. A file you downloaded", both `tag` lines as typed. The DOI
    form asks CrossRef for that work; the URL + citation form asks nothing."""
    monkeypatch.chdir(tmp_path)
    _figure(tmp_path / "screenshot.png", 3)
    _figure(tmp_path / "downloaded.png", 4)

    rc, out, err = _main(
        capsys, 'tag screenshot.png --url https://example.org/page --cite "Example Org, 2026"'
    )
    assert (rc, err, crossref_api) == (0, "", [])
    lines = out.splitlines()
    assert lines[1:3] == [
        "  Example Org, 2026",
        "  license: not stated by publisher (unknown)",
    ]
    rec = list(store.all_records().values())[-1]
    assert (rec.citation, rec.url, rec.doi, rec.confirmed, rec.source_kind) == (
        "Example Org, 2026",
        "https://example.org/page",
        None,
        True,
        "download",
    )

    rc, out, err = _main(capsys, "tag downloaded.png --doi 10.1111/mec.12953")
    assert (rc, err) == (0, "")
    assert crossref_api == ["https://api.crossref.org/works/10.1111/mec.12953"]
    assert out.splitlines()[1:3] == [
        f"  {WORK_CITATION} https://doi.org/10.1111/mec.12953",
        "  license: http://creativecommons.org/licenses/by/4.0/  (reuse-ok-attribution-required)",
    ]
    # "need at least one of" -- tag with nothing to attach is refused.
    rc, out, err = _main(capsys, "tag downloaded.png")
    assert (rc, out, err) == (2, "", "need at least one of --doi, --cite, --url\n")


def _paper(path: Path, figure: Path) -> Path:
    """A three-page paper with its DOI in the text of page 1 and one figure on page 3."""
    doc = fitz.open()
    p1 = doc.new_page()
    p1.insert_text((72, 72), "Root hairs under drought. https://doi.org/10.1111/nph.71477")
    doc.new_page()
    p3 = doc.new_page()
    # 416 x 288 points: the figure's own 520:360 shape, so the bbox is the rect.
    p3.insert_image(fitz.Rect(84, 126, 500, 414), filename=str(figure))
    doc.save(str(path))
    doc.close()
    return path


def test_the_grab_examples_run_as_written(tmp_path, own_store, crossref_api, capsys, monkeypatch):
    """README "2. A figure inside a paper PDF", all four lines, on a real PDF."""
    monkeypatch.chdir(tmp_path)
    _paper(tmp_path / "paper.pdf", _figure(tmp_path / "src" / "figure.png", 5))

    rc, out, err = _main(capsys, "images paper.pdf --page 3")
    assert (rc, out, err) == (0, "  [0] bbox=[84.0, 126.0, 500.0, 414.0]  520x360px\n", "")

    rc, out, err = _main(capsys, "grab paper.pdf --page 3 --image-index 0 -o fig.png")
    assert (rc, err) == (0, "")
    assert out.splitlines()[:2] == [
        "DOI 10.1111/nph.71477  (found in text of page 1)",
        "tagged -> fig.png",
    ]
    # The image's 416 x 288 point placement, rendered at the default 300 dpi.
    assert Image.open(tmp_path / "fig.png").size == (1734, 1200)

    rc, out, err = _main(
        capsys, "grab paper.pdf --page 3 --rect 84,126,505,730 --dpi 300 -o fig.png"
    )
    assert (rc, err) == (0, "")
    # 421 x 604 points at 300 dpi, rounded up to whole pixels.
    assert Image.open(tmp_path / "fig.png").size == (1755, 2517)

    rc, out, err = _main(capsys, "grab paper.pdf --page 3 --rect 0.1,0.1,0.9,0.5 --frac")
    assert (rc, err) == (0, "")
    dest = Path(out.splitlines()[1].removeprefix("tagged -> "))
    assert dest.parent == store.LIBRARY and dest.name.startswith("10.1111-nph.71477--")
    # 0.8 x 0.4 of PyMuPDF's default A4 page (595 x 842 points), at the
    # default 300 dpi, rounded out to whole pixels.
    assert Image.open(dest).size == (1985, 1405)

    # Every grab asked CrossRef for the one DOI the paper carries.
    assert crossref_api == ["https://api.crossref.org/works/10.1111/nph.71477"]
    rc, out, err = _main(capsys, "grab paper.pdf --page 3 --rect 84,126,505")
    assert (rc, out, err) == (2, "", "--rect wants x0,y0,x1,y1\n")


# ----------------------------------------- resolving: pending/confirm/dismiss


def _capture(seed: int, when: str, title: str) -> Record:
    blob = f"capture-{seed}".encode()
    return Record(
        sha256=sha256_bytes(blob),
        dhash=f"{0x0F0F_3C3C_5A5A_A5A5 ^ seed:016x}",
        source_kind="clipboard",
        confirmed=False,
        captured_local=when,
        source_detail={"clipboard_capture": {"process": "firefox.exe", "title": title}},
    )


@pytest.mark.xfail(
    strict=True,
    reason="README says `figcite pending` lists the queue newest first; it lists oldest first",
)
def test_pending_lists_the_queue_newest_first(own_store, capsys):
    """README: `figcite pending   # the queue, newest first`. The watcher files
    captures as they happen, so the older one reaches the manifest first."""
    store.put(_capture(1, "2026-12-01T09:00:00", "Older paper"))
    store.put(_capture(2, "2026-12-14T17:30:00", "Newer paper"))

    rc, out, err = _main(capsys, "pending")
    assert (rc, err) == (0, "")
    rows = [line for line in out.splitlines() if line.startswith("[m")]
    # Positive control: both captures are listed, one row each, as m0 and m1.
    assert sorted(r.split(" ", 1)[1] for r in rows) == [
        'captured from firefox.exe — window: "Newer paper" — 2026-12-14 17:30:00',
        'captured from firefox.exe — window: "Older paper" — 2026-12-01 09:00:00',
    ]
    assert [r.split(" ", 1)[0] for r in rows] == ["[m0]", "[m1]"]
    assert rows[0] == '[m0] captured from firefox.exe — window: "Newer paper" — 2026-12-14 17:30:00'


def test_the_readme_resolve_lines_confirm_and_dismiss(own_store, crossref_api, capsys):
    """README "Resolving what could not be grounded", run in order:
    `confirm m0 --doi`, `confirm m0 --own-work`, `dismiss m0 --reason ...`,
    `dismiss --undo d0`, and a dismissal with no reason refused."""
    store.put(_capture(1, "2026-12-01T09:00:00", "Root hairs under drought"))
    store.put(_capture(2, "2026-12-02T09:00:00", "My own plot"))
    store.put(_capture(3, "2026-12-03T09:00:00", "A blank region"))

    rc, out, err = _main(capsys, "confirm m0 --doi 10.1111/nph.71477")
    assert (rc, err) == (0, "")
    assert out == (
        f"resolved m0: {WORK_CITATION} https://doi.org/10.1111/nph.71477\n"
        "  (the image file itself is unchanged; the manifest now carries the citation)\n"
    )
    rc, out, err = _main(capsys, "confirm m0 --own-work")
    assert (rc, out, err) == (
        0,
        "resolved m0: This work\n"
        "  (the image file itself is unchanged; the manifest now carries the citation)\n",
        "",
    )

    # "The reason is required"
    rc, out, err = _main(capsys, "dismiss m0")
    assert (rc, out, err) == (
        2,
        "",
        "a dismissal needs a reason: say why this is not attributable\n",
    )
    rc, out, err = _main(capsys, 'dismiss m0 --reason "blank region, not a figure"')
    assert (rc, out, err) == (
        0,
        "dismissed m0: blank region, not a figure\n"
        "  (no citation was written; `figcite dismiss --undo` puts it back)\n",
        "",
    )
    rc, out, err = _main(capsys, "pending")
    assert out == (
        "nothing pending (run `figcite watch`, then snip something)\n"
        "\n1 dismissed as not attributable (`figcite dismiss --undo dN` restores one):\n"
        '[d0] captured from firefox.exe — window: "A blank region" — 2026-12-03 09:00:00\n'
        "      reason: blank region, not a figure\n"
    )
    rc, out, err = _main(capsys, "dismiss --undo d0")
    assert (rc, out, err) == (0, "restored d0 to the pending queue\n", "")
    assert [r.dismissed for r in store.all_records().values()] == ["", "", ""]


@pytest.mark.xfail(
    strict=True,
    reason="service.dismissed_items says 'newest capture last' but sorts by sha256, so d0/d1 follow the hash",
)
def test_dismissed_captures_are_listed_newest_capture_last(own_store):
    """`service.dismissed_items` docstring: "Captures resolved as not
    attributable, newest capture last." The `dN` that `--undo` takes is an
    index into that order."""
    from figcite import service

    older = _capture(1, "2026-12-01T09:00:00", "Older")
    newer = _capture(2, "2026-12-14T09:00:00", "Newer")
    # Which hash sorts first decides the order the code gives; make the newer
    # capture's hash the smaller one so the two orders disagree.
    older.sha256, newer.sha256 = "f" * 64, "0" * 64
    for rec in (older, newer):
        store.put(rec)
        service.dismiss(f"filed:{rec.sha256}", reason="not a figure")

    got = [i.context for i in service.dismissed_items()]
    # Positive control: both are listed.
    assert sorted(got) == [
        'captured from firefox.exe — window: "Newer" — 2026-12-14 09:00:00',
        'captured from firefox.exe — window: "Older" — 2026-12-01 09:00:00',
    ]
    assert got == [
        'captured from firefox.exe — window: "Older" — 2026-12-01 09:00:00',
        'captured from firefox.exe — window: "Newer" — 2026-12-14 09:00:00',
    ]


# ------------------------------------------------------------------- Zotero


class _ZoteroPage:
    def __init__(self, items):
        self._items = items
        self.status_code = 200
        self.headers: dict = {}

    def json(self):
        return copy.deepcopy(self._items)


ZOTERO_ITEMS = [
    {
        "data": {
            "key": "AAAA1111",
            "itemType": "journalArticle",
            "title": "Root hairs under drought",
            "DOI": "10.1111/nph.71477",
            "date": "2024",
            "creators": [{"lastName": "Okafor"}, {"lastName": "Moreau"}],
        }
    }
]


@pytest.fixture
def zotero_api(tmp_path, monkeypatch):
    """Zotero's API answering one page of one item; credentials and snapshot in tmp."""
    for var in (
        "FIGCITE_ZOTERO_API_KEY",
        "ZOTERO_API_KEY",
        "FIGCITE_ZOTERO_LIBRARY_ID",
        "ZOTERO_LIBRARY_ID",
        "FIGCITE_ZOTERO_LIBRARY_TYPE",
        "ZOTERO_LIBRARY_TYPE",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(zotero, "CONFIG_FILE", tmp_path / "config" / "zotero.json")
    monkeypatch.setattr(zotero, "CACHE_DIR", tmp_path / "zotero-cache")
    asked: list[str] = []

    def fake_get(path, key, **params):
        asked.append(path)
        return _ZoteroPage(ZOTERO_ITEMS if params.get("start", 0) == 0 else [])

    monkeypatch.setattr(zotero, "_get", fake_get)
    return asked


def test_zotero_configure_writes_the_0600_file_the_readme_names(tmp_path, zotero_api, capsys):
    """`figcite zotero configure --api-key <key> --library-id <id> --type group`
    writes `~/.config/figcite/zotero.json` mode 0600 and proves it can read
    the library; `zotero status` then reads the same file."""
    rc, out, err = _main(capsys, "zotero configure --api-key k-123 --library-id 4242 --type group")
    path = tmp_path / "config" / "zotero.json"
    assert (rc, err) == (0, "")
    assert out.splitlines()[0] == f"wrote {path} (mode 0600)"
    assert out.splitlines()[-1] == "  verified: 1 item(s) readable"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text()) == {
        "api_key": "k-123",
        "library_id": "4242",
        "library_type": "group",
    }
    assert zotero_api == ["/groups/4242/items"]

    rc, out, err = _main(capsys, "zotero status")
    assert (rc, err) == (0, "")
    assert out == (
        "Zotero: configured  -> groups/4242\n"
        "  1 item(s) cached, 1 resolvable to a DOI\n"
        "    from the DOI field: 1\n"
        "    from a doi.org URL: 0\n"
        "  1 unambiguous title(s)\n"
    )
    # --type takes only the two library kinds.
    with pytest.raises(SystemExit) as done:
        cli.main(["zotero", "configure", "--api-key", "k", "--library-id", "1", "--type", "org"])
    assert done.value.code == 2


def test_the_default_credential_file_is_the_one_the_readme_names(tmp_path, monkeypatch):
    """README: "Credentials are written to `~/.config/figcite/zotero.json`".

    The path is fixed when the module is imported, so a second copy of the
    module is executed here under a home of this test's own -- registered under
    a name of its own, so the `figcite.zotero` every other test uses is left
    alone. In-process rather than a fresh interpreter: the nightly mutation
    run imports figcite through trampolines and a subprocess there is slow."""

    def config_file_under(env_override):
        if env_override is None:
            monkeypatch.delenv("FIGCITE_ZOTERO_CONFIG", raising=False)
        else:
            monkeypatch.setenv("FIGCITE_ZOTERO_CONFIG", env_override)
        name = "figcite._audit_docs_zotero_copy"
        spec = importlib.util.spec_from_file_location(name, zotero.__file__)
        assert spec is not None and spec.loader is not None
        copy_ = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, copy_)
        spec.loader.exec_module(copy_)
        return copy_.CONFIG_FILE

    monkeypatch.setenv("HOME", str(tmp_path))
    assert config_file_under(None) == tmp_path / ".config" / "figcite" / "zotero.json"
    # ...and the override conftest relies on still moves it.
    assert config_file_under(str(tmp_path / "elsewhere.json")) == tmp_path / "elsewhere.json"


def test_the_zotero_snapshot_refreshes_itself_after_seven_days(zotero_api):
    """`figcite zotero sync   # refresh the local snapshot (auto after 7 days)`."""
    zotero.save_credentials("k-123", "4242", "user")
    zotero.sync()
    assert zotero_api == ["/users/4242/items"]
    snap = zotero._cache_file("4242", "user")

    def age(days):
        t = time.time() - days * 86400
        os.utime(snap, (t, t))

    age(6.9)
    assert [i["doi"] for i in zotero.library()] == ["10.1111/nph.71477"]
    assert zotero_api == ["/users/4242/items"]  # served from the snapshot
    age(7.1)
    assert [i["doi"] for i in zotero.library()] == ["10.1111/nph.71477"]
    assert zotero_api == ["/users/4242/items", "/users/4242/items"]  # refetched


@pytest.mark.xfail(
    strict=True,
    reason="`zotero status` unconfigured advises shell exports (which README says the watcher never sees) and never names `figcite zotero configure`",
)
def test_zotero_status_unconfigured_points_at_the_route_the_readme_recommends(zotero_api, capsys):
    """README: credentials go in the 0600 file written by `figcite zotero
    configure`, "**not** exported from a shell rc", because the watcher's shell
    "inherits no exports at all". The unconfigured `status` is the one screen
    a user reads to find out how to set it up."""
    rc, out, err = _main(capsys, "zotero status")
    # Positive control of the screen itself: unconfigured, exit 1.
    assert (rc, out.splitlines()[0], err) == (1, "Zotero: NOT CONFIGURED", "")
    assert "figcite zotero configure" in out


# --------------------------------------------------------- into the deck


def _deck(tmp_path: Path, n_cited: int) -> tuple[Path, list[Path]]:
    """n_cited figures each filed under its own DOI, then three unsourced
    pictures: a 4-inch figure, a 0.8 x 3 inch strip (under an inch one way
    only, so substantive) and a 0.9 x 0.9 inch picture (decorative). One per
    slide."""
    figs = []
    (tmp_path / "figs").mkdir(parents=True, exist_ok=True)
    for i in range(n_cited):
        rec = Record(
            doi=f"10.5555/doc.{i}",
            citation=f"Author{i}, A. (2020). Title {i}. J. Ex. {i}: 1-2.",
            short_cite=f"Author{i} 2020",
            license_url="https://creativecommons.org/licenses/by/4.0/",
            reuse="reuse-ok-attribution-required",
            source_kind="pdf-crop",
            confirmed=True,
        )
        f = tmp_path / "figs" / f"filed{i}.png"
        store.put(embed(_figure(tmp_path / "raw" / f"{i}.png", 100 + i), f, rec))
        figs.append(f)
    prs = Presentation()
    for f in figs + [_figure(tmp_path / "figs" / "unsourced.png", 99)]:
        prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_picture(
            str(f), Inches(1), Inches(1), width=Inches(4)
        )
    for name, seed, w, h in (("strip", 97, 0.8, 3.0), ("tiny", 98, 0.9, 0.9)):
        prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_picture(
            str(_figure(tmp_path / "figs" / f"{name}.png", seed)),
            Inches(1),
            Inches(1),
            width=Inches(w),
            height=Inches(h),
        )
    out = tmp_path / "deck.pptx"
    prs.save(str(out))
    return out, figs


def _texts(slide) -> list[tuple[str, str]]:
    return [(sh.name, sh.text_frame.text) for sh in slide.shapes if sh.has_text_frame]


def test_apply_writes_what_the_readme_says_it_writes(tmp_path, own_store, capsys):
    """README "What `apply` writes": alt-text with citation, DOI, licence and
    reuse verdict; a grey `[1] Shiragaki et al. 2020 · doi:…` caption; a
    numbered "Image credits" slide "paginated at 8 entries per slide"; the
    unsourced image named on it as `⚠ 1 image(s) on slide(s) 2 have no
    recorded source.`; "Pictures under 1 inch in both dimensions are treated
    as decorative and exempt"; `deck.cited.csv` / `.json`; idempotent."""
    src, _ = _deck(tmp_path, 9)
    rc, out, err = _main(capsys, f"apply {src} -o {tmp_path / 'deck.cited.pptx'}")
    assert (rc, err) == (0, "")
    assert out.splitlines()[:4] == [
        f"wrote {tmp_path / 'deck.cited.pptx'}",
        "  12 picture(s), 9 credited, 2 unsourced",
        f"  manifest: {tmp_path / 'deck.cited.csv'}",
        f"            {tmp_path / 'deck.cited.json'}",
    ]
    prs = Presentation(str(tmp_path / "deck.cited.pptx"))
    slides = list(prs.slides)
    assert len(slides) == 14  # 12 picture slides + 2 credit slides

    first = slides[0]
    assert ("figcite-caption-1", "[1] Author0 2020 · doi:10.5555/doc.0") in _texts(first)
    pic = next(sh for sh in first.shapes if sh.shape_type == 13)
    descr = pic._element.xpath("./p:nvPicPr/p:cNvPr")[0].get("descr")
    assert descr == (
        "Author0, A. (2020). Title 0. J. Ex. 0: 1-2. https://doi.org/10.5555/doc.0 "
        "License: https://creativecommons.org/licenses/by/4.0/ (reuse-ok-attribution-required)"
    )

    page1, page2 = _texts(slides[12]), _texts(slides[13])
    assert page1[0][1] == "Image credits (1/2)"
    assert [ln[:4] for ln in page1[1][1].split("\n")] == [f"[{n}] " for n in range(1, 9)]
    assert page2[0][1] == "Image credits (2/2)"
    assert page2[1][1].split("\n") == [
        "[9] Author8, A. (2020). Title 8. J. Ex. 8: 1-2. https://doi.org/10.5555/doc.8"
        "  License: https://creativecommons.org/licenses/by/4.0/ (reuse-ok-attribution-required)",
        # Slides 10 and 11 are the unsourced figure and strip; slide 12's
        # 0.9" picture is decorative and not counted.
        "⚠ 2 image(s) on slide(s) 10, 11 have no recorded source.",
    ]

    # "`apply` is idempotent -- re-running replaces its own captions and
    # credits slide rather than stacking a second copy."
    rc, out, err = _main(
        capsys, f"apply {tmp_path / 'deck.cited.pptx'} -o {tmp_path / 'again.pptx'}"
    )
    again = list(Presentation(str(tmp_path / "again.pptx")).slides)
    assert [_texts(s) for s in again] == [_texts(s) for s in slides]

    # `--no-captions` / `--no-credits` skip each.
    rc, out, err = _main(
        capsys, f"apply {src} -o {tmp_path / 'bare.pptx'} --no-captions --no-credits --no-manifest"
    )
    bare = list(Presentation(str(tmp_path / "bare.pptx")).slides)
    assert (rc, len(bare), sum(len(_texts(s)) for s in bare)) == (0, 12, 0)
    assert not (tmp_path / "bare.csv").exists()


def test_audit_reports_coverage_and_changes_nothing(tmp_path, own_store, capsys):
    """`figcite audit deck.pptx   # coverage report, changes nothing`."""
    src, _ = _deck(tmp_path, 1)
    before = src.read_bytes()
    manifest_before = store.MANIFEST.read_bytes()
    rc, out, err = _main(capsys, f"audit {src}")
    assert (rc, err) == (0, "")
    assert out.splitlines()[0] == (
        f"{src}: 4 picture(s), 1 with provenance, 0 unconfirmed, 2 substantive but unsourced"
    )
    assert out.splitlines()[1:] == [
        f"  slide   1  {'Picture 1':28} ok  Author0 2020 [embedded-metadata]",
        f"  slide   2  {'Picture 1':28} NO SOURCE    [no match]",
        f"  slide   3  {'Picture 1':28} NO SOURCE    [no match]",
        f"  slide   4  {'Picture 1':28} NO SOURCE   decorative [no match]",
    ]
    assert src.read_bytes() == before
    assert store.MANIFEST.read_bytes() == manifest_before


def test_the_manifest_flag_names_a_plain_stem(tmp_path, own_store, capsys):
    """Positive control for the xfail below: `--manifest out/credits` writes
    `out/credits.csv` and `out/credits.json`, and nothing else in `out`."""
    src, _ = _deck(tmp_path, 1)
    (tmp_path / "out").mkdir()
    rc, out, err = _main(
        capsys,
        f"apply {src} -o {tmp_path / 'deck.cited.pptx'} --manifest {tmp_path / 'out' / 'credits'}",
    )
    assert (rc, err) == (0, "")
    assert out.splitlines()[2:4] == [
        f"  manifest: {tmp_path / 'out' / 'credits.csv'}",
        f"            {tmp_path / 'out' / 'credits.json'}",
    ]
    assert sorted(os.listdir(tmp_path / "out")) == ["credits.csv", "credits.json"]


@pytest.mark.xfail(
    strict=True,
    reason="`apply --manifest` is documented as a 'path stem' but loses a dotted stem's last part: talk.cited -> talk.csv/.json",
)
def test_the_manifest_flag_keeps_a_dotted_stem_whole(tmp_path, own_store, capsys):
    """`--help`: "--manifest MANIFEST  path stem for the .csv/.json
    manifest". The stem `talk.cited` -- the name apply's own default gives --
    is cut to `talk`, and the manifest lands on `talk.csv` / `talk.json`,
    over whatever the user keeps under those names."""
    src, _ = _deck(tmp_path, 1)
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "talk.csv").write_text("sample,area\nA1,4.2\n")
    rc, out, err = _main(
        capsys,
        f"apply {src} -o {tmp_path / 'deck.cited.pptx'} --manifest {tmp_path / 'out' / 'talk.cited'}",
    )
    assert (rc, err) == (0, "")
    assert (tmp_path / "out" / "talk.csv").read_text() == "sample,area\nA1,4.2\n"
    assert sorted(os.listdir(tmp_path / "out")) == ["talk.cited.csv", "talk.cited.json", "talk.csv"]


# -------------------------------------------------------------- PDF output


def _board(tmp_path: Path) -> Path:
    """A one-page board: one filed figure, one unsourced figure."""
    rec = Record(
        doi="10.3390/horticulturae6040087",
        citation="Shiragaki, K. et al. (2020). Capsicum rDNA-ITS. Horticulturae 6: 87.",
        short_cite="Shiragaki et al. 2020",
        source_kind="pdf-crop",
        confirmed=True,
    )
    filed = tmp_path / "figs" / "filed.png"
    filed.parent.mkdir(parents=True, exist_ok=True)
    store.put(embed(_figure(tmp_path / "raw" / "f.png", 7), filed, rec))
    unsourced = _figure(tmp_path / "figs" / "unsourced.png", 8)
    doc = fitz.open()
    page = doc.new_page()
    page.insert_image(fitz.Rect(72, 72, 288, 222), filename=str(filed))
    page.insert_image(fitz.Rect(72, 300, 288, 450), filename=str(unsourced))
    out = tmp_path / "board.pdf"
    doc.save(str(out))
    doc.close()
    return out


def _page_texts(path: Path) -> list[str]:
    doc = fitz.open(str(path))
    try:
        return [str(p.get_text()) for p in doc]
    finally:
        doc.close()


def test_a_pdf_gets_captions_credits_and_manifest_as_the_readme_shows(tmp_path, own_store, capsys):
    """`figcite apply board.pdf -o board.cited.pdf   # captions + credits page
    + manifest`; the caption reads `[1] Shiragaki et al. 2020 · doi:…`, and
    "The PDF credits page says `page(s)` and drops the glyph"."""
    board = _board(tmp_path)
    rc, out, err = _main(capsys, f"apply {board} -o {tmp_path / 'board.cited.pdf'}")
    assert (rc, err) == (0, "")
    assert out.splitlines()[:4] == [
        f"wrote {tmp_path / 'board.cited.pdf'}",
        "  2 image(s), 1 credited, 1 unsourced",
        f"  manifest: {tmp_path / 'board.cited.csv'}",
        f"            {tmp_path / 'board.cited.json'}",
    ]
    assert _page_texts(tmp_path / "board.cited.pdf") == [
        "[1] Shiragaki et al. 2020 · doi:10.3390/horticulturae6040087\n",
        "Image credits\n"
        "[1] Shiragaki, K. et al. (2020). Capsicum rDNA-ITS. Horticulturae 6: 87. "
        "https://doi.org/10.3390/horticulturae6040087\n"
        "! 1 image(s) on page(s) 1 have no recorded source.\n",
    ]
    assert "⚠" not in "".join(_page_texts(tmp_path / "board.cited.pdf"))

    rc, out, err = _main(capsys, f"audit {board}")
    assert (rc, err) == (0, "")
    assert out == (
        f"{board}: 2 image(s), 1 with provenance, 0 unconfirmed, 1 substantive but unsourced\n"
        "  page   1  ok  Shiragaki et al. 2020  [manifest-dhash(d=0)]\n"
        "  page   1  NO SOURCE   [no match]\n"
    )


@pytest.mark.xfail(
    strict=True,
    reason="README: apply is idempotent; on a PDF a re-run stacks a second caption and a second credits page",
)
def test_reapplying_to_a_cited_pdf_does_not_stack(tmp_path, own_store, capsys):
    """README: "`apply` is idempotent -- re-running replaces its own captions
    and credits slide rather than stacking a second copy", and "`audit` and
    `apply` take a `.pdf` as well as a `.pptx`"."""
    board = _board(tmp_path)
    assert cli.main(["apply", str(board), "-o", str(tmp_path / "board.cited.pdf")]) == 0
    once = _page_texts(tmp_path / "board.cited.pdf")
    # Positive control: the first run added exactly one credits page.
    assert len(once) == 2
    assert (
        cli.main(
            ["apply", str(tmp_path / "board.cited.pdf"), "-o", str(tmp_path / "board.again.pdf")]
        )
        == 0
    )
    capsys.readouterr()
    assert _page_texts(tmp_path / "board.again.pdf") == once


# ----------------------------------------------------------- your own plots


@pytest.fixture
def git_project(tmp_path, monkeypatch):
    """A folder under git with one commit, as a script's working directory."""
    proj = tmp_path / "analysis"
    proj.mkdir()
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "figcite-tests",
        "GIT_AUTHOR_EMAIL": "tests@example.invalid",
        "GIT_COMMITTER_NAME": "figcite-tests",
        "GIT_COMMITTER_EMAIL": "tests@example.invalid",
    }
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "data v3"]):
        subprocess.run(["git", *args], cwd=proj, env=env, check=True, timeout=60)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=proj, capture_output=True, text=True, check=True
    ).stdout.strip()
    monkeypatch.chdir(proj)
    return proj, head


def test_mplhook_savefig_stamps_the_commit_and_working_directory(own_store, git_project):
    """README: `fc.savefig(fig, "out.png", cite="This work", dataset="rnaseq_v3")`
    -- "the git commit and working directory are stamped in" -- and the
    docstring's `figcite.mplhook.savefig(...)` spelling of the same call."""
    pytest.importorskip("matplotlib")
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    import figcite
    import figcite.mplhook as fc

    assert figcite.mplhook.savefig is fc.savefig
    proj, head = git_project
    fig, ax = plt.subplots()
    ax.plot([0, 1, 2], [2, 0, 1])
    rec = fc.savefig(fig, "out.png", cite="This work", dataset="rnaseq_v3")
    plt.close(fig)

    assert (rec.citation, rec.source_kind, rec.confirmed) == ("This work", "generated", True)
    assert (rec.source_detail["cwd"], rec.source_detail["git_commit"]) == (str(proj), head)
    assert rec.source_detail["dataset"] == "rnaseq_v3"
    assert rec.sha256 == sha256_bytes((proj / "out.png").read_bytes())
    assert store.get(rec.sha256) == rec
    png = Image.open(proj / "out.png")
    assert (png.info["Copyright"], png.info["Title"]) == ("This work", f"git:{head[:12]}")


def test_mplhook_install_files_an_ordinary_savefig(own_store, git_project):
    """README: `fc.install(dataset="rnaseq_v3")` then `fig.savefig("panel_a.png")
    # now filed, no call-site change` -- and after `uninstall()`, not filed."""
    pytest.importorskip("matplotlib")
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    import figcite.mplhook as fc

    proj, head = git_project
    fc.install(dataset="rnaseq_v3")
    try:
        fig, ax = plt.subplots()
        ax.plot([0, 1, 2], [1, 2, 0])
        fig.savefig("panel_a.png")
    finally:
        fc.uninstall()
    recs = list(store.all_records().values())
    assert [(r.citation, r.source_kind) for r in recs] == [("This work", "generated")]
    d = recs[0].source_detail
    assert (d["dataset"], d["git_commit"], d["path"], d["auto_registered"]) == (
        "rnaseq_v3",
        head,
        str(proj / "panel_a.png"),
        True,
    )
    assert recs[0].sha256 == sha256_bytes((proj / "panel_a.png").read_bytes())

    fig.savefig("panel_b.png")
    plt.close(fig)
    assert len(list(store.all_records().values())) == 1


# ------------------------------------------ files and names the README cites


def test_the_files_the_readme_points_at_exist(readme):
    """The README names a test to pin a policy, a doc, a push hook and its
    screenshots by path. Each is still there. (`bench/run.sh` is not checked
    here: the nightly mutation run copies the repo without `bench/`.)"""
    node = "tests/test_live.py::test_crossref_title_search_is_untrustworthy_by_design"
    assert node in readme
    # It exists at module level, in a module that marks every test `live`,
    # which the default run (`-m "not live"`, checked below) leaves out.
    tree = ast.parse((REPO / "tests" / "test_live.py").read_text(encoding="utf-8"))
    top = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert "test_crossref_title_search_is_untrustworthy_by_design" in top
    marks = [
        ast.unparse(n.value)
        for n in tree.body
        if isinstance(n, ast.Assign) and [ast.unparse(t) for t in n.targets] == ["pytestmark"]
    ]
    assert marks == ["[pytest.mark.live]"]

    assert "[docs/BENCHMARK.md](docs/BENCHMARK.md)" in readme
    assert (REPO / "docs" / "BENCHMARK.md").is_file()

    # "The unit suite, ruff, and pyright run automatically on `git push`"
    hook = REPO / ".githooks" / "pre-push"
    assert os.access(hook, os.X_OK)
    body = hook.read_text(encoding="utf-8")
    for tool in ("pytest", "ruff", "pyright"):
        assert re.search(rf"^[^#\n]*\b{tool}\b", body, flags=re.M), tool

    imgs = re.findall(
        r"raw\.githubusercontent\.com/musharna/figcite/master/(docs/img/[\w.-]+)", readme
    )
    assert len(imgs) == 6
    assert [p for p in imgs if not (REPO / p).is_file()] == []


def test_the_desktop_test_commands_are_opt_in_as_the_readme_says(readme):
    """README: "a bare `pytest` deliberately excludes them, and `-m live` alone skips
    them until you also pass `--run-desktop-destructive`"."""
    ini = (REPO / "pytest.ini").read_text(encoding="utf-8")
    assert re.search(r'^addopts = .*-m "not live"', ini, flags=re.M)
    conftest = (REPO / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert '"--run-desktop-destructive"' in conftest
    assert "python3 -m pytest tests/ -q -m live --run-desktop-destructive" in readme
