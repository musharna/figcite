"""Reproducibility audit: the same inputs give the same outputs.

"The same" means byte-identical across runs, across processes and across
PYTHONHASHSEED, with no wall-clock time, machine time zone, set or dict
iteration order, or storage order leaking into what figcite writes or answers.

Each test pins the outputs it covers to exact values or to a second run, and
carries a positive control that shows the check can fail: a changed input
changes the output, the hash seed really reached the child process, or a
nearer figure wins whatever the order.

Two tests are strict xfails. They reproduce one bug: `corpus.all_rows` reads
the figure index with no ORDER BY, so the order rows come back in is the
order they were indexed in, and two answers built on it change with that
order while the corpus holds exactly the same rows.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import textwrap
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
from PIL import Image

from figcite import _actions, bibtex, corpus, deck, pdfdeck, provenance, service, session_tabs
from figcite import store
from figcite.provenance import Record, dhash_bytes, embed

REPO = Path(__file__).resolve().parents[1]


# --------------------------------------------------------------- helpers


def _pattern_png(path: Path, seed: int = 7, size=(160, 120)) -> Path:
    """A deterministic image with real gradients, so its dhash carries signal."""
    im = Image.new("RGB", size)
    px = im.load()
    for x in range(size[0]):
        for y in range(size[1]):
            px[x, y] = ((x * 3 + seed) % 256, (y * 5 + x) % 256, (seed * 11 + y) % 256)
    im.save(path)
    return path


def _record(**over) -> Record:
    base = dict(
        doi="10.1234/repro.1",
        url="https://doi.org/10.1234/repro.1",
        citation="Müller A, Zed B (2020). Repro & <friends>. J Repro 1: 1.",
        short_cite="Müller & Zed 2020",
        authors=["Müller, Anna", "Zed, Bo"],
        year=2020,
        title="Repro & <friends>",
        container="J Repro",
        license_url="https://creativecommons.org/licenses/by/4.0",
        reuse="reuse-ok-attribution-required",
        source_kind="pdf-crop",
        source_detail={"zeta": 1, "alpha": {"y": 2, "b": [1, {"q": 1, "c": 2}]}},
        captured_utc="2020-06-01T16:00:00+00:00",
        captured_local="2020-06-01T12:00:00-04:00",
        confirmed=True,
    )
    base.update(over)
    return Record(**base)


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


# ------------------------------------------------- serialised record: key order


def test_record_json_is_independent_of_dict_insertion_order():
    """`Record.to_json` is the bytes of every sidecar, manifest line and PNG
    chunk. A `source_detail` assembled in a different order (each capture path
    files what it knows, in its own order) must serialise identically, or the
    same capture written twice gives two different manifest lines."""
    a = _record(source_detail={"zeta": 1, "alpha": {"y": 2, "b": 3}, "mid": None})
    b = _record(source_detail={"mid": None, "alpha": {"b": 3, "y": 2}, "zeta": 1})

    assert a.to_json() == b.to_json()
    assert a.to_json() == (
        '{"adapted_from": null, "authors": ["Müller, Anna", "Zed, Bo"], '
        '"captured_local": "2020-06-01T12:00:00-04:00", '
        '"captured_utc": "2020-06-01T16:00:00+00:00", '
        '"citation": "Müller A, Zed B (2020). Repro & <friends>. J Repro 1: 1.", '
        '"confirmed": true, "container": "J Repro", "dhash": "", '
        '"dismissed": "", "doi": "10.1234/repro.1", '
        '"license_url": "https://creativecommons.org/licenses/by/4.0", '
        '"note": "", "retracted": false, "reuse": "reuse-ok-attribution-required", '
        '"sha256": "", "short_cite": "Müller & Zed 2020", '
        '"source_detail": {"alpha": {"b": 3, "y": 2}, "mid": null, "zeta": 1}, '
        '"source_kind": "pdf-crop", "title": "Repro & <friends>", '
        '"url": "https://doi.org/10.1234/repro.1", "year": 2020}'
    )
    # Positive control: a changed VALUE does change the bytes.
    c = _record(source_detail={"zeta": 2, "alpha": {"y": 2, "b": 3}, "mid": None})
    assert c.to_json() != a.to_json()


# ------------------------------------------------- across processes and seeds

_CHILD = textwrap.dedent(
    r"""
    import hashlib, json, os, sys
    from pathlib import Path
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    os.environ["FIGCITE_HOME"] = str(out / "home")
    from PIL import Image
    from figcite import bibtex, deck, provenance, store
    from figcite.provenance import Record

    im = Image.new("RGB", (160, 120))
    px = im.load()
    for x in range(160):
        for y in range(120):
            px[x, y] = ((x * 3 + 7) % 256, (y * 5 + x) % 256, (77 + y) % 256)
    im.save(out / "src.png")
    im.save(out / "src.jpg", quality=90)
    im.save(out / "src.webp", lossless=True)

    # Eight keys inserted in SET order, which is what PYTHONHASHSEED moves.
    keys = {"zeta", "alpha", "mid", "omega", "beta", "kappa", "delta", "pi"}
    detail = {k: i for i, k in enumerate(sorted(keys))}
    shuffled = {k: detail[k] for k in keys}

    def rec(**over):
        base = dict(
            doi="10.1234/repro.1",
            citation="Müller A (2020). Repro. J 1: 1.",
            short_cite="Müller 2020",
            authors=["Müller, Anna"],
            year=2020,
            title="Repro",
            source_kind="pdf-crop",
            source_detail=shuffled,
            captured_utc="2020-06-01T16:00:00+00:00",
            captured_local="2020-06-01T12:00:00-04:00",
            confirmed=True,
        )
        base.update(over)
        return Record(**base)

    digests = {}
    for ext in ("png", "jpg", "webp"):
        r = provenance.embed(out / f"src.{ext}", out / f"o.{ext}", rec())
        written = out / ("o.png" if ext == "webp" else f"o.{ext}")
        digests[ext] = hashlib.sha256(written.read_bytes()).hexdigest()
        digests[ext + "_sidecar"] = Path(provenance.sidecar_path(written)).read_text("utf-8")
        store.put(r)
    digests["manifest"] = store.MANIFEST.read_text("utf-8")
    digests["bib"] = bibtex.records_to_bibtex(
        [rec(), rec(doi="10.1234/repro.2", title="Repro two")]
    )["bibtex"]
    # The whole `apply`, not `_write_manifest` alone: `apply` hands the
    # manifest writer records read back from JSON, which is what sorts them.
    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation()
    prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_picture(
        str(out / "o.png"), Inches(1), Inches(1), width=Inches(3)
    )
    prs.save(str(out / "deck.pptx"))
    deck.apply(out / "deck.pptx", out / "cited.pptx", manifest_path=out / "m.json")
    import zipfile
    z = zipfile.ZipFile(out / "cited.pptx")
    digests["deck_members"] = {
        n: hashlib.sha256(z.read(n)).hexdigest() for n in z.namelist()
    }
    digests["deck_json"] = (out / "m.json").read_text("utf-8")
    digests["deck_csv"] = (out / "m.csv").read_text("utf-8")
    # Positive controls, read by the parent: the seed did reach this process
    # (str hashes differ) and did reorder a dict built from a set.
    digests["str_hash"] = hash("figcite")
    digests["unsorted_detail"] = json.dumps(shuffled)
    print(json.dumps(digests))
    """
)


def _child(tmp_path: Path, seed: str) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("FIGCITE_")}
    env["PYTHONHASHSEED"] = seed
    env["PYTHONPATH"] = str(REPO)
    r = subprocess.run(
        [sys.executable, "-c", _CHILD, str(tmp_path / f"seed-{seed}")],
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
        env=env,
        timeout=120,
    )
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_written_files_are_byte_identical_across_processes_and_hash_seeds(tmp_path):
    """Embedded PNG/JPEG/WebP, their sidecars, the manifest, the .bib and the
    deck manifest from three separate processes under three hash seeds, each
    writing into a different directory: all byte-identical."""
    runs = {s: _child(tmp_path, s) for s in ("0", "1", "4242")}

    # Positive controls first: the seed reached each child and reordered a
    # set-built dict, so an output that leaked that order WOULD differ here.
    assert len({r["str_hash"] for r in runs.values()}) == 3
    assert len({r["unsorted_detail"] for r in runs.values()}) > 1

    artefacts = [k for k in runs["0"] if k not in ("str_hash", "unsorted_detail")]
    assert sorted(artefacts) == [
        "bib",
        "deck_csv",
        "deck_json",
        "deck_members",
        "jpg",
        "jpg_sidecar",
        "manifest",
        "png",
        "png_sidecar",
        "webp",
        "webp_sidecar",
    ]
    for k in artefacts:
        assert runs["0"][k] == runs["1"][k] == runs["4242"][k], k

    # The text artefacts pinned to their exact content, not only to each other.
    side = json.loads(runs["0"]["png_sidecar"])
    assert list(side["source_detail"]) == [
        "alpha",
        "beta",
        "delta",
        "kappa",
        "mid",
        "omega",
        "pi",
        "zeta",
    ]
    assert runs["0"]["manifest"].count("\n") == 3
    assert runs["0"]["bib"] == (
        "% Generated by `figcite bib`. Every entry is a work a figure in this\n"
        "% deck was taken from. Author/year/title come from CrossRef, not from\n"
        "% recall, so they can be cross-checked -- run `ghostcite <this file>`.\n"
        "\n"
        "@article{mller2020,\n"
        "  author = {Müller, Anna},\n"
        "  title = {Repro},\n"
        "  year = {2020},\n"
        "  doi = {10.1234/repro.1}\n"
        "}\n"
        "\n"
        "@article{mller2020a,\n"
        "  author = {Müller, Anna},\n"
        "  title = {Repro two},\n"
        "  year = {2020},\n"
        "  doi = {10.1234/repro.2}\n"
        "}\n"
    )
    png = runs["0"]["png"]
    # The deck carries the embedded PNG byte for byte, and the manifest names it.
    assert runs["0"]["deck_members"]["ppt/media/image1.png"] == png
    assert runs["0"]["deck_csv"].splitlines()[1] == (
        "1,1,Picture 1,embedded-metadata,True,10.1234/repro.1,Müller 2020,"
        f"Müller A (2020). Repro. J 1: 1.,,unknown,False,,pdf-crop,{png},"
        "2020-06-01T12:00:00-04:00"
    )
    deck_rec = json.loads(runs["0"]["deck_json"])[0]["record"]
    assert list(deck_rec["source_detail"].items()) == list(side["source_detail"].items())
    assert (deck_rec["sha256"], deck_rec["captured_utc"]) == (png, "2020-06-01T16:00:00+00:00")


def test_embed_in_process_matches_a_fresh_process(tmp_path):
    """The parent's own embed of the same pixels and record equals what the
    children wrote, so nothing process-local (a cache, an import-time global,
    the temp directory's name) enters the file."""
    child = _child(tmp_path, "7")
    src = tmp_path / "src.png"
    im = Image.new("RGB", (160, 120))
    px = im.load()
    for x in range(160):
        for y in range(120):
            px[x, y] = ((x * 3 + 7) % 256, (y * 5 + x) % 256, (77 + y) % 256)
    im.save(src)
    detail = {
        k: i
        for i, k in enumerate(
            sorted({"zeta", "alpha", "mid", "omega", "beta", "kappa", "delta", "pi"})
        )
    }
    rec = Record(
        doi="10.1234/repro.1",
        citation="Müller A (2020). Repro. J 1: 1.",
        short_cite="Müller 2020",
        authors=["Müller, Anna"],
        year=2020,
        title="Repro",
        source_kind="pdf-crop",
        source_detail=detail,
        captured_utc="2020-06-01T16:00:00+00:00",
        captured_local="2020-06-01T12:00:00-04:00",
        confirmed=True,
    )
    out = tmp_path / "parent" / "o.png"
    out.parent.mkdir()
    embed(src, out, rec)
    assert _sha(out) == child["png"]
    # Positive control: one character of the citation changes the file.
    rec2 = Record(**{**json.loads(rec.to_json()), "citation": "Müller A (2020). Repro. J 1: 2."})
    rec2.sha256 = rec2.dhash = ""
    embed(src, tmp_path / "parent" / "o2.png", rec2)
    assert _sha(tmp_path / "parent" / "o2.png") != child["png"]


# ------------------------------------------------------- wall clock and zones


class _FrozenDatetime(datetime):
    """`datetime.now` pinned to one instant; everything else is the real class."""

    instant = datetime(2026, 7, 1, 12, 0, 0, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        return cls.instant if tz is None else cls.instant.astimezone(tz)


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="time.tzset is POSIX-only")
@pytest.mark.parametrize("zone", ["UTC", "Asia/Tokyo", "America/Los_Angeles"])
def test_capture_stamps_do_not_depend_on_the_machine_time_zone(monkeypatch, tmp_path, zone):
    """`now_stamps` names the capture in UTC and in the project's fixed local
    zone, never in whatever TZ the process runs under, so the library file name
    derived from it (`library_dest`) is the same on every machine."""
    monkeypatch.setattr(provenance, "datetime", _FrozenDatetime)
    monkeypatch.setenv("TZ", zone)
    time.tzset()
    try:
        u, loc = provenance.now_stamps()
        rec = _actions.record_for(None, "Some cite", None, True, "manual", {})
        monkeypatch.setattr(store, "LIBRARY", tmp_path / "lib")
        dest = _actions.library_dest(rec, Path("figure.PNG"))
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()

    assert (u, loc) == ("2026-07-01T12:00:00+00:00", "2026-07-01T08:00:00-04:00")
    assert (rec.captured_utc, rec.captured_local) == (u, loc)
    assert dest == tmp_path / "lib" / "Some-cite--20260701T080000.png"
    # Positive control: the stamp really is read from the clock -- move the
    # clock and the name moves with it.
    monkeypatch.setattr(
        _FrozenDatetime, "instant", datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    )
    assert provenance.now_stamps() == ("2026-01-01T12:00:00+00:00", "2026-01-01T07:00:00-05:00")


# ------------------------------------------------------------- BibTeX keys


def test_bibtex_keys_follow_input_order_not_set_order():
    """Disambiguating suffixes are handed out in the order records arrive, and
    one entry per DOI keeps the FIRST record for it, so the .bib is a pure
    function of the record sequence."""
    a = _record(doi="10.1/A", title="A", source_detail={})
    b = _record(doi="10.1/B", title="B", source_detail={})
    a_again = _record(doi="10.1/a", title="A duplicate (other figure)", source_detail={})

    first = bibtex.records_to_bibtex([a, b, a_again])
    assert first == bibtex.records_to_bibtex([a, b, a_again])
    keys = re.findall(r"@article\{([^,]+),", first["bibtex"])
    titles = re.findall(r"title = \{([^}]*)\}", first["bibtex"])
    assert keys == ["mller2020", "mller2020a"]
    assert titles == ["A", "B"]
    assert first["included"] == 2
    # Positive control: reversing the input swaps which work gets the bare key.
    rev = bibtex.records_to_bibtex([b, a, a_again])
    assert re.findall(r"@article\{([^,]+),", rev["bibtex"]) == ["mller2020", "mller2020a"]
    assert re.findall(r"title = \{([^}]*)\}", rev["bibtex"]) == ["B", "A"]


# ------------------------------------------------------- deck and PDF writers


def _deck(tmp_path: Path, fig: Path) -> Path:
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[6])
    s.shapes.add_picture(str(fig), Inches(1), Inches(1), width=Inches(3))
    p = tmp_path / f"deck-{fig.stem}.pptx"
    prs.save(str(p))
    return p


