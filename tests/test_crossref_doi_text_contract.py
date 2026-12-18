"""`crossref.normalize_doi`, `find_dois` and `_cache_file`, compared whole.

Issue #19: the nightly mutation run left mutants alive in all three of the
functions that turn text into a DOI and a DOI into a cache file name, because
their tests fed them lower-case prefixes, DOIs that end in a digit, one DOI
per text and short DOIs. So nothing read:

- `normalize_doi`: a prefix in capitals (`DOI:`, `HTTPS://DOI.ORG/`), which
  is how a reference list or a PDF's running head prints it (dropping
  `re.I` survived), or the trailing punctuation strip (`rstrip(None)` and
  `lstrip` both survived);
- `find_dois`: the de-duplication (three mutants made every repeat a second
  DOI) and a DOI whose last character is `X`, as SICI check characters
  can be (the strip set widened to `XX.,;:XX` survived);
- `_cache_file`: the cut at 180 characters (181 survived).

Every assertion compares the whole value returned.
"""

from __future__ import annotations

import pytest

from figcite import crossref as C

# ------------------------------------------------------------- normalize_doi


@pytest.mark.parametrize(
    "given,doi",
    [
        ("10.5555/Badger.2021", "10.5555/Badger.2021"),
        ("doi:10.5555/Badger.2021", "10.5555/Badger.2021"),
        ("DOI: 10.5555/Badger.2021", "10.5555/Badger.2021"),
        ("  Doi:10.5555/Badger.2021  ", "10.5555/Badger.2021"),
        ("https://doi.org/10.5555/Badger.2021", "10.5555/Badger.2021"),
        ("HTTPS://DOI.ORG/10.5555/Badger.2021", "10.5555/Badger.2021"),
        ("http://dx.doi.org/10.5555/Badger.2021", "10.5555/Badger.2021"),
        ("HTTP://DX.DOI.ORG/10.5555/Badger.2021", "10.5555/Badger.2021"),
        ("10.5555/Badger.2021.", "10.5555/Badger.2021"),
        ("10.5555/Badger.2021 ;,]}> ", "10.5555/Badger.2021"),
        ("doi.org/10.5555/x", "doi.org/10.5555/x"),  # no scheme: not a resolver link
        ("", ""),
        (None, ""),
    ],
)
def test_a_doi_is_read_out_of_its_prefix_and_trailing_punctuation_in_any_case(given, doi):
    """The `doi:` and resolver prefixes are matched in any case and removed,
    the DOI's own case is kept, and prose punctuation after it is dropped.
    Only after it: what comes before a DOI is not touched by the strip."""
    assert C.normalize_doi(given) == doi


# ------------------------------------------------------------- find_dois


def test_a_doi_met_twice_in_any_case_is_listed_once_in_the_order_first_met():
    """DOIs are case-insensitive, so one paper cited as `10.1234/abc` and
    `10.1234/ABC` is one DOI, kept as first written. Three mutants of the
    `seen` set (`add(None)`, `add(d.upper())`, `d.upper() not in seen`)
    listed every repeat again."""
    text = (
        "As shown (10.1234/abc), and later (doi:10.5555/Def.9); "
        "see also https://doi.org/10.1234/ABC and 10.1234/abc. Also 10.5555/def."
    )

    assert C.find_dois(text) == ["10.1234/abc", "10.5555/Def.9", "10.5555/def"]


def test_a_doi_that_ends_in_x_keeps_its_x_and_only_prose_punctuation_is_trimmed():
    """A SICI DOI ends in a check character, which can be `X`. Only `.,;:`
    after a DOI is prose. Widening that set to `XX.,;:XX` cut the check
    character off, giving a DOI that resolves to nothing."""
    sici = "10.1002/(SICI)1097-0177(200005)218:1<235::AID-DVDY21>3.0.CO;2-X"

    assert C.find_dois(f"from {sici}.") == [sici]
    assert C.find_dois(f"from {sici}:, and 10.1234/abc;") == [sici, "10.1234/abc"]


@pytest.mark.parametrize("text", ["", None, "no identifier here", "10.12/too-short-a-prefix"])
def test_text_with_no_doi_lists_none(text):
    assert C.find_dois(text) == []


# ------------------------------------------------------------- _cache_file


