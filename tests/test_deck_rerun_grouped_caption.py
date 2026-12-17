"""Re-running `apply` replaces a caption the user has GROUPED with its figure.

The README promises "`apply` is idempotent -- re-running replaces its own
captions and credits slide rather than stacking a second copy". The first
thing a user does with a figure and its new caption is select both and
press Ctrl+G, so they move together. `_drop_existing_figcite_shapes` looked
for old captions only among the slide's top-level shapes, so a grouped one
survived the re-run and the figure carried two captions -- the stale one
still naming whatever the record said last time.
"""

from __future__ import annotations

from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from figcite import deck, store
from figcite.provenance import Record, embed


def _captions(path) -> list[str]:
    found: list[str] = []

    def walk(shapes):
        for sh in shapes:
            if deck._tag(sh) == "grpSp":
                walk(sh.shapes)
            elif sh.name.startswith(deck.CAPTION_PREFIX):
                found.append(sh.text_frame.text)

    for slide in Presentation(str(path)).slides:
        walk(slide.shapes)
    return found


def _applied_once(tmp_path, monkeypatch):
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
            Record(doi="10.1/r", citation="Cite R", short_cite="R 2020", confirmed=True),
        )
    )
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(str(tmp_path / "fig.png"), Inches(1), Inches(1), width=Inches(3))
    src = tmp_path / "src.pptx"
    prs.save(str(src))
    first = tmp_path / "first.pptx"
    deck.apply(src, first, credits=False)
    assert _captions(first) == ["[1] R 2020 · doi:10.1/r"]
    return first


def test_a_rerun_replaces_a_top_level_caption(tmp_path, monkeypatch):
    """Positive control: the case the idempotency test already covered."""
    first = _applied_once(tmp_path, monkeypatch)
    second = tmp_path / "second.pptx"

    report = deck.apply(first, second, credits=False)

    assert report["removed_prior_figcite_shapes"] == 1
    assert _captions(second) == ["[1] R 2020 · doi:10.1/r"]


def test_a_rerun_replaces_a_caption_grouped_with_its_figure(tmp_path, monkeypatch):
    first = _applied_once(tmp_path, monkeypatch)
    prs = Presentation(str(first))
    slide = prs.slides[0]
    members = list(slide.shapes)  # the picture and its caption
    group = slide.shapes.add_group_shape()
    for sh in members:
        group._element.append(sh._element)
    grouped = tmp_path / "grouped.pptx"
    prs.save(str(grouped))
    second = tmp_path / "second.pptx"

    report = deck.apply(grouped, second, credits=False)

    assert report["removed_prior_figcite_shapes"] == 1
    assert _captions(second) == ["[1] R 2020 · doi:10.1/r"]
    # The figure itself is still in its group, and still found.
    (g,) = [sh for sh in Presentation(str(second)).slides[0].shapes if deck._tag(sh) == "grpSp"]
    assert [deck._tag(sh) for sh in g.shapes] == ["pic"]
    assert [r["n"] for r in report["rows"]] == [1]
