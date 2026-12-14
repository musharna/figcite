"""`figcite.deck`'s shape helpers, each result compared whole.

The whole-module mutation sweep for issue #19 left survivors in four of deck's
small functions after the earlier contract files: `_tag` read with `[+1]`,
`iter_pictures` yielding None for the container, `get_alt_text` and
`set_alt_text` with nothing to read or write, and `set_alt_text`'s default
title and return value. The tests before these took `_tag` and the alt text of
real pictures that always had a namespace and a `cNvPr`, threw the container
away (`for pic, _ in ...`) and never read what `set_alt_text` returned.

Each test compares the whole result: the tag string, the list of (picture,
container) pairs, the attributes written on the element, and the returned
value. python-pptx reads and writes the decks, in memory and through a saved
file; a stand-in shape is used only for an element python-pptx never makes (an
un-namespaced tag, a shape with no `cNvPr`). Nothing touches the network.
"""

from __future__ import annotations

from types import SimpleNamespace

from lxml import etree
from pptx import Presentation

from figcite import deck

P = "http://schemas.openxmlformats.org/presentationml/2006/main"


# ---------------------------------------------------------------------- _tag


def test_tag_is_the_element_s_local_name_with_or_without_a_namespace():
    """`rsplit("}", 1)[-1]` survived `[+1]` (mutant 8): every element under
    test carried a namespace, so the split always had two parts and the
    second was also the last. An element with no namespace splits into one
    part, its whole tag, which is its local name; `[+1]` raises IndexError.

    Mutants 4, 5 and 7 (no maxsplit, `split`, maxsplit 2) are equivalent: a
    Clark-notation tag holds at most one "}" (lxml refuses "}" in a local
    name), so every split ends in the same last part.
    """

    def shape(tag):
        return SimpleNamespace(_element=etree.Element(tag))

    assert deck._tag(shape(f"{{{P}}}pic")) == "pic"
    assert deck._tag(shape(f"{{{P}}}grpSp")) == "grpSp"
    assert deck._tag(shape("pic")) == "pic"

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_textbox(0, 0, 100, 100)
    slide.shapes.add_group_shape()
    assert [deck._tag(sh) for sh in slide.shapes] == ["sp", "grpSp"]


# --------------------------------------------------------------- iter_pictures


def _png(path, rgb):
    from PIL import Image

    Image.new("RGB", (40, 30), rgb).save(path)
    return str(path)


def test_each_picture_is_yielded_with_the_shape_that_holds_it(tmp_path):
    """`walk(sh.shapes, sh)` and `walk(slide.shapes, slide)` survived having
    the container replaced by None (mutants 8, 15): `audit` and `apply` both
    discard it, and no test read it. The docstring promises it, and a caller
    placing anything next to a picture needs to know which coordinate space
    the picture sits in.

    A slide holds a picture, a text box, a group with a picture, and inside
    that group another group with a picture. Each picture comes with the
    slide or the innermost group around it, in document order, and the text
    box and the groups themselves are not pictures. The deck is saved and
    read back, so the walk runs over what python-pptx loads from a file.
    """
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    top = slide.shapes.add_picture(_png(tmp_path / "a.png", (200, 0, 0)), 0, 0)
    top.name = "top"
    slide.shapes.add_textbox(0, 0, 100, 100).name = "label"
    outer = slide.shapes.add_group_shape()
    outer.name = "outer"
    outer.shapes.add_picture(_png(tmp_path / "b.png", (0, 200, 0)), 0, 0).name = "in-outer"
    inner = outer.shapes.add_group_shape()
    inner.name = "inner"
    inner.shapes.add_picture(_png(tmp_path / "c.png", (0, 0, 200)), 0, 0).name = "in-inner"
    prs.save(str(tmp_path / "groups.pptx"))

    loaded = Presentation(str(tmp_path / "groups.pptx")).slides[0]

    def holding(holder):
        if holder is None or holder is loaded:
            return holder and "slide"
        return deck._tag(holder), holder.name

    got = [(pic.name, holding(holder)) for pic, holder in deck.iter_pictures(loaded)]

    assert got == [
        ("top", "slide"),
        ("in-outer", ("grpSp", "outer")),
        ("in-inner", ("grpSp", "inner")),
    ]


# ---------------------------------------------------------------- get_alt_text


def _picture(tmp_path):
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    return slide.shapes.add_picture(_png(tmp_path / "fig.png", (90, 120, 30)), 0, 0)


# python-pptx makes every shape element with a cNvPr; this one has none, like
# an element outside python-pptx's shape classes.
NO_CNVPR = SimpleNamespace(_element=etree.Element(f"{{{P}}}contentPart"))


def test_alt_text_is_empty_when_there_is_none_to_read(tmp_path):
    """`(c.get("descr") or "") if c is not None else ""` survived `or "XXXX"`,
    `else "XXXX"` and `or True` (mutants 9, 11, 4): the pictures under test
    always had alt text by the time it was read, and always had a `cNvPr`.

    python-pptx fills `descr` with the image's file name, but a picture from
    a deck another program wrote often has no `descr` at all (removed here to
    stand for one), and a shape with no `cNvPr` has nowhere to keep one: both
    read as "", which `audit` reports as no alt text. Positive controls: the
    file name python-pptx wrote reads back, and so does alt text written over
    it.
    """
    pic = _picture(tmp_path)
    assert deck.get_alt_text(pic) == "fig.png"
    del pic._element.nvPicPr.cNvPr.attrib["descr"]

    assert deck.get_alt_text(pic) == ""
    assert deck.get_alt_text(NO_CNVPR) == ""

    pic._element.nvPicPr.cNvPr.set("descr", "Stomata at dawn — Müller 2020")
    assert deck.get_alt_text(pic) == "Stomata at dawn — Müller 2020"


# ---------------------------------------------------------------- set_alt_text


def test_set_alt_text_writes_what_it_is_given_and_says_whether_it_could(tmp_path):
    """`title: str = ""` survived `"XXXX"`, and both returns survived being
    flipped (mutants 1, 18, 5): `apply` always passes a title and ignores the
    return value, and no test called it on a shape with no `cNvPr`.

    With no title, only the description is written: no title attribute
    appears. With one, both are. Either way it returns True, and the saved
    deck reads back the same attributes. On a shape with nowhere to write, it
    returns False and writes nothing.
    """
    pic = _picture(tmp_path)
    cnvpr = pic._element.nvPicPr.cNvPr
    ident = {"id": cnvpr.get("id"), "name": cnvpr.get("name")}

    assert deck.set_alt_text(pic, "Leaf hairs — Ødegaard 2021") is True
    assert dict(cnvpr.attrib) == {**ident, "descr": "Leaf hairs — Ødegaard 2021"}

    assert deck.set_alt_text(pic, "Leaf hairs, Fig. 2", "figcite [3]") is True
    assert dict(cnvpr.attrib) == {**ident, "descr": "Leaf hairs, Fig. 2", "title": "figcite [3]"}

    pic.part.package.presentation_part.presentation.save(str(tmp_path / "alt.pptx"))
    (saved,) = Presentation(str(tmp_path / "alt.pptx")).slides[0].shapes
    assert dict(saved._element.nvPicPr.cNvPr.attrib) == dict(cnvpr.attrib)

    before = etree.tostring(NO_CNVPR._element)
    assert deck.set_alt_text(NO_CNVPR, "nowhere to put this", "figcite [4]") is False
    assert etree.tostring(NO_CNVPR._element) == before