def _pdf(tmp_path: Path, fig: Path) -> Path:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(pymupdf.Rect(50, 50, 250, 200), filename=str(fig))
    p = tmp_path / f"deck-{fig.stem}.pdf"
    doc.save(str(p))
    doc.close()
    return p


def _tagged(tmp_path: Path, citation: str, name: str = "fig", seed: int = 7) -> Path:
    fig = tmp_path / f"{name}.png"
    rec = embed(
        _pattern_png(tmp_path / f"raw-{name}.png", seed=seed),
        fig,
        _record(
            doi=f"10.1234/{name}",
            citation=citation,
            short_cite="Müller 2020",
            source_detail={},
        ),
    )
    store.put(rec)
    return fig


def test_deck_apply_content_is_identical_at_two_different_times(tmp_path, monkeypatch):
    """`figcite apply deck.pptx` run a day apart writes the same content: every
    zip member, the CSV and the JSON manifest are byte-identical. Only the zip
    container's own member dates (python-pptx stamps `time.localtime()` on each
    entry) follow the clock, and the run below shows that they do."""
    fig = _tagged(tmp_path, "Repro A (2020). Deck. J 1: 1.")
    src = _deck(tmp_path, fig)

    real_time = time.time
    t0 = 1_780_000_000.0
    monkeypatch.setattr(time, "time", lambda: t0)
    r1 = deck.apply(src, tmp_path / "o1.pptx", manifest_path=tmp_path / "m1.json")
    monkeypatch.setattr(time, "time", lambda: t0 + 86_400)
    r2 = deck.apply(src, tmp_path / "o2.pptx", manifest_path=tmp_path / "m2.json")
    monkeypatch.setattr(time, "time", real_time)

    z1, z2 = zipfile.ZipFile(tmp_path / "o1.pptx"), zipfile.ZipFile(tmp_path / "o2.pptx")
    assert z1.namelist() == z2.namelist()
    for name in z1.namelist():
        assert z1.read(name) == z2.read(name), name
    assert (tmp_path / "m1.csv").read_bytes() == (tmp_path / "m2.csv").read_bytes()
    assert (tmp_path / "m1.json").read_bytes() == (tmp_path / "m2.json").read_bytes()
    assert (
        r1["entries"]
        == r2["entries"]
        == [
            "[1] Repro A (2020). Deck. J 1: 1. https://doi.org/10.1234/fig  License: "
            "https://creativecommons.org/licenses/by/4.0 (reuse-ok-attribution-required)"
        ]
    )
    # The input deck's core properties pass through untouched: no "modified"
    # stamp is written into the content.
    assert z1.read("docProps/core.xml") == zipfile.ZipFile(src).read("docProps/core.xml")
    rows = list(csv.DictReader(io.StringIO((tmp_path / "m1.csv").read_text("utf-8"))))
    assert [(r["n"], r["slide"], r["doi"]) for r in rows] == [("1", "1", "10.1234/fig")]

    # The container dates DO follow the clock: the patch reached the writer,
    # so content that read the clock would have differed above.
    assert z1.infolist()[0].date_time != z2.infolist()[0].date_time

    # Positive control: a figure with another citation gives other content.
    other = _deck(tmp_path, _tagged(tmp_path, "Repro B (2021). Deck. J 2: 2.", "other", seed=9))
    deck.apply(other, tmp_path / "o3.pptx")
    z3 = zipfile.ZipFile(tmp_path / "o3.pptx")
    assert z1.read("ppt/slides/slide1.xml") != z3.read("ppt/slides/slide1.xml")


