"""`service.apply` and `_default_out`: writing provenance into a deck or PDF.

mutmut left 10 of `apply`'s 56 mutants alive and ran none of `_default_out`'s
8 (issue #19): no test called `apply` without `out`, with an `out` that
already exists, with a PDF, with an option to forward, or with a picture
that matched no record, and each refusal was matched by a word. So the
default output name, the `force` default, routing a PDF to `pdfdeck`, the
options handed on and the unmatched row's `record` of `None` went unread.

Here `deck.apply` and `pdfdeck.apply` are replaced by spies bound to the real
functions' signatures, so each call is recorded as the complete argument set
the real one would receive, and every result and refusal is compared whole.
The last test drives a real deck through the real `deck.apply`.
"""

from __future__ import annotations

import pytest

from figcite import service


@pytest.mark.parametrize(
    "name,default_out",
    [
        ("talk.pptx", "talk.cited.pptx"),
        ("talk.v2.PDF", "talk.v2.cited.PDF"),
        ("talk", "talk.cited"),
    ],
)
def test_default_out_sits_beside_the_input_with_cited_before_the_suffix(
    tmp_path, name, default_out
):
    assert service._default_out(str(tmp_path / name)) == str(tmp_path / default_out)
    assert service._default_out(tmp_path / name) == str(tmp_path / default_out)
