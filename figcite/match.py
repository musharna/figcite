"""Comparing one image against corpus figures.

Two stages. dhash is free and exact-ish; ORB handles crops. Neither ever
returns a bare boolean, because the caller must be able to tell "searched and
found nothing" from "could not look" -- they license different next actions.
The first means the figure is not in your corpus. The second means you learned
nothing at all, and treating it as the first is how a tool ends up asserting
an absence it never observed.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Union

from .provenance import dhash_bytes, hamming

DHASH_THRESHOLD = 6

# ORB tuning. All three exist to make the matcher decline rather than guess.
MIN_KEYPOINTS = 25  # below this the query is too smooth to identify at all
MIN_INLIERS = 15  # below this nothing in the corpus is a real hit
MIN_MARGIN = 3.0  # top must beat the runner-up by this factor to be asserted
ORB_FEATURES = 1500  # shared by query and cache, so both sides see the same set


@dataclass
class Match:
    doi: str
    pmcid: str
    label: str
    method: str
    score: float
    margin: float
    # What that number MEANS, written by the matcher that produced it. The two
    # matchers score on opposite polarities -- dhash reports a hamming
    # distance, where 0 is a perfect hit, and ORB reports inlier count, where
    # higher is better -- so a bare number rendered next to a DOI tells a
    # reader nothing, and tells them the wrong thing half the time. Labelling
    # it here rather than in a front end keeps a third matcher from inheriting
    # whichever unit the UI happened to hard-code.
    score_label: str = ""


@dataclass
class NoMatch:
    pass


@dataclass
class CouldNotDecide:
    reason: str
    # The papers this could not choose between, when that is the reason. Not
    # the same as having learned nothing: the figure IS in the corpus, more
    # than once, so a search that finds nothing may not overrule it.
    dois: tuple[str, ...] = ()


Verdict = Union[Match, NoMatch, CouldNotDecide]


def by_dhash(query_bytes: bytes, rows) -> Verdict:
    """Nearest corpus figure by perceptual hash.

    A miss is CouldNotDecide, never NoMatch: dhash cannot see a crop at all
    (measured -- hamming 7 for 5% off each edge, against a threshold of 6), so
    its silence is not evidence the figure is absent from the corpus.

    Every way this can fail has to arrive at one of the three verdicts, the
    same contract `by_orb` states for itself. Hashing was the one step outside
    it: `dhash_bytes` hands the bytes to PIL, and PIL RAISES on a file it
    cannot read, so `figcite whereis` on a truncated or non-image file
    escaped as `OSError` rather than answering. `by_orb` already guards the
    identical case one function down; this twin never got the same treatment.
    """
    if not rows:
        return CouldNotDecide("the corpus is empty -- run `figcite corpus build`")

    try:
        dh = dhash_bytes(query_bytes)
    except OSError:
        # PIL's own refusal, and ONLY that. UnidentifiedImageError subclasses
        # OSError, and so does "Truncated File Read"; anything else -- a
        # MemoryError, a bug in here -- still fails loudly.
        #
        # This caught `(OSError, ValueError)` when it was first written an
        # hour earlier, and the exception-routing mutation tier showed the
        # `ValueError` arm was never exercised. Probed 12 adversarial inputs
        # -- zero-width, zero-height, 1-bit, 16-bit, seven TIFF colour modes
        # -- and every failure was OSError. Breadth nobody can point at is a
        # list of names guarding an open set, and the narrowing is the safe
        # direction anyway: an unforeseen ValueError now surfaces instead of
        # being quietly relabelled "could not decide".
        #
        # Note this decision belongs HERE and not in `dhash_bytes`, which is
        # also called at INDEX time by `corpus.build` and `provenance.embed`.
        # An unreadable file is a real error when you are cataloguing it and a
        # legitimate "could not look" when you are querying with it; folding
        # that into the hash function would file a figure with an empty hash
        # instead of telling anyone.
        return CouldNotDecide("the query image could not be decoded")
    # A dhash distance only means something when BOTH hashes carry signal. A
    # flat fill has no gradients, so it hashes to all zeros -- and sits at
    # hamming 0 from every other featureless figure and within the threshold
    # of anything sparse. `figcite whereis` answered five distinct blank
    # fixtures with the same DOI at "hamming 6": confident, and wrong about
    # whose figure it was.
    #
    # `corpus.can_compare_dhash` already states this rule and already enforces
    # it in `duplicates_of_dhash`. It was simply never consulted where a
    # distance becomes a VERDICT. Both ends are checked, exactly as the
    # duplicate path checks both -- a degenerate CANDIDATE is as meaningless
    # as a degenerate query. Imported here rather than at module scope because
    # `corpus` reaches back into this module.
    from .corpus import can_compare_dhash

    if not can_compare_dhash(dh):
        return CouldNotDecide(
            "this image is too smooth to identify: its perceptual hash has no "
            "gradients to compare, so any 'match' would name a figure at random"
        )
    # Comparable means comparable WITH THIS QUERY, not merely well-formed:
    # `hamming` also refuses a hash of another width (a hand-edited row, or one
    # from another hash size) and answers its 999 sentinel, which is not a
    # distance. Ranked as one, it became the runner-up and the Match reported
    # a margin of 999 -- wider than a 64-bit hash can be.
    comparable = [r for r in rows if can_compare_dhash(r.dhash) and len(r.dhash) == len(dh)]
    if not comparable:
        return CouldNotDecide("no corpus figure has a comparable perceptual hash")
    scored = sorted(((hamming(dh, r.dhash), r) for r in comparable), key=lambda t: t[0])
    best_d, best = scored[0]
    if best_d > DHASH_THRESHOLD:
        return CouldNotDecide(
            "no perceptual-hash hit; dhash cannot see a crop, so this is not "
            "evidence the figure is absent"
        )
    # A figure published twice (a reprint, a preprint and its article) hashes
    # the same in both papers. Naming the first row's would credit a paper for
    # its place in the corpus, so name them all, in an order rows do not set.
    tied = {(r.doi or r.pmcid).strip().lower(): r.doi or r.pmcid for d, r in scored if d == best_d}
    if len(tied) > 1:
        dois = tuple(tied[k] for k in sorted(tied))
        return CouldNotDecide(
            f"{len(dois)} papers hold a figure equally close to this one "
            f"(hamming {best_d}): {', '.join(dois)}",
            dois=dois,
        )
    # 64 stands in for "as far away as an 8x8 dhash can be" when there is only
    # one row, so a lone corpus figure reports a wide margin rather than none.
    runner_up = scored[1][0] if len(scored) > 1 else 64
    return Match(
        doi=best.doi,
        pmcid=best.pmcid,
        label=best.label,
        method="dhash",
        score=float(best_d),
        margin=float(runner_up - best_d),
        score_label=f"hamming {best_d}",
    )


def opencv_available() -> bool:
    try:
        import cv2  # noqa: F401
    except Exception:
        return False
    return True


def _decode(data: bytes):
    """The decoded image, or None when the bytes are not a readable image.

    None is the whole contract: every caller reads it as "could not look".
    `imdecode` returns None for most junk, but it RAISES for some -- zero
    bytes among them -- and a raise is a fourth outcome none of the verdicts
    can express. Narrow on purpose: OpenCV's own refusal is the recoverable
    case, anything else still fails loudly.
    """
    import cv2
    import numpy as np

    try:
        return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_GRAYSCALE)
    except cv2.error:
        return None


def by_orb(query_bytes: bytes, rows, image_root, descriptor_dir=None) -> Verdict:
    """Sub-image search: find the corpus figure this crop came out of.

    Scored by RANSAC INLIERS, not raw match counts. Raw counts do not
    discriminate -- measured on text-heavy inputs they ranked an unrelated
    document level with the truth (1.5x). Inliers separated the same cases by a
    median 38.9x, because spurious matches are not geometrically consistent
    with any single transform.
    """
    if not opencv_available():
        return CouldNotDecide(
            "opencv is not installed, so a cropped figure cannot be matched; "
            "install figcite[match] to enable it"
        )

    import cv2
    import numpy as np

    query = _decode(query_bytes)
    if query is None:
        return CouldNotDecide("the query image could not be decoded")

    orb = cv2.ORB.create(nfeatures=ORB_FEATURES)
    kq, dq = orb.detectAndCompute(query, None)
    if dq is None or len(kq) < MIN_KEYPOINTS:
        return CouldNotDecide(
            f"only {0 if dq is None else len(kq)} visual features in this image "
            f"(need {MIN_KEYPOINTS}); it is too smooth to identify"
        )

    bf = cv2.BFMatcher(cv2.NORM_HAMMING)
    scored = []
    for row in rows:
        d, pts = _target_features(row, image_root, descriptor_dir, orb)
        if d is None or pts is None or len(d) < 10:
            continue
        pairs = [p for p in bf.knnMatch(dq, d, k=2) if len(p) == 2]
        good = [m for m, s in pairs if m.distance < 0.75 * s.distance]
        inliers = 0
        if len(good) >= 8:
            src = np.asarray([kq[m.queryIdx].pt for m in good], dtype=np.float32).reshape(-1, 1, 2)
            dst = np.asarray([pts[m.trainIdx] for m in good], dtype=np.float32).reshape(-1, 1, 2)
            _, mask = cv2.findHomography(src, dst, cv2.RANSAC, 5.0)
            inliers = int(mask.sum()) if mask is not None else 0
        scored.append((inliers, row))

    if not scored:
        return CouldNotDecide("no corpus figure could be read for comparison")

    scored.sort(key=lambda t: t[0], reverse=True)
    best_n, best = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0
    if best_n < MIN_INLIERS:
        return NoMatch()
    margin = best_n / max(second, 1)
    if margin < MIN_MARGIN:
        return CouldNotDecide(
            f"the two best candidates are too close to call ({best_n} vs {second})"
        )
    return Match(
        doi=best.doi,
        pmcid=best.pmcid,
        label=best.label,
        method="orb",
        score=float(best_n),
        margin=float(margin),
        score_label=f"{best_n} inliers",
    )


def _target_features(row, image_root, descriptor_dir, orb):
    """(descriptors, keypoint_xy) for one corpus figure.

    Prefers the build-time cache and falls back to decoding the image, so a
    corpus built before opencv was installed still works once it is -- and so
    a missing cache entry degrades in speed, never in correctness.

    Returning `(None, None)` is this function's ONE way of saying "this row is
    unusable"; the caller skips such rows, and if every row is unusable
    `by_orb` returns CouldNotDecide. Every way a row can fail has to arrive
    there, or it escapes as an exception and the query gets no verdict at all
    -- neither Match, nor NoMatch, nor CouldNotDecide.
    """
    import cv2
    import numpy as np

    if descriptor_dir is not None:
        cached = Path(descriptor_dir) / (row.image_path + ".npz")
        if cached.exists():
            try:
                with np.load(str(cached)) as z:
                    return z["desc"], z["pts"]
            except Exception:
                pass  # a corrupt cache entry is a slow path, not a failure
    img = cv2.imread(str(Path(image_root) / row.image_path), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None, None
    try:
        kp, desc = orb.detectAndCompute(img, None)
    except cv2.error:
        # OpenCV REFUSES some decodable images rather than returning nothing
        # for them -- a 1x1 PNG raises out of `resize`, because the detector
        # needs a patch larger than the whole image. Found by this module's
        # own audit: one such figure anywhere in the corpus crashed the entire
        # query. Narrow on purpose: cv2's own refusal is the recoverable case,
        # and anything else (a MemoryError, a bad `orb`) still fails loudly.
        return None, None
    if desc is None or not kp:
        return None, None
    return desc, np.asarray([k.pt for k in kp], dtype=np.float32).reshape(-1, 2)
