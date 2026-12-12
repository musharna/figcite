"""`clipboard._paste_caption`: the text PowerPoint is offered beside a handed-back figure.

The watcher puts it on the clipboard with the file, so it lands on a slide
with no further command. It is read from the manifest, and only a CONFIRMED
record is captioned: a guessed citation must never reach a slide.

Issue #19: the nightly mutation run left 4 of its 15 mutants alive. Its tests
filed records that all had a short citation, so the fall-back to the full
citation, its 60-character cut, and a record that has a DOI and nothing else
to call it by were never read. Each case here files a real record in the real
manifest and compares the caption exactly.
"""

from __future__ import annotations

import pytest
from PIL import Image

from figcite import clipboard, store
from figcite.provenance import Record

DOI = "10.1016/j.celrep.2026.117555"
URL = f"https://doi.org/{DOI}"
LONG = (
    "Ghafouri, S., Okafor, N. and Lindqvist, B. (2026) A conserved ARF-DNA "
    "interface. Cell Reports 45, 117555."
)


def _filed(tmp_path, colour, **fields):
    """A library image, registered in the manifest with these record fields."""
    img = tmp_path / f"fig-{'-'.join(map(str, colour))}.png"
    Image.new("RGB", (40, 30), colour).save(img)
    store.register_existing(img, Record(**fields))
    return img


@pytest.mark.parametrize(
    "fields, caption",
    [
        (
            {"short_cite": "Ghafouri et al. 2026", "citation": LONG, "doi": DOI},
            f"Ghafouri et al. 2026 · {URL}",
        ),
        # No short citation: the full one, cut at 60 characters.
        ({"citation": LONG, "doi": DOI}, f"{LONG[:60]} · {URL}"),
        ({"citation": LONG}, LONG[:60]),
        # Nothing to call it by but its DOI: the link alone, with no separator.
        ({"doi": DOI}, URL),
        ({"short_cite": "Ghafouri et al. 2026"}, "Ghafouri et al. 2026"),
        # Confirmed, but nothing to say.
        ({}, None),
    ],
)
def test_a_confirmed_record_is_captioned_exactly_and_a_guess_is_not(tmp_path, fields, caption):
    assert len(LONG) > 61  # long enough that a cut at 61 would differ
    confirmed = _filed(tmp_path, (10, 20, 30), confirmed=True, **fields)
    guessed = _filed(tmp_path, (30, 20, 10), confirmed=False, **fields)

    assert clipboard._paste_caption(confirmed) == caption
    assert clipboard._paste_caption(guessed) is None


def test_a_file_that_is_gone_or_was_never_filed_has_no_caption(tmp_path):
    filed = _filed(tmp_path, (1, 2, 3), confirmed=True, doi=DOI)
    stray = tmp_path / "stray.png"
    Image.new("RGB", (40, 30), (4, 5, 6)).save(stray)

    assert clipboard._paste_caption(filed) == URL
    assert clipboard._paste_caption(stray) is None
    assert clipboard._paste_caption(tmp_path / "gone.png") is None
