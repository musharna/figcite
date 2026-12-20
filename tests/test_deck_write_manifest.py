"""`deck._write_manifest`: the apply-manifest, asserted whole.

`figcite apply` writes two files beside the cited deck: a CSV for people, one
row per picture with the columns a reviewer checks before a deck goes out, and
a JSON list that `figcite bib <manifest>.json` reads back as the authoritative
record of what went into that deck. Both are file formats, so their bytes are
the product.

82 of the function's 259 mutants survived the nightly run (issue #19). Its
only tests went through `apply` and asked whether a DOI, a license URL and a
reuse label appeared somewhere in the CSV, or read the DOI back out of the
JSON. Nothing compared either file whole, nothing read the columns of a
picture that has no source, nothing checked where the CSV was written or how
the JSON was laid out, and nothing read the return value's `json` key.

So each test here compares complete values: the return value, the directory
listing, and each file's exact bytes. The rows are built in the shape `apply`
builds them, and the last test checks that against a real `apply`, so the
fixture cannot drift from it. One picture is matched to a record whose every
column holds a distinct value (a column written from the wrong field, or not
at all, cannot match), and one picture has no recorded source.
"""

from __future__ import annotations

import _pyio
import json
import os
import random

import pytest
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches

from figcite import cli, deck
from figcite.provenance import Record, embed

REC = Record(
    sha256="ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
    dhash="c3c3e1e1f0f07878",
    doi="10.1234/figcite.42",
    url="https://doi.org/10.1234/figcite.42",
    citation="Müller, A. & Ødegaard, B. (2021). Leaf venation — a survey. J. Plant Sci. 7: 11.",
    short_cite="Müller & Ødegaard 2021",
    authors=["Müller, A.", "Ødegaard, B."],
    year=2021,
    title="Leaf venation — a survey",
    container="J. Plant Sci.",
    license_url="https://creativecommons.org/licenses/by/4.0/",
    reuse="reuse-ok-attribution-required",
    retracted=False,
    adapted_from="10.5555/upstream.7",
    source_kind="pdf-crop",
    source_detail={"pdf": "Müller 2021.pdf", "page": 3},
    captured_utc="2026-12-09T13:05:00Z",
    captured_local="2026-12-09T14:05:00",
    confirmed=True,
)


def _rows() -> list[dict]:
    """A picture matched to REC, and one with no recorded source."""
    return [
        {
            "slide": 2,
            "shape": "Picture 3",
            "matched_by": "embedded-metadata",
            "n": 1,
            "record": REC,
        },
        {"slide": 3, "shape": "Picture 7", "matched_by": "no match", "n": None, "record": None},
    ]


# The csv module ends every row '\r\n' and quotes the one field holding a
# comma. An unsourced picture has no credit number and every record column
# blank: not "None", and not a Record default such as reuse's "unknown".
EXPECTED_CSV = (
    "n,slide,shape,matched_by,confirmed,doi,short_cite,citation,license_url,reuse,"
    "retracted,adapted_from,source_kind,sha256,captured_local\r\n"
    "1,2,Picture 3,embedded-metadata,True,10.1234/figcite.42,Müller & Ødegaard 2021,"
    '"Müller, A. & Ødegaard, B. (2021). Leaf venation — a survey. J. Plant Sci. 7: 11.",'
    "https://creativecommons.org/licenses/by/4.0/,reuse-ok-attribution-required,False,"
    "10.5555/upstream.7,pdf-crop,"
    "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad,2026-12-09T14:05:00\r\n"
    ",3,Picture 7,no match,,,,,,,,,,,\r\n"
)

