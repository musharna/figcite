"""`pdfdeck._write_manifest`, asserted whole: both files, byte for byte, and what it returns.

Issue #19 (the nightly mutation run) left 72 of `_write_manifest`'s 219
mutants alive. The manifest is the PDF route's record of which credit belongs
to which image on which page, and the suite checked it with `DOI in csv_text`,
`rows[0]["record"]["doi"] == DOI` and `"page" in rows[0]`. So any column but
the DOI could empty out, an image with no source could read "XXXX", the JSON
could lose its indentation or escape every accent, and the path returned for
the JSON could name a file that does not exist, and no test could tell.
Two gaps needed more than a whole value: `newline=""` and `encoding="utf-8"`
change the bytes only on Windows, where no test runs, and `apply` builds each
row with its record last, so a record kept in place looked the same as one
moved to the end.

Every assertion here on the function's output is on the whole value: the
dict it returns, the directory it writes into, the CSV's bytes and the JSON's
text. The rows are what `pdfdeck.apply` builds (`page`, `matched_by`, `n`,
`record`): a confirmed record with every column filled and a value no other
column holds, an unconfirmed one whose DOI and licence are None and whose
citation and short cite are empty, and an image with no source.

Each call hands `_write_manifest` a stem without a dot, as the suite's other
manifest tests do. Given one with a dot, it strips the last suffix as well:
for `-o board.cited.pdf`, `figcite apply` passes `board.cited` and the
manifest lands in `board.csv` and `board.json`, where the README's "What
`apply` writes" names `deck.cited.csv` for a deck. Whether that strip is the
contract is open (the PR for this file reports it), so it is not pinned here:
these tests hold whichever way it is settled.

Left alive, because no output can tell them apart (the PR for this file
lists them by id):

- `encoding="UTF-8"` for `"utf-8"`, twice: codec names are case-insensitive.
- `ensure_ascii=None` for `False`: json reads the flag for its truth value.
- a `getattr` default of `None` for `""`, on `confirmed` and on the seven
  columns read as `getattr(...) or ""`: the `or ""` turns the None back into
  "", and the csv module writes `confirmed`'s None as an empty field.
"""

from __future__ import annotations

import _pyio
import csv
import os

from figcite import cli, pdfdeck
from figcite.provenance import Record

CONFIRMED = Record(
    sha256="a" * 64,
    dhash="0f1e2d3c4b5a6978",
    doi="10.3390/horticulturae6040087",
    url="https://example.org/fig-2",
    citation="Müller, A. (2020). Écologie des figures. Nature 1: 2.",
    short_cite="Müller 2020",
    authors=["Müller, Anna"],
    year=2020,
    title="Écologie des figures",
    container="Nature",
    license_url="https://creativecommons.org/licenses/by/4.0/",
    reuse="reuse-ok-attribution-required",
    source_kind="pdf-crop",
    source_detail={
        "clipboard_capture": {
            "process": "firefox",
            "title": "Fig. 2 | Nature",
            "captured_local": "2026-08-13T23:59:00-04:00",
        }
    },
    captured_utc="2026-08-14T03:59:00+00:00",
    captured_local="2026-08-13T23:59:00-04:00",
    confirmed=True,
)

# A capture nobody has confirmed: no DOI and no licence (both None), no
# citation or short cite (both ""); `reuse` keeps its default, "unknown".
UNCONFIRMED = Record(
    source_kind="clipboard",
    source_detail={"app": "AcroRd32", "pdf": "C:/papers/smith.pdf"},
    captured_local="2026-08-12T10:00:00-04:00",
)


def _rows() -> list[dict]:
    """Three images as `pdfdeck.apply` reports them: matched by the embedded
    record, matched perceptually, and matched by nothing."""
    return [
        {"page": 4, "matched_by": "embedded-metadata", "n": 1, "record": CONFIRMED},
        {"page": 7, "matched_by": "manifest-dhash(d=3)", "n": 2, "record": UNCONFIRMED},
        {"page": 9, "matched_by": "no match", "n": None, "record": None},
    ]


HEADER = (
    "n,page,matched_by,confirmed,doi,short_cite,citation,license_url,reuse,"
    "source_kind,captured_local,context\r\n"
)

