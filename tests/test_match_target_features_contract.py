"""`match._target_features`: what one corpus figure hands the matcher, compared whole.

The function has two routes to the same answer: the build-time cache that
`corpus.write_descriptors` writes, and a decode of the figure itself when the
cache entry is missing. Its docstring promises that a missing cache entry
"degrades in speed, never in correctness", which is a claim that the two
routes return the same thing. No test compared them, so the decode route
could read the figure in colour or hand back float64 keypoints and every
query still came out the same (issue #19: mutants 16, 18, 35 and 37 survived).

Each test reads the returned arrays whole (values, shape and dtype), and the
image the detector is handed through an `orb` that records it; `orb` is a
parameter of the function, so that recorder stands where the real detector
does without patching anything.
"""

from __future__ import annotations

import io
import random

import numpy as np
import pytest
from PIL import Image, ImageDraw

from figcite import corpus, match

pytestmark = pytest.mark.skipif(not match.opencv_available(), reason="opencv not installed")


class _Row:
    def __init__(self, image_path):
        self.image_path = image_path


def _textured(seed, size=(320, 240)):
    """A colour figure with plenty of ORB corners."""
    rnd = random.Random(seed)
    im = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(im)
    for _ in range(90):
        x, y = rnd.randrange(size[0] - 40), rnd.randrange(size[1] - 40)
        w, h = rnd.randrange(8, 38), rnd.randrange(8, 38)
        col = (rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
        (d.rectangle if rnd.random() < 0.5 else d.ellipse)([x, y, x + w, y + h], fill=col)
    return im


def _png(img) -> bytes:
    b = io.BytesIO()
    img.save(b, "PNG")
    return b.getvalue()


def _orb():
    import cv2

    return cv2.ORB.create(nfeatures=match.ORB_FEATURES)


class _RecordingOrb:
    """The real detector, keeping every image it is handed."""

    def __init__(self):
        self.real = _orb()
        self.images = []

    def detectAndCompute(self, img, mask):
        self.images.append(img)
        return self.real.detectAndCompute(img, mask)


def test_the_detector_is_handed_the_figure_as_its_exact_grey_levels(tmp_path):
    """`cv2.imread(..., cv2.IMREAD_GRAYSCALE)` survived losing its flag (16, 18).

    Without the flag OpenCV reads the figure as three BGR channels, and the
    detector converts it to grey with its own rounding: the descriptors the
    decode route computes then come from a different image than the one the
    cache was built from. A greyscale PNG has one right answer, its own pixel
    values, so that is what the detector must be handed.
    """
    pixels = np.array([[(x * 37 + y * 101) % 256 for x in range(48)] for y in range(32)], np.uint8)
    Image.fromarray(pixels, "L").save(tmp_path / "fig.png")
    orb = _RecordingOrb()

    match._target_features(_Row("fig.png"), str(tmp_path), None, orb)

    assert len(orb.images) == 1, orb.images
    (seen,) = orb.images
    assert seen.dtype == np.uint8 and seen.shape == (32, 48), (seen.dtype, seen.shape)
    assert np.array_equal(seen, pixels)


def test_a_missing_cache_entry_gives_the_same_features_as_the_cache(tmp_path):
    """The docstring's promise, compared array for array.

    The cache is written by the real `corpus.write_descriptors`, which stores
    keypoints as float32 (N, 2). The decode route survived returning float64
    (35, 37): the same numbers in a different array, so whoever reads a row's
    features got a different type depending on whether a cache file happened
    to exist. Both routes are read here and must agree on values, shape and
    dtype, for a colour figure (the shape real corpus figures have).
    """
    img = _textured(7)
    blob = _png(img)
    (tmp_path / "fig.png").write_bytes(blob)
    assert corpus.write_descriptors("fig.png", blob) is True
    desc_dir = corpus.DESCRIPTOR_DIR

    cached_desc, cached_pts = match._target_features(
        _Row("fig.png"), str(tmp_path), desc_dir, _orb()
    )
    decoded_desc, decoded_pts = match._target_features(_Row("fig.png"), str(tmp_path), None, _orb())

    # The premise: the first call really did come from the cache. A cache file
    # read with np.load comes back as arrays exactly as saved; prove it was read
    # by checking against the file itself rather than trusting the path.
    with np.load(str(corpus.descriptor_path("fig.png"))) as z:
        assert np.array_equal(cached_desc, z["desc"]) and np.array_equal(cached_pts, z["pts"])

    assert cached_pts.dtype == np.float32 and cached_pts.ndim == 2 and cached_pts.shape[1] == 2
    assert decoded_pts.dtype == cached_pts.dtype, (decoded_pts.dtype, cached_pts.dtype)
    assert decoded_pts.shape == cached_pts.shape, (decoded_pts.shape, cached_pts.shape)
    assert np.array_equal(decoded_pts, cached_pts)
    assert decoded_desc.dtype == cached_desc.dtype == np.uint8
    assert np.array_equal(decoded_desc, cached_desc)
    assert len(cached_desc) > 25, "premise: a textured figure yields real features"


def test_the_keypoints_are_the_detectors_own_coordinates(tmp_path):
    """The decode route's points, compared with what the detector found.

    Pinned against the detector's own `KeyPoint.pt` values rather than a
    second copy of the expression under test, so a change of order, shape or
    rounding in the conversion is seen.
    """
    (tmp_path / "fig.png").write_bytes(_png(_textured(8)))
    orb = _RecordingOrb()

    desc, pts = match._target_features(_Row("fig.png"), str(tmp_path), None, orb)

    kp, want_desc = _orb().detectAndCompute(orb.images[0], None)
    want = np.array([k.pt for k in kp], dtype=np.float32)
    assert pts.dtype == np.float32
    assert pts.shape == (len(kp), 2)
    assert np.array_equal(pts, want)
    assert np.array_equal(desc, want_desc)
