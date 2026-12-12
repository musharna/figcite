"""`figcite audit`, asserted whole: every line it prints for a deck and a PDF.

Issue #19 (the nightly mutation run) counted 33 of `cmd_audit`'s mutants
alive, and mutmut 3.8.1 run on `figcite.cli`, before this file, left the same
33 of its 103. Its tests stood in for `deck.audit` and `pdfdeck.audit` with
lambdas that ignored the path and threshold they were handed, and looked for
a word in the output ("NO SOURCE", a citation, "decorative"). So:

- the file audited and `--min-inches` could be dropped on either route;
- the PDF route's summary line could print `None`;
- the `ok ` / `UNC` mark could be constant, or say anything else;
- the PDF route's label falls back from short cite to DOI to the capture's
  context (cut at 60) to "(context only)", and no record in the suite was
  missing a short cite, so none of that was read;
- a picture's shape name is cut at 28 characters and padded to 28, and no
  name in the suite was long enough to reach the cut;
- the blank tag of a substantive picture and both exit codes went unread.

So the first tests here hand `cmd_audit` reports with every one of those
shapes through stand-ins bound to the real auditors' signatures, record what
each is asked, and compare stdout, stderr and the exit code whole. The last
two replace nothing: a real deck and a real PDF, with records in this test's
own store, through the real auditors and matchers.
"""

from __future__ import annotations

import dataclasses
import inspect
import random

import pymupdf
import pytest
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Emu, Inches

from figcite import cli, deck, pdfdeck, store
from figcite.provenance import Record, embed, sha256_bytes

CONFIRMED = Record(
    doi="10.5555/figcite.audit.confirmed",
    citation="Moreau, L. & Tanaka, H. (2022). Stomatal density. New Phytol. 235: 44-59.",
    short_cite="Moreau & Tanaka 2022",
    source_kind="pdf-crop",
    confirmed=True,
)
# Unconfirmed, with a DOI but no short cite: the label is the DOI.
DOI_ONLY = Record(doi="10.5555/figcite.audit.doi-only", source_kind="clipboard", confirmed=False)
# No short cite and no DOI, but a capture context longer than the 60 the PDF
# label shows of it.
CONTEXT = {"clipboard_capture": {"process": "firefox", "title": "Figure 2 | Plant Physiology"}}
CONTEXT_ONLY = Record(
    source_kind="clipboard",
    source_detail=CONTEXT,
    captured_local="2026-12-09T10:04:05-05:00",
    confirmed=False,
)
CONTEXT_LINE = 'captured from firefox — window: "Figure 2 | Plant Physiology" — 2026-12-09 10:04:05'
assert CONTEXT_ONLY.context_line() == CONTEXT_LINE and len(CONTEXT_LINE) > 61
# Nothing to show at all.
BLANK = Record(source_kind="generated", confirmed=True)
assert BLANK.context_line() == ""

LONG_SHAPE = "Picture 7 -- the stomata panel, cropped"
assert len(LONG_SHAPE) > 29


@pytest.fixture
def auditors(monkeypatch):
    """Stand in for both auditors, keeping their signatures, and record each
    call bound to them, defaults applied."""
    asked: list = []

    def install(module, report):
        real = inspect.signature(module.audit)

        def audit(*args, **kwargs):
            bound = real.bind(*args, **kwargs)
            bound.apply_defaults()
            asked.append((module.__name__, dict(bound.arguments)))
            return report

        audit.__signature__ = real  # type: ignore[attr-defined]
        monkeypatch.setattr(module, "audit", audit)

    install.asked = asked  # type: ignore[attr-defined]
    return install


def _run(capsys, *argv):
    rc = cli.main(["audit", *argv])
    got = capsys.readouterr()
    return rc, got.out, got.err