# Two-space indent, non-ASCII written as itself rather than \u-escaped, each
# row's own fields in their order with the whole record last, and no trailing
# newline. A field added to Record changes this file, and this literal with it.
EXPECTED_JSON = """\
[
  {
    "slide": 2,
    "shape": "Picture 3",
    "matched_by": "embedded-metadata",
    "n": 1,
    "record": {
      "sha256": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
      "dhash": "c3c3e1e1f0f07878",
      "doi": "10.1234/figcite.42",
      "url": "https://doi.org/10.1234/figcite.42",
      "citation": "Müller, A. & Ødegaard, B. (2021). Leaf venation — a survey. J. Plant Sci. 7: 11.",
      "short_cite": "Müller & Ødegaard 2021",
      "authors": [
        "Müller, A.",
        "Ødegaard, B."
      ],
      "year": 2021,
      "title": "Leaf venation — a survey",
      "container": "J. Plant Sci.",
      "license_url": "https://creativecommons.org/licenses/by/4.0/",
      "reuse": "reuse-ok-attribution-required",
      "retracted": false,
      "adapted_from": "10.5555/upstream.7",
      "source_kind": "pdf-crop",
      "source_detail": {
        "pdf": "Müller 2021.pdf",
        "page": 3
      },
      "captured_utc": "2026-12-09T13:05:00Z",
      "captured_local": "2026-12-09T14:05:00",
      "confirmed": true,
      "dismissed": "",
      "note": ""
    }
  },
  {
    "slide": 3,
    "shape": "Picture 7",
    "matched_by": "no match",
    "n": null,
    "record": null
  }
]"""


@pytest.mark.parametrize("given", ["talk", "talk.pptx", "talk.csv"])
def test_the_manifest_is_written_whole(tmp_path, given):
    """Both files, byte for byte, where the return value says they are.

    `given` is a bare stem (what `--manifest talk` passes), the deck's own
    path (`talk.pptx`) or one of the manifest's own files (`talk.csv`); each
    way the files are `talk.csv` and `talk.json` beside it, and nothing else
    is written.
    """
    got = deck._write_manifest(str(tmp_path / given), _rows())

    assert got == {"csv": str(tmp_path / "talk.csv"), "json": str(tmp_path / "talk.json")}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["talk.csv", "talk.json"]
    # Decoded strictly, with no newline translation: the bytes are compared.
    # The CSV ends its rows '\r\n' everywhere; the JSON is written in text
    # mode, so its lines end in the platform's separator ('\n' here).
    assert (tmp_path / "talk.csv").read_bytes().decode("utf-8") == EXPECTED_CSV
    assert (tmp_path / "talk.json").read_bytes().decode("utf-8") == EXPECTED_JSON.replace(
        "\n", os.linesep
    )
    # The JSON half is what `figcite bib talk.json` reads; it reads back as
    # the record that went into the deck, and the unsourced picture as nothing.
    assert cli._records_for_bib(got["json"]) == [REC]


def test_the_manifest_is_the_same_utf_8_on_windows(tmp_path, monkeypatch):
    """`newline=""` and both `encoding="utf-8"` survived being replaced by None
    and being dropped (issue #19), because on Linux the defaults they override
    are already no translation and UTF-8.

    On Windows, where the README says everything but the clipboard watcher
    runs, they are not. Python 3.11-3.14 writes text in the ANSI code page and
    writes every '\\n' as '\\r\\n'. Without `newline=""` each CSV row would end
    '\\r\\r\\n', which a spreadsheet or the csv module reads as a blank row after
    every picture. Without `encoding="utf-8"`, "Müller" would be written as
    cp1252 bytes: the CSV's bytes would depend on the machine that wrote it,
    and `figcite bib`, which decodes the JSON half as UTF-8, could not read it.

    The C `open()` takes its default line ending from how CPython was
    compiled, so no Linux process can make it write '\\r\\n'. CPython's
    pure-Python I/O stack, `_pyio`, applies the same rules but reads them at
    run time, from `os.linesep` and from its `text_encoding`, so the platform
    is modelled there. `_write_manifest` calls the name `open` in deck's
    namespace, which is where the model is installed.
    """
    monkeypatch.setattr(os, "linesep", "\r\n")
    monkeypatch.setattr(_pyio, "text_encoding", lambda encoding, stacklevel=2: encoding or "cp1252")
    monkeypatch.setattr(deck, "open", _pyio.open, raising=False)
    # Premise, checked rather than assumed: the model reaches the `open` that
    # `_write_manifest` calls, with Windows' defaults, and the text used here
    # is text the two encodings write differently.
    probe = tmp_path / "probe" / "defaults.txt"
    probe.parent.mkdir()
    with deck.open(probe, "w") as fh:
        fh.write("Müller —\n")
    assert probe.read_bytes() == b"M\xfcller \x97\r\n", (
        "the Windows model no longer reaches deck.open"
    )
    assert "Müller" in EXPECTED_CSV and "Müller" in EXPECTED_JSON

    got = deck._write_manifest(str(tmp_path / "talk.pptx"), _rows())

    assert got == {"csv": str(tmp_path / "talk.csv"), "json": str(tmp_path / "talk.json")}
    # The CSV's bytes are the ones Linux writes: the csv module's own '\r\n'
    # row ends, untranslated, in UTF-8.
    assert (tmp_path / "talk.csv").read_bytes() == EXPECTED_CSV.encode("utf-8")
    # The JSON is opened in ordinary text mode, so on Windows its lines end
    # '\r\n'. That is whitespace to JSON; the encoding is still UTF-8.
    assert (tmp_path / "talk.json").read_bytes() == EXPECTED_JSON.replace("\n", "\r\n").encode(
        "utf-8"
    )
    assert cli._records_for_bib(got["json"]) == [REC]


