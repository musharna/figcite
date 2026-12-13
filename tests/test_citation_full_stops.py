"""A citation ends each part with one full stop, never two.

`crossref.format_citation` closed the credit, the title and the journal part
with `"."` whatever they already ended with. So a work CrossRef lists with no
authors and no publisher was cited "Anon.." on the slide, an author whose
given name CrossRef records as initials ("J. R.") was cited "Smith, J. R..",
a title that ends in a question was "Do badgers dig?.", and an abbreviated
journal was "Mammal Rev..". The fallback credit was the plainest case: the
function's own "Anon." could never be printed as written.

Found from issue #19: the mutants of the "Anon." literal survived because no
test formatted a work with neither authors nor publisher, and the first test
that did read "Anon..".
"""

from __future__ import annotations

import pytest

from figcite import crossref as C


@pytest.mark.parametrize(
    "work,full",
    [
        pytest.param({}, "Anon.", id="no-credit-at-all"),
        pytest.param(
            {"author": [{"family": "Smith", "given": "J. R."}], "title": ["Do badgers dig?"]},
            "Smith, J. R. Do badgers dig?",
            id="initials-and-a-question",
        ),
        pytest.param(
            {
                "publisher": "Elsevier Inc.",
                "issued": {"date-parts": [[2020]]},
                "title": ["Setts revisited."],
                "container-title": ["Mammal Rev."],
            },
            "Elsevier Inc. (2020). Setts revisited. Mammal Rev.",
            id="stops-on-every-part",
        ),
        pytest.param(
            {
                "publisher": "Badger Society",
                "title": ["Dig!"],
                "container-title": ["Mammal Rev."],
                "volume": "12",
            },
            "Badger Society. Dig! Mammal Rev. 12.",
            id="exclamation-and-a-volume-after-the-stop",
        ),
    ],
)
def test_a_part_that_already_ends_a_sentence_gets_no_second_full_stop(work, full):
    assert C.format_citation(work)[0] == full


def test_a_part_that_does_not_end_a_sentence_still_gets_its_full_stop():
    """Positive control: dropping the stop altogether passes the cases above."""
    work = {
        "author": [{"family": "Smith", "given": "Ann"}],
        "title": ["Setts of Europe"],
        "container-title": ["Mammal Review"],
        "volume": "50",
        "page": "101-120",
    }

    assert C.format_citation(work) == (
        "Smith, Ann. Setts of Europe. Mammal Review 50: 101-120.",
        "Smith",
    )
    assert C.format_citation({"publisher": "Badger Society"})[0] == "Badger Society."
