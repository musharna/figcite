"""`figcite.bibtex`, compared whole.

tests/test_bibtex.py asks whether a field or a word is somewhere in the output
("RETRACTED" in the .bib, `included == 1`), so the nightly mutation run (issue
#19) left 47 of the module's 202 mutants alive: the journal and url fields'
names, the retraction note's wording, the separator between notes and between
fields, the file's header, what follows the last entry, a skip that ended the
loop instead of moving past one record, the cite key of a surname holding a
space or an apostrophe, and the arguments `run_ghostcite` hands `subprocess`.

Here each function's answer is compared with the exact value it must have.
`run_ghostcite` runs a real `ghostcite` executable on PATH through the real
`subprocess`, and the call it makes is recorded on its way through.
"""

from __future__ import annotations

from figcite import bibtex

# ------------------------------------------------------------------ escape


def test_escape_maps_every_bibtex_special_and_nothing_else():
    """All ten specials in one string, between plain and non-ASCII text that
    must come through untouched."""
    raw = "Müller \\ & % $ # _ { } ~ ^ plain"
    assert bibtex.escape(raw) == (
        "Müller \\textbackslash{} \\& \\% \\$ \\# \\_ \\{ \\} "
        "\\textasciitilde{} \\textasciicircum{} plain"
    )


def test_escape_of_nothing_is_nothing():
    """An empty or absent value escapes to the empty string, not to text a
    reader of the .bib would take for a title."""
    assert bibtex.escape("") == ""
    assert bibtex.escape(None) == ""  # type: ignore[arg-type]
    # Positive control: a value with something in it does come through.
    assert bibtex.escape("A&B") == "A\\&B"
