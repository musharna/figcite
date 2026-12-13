"""`match.by_orb`: every verdict compared whole, and the geometry it fits pinned.

The existing ORB tests ask whether a crop is found and whether the margin
clears the floor, so 32 of this function's 159 mutants lived (issue #19):
the Match's pmcid, label, method and score label were never read, the margin
of a lone candidate was never read exactly, no reason was read whole, and
no test put a point where RANSAC's 5-pixel threshold decides whether it
counts, so the homography could be fitted by least squares, or with another
threshold, and every query came out the same.

## The harness

The query is a real image and its keypoints are the real detector's. Each
corpus figure is a descriptor-cache entry (`_target_features` reads it
first) whose points are chosen: point i is query keypoint i, moved by a set
number of pixels or not at all. The brute-force matcher is replaced by one
that pairs query descriptor i with corpus descriptor i for as many pairs as
the test asks, so the number of good matches is exact; `findHomography` is
the real one, so what counts as an inlier is OpenCV's RANSAC deciding on
points whose error is known. Unmoved points are exact inliers of the
identity, a point moved 4 px is one only at a threshold of at least 4, and a
point moved 5.5 px only at a threshold of at least 5.5. The corpus points
are spread over the whole query (see `_spread`), so the identity is the one
homography that fits them.

Constants are moved only where a branch is unreachable with the shipped
ones, and the test says so.
"""

from __future__ import annotations

import io
import random

import numpy as np
import pytest
from PIL import Image, ImageDraw

from figcite import match

pytestmark = pytest.mark.skipif(not match.opencv_available(), reason="opencv not installed")


def _textured(seed, size=(320, 320)):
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


QUERY = _png(_textured(5))


def _query_points():
    """The keypoints `by_orb` computes for QUERY, computed the same way."""
    import cv2

    img = cv2.imdecode(np.frombuffer(QUERY, np.uint8), cv2.IMREAD_GRAYSCALE)
    kp, _ = cv2.ORB.create(nfeatures=match.ORB_FEATURES).detectAndCompute(img, None)
    return np.float32([k.pt for k in kp])


def _spread(pts, n):
    """`n` keypoint indices chosen far apart (farthest-point order).

    ORB lists its keypoints clustered: the first twenty of QUERY lie in one
    strip 32 px tall, across which a homography can bend to absorb a 5 px
    move. Points spread over the whole image pin it to the identity.
    """
    idx = [0]
    dist = np.linalg.norm(pts - pts[0], axis=1)
    for _ in range(n - 1):
        j = int(dist.argmax())
        idx.append(j)
        dist = np.minimum(dist, np.linalg.norm(pts - pts[j], axis=1))
    return idx


class Row:
    def __init__(self, image_path, doi, pmcid, label):
        self.image_path, self.doi, self.pmcid, self.label = image_path, doi, pmcid, label


class _Pair:
    """One cv2.DMatch, with the three fields `by_orb` reads."""

    def __init__(self, q, t, distance):
        self.queryIdx, self.trainIdx, self.distance = q, t, distance


class Corpus:
    """Cache entries with chosen points, and a matcher that pairs them."""

    def __init__(self, tmp_path, monkeypatch):
        import cv2

        self.root = tmp_path
        self.desc_dir = tmp_path / "desc"
        self.desc_dir.mkdir()
        self.qpts = _query_points()
        assert len(self.qpts) >= 40, f"premise: the query has {len(self.qpts)} keypoints"
        self.order = _spread(self.qpts, 40)
        self.pairs = {}  # tag -> number of good pairs
        self.matchers = []  # normType each BFMatcher was built with

        corpus = self

        class _BF:
            def knnMatch(self, dq, d, k=2):
                assert k == 2
                n = corpus.pairs[int(d[0, 0])]
                q = corpus.order
                return [[_Pair(q[i], i, 0), _Pair(q[i], (i + 1) % len(d), 100)] for i in range(n)]

        def _bf(*args, **kwargs):
            corpus.matchers.append((args, kwargs))
            return _BF()

        monkeypatch.setattr(cv2, "BFMatcher", _bf)

    def add(self, tag, n_good, moves=None, *, doi, pmcid="PMC1", label="Figure 1"):
        """A corpus figure whose first `n_good` points pair with the query's.

        Point i sits on the query's i-th spread keypoint, moved by
        `moves[i] = (dx, dy)` pixels when given, so its error under the
        identity is exactly that distance.
        """
        pts = self.qpts[self.order[: max(n_good, 10)]].copy()
        for i, (dx, dy) in (moves or {}).items():
            pts[i] += np.float32([dx, dy])
        desc = np.full((len(pts), 32), tag, dtype=np.uint8)
        name = f"fig{tag}.png"
        np.savez(str(self.desc_dir / (name + ".npz")), desc=desc, pts=pts)
        self.pairs[tag] = n_good
        return Row(name, doi, pmcid, label)

    def run(self, rows):
        return match.by_orb(QUERY, rows, self.root, self.desc_dir)


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    return Corpus(tmp_path, monkeypatch)


