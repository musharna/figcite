"""Reading a DOI out of an address: `_clean_doi_from_url` and `_normalize_pii`.

Issue #19: the nightly mutation run left survivors in both. The tests fed
them addresses whose DOI ended the path cleanly and PIIs spelt in capitals,
so nothing observed what is stripped from the end of a DOI found in a URL,
or a PII written in lower case.

Each test compares the exact identifier returned. Nothing here touches the
network: these functions only read the address.
"""

from __future__ import annotations

import pytest

from figcite import browser as B

# ------------------------------------------------------ _clean_doi_from_url


@pytest.mark.parametrize(
    ("url", "doi"),
    [
        # A slash after the DOI: the path's own separator, not the DOI's.
        ("https://doi.org/10.1111/nph.71477/", "10.1111/nph.71477"),
        ("https://doi.org/10.1111/nph.71477//", "10.1111/nph.71477"),
        # Sentence punctuation a URL picked up where it was pasted from.
        ("https://doi.org/10.1111/nph.71477/.", "10.1111/nph.71477"),
        ("https://doi.org/10.1111/nph.71477;", "10.1111/nph.71477"),
        # Percent-encoding is decoded first, so an encoded slash is cut too.
        ("https://doi.org/10.1002/pld3.70045%2F", "10.1002/pld3.70045"),
    ],
)
def test_what_follows_a_doi_in_an_address_is_not_part_of_it(url, doi):
    """Trailing slashes and punctuation after a DOI in an address are cut
    from its END. A DOI that kept them is one CrossRef does not have, and
    `url_to_doi` would report the page as having no verified DOI."""
    assert B.doi_from_url_text(url) == doi
    assert B._clean_doi_from_url(url.split("doi.org/", 1)[1]) == doi


def test_only_the_end_of_a_doi_is_cleaned_and_only_of_those_characters():
    """A DOI may contain dots, slashes and semicolons anywhere but its end,
    and may END in a letter or digit of any kind: those are kept. The
    second is a Wiley DOI, which ends in `.x`; the third ends in a capital
    X, as ISSN-derived identifiers can."""
    for doi in (
        "10.1002/(SICI)1097-0258(19980430)17:8<857::AID-SIM777>3.0.CO;2-E",
        "10.1111/j.1469-8137.2009.02935.x",
        "10.5555/figcite.1365-313X",
    ):
        assert B._clean_doi_from_url(doi) == doi
        assert B._clean_doi_from_url(doi + "/") == doi

    # Refusal in the same test: an address with no DOI in it has none.
    assert B.doi_from_url_text("https://academic.oup.com/plphys/article/194/1/258/7273633") is None


@pytest.mark.parametrize(
    ("url", "doi"),
    [
        (
            "https://www.frontiersin.org/journals/plant-science/articles/10.3389/fpls.2017.00491/full/",
            "10.3389/fpls.2017.00491",
        ),
        (
            "https://nph.onlinelibrary.wiley.com/doi/10.1111/nph.71477/abstract/",
            "10.1111/nph.71477",
        ),
        ("https://link.springer.com/content/pdf/10.1038/msb.2013.40.pdf/", "10.1038/msb.2013.40"),
        (
            "https://www.biorxiv.org/content/10.1101/2023.01.01.522000v1.full/",
            "10.1101/2023.01.01.522000",
        ),
    ],
)
def test_a_publisher_suffix_is_cut_when_the_address_ends_in_a_slash(url, doi):
    """Publishers put a view after the DOI (`/full`, `/abstract`, `.pdf`,
    `v1.full`), and an address can end in a slash after it. The suffix was
    only recognised at the very end of the address, so with the slash there
    `/full` was kept as part of the DOI: `10.3389/fpls.2017.00491/full`,
    which CrossRef does not have, so the page's real DOI was not verified
    from its address at all.

    Positive control in the same test: without the slash, the same address
    gives the same DOI, as it always did.
    """
    assert B.doi_from_url_text(url.rstrip("/")) == doi
    assert B.doi_from_url_text(url) == doi
