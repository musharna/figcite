"""One picture whose record holds text UTF-8 cannot encode does not fail `apply`.

`read_embedded` parses the figcite chunk of ANY PNG in a deck, and JSON can
spell a lone surrogate (`"\\udcff"`) that Python decodes to a `str` holding
one -- which is also what `os.fsdecode` makes of a file name that is not
UTF-8. The deck itself survives it (`_xml_text` reads the character as a
space), but `_write_manifest` opened both files as strict UTF-8, so the
first such character raised UnicodeEncodeError: `apply` failed after the
cited deck was saved, leaving the JSON manifest cut off mid-record.

The manifest now writes such a character as a backslash escape. In the JSON
that escape IS the JSON spelling of the character, so the record reads back
exactly; in the CSV it is visible text. Valid text is written as before.
"""

from __future__ import annotations

import csv
import json

from PIL import Image, PngImagePlugin
from pptx import Presentation
from pptx.util import Inches

from figcite import deck
from figcite.provenance import TEXT_KEY


def _deck_with_chunk(tmp_path, record: dict, color, name):
    meta = PngImagePlugin.PngInfo()
    meta.add_text(TEXT_KEY, json.dumps(record))  # ASCII: the surrogate is an escape
    img = tmp_path / f"{name}.png"
    Image.new("RGB", (300, 200), color).save(img, pnginfo=meta)
    return img


def _apply(tmp_path, images):
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    for i, img in enumerate(images):
        slide.shapes.add_picture(str(img), Inches(0.5), Inches(0.3 + 2.4 * i), width=Inches(3))
    src = tmp_path / "talk.pptx"
    prs.save(str(src))
    out = tmp_path / "talk.cited.pptx"
    return deck.apply(src, out, manifest_path=out)


def test_a_record_with_a_lone_surrogate_is_written_and_reads_back(tmp_path):
    bad = _deck_with_chunk(
        tmp_path,
        {
            "doi": "10.1/x",
            "citation": "Cite \udcff X",
            "confirmed": True,
            "source_detail": {"pdf": "\udcff.pdf"},
        },
        (9, 9, 9),
        "bad",
    )
    good = _deck_with_chunk(
        tmp_path,
        {"doi": "10.1/m", "citation": "Müller (2021) — ok", "confirmed": True},
        (200, 9, 9),
        "good",
    )

    report = _apply(tmp_path, [bad, good])

    assert report["manifest"] == {
        "csv": str(tmp_path / "talk.cited.csv"),
        "json": str(tmp_path / "talk.cited.json"),
    }
    rows = json.loads((tmp_path / "talk.cited.json").read_text("utf-8"))
    assert [(r["n"], r["record"]["citation"], r["record"]["source_detail"]) for r in rows] == [
        (1, "Cite \udcff X", {"pdf": "\udcff.pdf"}),
        (2, "Müller (2021) — ok", {}),
    ]
    with open(tmp_path / "talk.cited.csv", encoding="utf-8", newline="") as fh:
        cites = [r["citation"] for r in csv.DictReader(fh)]
    assert cites == ["Cite \\udcff X", "Müller (2021) — ok"]


def test_valid_non_ascii_text_is_written_as_itself(tmp_path):
    """Positive control: the escape is reached only by text UTF-8 cannot hold."""
    good = _deck_with_chunk(
        tmp_path,
        {"doi": "10.1/m", "citation": "Ødegaard “quoted” 😀", "confirmed": True},
        (200, 9, 9),
        "good",
    )

    _apply(tmp_path, [good])

    raw = (tmp_path / "talk.cited.json").read_bytes()
    assert "Ødegaard “quoted” 😀".encode("utf-8") in raw
    assert b"\\u" not in raw
    assert "Ødegaard “quoted” 😀" in (tmp_path / "talk.cited.csv").read_text("utf-8")