# ------------------------------------------------------- the whole Match


def test_a_lone_hit_is_reported_whole_with_ransacs_five_pixel_inliers(corpus):
    """Thirty good pairs: 24 exact, 2 moved 60 px, 2 moved 4 px, 2 moved 5.5 px.

    At RANSAC's 5 px threshold that is 26 inliers. Measured on this layout:
    least squares (method None, 97) lets the 60 px points drag the fit and
    keeps 20, a threshold of 6 (103) keeps 28, and the default threshold of
    3 (98, 102) keeps 24. A lone candidate has no runner-up, which
    `max(second, 1)` reads as 1, so the margin is the score itself;
    `max(second, 2)` (139) halves it. The rest of the record -- pmcid, label,
    method and the unit of the score (143-157) -- was never read.
    """
    import cv2

    moves = {24: (60, 0), 25: (0, 60), 26: (4, 0), 27: (-4, 0), 28: (0, 5.5), 29: (0, -5.5)}
    row = corpus.add(1, 30, moves, doi="10.1/hit", pmcid="PMC42", label="Figure 3")

    assert corpus.run([row]) == match.Match(
        doi="10.1/hit",
        pmcid="PMC42",
        label="Figure 3",
        method="orb",
        score=26.0,
        margin=26.0,
        score_label="26 inliers",
    )
    # ORB descriptors are binary strings: the matcher must count differing
    # bits. Under BFMatcher(None) (28) OpenCV measures them as L2 vectors.
    assert corpus.matchers == [((cv2.NORM_HAMMING,), {})]


def test_the_margin_divides_by_the_real_runner_up(corpus):
    """With a runner-up the margin is the ratio of the two scores, read exactly."""
    rows = [
        corpus.add(1, 30, doi="10.1/best", pmcid="PMC1", label="Figure 1"),
        corpus.add(2, 8, doi="10.1/second", pmcid="PMC2", label="Figure 2"),
    ]

    assert corpus.run(rows) == match.Match(
        doi="10.1/best",
        pmcid="PMC1",
        label="Figure 1",
        method="orb",
        score=30.0,
        margin=3.75,
        score_label="30 inliers",
    )


# ---------------------------------- what a candidate scores when it cannot be fitted


def test_a_candidate_with_too_few_good_matches_scores_zero(corpus, monkeypatch):
    """`inliers = 0` survived `0 -> 1` (61).

    Seven good pairs are too few to fit a homography, so that candidate
    scores nothing. With the shipped floors a runner-up of 0 or 1 gives the
    same margin, so the score is read where the runner-up is printed: the
    "too close to call" reason, reached by raising MIN_MARGIN above any
    margin this corpus can give.
    """
    rows = [
        corpus.add(1, 20, doi="10.1/best"),
        corpus.add(2, 7, doi="10.1/few"),
    ]

    # Positive control, shipped floors: the hit is asserted over a runner-up of 0.
    assert corpus.run(rows) == match.Match(
        doi="10.1/best",
        pmcid="PMC1",
        label="Figure 1",
        method="orb",
        score=20.0,
        margin=20.0,
        score_label="20 inliers",
    )

    monkeypatch.setattr(match, "MIN_MARGIN", 100.0)
    assert corpus.run(rows) == match.CouldNotDecide(
        "the two best candidates are too close to call (20 vs 0)"
    )


def test_a_homography_that_reports_no_mask_scores_zero(corpus, monkeypatch):
    """`int(mask.sum()) if mask is not None else 0` survived both ways (106, 109).

    OpenCV 5.0 hands back an all-zero mask when it cannot fit, so the guard is
    for a binding that hands back none. That outcome is produced here by
    wrapping the real `findHomography` for one candidate only (the one with
    twelve pairs); the other is fitted for real. Without the guard (106) the
    query raises AttributeError; with `else 1` (109) the unfitted candidate
    scores 1, which the "too close to call" reason prints.
    """
    import cv2

    real = cv2.findHomography

    def _no_mask_for_twelve(src, dst, *args):
        if len(src) == 12:
            return None, None
        return real(src, dst, *args)

    monkeypatch.setattr(cv2, "findHomography", _no_mask_for_twelve)
    rows = [
        corpus.add(1, 20, doi="10.1/best"),
        corpus.add(2, 12, doi="10.1/unfitted"),
    ]

    assert corpus.run(rows) == match.Match(
        doi="10.1/best",
        pmcid="PMC1",
        label="Figure 1",
        method="orb",
        score=20.0,
        margin=20.0,
        score_label="20 inliers",
    )
    monkeypatch.setattr(match, "MIN_MARGIN", 100.0)
    assert corpus.run(rows) == match.CouldNotDecide(
        "the two best candidates are too close to call (20 vs 0)"
    )