# MuPDF writes EACH /ID element as hex (`<...>`) or as a literal string
# (`(...)`), whichever is shorter for its bytes: about one in fifty comes out
# literal, a byte shorter. The second element is drawn fresh on every save;
# the first is kept from the input, whose own save drew it the same way, so
# either can be literal. MuPDF's draws repeat within a process, so which save
# meets a literal one depends on how many saves ran before it: matching only a
# hex first element failed in some full-suite orders and passed alone.
_PDF_STRING = rb"<[0-9A-Fa-f]*>|\((?:\\.|[^\\)])*\)"
_TRAILER_ID = re.compile(rb"/ID\[(" + _PDF_STRING + rb")(?:" + _PDF_STRING + rb")\]", re.DOTALL)


def _split_trailer(pdf: bytes) -> tuple[bytes, bytes]:
    """(every byte before the trailer, the trailer with its random /ID half blanked).

    The cross-reference table and every object come before the trailer, so
    the first part is compared byte for byte; `startxref` names the table's
    offset, which the trailer's own length cannot move.
    """
    i = pdf.rindex(b"\ntrailer\n")
    head, tail = pdf[:i], pdf[i:]
    assert len(_TRAILER_ID.findall(tail)) == 1, tail[:300]
    return head, _TRAILER_ID.sub(rb"/ID[\1]", tail)