def test_a_pdf_report_line_by_line(auditors, capsys):
    auditors(
        pdfdeck,
        {
            "file": "talk/export.pdf",
            "pictures": 6,
            "tagged": 4,
            "unconfirmed": 2,
            "untagged_substantive": 1,
            "rows": [
                {"page": 3, "matched_by": "no match", "record": None},
                {"page": 12, "matched_by": "manifest-sha256", "record": CONFIRMED},
                {"page": 104, "matched_by": "embedded-metadata", "record": DOI_ONLY},
                {"page": 5, "matched_by": "manifest-dhash(d=2)", "record": CONTEXT_ONLY},
                {"page": 6, "matched_by": "manifest-sha256", "record": BLANK},
            ],
        },
    )

    rc, out, err = _run(capsys, "talk/export.pdf", "--min-inches", "0.75")

    assert auditors.asked == [
        ("figcite.pdfdeck", {"pdf_path": "talk/export.pdf", "min_inches": 0.75})
    ]
    assert out == (
        "talk/export.pdf: 6 image(s), 4 with provenance, 2 unconfirmed, "
        "1 substantive but unsourced\n"
        "  page   3  NO SOURCE   [no match]\n"
        "  page  12  ok  Moreau & Tanaka 2022  [manifest-sha256]\n"
        "  page 104  UNC 10.5555/figcite.audit.doi-only  [embedded-metadata]\n"
        f"  page   5  UNC {CONTEXT_LINE[:60]}  [manifest-dhash(d=2)]\n"
        "  page   6  ok  (context only)  [manifest-sha256]\n"
    ), out
    assert (rc, err) == (0, "")


def test_a_deck_report_line_by_line(auditors, capsys):
    auditors(
        deck,
        {
            "pptx": "talk/deck.pptx",
            "pictures": 5,
            "tagged": 2,
            "unconfirmed": 1,
            "untagged_substantive": 1,
            "rows": [
                {
                    "slide": 1,
                    "shape": "Icon",
                    "decorative": True,
                    "matched_by": "no match",
                    "record": None,
                },
                {
                    "slide": 2,
                    "shape": LONG_SHAPE,
                    "decorative": False,
                    "matched_by": "no match",
                    "record": None,
                },
                {
                    "slide": 10,
                    "shape": LONG_SHAPE,
                    "decorative": False,
                    "matched_by": "manifest-sha256",
                    "record": CONFIRMED,
                },
                {
                    "slide": 110,
                    "shape": "Graph",
                    "decorative": False,
                    "matched_by": "embedded-metadata",
                    "record": DOI_ONLY,
                },
            ],
        },
    )

    rc, out, err = _run(capsys, "talk/deck.pptx", "--min-inches", "0.75")

    assert auditors.asked == [("figcite.deck", {"pptx_path": "talk/deck.pptx", "min_inches": 0.75})]
    cut = LONG_SHAPE[:28]
    assert out == (
        "talk/deck.pptx: 5 picture(s), 2 with provenance, 1 unconfirmed, "
        "1 substantive but unsourced\n"
        "  slide   1  Icon                         NO SOURCE   decorative [no match]\n"
        f"  slide   2  {cut} NO SOURCE    [no match]\n"
        f"  slide  10  {cut} ok  Moreau & Tanaka 2022 [manifest-sha256]\n"
        "  slide 110  Graph                        UNC 10.5555/figcite.audit.doi-only "
        "[embedded-metadata]\n"
    ), out
    assert (rc, err) == (0, "")


def test_the_threshold_defaults_to_one_inch_on_both_routes(auditors, capsys):
    empty = {"pictures": 0, "tagged": 0, "unconfirmed": 0, "untagged_substantive": 0, "rows": []}
    auditors(pdfdeck, {**empty, "file": "a.PDF"})
    auditors(deck, {**empty, "pptx": "a.pptx"})

    assert _run(capsys, "a.PDF") == (
        0,
        "a.PDF: 0 image(s), 0 with provenance, 0 unconfirmed, 0 substantive but unsourced\n",
        "",
    )
    assert _run(capsys, "a.pptx") == (
        0,
        "a.pptx: 0 picture(s), 0 with provenance, 0 unconfirmed, 0 substantive but unsourced\n",
        "",
    )
    assert auditors.asked == [
        ("figcite.pdfdeck", {"pdf_path": "a.PDF", "min_inches": 1.0}),
        ("figcite.deck", {"pptx_path": "a.pptx", "min_inches": 1.0}),
    ]