def test_a_row_with_half_its_features_missing_is_skipped(corpus, monkeypatch):
    """`if d is None or pts is None or ...` survived `or` -> `and` (40).

    `_target_features` promises both arrays or neither, and `by_orb` does not
    take that on trust: a row with descriptors but no points, or points but no
    descriptors, is skipped like any unusable row. Under `and` either one
    reaches `len(None)` or `None[...]` and the whole query raises TypeError.
    """
    good = corpus.add(1, 20, doi="10.1/best")
    no_pts = corpus.add(2, 20, doi="10.1/no-points")
    no_desc = corpus.add(3, 20, doi="10.1/no-descriptors")
    real = match._target_features

    def _half(row, image_root, descriptor_dir, orb):
        d, pts = real(row, image_root, descriptor_dir, orb)
        if row is no_pts:
            return d, None
        if row is no_desc:
            return None, pts
        return d, pts

    monkeypatch.setattr(match, "_target_features", _half)

    assert corpus.run([no_pts, good, no_desc]) == match.Match(
        doi="10.1/best",
        pmcid="PMC1",
        label="Figure 1",
        method="orb",
        score=20.0,
        margin=20.0,
        score_label="20 inliers",
    )
    # And with only the half-missing rows, nothing was read.
    assert corpus.run([no_pts, no_desc]) == match.CouldNotDecide(
        "no corpus figure could be read for comparison"
    )


# ------------------------------------------------------- every refusal, whole


def test_without_opencv_the_reason_says_how_to_install_it(tmp_path, monkeypatch):
    monkeypatch.setattr(match, "opencv_available", lambda: False)

    assert match.by_orb(QUERY, [], tmp_path) == match.CouldNotDecide(
        "opencv is not installed, so a cropped figure cannot be matched; "
        "install figcite[match] to enable it"
    )


def test_with_opencv_the_same_call_gets_past_the_install_check(tmp_path):
    """Positive control for the test above: with opencv present and an empty
    corpus, the answer is the empty-corpus reason, not the install one."""
    assert match.by_orb(QUERY, [], tmp_path) == match.CouldNotDecide(
        "no corpus figure could be read for comparison"
    )


def test_an_unreadable_query_says_it_could_not_be_decoded(corpus):
    row = corpus.add(1, 20, doi="10.1/best")

    assert match.by_orb(b"%PDF-1.4\n", [row], corpus.root, corpus.desc_dir) == (
        match.CouldNotDecide("the query image could not be decoded")
    )
    assert corpus.run([row]) == match.Match(
        doi="10.1/best",
        pmcid="PMC1",
        label="Figure 1",
        method="orb",
        score=20.0,
        margin=20.0,
        score_label="20 inliers",
    )


def test_a_corpus_of_missing_files_says_none_could_be_read(tmp_path):
    rows = [Row("gone.png", "10.1/gone", "PMC1", "Figure 1")]

    assert match.by_orb(QUERY, rows, tmp_path) == match.CouldNotDecide(
        "no corpus figure could be read for comparison"
    )
    # The same row, once its file exists, is read and compared: an unrelated
    # figure, so a real NoMatch rather than "could not read".
    _textured(77).save(tmp_path / "gone.png")
    assert match.by_orb(QUERY, rows, tmp_path) == match.NoMatch()


def test_keypoints_without_descriptors_count_as_no_features(tmp_path, monkeypatch):
    """`{0 if dq is None else len(kq)}` survived `(dq is None) and False` (23).

    The real detector returns no descriptors only when it found no keypoints,
    so the two agree and the count is 0 either way. A detector that finds
    keypoints it cannot describe has still given nothing to match, and the
    reason has to say 0, not the number of points it could not use.
    """
    import cv2

    class _Undescribed:
        def detectAndCompute(self, img, mask):
            return [cv2.KeyPoint(float(i), float(i), 7.0) for i in range(40)], None

    class _ORB:
        @staticmethod
        def create(nfeatures):
            assert nfeatures == match.ORB_FEATURES
            return _Undescribed()

    _textured(78).save(tmp_path / "c.png")
    rows = [Row("c.png", "10.1/c", "PMC1", "Figure 1")]
    real_orb = cv2.ORB
    monkeypatch.setattr(cv2, "ORB", _ORB)

    assert match.by_orb(QUERY, rows, tmp_path) == match.CouldNotDecide(
        f"only 0 visual features in this image (need {match.MIN_KEYPOINTS}); "
        "it is too smooth to identify"
    )
    # Positive control: the real detector describes this query and it is compared.
    monkeypatch.setattr(cv2, "ORB", real_orb)
    assert match.by_orb(QUERY, rows, tmp_path) == match.NoMatch()