def test_the_cache_file_is_the_lower_cased_doi_made_safe_and_cut_at_180_characters(
    tmp_path, monkeypatch
):
    """One file per DOI under `CACHE`: the DOI lower-cased, every character
    but letters, digits, `.`, `_` and `-` made `_`, cut at 180 characters so
    a long SICI DOI still makes a legal file name. A cut at 181 survived."""
    monkeypatch.setattr(C, "CACHE", tmp_path)

    assert C._cache_file("10.5555/Badger.2021") == tmp_path / "10.5555_badger.2021.json"
    assert (
        C._cache_file("10.1002/(SICI)1097-0177(200005)218:1<235::AID-DVDY21>3.0.CO;2-X")
        == tmp_path / "10.1002__sici_1097-0177_200005_218_1_235__aid-dvdy21_3.0.co_2-x.json"
    )

    long = "10.5555/" + "Ab" * 100  # 208 characters
    name = ("10.5555_" + "ab" * 100)[:180]
    assert len(name) == 180
    assert C._cache_file(long) == tmp_path / f"{name}.json"
    # Exactly 180 is not cut.
    assert C._cache_file(long[:180]) == tmp_path / f"{name}.json"


# ------------------------------------------- strings that are not DOIs (review)


@pytest.mark.parametrize(
    "text",
    [
        "the prefix 10.1234/. and then 10.5555/real.",
        "an empty one (10.1234/) before 10.5555/real",
        "and 10.1234/:, before 10.5555/real",
    ],
    ids=["full-stop", "bracket", "colon-comma"],
)
def test_a_prefix_whose_suffix_is_all_punctuation_is_not_a_doi(text):
    """The pattern needs one suffix character, and the punctuation trimmed
    after the match can be all of it, so "10.1234/." came back as the DOI
    `10.1234/`, with no suffix. `pdfgrab.discover_doi` takes the first DOI a
    page holds, so that string, which names no work, stood in front of the
    paper's real DOI further down the page.

    Positive control in the same test: the real DOI after it is found.
    """
    assert C.find_dois(text) == ["10.5555/real"]


@pytest.mark.parametrize(
    "digits", ["\u0661\u0662\u0663\u0664", "\uff11\uff12\uff13\uff14", "\u0967\u0968\u0969\u096a"]
)
def test_a_registrant_code_in_digits_other_than_ascii_is_not_a_doi(digits):
    """`\\d` in a `str` pattern matches every Unicode decimal digit, so
    Arabic-Indic, full-width or Devanagari digits after `10.` made a DOI
    that no registry issues (registrant codes are ASCII digits), and it was
    listed ahead of the real one.

    Positive control in the same test: the ASCII DOI after it is found.
    """
    assert C.find_dois(f"10.{digits}/abc then 10.5555/real") == ["10.5555/real"]


@pytest.mark.parametrize(
    "given",
    [
        "DOI: https://doi.org/10.5555/Badger.2021",
        "DOI https://doi.org/10.5555/Badger.2021",
        "doi:doi:10.5555/Badger.2021",
        "https://www.doi.org/10.5555/Badger.2021",
        "doi: https://dx.doi.org/10.5555/Badger.2021",
        "10.5555/Badger.2021.\u00a0.",
        "10.5555/Badger.2021)\u2003.",
    ],
)
def test_a_doi_pasted_with_its_label_and_its_link_is_the_doi(given):
    """Journals print a DOI as "DOI: https://doi.org/10...." (or, Springer,
    "DOI https://doi.org/..."), and that is what a reader copies.
    `normalize_doi` removed one prefix, so the label went and the link
    stayed: `figcite tag --doi` asked CrossRef for the work
    `https://doi.org/10.5555/...`, got a 404, and said the DOI does not
    exist. Its prose trim knew only the ASCII space, so a no-break space
    between trailing punctuation left a full stop on the DOI, which a
    second pass then removed: the function did not agree with itself.

    Positive control in the same test: a DOI with one prefix, or none, is
    the same DOI, and a second pass changes nothing.
    """
    assert C.normalize_doi(given) == "10.5555/Badger.2021"
    assert C.normalize_doi(C.normalize_doi(given)) == "10.5555/Badger.2021"
    for one in ("doi:10.5555/Badger.2021", "https://doi.org/10.5555/Badger.2021"):
        assert C.normalize_doi(one) == "10.5555/Badger.2021"
    assert C.normalize_doi("10.5555/Badger.2021") == "10.5555/Badger.2021"
