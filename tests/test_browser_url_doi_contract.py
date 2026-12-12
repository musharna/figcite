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


# ----------------------------------------------------------- _normalize_pii


def test_a_pii_is_written_in_capitals_without_punctuation_whatever_case_it_came_in():
    """CrossRef indexes a PII as Elsevier writes it: capitals and digits, no
    punctuation. Cell Press punctuates it, and the address pattern matches
    it in either case, so `s1674-2052(18)30156-4` in an address is the same
    identifier as `S1674205218301564`, letters and all; dropping the
    lower-case letters instead of raising them would ask CrossRef about
    `1674205218301564`, which is no one's PII."""
    assert B._normalize_pii("s1674-2052(18)30156-4") == "S1674205218301564"
    assert B._normalize_pii("s2211124726x00059") == "S2211124726X00059"
    assert B._normalize_pii("S1674-2052(18)30156-4") == "S1674205218301564"
    # Already in CrossRef's form: unchanged.
    assert B._normalize_pii("S1055790325001277") == "S1055790325001277"
    # And the address pattern does hand it a lower-case PII.
    url = "https://www.cell.com/molecular-plant/fulltext/s1674-2052(18)30156-4"
    assert [m.group(1) for m in B.PII_IN_URL.finditer(url)] == ["s1674-2052(18)30156-4"]


# ------------------------------------------------ doi_from_publisher_pattern


@pytest.mark.parametrize(
    "url",
    [
        # A figure's anchor: what a snip of one figure of the article is on.
        "https://www.nature.com/articles/s41598-019-42976-3#Fig1",
        # The query Nature itself appends when it redirects a first visit.
        "https://www.nature.com/articles/s41598-019-42976-3?error=cookies_not_supported&code=7f",
        "https://www.nature.com/articles/s41598-019-42976-3/?utm_source=rss",
        "https://www.nature.com/articles/s41598-019-42976-3.pdf#page=2",
    ],
)
def test_a_nature_article_is_recognised_with_a_query_or_anchor_after_it(url):
    """Nature's article address maps to its DOI by Nature's own scheme. The
    pattern was anchored at the end of the whole address, so a query string
    or a `#Fig1` anchor after the article id, neither of which is part of
    the path, made the address match nothing, and the article's DOI was not
    found from its address.

    Positive control and refusal in the same test: the bare address gives
    the same DOI, and an address that is not an article gives none.
    """
    assert B.doi_from_publisher_pattern(url.split("#")[0].split("?")[0]) == (
        "10.1038/s41598-019-42976-3"
    )
    assert B.doi_from_publisher_pattern(url) == "10.1038/s41598-019-42976-3"
    assert B.doi_from_publisher_pattern("https://www.nature.com/search?q=s41598#articles") is None
