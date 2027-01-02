"""Regression tests for the fuzz findings in issue #11.

Each crash reached a figcite entry point from input figcite did not write:
a window title, a `--rect`/`--dpi` on the command line, a sidecar or PNG
chunk holding a record. Every test here pairs the refusal with the legitimate
path still working, so "refuse everything" cannot pass it.
"""

from __future__ import annotations

import io
import json
import math
import random
import re
import time

import fitz
import pytest
from PIL import Image, PngImagePlugin

from figcite import cli, pdfgrab
from figcite.bibtex import cite_key, records_to_bibtex
from figcite.clipboard import pdf_name_from_title
from figcite.pdfgrab import crop
from figcite.provenance import Record, hamming, read_embedded, read_sidecar, write_sidecar

# ------------------------------------------------------------ item 1: titles

# The shipped pattern before the fix. Kept ONLY as the oracle for the
# equivalence test, on inputs short enough that its quadratic cost is nothing.
_OLD_TITLE_RE = re.compile(r"([^\\/:*?\"<>|]+\.pdf)", re.I)


def _old_pdf_name(title):
    m = _OLD_TITLE_RE.search(title or "")
    return m.group(1).strip() if m else None


def _best_of(fn, arg, reps=5):
    best = math.inf
    for _ in range(reps):
        t0 = time.perf_counter()
        fn(arg)
        best = min(best, time.perf_counter() - t0)
    return best


def test_a_long_title_without_a_pdf_costs_one_pass_not_n_squared():
    """`watch` ran this over every foreground title; 50,000 characters took
    ~5 s per snip because the unanchored search backtracked from every
    offset.

    Not a wall-clock budget: the cost is measured against ONE linear regex pass
    over the same title on the same host, so a slow machine slows both sides.
    The old code was thousands of passes' worth at this length; linear code is
    a few. 50x sits far from both.
    """
    title = "a" * 20_000
    one_pass = _best_of(lambda t: re.findall(r"[^\\/:*?\"<>|]+", t), title)
    cost = _best_of(pdf_name_from_title, title, reps=3)
    assert pdf_name_from_title(title) is None
    assert cost < 50 * one_pass, (
        f"pdf_name_from_title took {cost:.4f}s, {cost / one_pass:.0f}x one linear pass"
    )

    # Positive control: the same function still finds the name, at that length too.
    assert pdf_name_from_title("a" * 20_000 + " paper.pdf - Viewer") == "a" * 20_000 + " paper.pdf"
    assert (
        pdf_name_from_title(r"C:\Users\me\Downloads\Smith 2020.PDF - SumatraPDF")
        == "Smith 2020.PDF"
    )


def test_the_title_parser_gives_the_old_answer_for_every_input():
    """The rewrite is for cost only. Any input where it differs from the
    shipped regex is a behaviour change, so compare on a corpus built to
    exercise the edges: case, '.pdf' at offset 0, repeats, every separator."""
    toks = [".pdf", ".PDF", ".Pdf", "pdf", ".", "a", " ", "\\", "/", ":", "|", '"']
    toks += ["*", "?", "<", ">", "é", "İ", "\t", ".pd", "f"]
    rng = random.Random(11)
    matched = 0
    for _ in range(20_000):
        t = "".join(rng.choice(toks) for _ in range(rng.randint(0, 12)))
        assert pdf_name_from_title(t) == _old_pdf_name(t), repr(t)
        matched += _old_pdf_name(t) is not None
    for t in (None, "", ".pdf", "x.pdf", "a.pdf b.pdf | c.pdf"):
        assert pdf_name_from_title(t) == _old_pdf_name(t), repr(t)
    # The corpus must hit both outcomes, or agreement proves little.
    assert 1_000 < matched < 19_000, matched


# ------------------------------------------------------------- item 2: crop


@pytest.fixture
def pdf(tmp_path):
    path = tmp_path / "paper.pdf"
    doc = fitz.open()
    page = doc.new_page(width=200, height=200)
    page.insert_text((20, 30), "A demonstration of cropping", fontsize=8)
    page.insert_text((20, 50), "https://doi.org/10.1234/demo-doi")
    page.draw_rect(fitz.Rect(20, 80, 180, 180), color=(0, 0, 1), fill=(0.2, 0.4, 0.9))
    doc.save(path)
    doc.close()
    return path