def test_the_trailer_split_reads_both_id_forms():
    """Control for the helper: the two forms MuPDF writes (both observed from
    `pdfdeck.apply`) compare equal, and a different FIRST element does not."""
    hexed = (
        b"x\ntrailer\n<</Size 16/Root 1 0 R/ID[<6EC3B73FC3AB591166314B3AC28C6624>"
        b"<FC97BBBFD06BC9465C0A124CABF551CD>]>>\nstartxref\n61766\n%%EOF\n"
    )
    literal = (
        b"x\ntrailer\n<</Size 16/Root 1 0 R/ID[<6EC3B73FC3AB591166314B3AC28C6624>"
        b"(\\2612EyuDZ\\324Sw\\027\\342\\026gYO)]>>\nstartxref\n61766\n%%EOF\n"
    )
    assert (
        _split_trailer(hexed)
        == _split_trailer(literal)
        == (
            b"x",
            b"\ntrailer\n<</Size 16/Root 1 0 R/ID[<6EC3B73FC3AB591166314B3AC28C6624>]>>"
            b"\nstartxref\n61766\n%%EOF\n",
        )
    )
    other_first = hexed.replace(b"<6EC3B73F", b"<00C3B73F")
    assert _split_trailer(other_first) != _split_trailer(hexed)

    # A literal FIRST element, as MuPDF wrote it into an input PDF (seen in a
    # full-suite run): it is kept, only the second element is blanked, and a
    # different literal first element still compares unequal.
    first_literal = (
        b"x\ntrailer\n<</Size 16/Root 1 0 R/ID[(\\021U\\)&WgI7%lM\\302\\213\\302\\225H)"
        b"<15D32786D3156C3FA965B12ADDD24EAE>]>>\nstartxref\n61843\n%%EOF\n"
    )
    assert _split_trailer(first_literal) == (
        b"x",
        b"\ntrailer\n<</Size 16/Root 1 0 R/ID[(\\021U\\)&WgI7%lM\\302\\213\\302\\225H)]>>"
        b"\nstartxref\n61843\n%%EOF\n",
    )
    assert _split_trailer(first_literal.replace(b"WgI7", b"WgI8")) != _split_trailer(first_literal)


