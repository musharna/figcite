"""A picture LINKED to a file outside the deck is counted, not skipped or fatal.

PowerPoint's Insert > Pictures > "Link to File" writes `<a:blip r:link="rIdN">`
with an external relationship and no `r:embed`: the deck holds no bytes for
it. python-pptx refuses `shape.image` on such a picture, and `match_picture`
reports that as "unreadable image (...)" rather than letting it fail the
whole audit. Nothing drove that route through a real deck (it was the only
part of `deck.py` no test reached). This one builds the link the way
PowerPoint stores it, beside an ordinary embedded picture.
"""

from __future__ import annotations

from PIL import Image
from pptx import Presentation
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.util import Inches

from figcite import deck, store
from figcite.provenance import Record, embed


def _deck(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "MANIFEST", tmp_path / "manifest.jsonl")
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)
    raw = tmp_path / "raw.png"
    im = Image.new("RGB", (300, 200))
    for x in range(300):
        im.putpixel((x, x % 200), (x % 256, 90, 160))
    im.save(raw)
    store.put(
        embed(
            raw,
            tmp_path / "fig.png",
            Record(doi="10.1/e", citation="Cite E", short_cite="E 2020", confirmed=True),
        )
    )
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(str(tmp_path / "fig.png"), Inches(0.5), Inches(0.5), width=Inches(3))
    linked = slide.shapes.add_picture(str(raw), Inches(5), Inches(0.5), width=Inches(3))
    linked.name = "linked"
    blip = linked._element.blipFill.blip
    rid = slide.part.relate_to("file:///C:/figures/raw.png", RT.IMAGE, is_external=True)
    del blip.attrib[qn("r:embed")]
    blip.set(qn("r:link"), rid)
    src = tmp_path / "linked.pptx"
    prs.save(str(src))
    return src


def test_audit_counts_a_linked_picture_as_unsourced(tmp_path, monkeypatch):
    src = _deck(tmp_path, monkeypatch)

    report = deck.audit(src)

    rows = [(r["shape"], r["matched_by"], r["record"] is None) for r in report["rows"]]
    assert rows[0][1:] == ("embedded-metadata", False)  # positive control
    assert rows[1][0] == "linked"
    assert rows[1][1].startswith("unreadable image (") and rows[1][2]
    assert (report["pictures"], report["tagged"], report["untagged_substantive"]) == (2, 1, 1)


def test_apply_names_a_linked_picture_s_slide_as_unsourced(tmp_path, monkeypatch):
    src = _deck(tmp_path, monkeypatch)
    out = tmp_path / "out.pptx"

    report = deck.apply(src, out)

    assert (report["pictures"], report["cited"], report["unsourced"]) == (2, 1, 1)
    slides = Presentation(str(out)).slides
    linked = next(sh for sh in slides[0].shapes if sh.name == "linked")
    assert deck.get_alt_text(linked).startswith("Source not recorded")
    body = slides[1].shapes[1].text_frame.text
    assert "⚠ 1 image(s) on slide(s) 1 have no recorded source." in body