# The csv module ends every row with "\r\n" whatever the platform, quotes a
# field holding a comma or a quote, and doubles the quote inside it. None (the
# unmatched image's `n`) is written as an empty field.
EXPECTED_CSV = (
    HEADER
    + "1,4,embedded-metadata,True,10.3390/horticulturae6040087,Müller 2020,"
    + '"Müller, A. (2020). Écologie des figures. Nature 1: 2.",'
    + "https://creativecommons.org/licenses/by/4.0/,reuse-ok-attribution-required,"
    + "pdf-crop,2026-08-13T23:59:00-04:00,"
    + '"captured from firefox — window: ""Fig. 2 | Nature"" — '
    + 'https://example.org/fig-2 — 2026-08-13 23:59:00"\r\n'
    + "2,7,manifest-dhash(d=3),False,,,,,unknown,clipboard,2026-08-12T10:00:00-04:00,"
    + "captured from AcroRd32 — pdf: C:/papers/smith.pdf — 2026-08-12 10:00:00\r\n"
    + ",9,no match,,,,,,,,,\r\n"
)

# Indented by 2, accents written as themselves, each row's own fields first and
# its record last, and no newline after the closing bracket.
EXPECTED_JSON = """\
[
  {
    "page": 4,
    "matched_by": "embedded-metadata",
    "n": 1,
    "record": {
      "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "dhash": "0f1e2d3c4b5a6978",
      "doi": "10.3390/horticulturae6040087",
      "url": "https://example.org/fig-2",
      "citation": "Müller, A. (2020). Écologie des figures. Nature 1: 2.",
      "short_cite": "Müller 2020",
      "authors": [
        "Müller, Anna"
      ],
      "year": 2020,
      "title": "Écologie des figures",
      "container": "Nature",
      "license_url": "https://creativecommons.org/licenses/by/4.0/",
      "reuse": "reuse-ok-attribution-required",
      "retracted": false,
      "adapted_from": null,
      "source_kind": "pdf-crop",
      "source_detail": {
        "clipboard_capture": {
          "process": "firefox",
          "title": "Fig. 2 | Nature",
          "captured_local": "2026-08-13T23:59:00-04:00"
        }
      },
      "captured_utc": "2026-08-14T03:59:00+00:00",
      "captured_local": "2026-08-13T23:59:00-04:00",
      "confirmed": true,
      "dismissed": "",
      "note": ""
    }
  },
  {
    "page": 7,
    "matched_by": "manifest-dhash(d=3)",
    "n": 2,
    "record": {
      "sha256": "",
      "dhash": "",
      "doi": null,
      "url": null,
      "citation": "",
      "short_cite": "",
      "authors": [],
      "year": null,
      "title": "",
      "container": "",
      "license_url": null,
      "reuse": "unknown",
      "retracted": false,
      "adapted_from": null,
      "source_kind": "clipboard",
      "source_detail": {
        "app": "AcroRd32",
        "pdf": "C:/papers/smith.pdf"
      },
      "captured_utc": "",
      "captured_local": "2026-08-12T10:00:00-04:00",
      "confirmed": false,
      "dismissed": "",
      "note": ""
    }
  },
  {
    "page": 9,
    "matched_by": "no match",
    "n": null,
    "record": null
  }
]"""


def test_both_manifest_files_are_written_whole(tmp_path):
    """Given a stem, the two files are `<stem>.csv` and `<stem>.json`, nothing
    else is written, and the dict returned names exactly those two."""
    written = pdfdeck._write_manifest(tmp_path / "credits", _rows())

    assert written == {
        "csv": str(tmp_path / "credits.csv"),
        "json": str(tmp_path / "credits.json"),
    }
    assert sorted(p.name for p in tmp_path.iterdir()) == ["credits.csv", "credits.json"]
    assert (tmp_path / "credits.csv").read_bytes() == EXPECTED_CSV.encode("utf-8")
    assert (tmp_path / "credits.json").read_text(encoding="utf-8") == EXPECTED_JSON


def test_a_dotted_stem_is_kept_whole_and_the_decks_own_suffix_is_swapped(tmp_path):
    """`apply --manifest talk.cited` hands the stem through as given; cutting
    any suffix wrote talk.csv / talk.json, over the user's own files. The
    deck's path (apply's default) still has its `.pdf` swapped."""
    (tmp_path / "talk.csv").write_text("sample,area\nA1,4.2\n", encoding="utf-8")

    # Positive control: the default, the cited PDF's own path.
    assert pdfdeck._write_manifest(tmp_path / "paper.cited.pdf", _rows()) == {
        "csv": str(tmp_path / "paper.cited.csv"),
        "json": str(tmp_path / "paper.cited.json"),
    }

    assert pdfdeck._write_manifest(tmp_path / "talk.cited", _rows()) == {
        "csv": str(tmp_path / "talk.cited.csv"),
        "json": str(tmp_path / "talk.cited.json"),
    }
    assert (tmp_path / "talk.csv").read_text(encoding="utf-8") == "sample,area\nA1,4.2\n"
    # Either of the manifest's own two files names the pair, as the deck does.
    for given in ("handout.csv", "handout.json"):
        assert pdfdeck._write_manifest(tmp_path / given, _rows()) == {
            "csv": str(tmp_path / "handout.csv"),
            "json": str(tmp_path / "handout.json"),
        }
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "handout.csv",
        "handout.json",
        "paper.cited.csv",
        "paper.cited.json",
        "talk.cited.csv",
        "talk.cited.json",
        "talk.csv",
    ]


