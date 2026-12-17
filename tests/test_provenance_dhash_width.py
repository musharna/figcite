"""`dhash_bytes` gives one hex width for every image at a given size.

The width was `size * size // 4` digits, which rounds down: at size 3 (9
bits) a flat image hashed to "00" and a busy one to "1ff", and `hamming`
answers 999 -- "cannot be compared" -- for hashes of different lengths, so
two images could never match at an odd size however alike they were.
"""

from __future__ import annotations

import io

import pytest
from PIL import Image

from figcite.provenance import dhash_bytes, hamming


def _png(im: Image.Image) -> bytes:
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


FLAT = _png(Image.new("L", (40, 40), 128))
# Bright on the left, dark on the right: every left > right, every bit set.
FALLING = _png(Image.linear_gradient("L").rotate(-90).resize((40, 40)))


@pytest.mark.parametrize("size", [1, 2, 3, 5, 7, 8, 9, 16])
def test_dhash_has_one_width_for_every_image_at_a_given_size(size):
    want = -(-size * size // 4)
    a, b = dhash_bytes(FLAT, size), dhash_bytes(FALLING, size)
    assert len(a) == len(b) == want
    assert int(a, 16) == 0
    assert int(b, 16) == 2 ** (size * size) - 1
    assert hamming(a, b) == size * size


def test_the_default_dhash_is_unchanged():
    """Positive control: size 8 already divided evenly, so every hash
    stored in a manifest keeps matching."""
    assert dhash_bytes(FALLING) == "f" * 16
    assert dhash_bytes(FLAT) == "0" * 16
    assert dhash_bytes(FALLING) == dhash_bytes(FALLING, 8)