@pytest.mark.parametrize(
    ("rect", "frac", "dpi", "match"),
    [
        # The issue's own fuzz case: raw FzErrorArgument from MuPDF.
        ((-0.0, 0.0, -math.inf, -0.0), False, 0, "dpi must be positive"),
        ((0, 0, 100, 100), False, 0, "dpi must be positive"),
        # Rendered a mirrored/garbage image and reported success.
        ((0, 0, 100, 100), False, -50, "dpi must be positive"),
        ((0, 0, math.nan, 100), False, 72, "finite"),
        ((0, 0, math.inf, 100), False, 72, "finite"),
        ((0, -math.inf, 0.5, 0.5), True, 72, "finite"),
        # Empty or inverted: FzErrorArgument from native code.
        ((50, 50, 10, 10), False, 72, "x0 < x1"),
        ((0, 0, 0, 0), False, 72, "x0 < x1"),
        ((0, 50, 100, 50), False, 72, "x0 < x1"),
        # Well-formed but entirely off the page: FzErrorArgument too.
        ((300, 300, 400, 400), False, 72, "outside page"),
    ],
)
def test_crop_refuses_a_rect_or_dpi_mupdf_cannot_render(tmp_path, pdf, rect, frac, dpi, match):
    out = tmp_path / "bad.png"
    with pytest.raises(ValueError, match=match):
        crop(pdf, 1, out, rect=rect, frac=frac, dpi=dpi)
    assert not out.exists(), "a refused crop still wrote an image"

    # Positive control, same page, same call shape.
    good = tmp_path / "good.png"
    detail = crop(pdf, 1, good, rect=(10, 10, 110, 60), dpi=72)
    assert detail["pixels"] == [100, 50], detail
    assert detail["rect_points"] == [10.0, 10.0, 110.0, 60.0], detail
    # A rect that only PARTLY overlaps the page is still a crop, not an error.
    edge = crop(pdf, 1, tmp_path / "edge.png", rect=(150, 150, 400, 400), dpi=72)
    assert edge["pixels"] == [50, 50], edge


@pytest.fixture
def _no_crossref(monkeypatch):
    work = {"title": ["A demonstration of cropping"]}
    monkeypatch.setattr(pdfgrab, "fetch_work", lambda doi: work)
    monkeypatch.setattr(
        cli,
        "_record_for",
        lambda *a, **kw: Record(
            doi="10.1234/demo-doi",
            citation="Demo et al. 2024",
            confirmed=True,
            source_kind="pdf-crop",
        ),
    )


@pytest.mark.usefixtures("_no_crossref")
def test_grab_with_a_nan_rect_fails_instead_of_filing_a_garbage_crop(tmp_path, pdf, capsys):
    """Through the real CLI: `--rect` parses with float(), so "nan" was a
    number, the crop "succeeded", and grab filed it with exit 0."""
    out = tmp_path / "nan.png"
    rc = cli.main(["grab", str(pdf), "--page", "1", "--out", str(out), "--rect", "0,0,nan,100"])
    assert rc != 0, "grab filed a crop of a NaN rect"
    assert "finite" in capsys.readouterr().err
    assert not out.exists()

    rc = cli.main(["grab", str(pdf), "--page", "1", "--out", str(out), "--dpi", "0"])
    assert rc != 0, "grab ran with --dpi 0"
    assert not out.exists()

    ok = tmp_path / "ok.png"
    rc = cli.main(["grab", str(pdf), "--page", "1", "--out", str(ok), "--rect", "10,10,110,60"])
    assert rc == 0
    assert ok.exists() and ok.stat().st_size > 0


# ------------------------------------------ items 3, 4, 7, 8, 9: record types

# Each shape the fuzzer found, plus the renderer it crashed. All of them came
# in through Record.from_dict, which is what reads sidecars, manifest lines
# and PNG chunks.
_WRONG_TYPED = [
    ({"doi": [None]}, "doi"),  # item 3: records_to_bibtex -> .lower()
    ({"authors": [[]]}, "authors"),  # item 4: cite_key -> .split()
    ({"url": True}, "url"),  # item 7: display -> +=
    ({"url": [None]}, "url"),  # item 7: display returned a LIST
    ({"source_detail": 1}, "source_detail"),  # item 8: context_line -> .get
    ({"captured_local": 1}, "captured_local"),  # item 9: context_line -> [:19]
    ({"sha256": None, "captured_local": [None]}, "captured_local"),  # item 9
    ({"year": "2020"}, "year"),
    ({"year": True}, "year"),
    ({"confirmed": "yes"}, "confirmed"),
    ({"authors": "Smith, J"}, "authors"),
]


@pytest.mark.parametrize(("data", "field"), _WRONG_TYPED)
def test_a_wrong_typed_record_is_refused_where_it_is_read(data, field):
    with pytest.raises(ValueError, match=rf"Record\.{field} must be"):
        Record.from_dict(data)

    # Positive control: the same field with its real type renders everywhere
    # the wrong one crashed.
    good = {
        "doi": "10.1/x",
        "authors": ["Smith, Jane"],
        "url": "https://example.org/p",
        "source_detail": {"clipboard_capture": {"process": "firefox", "title": "T"}},
        "captured_local": "2026-01-02T03:04:05-05:00",
        "year": 2020,
        "confirmed": True,
    }
    rec = Record.from_dict(good)
    assert isinstance(rec.display(), str) and "10.1/x" in rec.display()
    assert cite_key(rec) == "smith2020"
    assert "@" in records_to_bibtex([rec])["bibtex"]


