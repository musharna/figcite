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