def test_pdfdeck_apply_differs_only_in_the_trailer_id(tmp_path):
    """Repeated `apply` runs over the same PDF differ in exactly one place: the
    second half of the trailer /ID, which MuPDF draws fresh on every save (the
    PDF spec's "changed on every update" half). Every object, the xref table,
    the metadata and the manifests are identical."""
    import pymupdf

    src = _pdf(tmp_path, _tagged(tmp_path, "Repro P (2020). Pdf. J 1: 1."))

    pdfdeck.apply(src, tmp_path / "o1.pdf", manifest_path=tmp_path / "m1.json")
    first = _split_trailer((tmp_path / "o1.pdf").read_bytes())
    # Several saves, so both /ID spellings are likely to be met here as well.
    for i in range(2, 8):
        pdfdeck.apply(src, tmp_path / f"o{i}.pdf", manifest_path=tmp_path / f"m{i}.json")
        assert _split_trailer((tmp_path / f"o{i}.pdf").read_bytes()) == first, i
        assert (tmp_path / f"m{i}.csv").read_bytes() == (tmp_path / "m1.csv").read_bytes()
        assert (tmp_path / f"m{i}.json").read_bytes() == (tmp_path / "m1.json").read_bytes()
    with pymupdf.open(tmp_path / "o1.pdf") as d1:
        assert d1.metadata["creationDate"] == d1.metadata["modDate"] == ""
        text = d1[-1].get_text()
    assert "Repro P (2020). Pdf. J 1: 1." in text

    # Positive control: another citation survives the /ID normalisation.
    other = _pdf(tmp_path, _tagged(tmp_path, "Repro Q (2021). Pdf. J 2: 2.", "other", seed=9))
    pdfdeck.apply(other, tmp_path / "o9.pdf")
    assert _split_trailer((tmp_path / "o9.pdf").read_bytes())[0] != first[0]


