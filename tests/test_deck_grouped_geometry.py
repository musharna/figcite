"""A picture inside a group is placed by the GROUP's transform, not its own numbers.

A shape in a `p:grpSp` keeps its `a:off`/`a:ext` in the group's CHILD
coordinate space. The group's own `a:xfrm` maps that space onto the slide:

    slide_x = off.x + (child_x - chOff.x) * ext.cx / chExt.cx

and the same for y. Moving a group in PowerPoint rewrites only the group's
`a:off`; resizing it rewrites only `a:ext`. The children keep their numbers.

`deck.apply` read `pic.left`/`pic.top`/`pic.width`/`pic.height` -- the child
numbers -- as slide positions. So a figure in a group that had been moved got
its caption where the figure USED to be, under some other shape or in empty
space, and `audit`'s size and the "decorative" exemption read the picture's
unscaled size, not the size it is shown at.

Each case builds a real group with python-pptx (whose `add_picture` on a
group sets `chOff`/`chExt` to match), moves or scales it the way PowerPoint
does, and reads the caption back from the saved file.
"""

from __future__ import annotations

import random

import pytest
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Emu, Inches

from figcite import deck, store
from figcite.provenance import Record, embed

GAP = 36576  # 0.04 in, deck._add_caption's gap below a picture


@pytest.fixture(autouse=True)
def _own_manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "MANIFEST", tmp_path / "manifest.jsonl")
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)


def _tagged(tmp_path, seed=1):
    raw = tmp_path / f"raw-{seed}.png"
    rng = random.Random(seed)
    im = Image.new("RGB", (420, 300), (250, 250, 248))
    d = ImageDraw.Draw(im)
    for _ in range(30):
        x, y = rng.randrange(360), rng.randrange(240)
        d.rectangle([x, y, x + 40, y + 40], fill=(rng.randrange(256), 40, 90))
    im.save(raw)
    rec = embed(
        raw,
        tmp_path / f"fig-{seed}.png",
        Record(doi="10.1/g", citation="Cite G", short_cite="G 2020", confirmed=True),
    )
    store.put(rec)
    return tmp_path / f"fig-{seed}.png"


def _xfrm(group):
    return group._element.grpSpPr.xfrm


def _grouped(tmp_path, *, move=(0, 0), scale=1.0):
    """A 3in x 2in picture at (0.5in, 0.5in) in a group, then moved/scaled."""
    img = _tagged(tmp_path)
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    group = slide.shapes.add_group_shape()
    group.shapes.add_picture(str(img), Inches(0.5), Inches(0.5), width=Inches(3), height=Inches(2))
    x = _xfrm(group)
    # As python-pptx builds it, the group's space IS the slide's space.
    assert (x.off.x, x.off.y, x.ext.cx, x.ext.cy) == (x.chOff.x, x.chOff.y, x.chExt.cx, x.chExt.cy)
    x.off.x += int(move[0])
    x.off.y += int(move[1])
    x.ext.cx = int(x.ext.cx * scale)
    x.ext.cy = int(x.ext.cy * scale)
    src = tmp_path / "grouped.pptx"
    prs.save(str(src))
    return src


def _caption_box(path):
    (cap,) = [
        sh
        for sh in Presentation(str(path)).slides[0].shapes
        if sh.name.startswith("figcite-caption")
    ]
    return cap.left, cap.top, cap.width


def test_a_group_that_was_never_moved_captions_as_before(tmp_path):
    """Positive control: an identity group transform changes nothing."""
    src = _grouped(tmp_path)
    out = tmp_path / "out.pptx"

    deck.apply(src, out, credits=False)

    assert _caption_box(out) == (Inches(0.5), Inches(2.5) + GAP, Inches(3))


def test_a_moved_group_s_caption_follows_the_picture(tmp_path):
    src = _grouped(tmp_path, move=(Inches(5), Inches(1)))
    out = tmp_path / "out.pptx"

    deck.apply(src, out, credits=False)

    # The picture is shown at (5.5in, 1.5in) to (8.5in, 3.5in).
    assert _caption_box(out) == (Inches(5.5), Inches(3.5) + GAP, Inches(3))


def test_a_scaled_group_s_caption_takes_the_size_the_picture_is_shown_at(tmp_path):
    src = _grouped(tmp_path, scale=0.5)
    out = tmp_path / "out.pptx"

    deck.apply(src, out, credits=False)

    # Scaled about the group's own top-left (0.5in, 0.5in): shown 1.5in x 1in.
    assert _caption_box(out) == (Inches(0.5), Inches(1.5) + GAP, Inches(1.5))


def test_nested_groups_compose(tmp_path):
    """An inner group scaled by half, inside an outer group moved by (2in, 1in)."""
    img = _tagged(tmp_path)
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    outer = slide.shapes.add_group_shape()
    inner = outer.shapes.add_group_shape()
    inner.shapes.add_picture(str(img), Inches(1), Inches(1), width=Inches(4), height=Inches(2))
    ix = _xfrm(inner)
    ix.ext.cx, ix.ext.cy = ix.ext.cx // 2, ix.ext.cy // 2
    ox = _xfrm(outer)
    # python-pptx sized the outer group around the inner one before it was scaled.
    ox.off.x += int(Inches(2))
    ox.off.y += int(Inches(1))
    src = tmp_path / "nested.pptx"
    prs.save(str(src))
    out = tmp_path / "out.pptx"

    deck.apply(src, out, credits=False)

    # inner: (1,1)-(5,3) scaled 0.5 about (1,1) -> (1,1)-(3,2); outer moves it by (2,1).
    assert _caption_box(out) == (Inches(3), Inches(3) + GAP, Inches(2))


def test_audit_reports_the_size_a_scaled_group_shows_its_picture_at(tmp_path):
    """A 3in figure in a group shrunk to a quarter is a 0.75in x 0.5in icon."""
    shrunk = _grouped(tmp_path, scale=0.25)
    rows = deck.audit(shrunk)["rows"]
    assert [(r["size_in"], r["decorative"]) for r in rows] == [([0.75, 0.5], True)]

    # Positive control: the same picture in an unscaled group is full size.
    full = _grouped(tmp_path, scale=1.0)
    rows = deck.audit(full)["rows"]
    assert [(r["size_in"], r["decorative"]) for r in rows] == [([3.0, 2.0], False)]


def test_a_group_with_a_zero_child_extent_reads_as_unscaled(tmp_path):
    """`chExt` of 0 would divide by zero; the spec gives no scale, so none is applied."""
    src = _grouped(tmp_path, move=(Inches(1), 0))
    prs = Presentation(str(src))
    (group,) = prs.slides[0].shapes
    x = _xfrm(group)
    x.chExt.cx = x.chExt.cy = 0
    prs.save(str(src))
    out = tmp_path / "out.pptx"

    deck.apply(src, out, credits=False)

    assert _caption_box(out) == (Inches(1.5), Inches(2.5) + GAP, Inches(3))


def test_a_group_with_no_transform_reads_as_the_identity(tmp_path):
    """A `grpSpPr` with no `a:xfrm` is valid XML; the children are then slide positions."""
    src = _grouped(tmp_path)
    prs = Presentation(str(src))
    (group,) = prs.slides[0].shapes
    group._element.grpSpPr.remove(_xfrm(group))
    prs.save(str(src))
    out = tmp_path / "out.pptx"

    deck.apply(src, out, credits=False)

    assert _caption_box(out) == (Inches(0.5), Inches(2.5) + GAP, Emu(Inches(3)))