# ----------------------------------------------------------- real auditors

INCH = 914400


def _figure(path, seed, size=(240, 180)):
    """Structured, not noise or a flat fill, so the dhash is not degenerate."""
    rng = random.Random(seed)
    im = Image.new("RGB", size, (250, 250, 248))
    d = ImageDraw.Draw(im)
    for _ in range(20):
        x0, y0 = rng.randrange(size[0] - 40), rng.randrange(size[1] - 40)
        w, h = rng.randrange(10, 60), rng.randrange(10, 50)
        col = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        d.rectangle([x0, y0, x0 + w, y0 + h], fill=col)
    im.save(path)
    return path


def _filed(tmp_path, name, seed, rec):
    path = _figure(tmp_path / name, seed)
    store.put(dataclasses.replace(rec, sha256=sha256_bytes(path.read_bytes())))
    return path


def test_a_real_deck_through_the_real_auditor(tmp_path, capsys):
    filed = _filed(tmp_path, "filed.png", 1, CONFIRMED)
    guessed = _filed(tmp_path, "guessed.png", 2, DOI_ONLY)
    bare = _figure(tmp_path / "bare.png", 3)
    icon = _figure(tmp_path / "icon.png", 4)
    prs = Presentation()
    for pics in (
        [("Filed figure", filed, 3 * INCH, 2 * INCH), (LONG_SHAPE, bare, 2 * INCH, INCH)],
        [("Guessed", guessed, 2 * INCH, 2 * INCH), ("Icon", icon, INCH // 2, INCH // 2)],
    ):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        for i, (name, img, w, h) in enumerate(pics):
            slide.shapes.add_picture(str(img), Inches(0.2 + 3 * i), Inches(0.2), Emu(w), Emu(h))
            slide.shapes[-1].name = name
    path = tmp_path / "talk.pptx"
    prs.save(str(path))

    rc, out, err = _run(capsys, str(path))

    assert out == (
        f"{path}: 4 picture(s), 2 with provenance, 1 unconfirmed, 1 substantive but unsourced\n"
        "  slide   1  Filed figure                 ok  Moreau & Tanaka 2022 [manifest-sha256]\n"
        f"  slide   1  {LONG_SHAPE[:28]} NO SOURCE    [no match]\n"
        "  slide   2  Guessed                      UNC 10.5555/figcite.audit.doi-only "
        "[manifest-sha256]\n"
        "  slide   2  Icon                         NO SOURCE   decorative [no match]\n"
    ), out
    assert (rc, err) == (0, "")


def test_a_real_pdf_through_the_real_auditor(tmp_path, capsys):
    tagged = tmp_path / "tagged.png"
    store.put(embed(_figure(tmp_path / "raw.png", 5), tagged, CONFIRMED))
    unconfirmed = tmp_path / "unconfirmed.png"
    store.put(embed(_figure(tmp_path / "raw2.png", 6), unconfirmed, CONTEXT_ONLY))
    bare = _figure(tmp_path / "bare.png", 7)

    doc = pymupdf.open()
    for img, inches in ((tagged, 3.0), (bare, 2.0), (unconfirmed, 0.5)):
        page = doc.new_page(width=612, height=792)
        page.insert_image(
            pymupdf.Rect(40, 40, 40 + inches * 72, 40 + inches * 54), filename=str(img)
        )
    path = tmp_path / "talk.pdf"
    doc.save(str(path))
    doc.close()

    rc, out, err = _run(capsys, str(path))

    assert out == (
        f"{path}: 3 image(s), 2 with provenance, 1 unconfirmed, 1 substantive but unsourced\n"
        # A PDF re-encodes what it embeds, so neither the bytes' hash nor the
        # embedded record survives: both are found by their pixels.
        "  page   1  ok  Moreau & Tanaka 2022  [manifest-dhash(d=0)]\n"
        "  page   2  NO SOURCE   [no match]\n"
        f"  page   3  UNC {CONTEXT_LINE[:60]}  [manifest-dhash(d=0)]\n"
    ), out
    assert (rc, err) == (0, "")