# ------------------------------------------------- corpus storage order


@pytest.fixture()
def corpus_dir(tmp_path, monkeypatch):
    """A private figure index, switchable between two databases."""
    monkeypatch.setattr(session_tabs, "tab_candidates", lambda path=None: [])

    def use(name: str):
        root = tmp_path / name
        monkeypatch.setattr(corpus, "CORPUS_DIR", root)
        monkeypatch.setattr(corpus, "DB_PATH", root / "figures.sqlite")
        monkeypatch.setattr(corpus, "IMAGE_DIR", root / "images")
        monkeypatch.setattr(corpus, "DESCRIPTOR_DIR", root / "descriptors")
        return corpus.connect()

    return use


def _fig_row(dh: str, doi: str, pmcid: str) -> corpus.FigureRow:
    return corpus.FigureRow(
        pmcid=pmcid,
        doi=doi,
        label="Figure 1",
        caption=f"caption of {pmcid}",
        licence="CC BY",
        source_url=f"https://example.org/{pmcid}.png",
        dhash=dh,
        width=160,
        height=120,
        image_path=f"{pmcid}/f1.png",
    )


def _index(conn, rows) -> None:
    for r in rows:
        corpus.upsert(conn, r)
    conn.close()


def _near(hex_hash: str, bits: int) -> str:
    v = int(hex_hash, 16)
    for i in range(bits):
        v ^= 1 << i
    return format(v, f"0{len(hex_hash)}x")


