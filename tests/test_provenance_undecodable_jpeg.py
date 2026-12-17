"""`read_embedded` on a JPEG whose header reads but whose pixels do not.

The function promises a Record or None, and `deck.match_picture` and
`pdfdeck.match_image` call it unguarded. A JPEG's EXIF sits in its header, so
a file cut short after it opened, gave up its citation, and then raised
OSError from `dhash_bytes` -- ending the whole audit over one picture.
"""

from __future__ import annotations

import io

import pytest
from PIL import Image

from figcite import deck, pdfdeck, provenance
from figcite.provenance import EXIF_IMAGE_DESCRIPTION, read_embedded


def _jpeg_with_description(desc: str) -> bytes:
    im = Image.effect_noise((48, 40), 60).convert("RGB")
    exif = im.getexif()
    exif[EXIF_IMAGE_DESCRIPTION] = desc.encode("utf-8")
    b = io.BytesIO()
    im.save(b, "JPEG", exif=exif.tobytes(), quality=90)
    return b.getvalue()


def test_a_truncated_jpeg_with_an_exif_citation_reads_as_no_record():
    """The PNG branch already answers None for bytes that do not decode
    (issue #11, item 6); the JPEG branch now gives the same answer."""
    whole = _jpeg_with_description("Harris et al. 2020")
    # Positive control: the undamaged file gives its citation back, hashed.
    got = read_embedded(whole)
    assert got is not None and got.citation == "Harris et al. 2020"
    assert got.sha256 == provenance.sha256_bytes(whole)
    assert got.dhash == provenance.dhash_bytes(whole)

    cut = whole[: len(whole) - 200]
    with pytest.raises(OSError, match="truncated"):
        Image.open(io.BytesIO(cut)).load()  # the bytes really do not decode
    assert Image.open(io.BytesIO(cut)).getexif()[EXIF_IMAGE_DESCRIPTION]  # but the EXIF does
    assert read_embedded(cut) is None


def test_one_damaged_picture_does_not_end_a_pdf_or_deck_audit(monkeypatch):
    """The per-item scope the fix exists for: the damaged image gets the row
    its caller already has for an image it cannot hash, and the intact one
    beside it still matches by its embedded citation."""
    monkeypatch.setattr("figcite.store.find_similar", lambda *a, **k: None)
    whole = _jpeg_with_description("Harris et al. 2020")
    cut = whole[: len(whole) - 200]

    rec, how = pdfdeck.match_image(whole, {})
    assert how == "embedded-metadata" and rec is not None and rec.citation == "Harris et al. 2020"
    assert pdfdeck.match_image(cut, {}) == (None, "no match (image could not be hashed)")

    class _Shape:
        def __init__(self, blob: bytes):
            self.image = type("I", (), {"blob": blob})()

    assert deck.match_picture(_Shape(whole), manifest={})[1] == "embedded-metadata"
    assert deck.match_picture(_Shape(cut), manifest={}) == (
        None,
        "no match (image could not be hashed)",
    )