def test_the_record_follows_the_row_fields_whatever_order_the_row_was_built_in(tmp_path):
    """The record is filtered out of the row and appended, so it is last in
    every JSON object. `apply` happens to build its rows with the record last
    already, which is why a filter that let the record through, to be
    overwritten in place, passed every test: it keeps the record wherever the
    row had it."""
    row = {"record": None, "matched_by": "no match", "page": 6, "n": None}

    written = pdfdeck._write_manifest(tmp_path / "order", [row])

    assert written == {"csv": str(tmp_path / "order.csv"), "json": str(tmp_path / "order.json")}
    assert (tmp_path / "order.json").read_text(encoding="utf-8") == (
        "[\n"
        "  {\n"
        '    "matched_by": "no match",\n'
        '    "page": 6,\n'
        '    "n": null,\n'
        '    "record": null\n'
        "  }\n"
        "]"
    )
    assert (tmp_path / "order.csv").read_bytes() == (HEADER + ",6,no match,,,,,,,,,\r\n").encode()


def test_figcite_bib_reads_every_record_back_from_the_json(tmp_path):
    """The .json half is an input as well as a report: `figcite bib
    <manifest>.json` cites exactly the records in it. Read back through that
    command's own reader, it yields the two records written, field for field,
    and nothing for the image that had none."""
    written = pdfdeck._write_manifest(tmp_path / "credits", _rows())

    assert cli._records_for_bib(written["json"]) == [CONFIRMED, UNCONFIRMED]


def _open_as_on_windows(
    file,
    mode="r",
    buffering=-1,
    encoding=None,
    errors=None,
    newline=None,
    closefd=True,
    opener=None,
):
    """`open` as CPython 3.11-3.14 behaves on Windows, run on any platform.

    Two of Windows' defaults change a text file's bytes, and Linux has
    neither of them:

    - with no `newline=""`, every "\\n" written becomes `os.linesep`, "\\r\\n"
      there, so the "\\r\\n" the csv module ends each row with becomes
      "\\r\\r\\n": a blank line between rows when Excel opens it;
    - with no `encoding`, text is written in the ANSI code page
      (`locale.getencoding()`: cp1252 on a Western install), so "ü" is one
      byte, not UTF-8's two. PEP 686 makes the default UTF-8 from 3.15.

    `_pyio` is CPython's pure-Python io module, run against the same tests as
    the C one. It translates newlines to whatever `os.linesep` holds when the
    file is opened, which the test sets; the code page is supplied here.
    """
    if encoding is None and "b" not in mode:
        encoding = "cp1252"
    return _pyio.open(file, mode, buffering, encoding, errors, newline, closefd, opener)


def test_on_windows_the_csv_bytes_are_the_same_and_both_files_stay_utf8(tmp_path, monkeypatch):
    """`newline=""` and `encoding="utf-8"` are what make the CSV identical on
    every platform, and only Windows can tell whether they are there: on
    Linux, text mode writes "\\n" as itself, and under a UTF-8 locale the
    default encoding is UTF-8 already. So the manifest is written here
    through Windows' defaults.

    The JSON opens without `newline=""`, so on Windows its line ends become
    "\\r\\n"; that is the behaviour today and it is pinned with the rest."""
    monkeypatch.setattr(os, "linesep", "\r\n")

    # Control: the emulation is live. The same writer with neither setting
    # produces the doubled line end and the one-byte "ü" described above. If
    # this stopped being true, the assertions below would pass vacuously.
    probe = tmp_path / "control.csv"
    with _open_as_on_windows(probe, "w") as fh:
        csv.writer(fh).writerow(["Müller"])
    assert probe.read_bytes() == b"M\xfcller\r\r\n"

    monkeypatch.setattr(pdfdeck, "open", _open_as_on_windows, raising=False)
    pdfdeck._write_manifest(tmp_path / "credits", _rows())

    assert (tmp_path / "credits.csv").read_bytes() == EXPECTED_CSV.encode("utf-8")
    assert (tmp_path / "credits.json").read_bytes() == (
        EXPECTED_JSON.replace("\n", "\r\n").encode("utf-8")
    )