def test_whereis_names_the_nearer_figure_whatever_the_index_order(tmp_path, corpus_dir):
    """Positive control for the xfail below: when one figure is strictly nearer,
    `whereis` names it whichever order the corpus was built in."""
    q = _pattern_png(tmp_path / "query.png")
    dh = dhash_bytes(q.read_bytes())
    near, far = _fig_row(dh, "10.1/near", "PMC1"), _fig_row(_near(dh, 3), "10.1/far", "PMC2")

    _index(corpus_dir("ab"), [near, far])
    ab = service.whereis(q)
    _index(corpus_dir("ba"), [far, near])
    ba = service.whereis(q)

    assert ab == ba
    assert ab["verdict"] == "match"
    assert [(m["doi"], m["score"], m["score_label"]) for m in ab["matches"]] == [
        ("10.1/near", 0.0, "hamming 0")
    ]


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="corpus.all_rows has no ORDER BY, so whereis names whichever tied figure was indexed first",
)
def test_whereis_answer_does_not_depend_on_index_order(tmp_path, corpus_dir):
    """The same figure filed under two papers (a reprint, which a PMC corpus
    holds routinely) sits at the same distance from the query. Two corpora
    holding exactly the same two rows, indexed in opposite orders, must give
    the same answer -- whether that answer names one of them by a stable rule
    or declines to choose. Today each names the paper it indexed first, as a
    plain "match" with no margin in the payload to warn that it was a tie."""
    q = _pattern_png(tmp_path / "query.png")
    dh = dhash_bytes(q.read_bytes())
    a, b = _fig_row(dh, "10.1/paper-a", "PMC1"), _fig_row(dh, "10.1/paper-b", "PMC2")

    _index(corpus_dir("ab"), [a, b])
    ab = service.whereis(q)
    _index(corpus_dir("ba"), [b, a])
    ba = service.whereis(q)

    # Same rows in both indexes, so the inputs really are the same.
    held = []
    for name in ("ab", "ba"):
        conn = corpus_dir(name)
        held.append(sorted(map(repr, corpus.all_rows(conn))))
        conn.close()
    assert held[0] == held[1]
    assert ab["verdict"] == ba["verdict"] == "match"
    assert ab == ba


def test_duplicates_lists_every_reprint_whatever_the_index_order(tmp_path, corpus_dir):
    """Positive control for the xfail below: the SET of other papers carrying
    the figure is the same however the corpus was built."""
    q = _pattern_png(tmp_path / "query.png")
    dh = dhash_bytes(q.read_bytes())
    rows = [_fig_row(dh, f"10.1/p{i}", f"PMC{i}") for i in (1, 2, 3)]

    _index(corpus_dir("fwd"), rows)
    fwd = service.duplicates(q, credited_doi="10.1/p1")
    _index(corpus_dir("rev"), rows[::-1])
    rev = service.duplicates(q, credited_doi="10.1/p1")

    assert fwd["reason"] == rev["reason"] == ""
    assert sorted(o["doi"] for o in fwd["others"]) == ["10.1/p2", "10.1/p3"]
    assert sorted(o["doi"] for o in rev["others"]) == ["10.1/p2", "10.1/p3"]


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="corpus.all_rows has no ORDER BY, so duplicates lists other papers in index order",
)
def test_duplicates_report_does_not_depend_on_index_order(tmp_path, corpus_dir):
    """Same rows, built in opposite orders: the report must be the same list,
    not the same set in a different order (CLI output, the web UI and the
    audit's duplicate column all print it as given)."""
    q = _pattern_png(tmp_path / "query.png")
    dh = dhash_bytes(q.read_bytes())
    rows = [_fig_row(dh, f"10.1/p{i}", f"PMC{i}") for i in (1, 2, 3)]

    _index(corpus_dir("fwd"), rows)
    fwd = service.duplicates(q, credited_doi="10.1/p1")
    _index(corpus_dir("rev"), rows[::-1])
    rev = service.duplicates(q, credited_doi="10.1/p1")

    assert fwd == rev
