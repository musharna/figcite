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

import pytest

from figcite import bibtex
from figcite.provenance import Record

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


# ---------------------------------------------------------------- cite_key


def _rec(**kw) -> Record:
    base = dict(
        doi="10.1/a",
        authors=["Harris, Charles R."],
        year=2020,
        title="T",
        container="Nature",
        source_kind="pdf-crop",
        confirmed=True,
    )
    base.update(kw)
    return Record(**base)


@pytest.mark.parametrize(
    "first_author,year,key",
    [
        ("Harris, Charles R.", 2020, "harris2020"),
        # The family name is everything before the comma, spaces and all.
        ("van der Berg, Anna", 2021, "vanderberg2021"),
        ("Smith,John", 2019, "smith2019"),
        # Anything but an ASCII letter is dropped from the key, not replaced.
        ("O'Brien-Hall, Pat", 2018, "obrienhall2018"),
        ("Smith", None, "smithnd"),
        ("", 2017, "anon2017"),
        ("1234, Five", 2016, "anon2016"),
    ],
)
def test_cite_key_is_the_family_name_letters_and_year(first_author, year, key):
    rec = _rec(authors=[first_author, "Second, Author"], year=year)
    assert bibtex.cite_key(rec) == key


class _Probed(set):
    """A `taken` set that records every key it is asked about, and stops a
    search that has asked about more keys than any answer here needs."""

    def __init__(self, *a):
        super().__init__(*a)
        self.asked: list = []

    def __contains__(self, key):
        self.asked.append(key)
        if len(self.asked) > 10:
            raise AssertionError(f"cite_key kept searching: {self.asked}")
        return super().__contains__(key)


def test_cite_key_tries_each_suffix_once_in_order_and_claims_the_first_free():
    taken = _Probed({"harris2020", "harris2020a", "harris2020b"})
    assert bibtex.cite_key(_rec(), taken) == "harris2020c"
    assert taken.asked == ["harris2020", "harris2020a", "harris2020b", "harris2020c"]
    assert set(taken) == {"harris2020", "harris2020a", "harris2020b", "harris2020c"}

    # A free key is claimed as it is, after one look.
    fresh = _Probed()
    assert bibtex.cite_key(_rec(), fresh) == "harris2020"
    assert fresh.asked == ["harris2020"]
    assert set(fresh) == {"harris2020"}


def test_cite_key_without_a_taken_set_gives_the_bare_key_every_time():
    assert [bibtex.cite_key(_rec()) for _ in range(3)] == ["harris2020"] * 3


# ----------------------------------------------------------- _authors_field


def test_authors_field_joins_escaped_names_with_and_and_is_empty_without_any():
    rec = _rec(authors=["Harris, Charles R.", "O'Neil & Sons, Ltd_", "van der Waals, J."])
    assert bibtex._authors_field(rec) == (
        "Harris, Charles R. and O'Neil \\& Sons, Ltd\\_ and van der Waals, J."
    )
    assert bibtex._authors_field(_rec(authors=["Solo, Han"])) == "Solo, Han"
    assert bibtex._authors_field(_rec(authors=[])) == ""