def _image(path, seed):
    rng = random.Random(seed)
    im = Image.new("RGB", (400, 300), (250, 250, 248))
    d = ImageDraw.Draw(im)
    for _ in range(24):
        x0, y0 = rng.randrange(340), rng.randrange(240)
        w, h = rng.randrange(20, 80), rng.randrange(15, 60)
        col = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        (d.rectangle if rng.random() < 0.5 else d.ellipse)([x0, y0, x0 + w, y0 + h], fill=col)
    im.save(path)
    return path


def test_the_rows_here_are_the_rows_apply_builds(tmp_path):
    """The rows above are built by hand, so they are checked against a real
    `apply`, on a deck with one picture that carries an embedded record and
    one that carries nothing.

    `record` is the last key of every row `apply` builds, which is why the
    record filter's `"record"` misspelled (mutants 243, 244) once passed as
    equivalent: the Record got through and was overwritten in place, still
    last. The test below builds a row in another order and kills both.
    """
    keys = ["slide", "shape", "matched_by", "n", "record"]
    tagged = tmp_path / "tagged.png"
    embed(
        _image(tmp_path / "raw.png", 7),
        tagged,
        Record(doi="10.1234/figcite.42", citation="Müller 2021", confirmed=True),
    )
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    for top, img in ((0.5, tagged), (3.0, _image(tmp_path / "plain.png", 8))):
        slide.shapes.add_picture(str(img), Inches(0.5), Inches(top), width=Inches(3))
    src = tmp_path / "talk.pptx"
    prs.save(str(src))

    rep = deck.apply(str(src), str(tmp_path / "out.pptx"), manifest_path=str(tmp_path / "out"))

    assert [list(r) for r in rep["rows"]] == [keys, keys]
    assert [(r["slide"], r["matched_by"], r["n"], r["record"] is None) for r in rep["rows"]] == [
        (1, "embedded-metadata", 1, False),
        (1, "no match", None, True),
    ]
    written = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert [list(r) for r in written] == [keys, keys]


def test_the_record_follows_the_row_fields_whatever_order_the_row_was_built_in(tmp_path):
    """The record is filtered out of the row and appended, so it is last in
    every JSON object, whatever order the row's keys came in. A filter that
    let it through (mutants 243, 244: `"record"` misspelled) leaves it where
    the row had it, here first, and the JSON says so. The CSV's columns are
    fixed by the header, so the order does not reach it."""
    row = {"record": None, "matched_by": "no match", "n": None, "shape": "Picture 9", "slide": 5}

    written = deck._write_manifest(tmp_path / "order", [row])

    assert written == {"csv": str(tmp_path / "order.csv"), "json": str(tmp_path / "order.json")}
    assert (tmp_path / "order.json").read_bytes().decode("utf-8") == (
        "[\n"
        "  {\n"
        '    "matched_by": "no match",\n'
        '    "n": null,\n'
        '    "shape": "Picture 9",\n'
        '    "slide": 5,\n'
        '    "record": null\n'
        "  }\n"
        "]"
    ).replace("\n", os.linesep)
    assert (tmp_path / "order.csv").read_bytes().decode("utf-8") == (
        EXPECTED_CSV.split("\r\n")[0] + "\r\n" + ",5,Picture 9,no match,,,,,,,,,,,\r\n"
    )