def test_the_issue_repros_raise_valueerror_not_a_renderer_crash():
    """The exact calls from the issue. Item 4 builds the Record directly, so
    the check has to live in the constructor, not only in from_dict."""
    with pytest.raises(ValueError, match="doi"):
        records_to_bibtex([Record.from_dict({"doi": [None]})], include_unconfirmed=True)
    with pytest.raises(ValueError, match="authors"):
        cite_key(Record(authors=[[]]))
    with pytest.raises(ValueError, match="url"):
        Record.from_dict({"url": True}).display()

    # Positive control: a well-typed record built the same two ways.
    assert cite_key(Record(authors=["Doe, John"], year=1999)) == "doe1999"
    assert (
        "10.1/ok"
        in records_to_bibtex([Record.from_dict({"doi": "10.1/ok"})], include_unconfirmed=True)[
            "bibtex"
        ]
    )


def test_json_null_in_a_field_without_a_none_form_reads_as_absent():
    """A manifest line with `"title": null` must load, not vanish from the
    store: null is JSON's "no value", so the field keeps its default."""
    rec = Record.from_dict({"sha256": None, "title": None, "authors": None, "doi": None})
    assert (rec.sha256, rec.title, rec.authors, rec.doi) == ("", "", [], None)
    assert isinstance(rec.display(), str)


def test_a_record_must_be_an_object():
    with pytest.raises(ValueError, match="JSON object"):
        Record.from_dict(["doi", "10.1/x"])
    assert Record.from_dict({}).display() == "(no citation)  [UNCONFIRMED]"


@pytest.mark.parametrize(
    "detail",
    [
        {"clipboard_capture": 1},
        {"clipboard_capture": {"title": 5}},
        {"clipboard_capture": {"captured_local": 7}},
        {"url": 3},
        {"app": ["x"], "pdf": 0},
    ],
)
def test_context_line_reads_free_form_source_detail_without_crashing(detail):
    """source_detail is dict[str, Any] by design, so its inner values are
    not type-checked at construction; context_line reads them as text only
    when they are text. Same crash family as item 8, one level down."""
    assert Record(source_detail=detail).context_line() == ""

    rec = Record(
        source_detail={
            "clipboard_capture": {
                "process": "firefox",
                "title": "Paper",
                "captured_local": "2026-01-02T03:04:05",
            },
            "url": "https://example.org/p",
            "pdf": "paper.pdf",
        }
    )
    assert rec.context_line() == (
        'captured from firefox — window: "Paper" — https://example.org/p'
        " — pdf: paper.pdf — 2026-01-02 03:04:05"
    )


def test_a_hand_edited_sidecar_reads_as_no_record(tmp_path):
    """The real file path the fuzzer's dicts stand for: a sidecar on disk."""
    img = tmp_path / "fig.png"
    img.write_bytes(b"not read")
    write_sidecar(img, Record(doi="10.1/x", citation="C"))
    assert read_sidecar(img).doi == "10.1/x"  # positive control

    p = tmp_path / "fig.png.figcite.json"
    assert p.exists(), "sidecar naming changed; this test no longer reaches it"
    data = json.loads(p.read_text(encoding="utf-8"))
    data["authors"] = [[]]
    p.write_text(json.dumps(data), encoding="utf-8")
    assert read_sidecar(img) is None


# -------------------------------------------------------- item 5: hamming


@pytest.mark.parametrize(("a", "b"), [("0", ":"), (":", "0"), ("0x1f", "00ff"), (" 1f", "01f")])
def test_hamming_on_a_non_hex_hash_is_incomparable_not_an_exception(a, b):
    assert hamming(a, b) == 999
    # Positive control: hex of any case still compares.
    assert hamming("00ff", "00FE") == 1
    assert hamming("abcd", "abcd") == 0


# ---------------------------------------------- item 6: corrupt PNG bytes


def _tagged_png() -> bytes:
    im = Image.new("RGB", (4, 4), color=(10, 20, 30))
    meta = PngImagePlugin.PngInfo()
    meta.add_text("figcite", Record(doi="10.1/x", citation="Someone 2020", title="T").to_json())
    buf = io.BytesIO()
    im.save(buf, "PNG", pnginfo=meta)
    return buf.getvalue()


def test_read_embedded_on_a_corrupt_or_truncated_png_finds_no_record():
    blob = _tagged_png()
    idat = blob.index(b"IDAT")
    # One byte inside the compressed pixel stream, as the fuzzer found.
    corrupt = bytearray(blob)
    corrupt[idat + 8] ^= 0xFF
    assert read_embedded(bytes(corrupt)) is None
    # Cut inside IDAT: the header and the text chunk before it still parse.
    assert read_embedded(blob[: idat + 8]) is None

    # Positive control: the intact bytes give the record back.
    rec = read_embedded(blob)
    assert rec is not None and rec.doi == "10.1/x" and rec.citation == "Someone 2020"
