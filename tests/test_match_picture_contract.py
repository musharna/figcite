"""`deck.match_picture`: the whole answer on every route, through a real deck.

Issue #19: 16 of its mutants survived the nightly run. Its tests reached two
of its five routes (embedded metadata, a SUPPLIED manifest's sha256) and
looked at a field or two of what came back, so nothing observed:

  * the perceptual route at all -- what it returns, that the copy is marked
    unconfirmed, the note it appends, the label carrying the distance, or the
    hash it hands `store.find_similar`;
  * the default distance (6) or that `fuzzy_distance` reaches the lookup;
  * a call that names no manifest, the call `audit`'s callers outside this
    module would make, which must read the store;
  * the exact label for bytes that are not an image.

Every picture here is read back out of a saved .pptx by python-pptx, so the
blob is the one a real deck holds, and the store is the real manifest file
(conftest gives each test its own). The perceptual distance is set exactly by
filing a record whose `dhash` is the deck picture's own hash with chosen bits
flipped, so a boundary is a boundary and not whatever a re-encode produced;
one test also re-encodes a figure for real, through `audit`.

That the perceptual answer is a COPY cannot be seen through the real store:
`store.all_records()` parses a fresh `Record` from the manifest file on every
call, so the object `match_picture` is handed is already nobody else's, and
marking it unconfirmed in place would change nothing anyone holds. The copy
is what keeps a library record intact once something hands back one it keeps
(a cache, an in-memory manifest), so it is observed through a stand-in for
`store.find_similar`, bound to its real signature, that returns one object
and keeps it.
"""

from __future__ import annotations

import inspect
import io
import random
from dataclasses import asdict

from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches

from figcite import deck, store
from figcite.corpus import can_compare_dhash
from figcite.provenance import Record, dhash_bytes, embed, hamming, read_embedded, sha256_bytes

DOI = "10.3390/horticulturae6040087"
CITE = "Shiragaki et al. (2020). Horticulturae 6: 87."
NOTE_TAIL = "the deck's copy was re-encoded]"


def _figure(path, seed=0):
    """Textured, so its dhash is neither all zeros nor all ones."""
    im = Image.new("RGB", (120, 90))
    for x in range(120):
        for y in range(90):
            v = (x * (37 + seed) + y * 101) % 256
            im.putpixel((x, y), (v, (v + 90) % 256, 140))
    im.save(path)
    return path


def _shapes(path, seed=1, size=(400, 300)):
    """Flat shapes on a pale ground: what a JPEG re-encode barely moves."""
    rng = random.Random(seed)
    im = Image.new("RGB", size, (250, 250, 248))
    d = ImageDraw.Draw(im)
    for _ in range(24):
        x0, y0 = rng.randrange(size[0] - 60), rng.randrange(size[1] - 60)
        w, h = rng.randrange(20, 80), rng.randrange(15, 60)
        col = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        (d.rectangle if rng.random() < 0.5 else d.ellipse)([x0, y0, x0 + w, y0 + h], fill=col)
    im.save(path)
    return path


def _picture_from_saved_deck(tmp_path, img, name="d.pptx"):
    """The Picture shape python-pptx reads back out of a saved file."""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(str(img), Inches(1), Inches(1), width=Inches(3))
    path = tmp_path / name
    prs.save(str(path))
    (pic,) = [sh for sh in Presentation(str(path)).slides[0].shapes if deck._tag(sh) == "pic"]
    return pic


def _flip(dh: str, k: int) -> str:
    """`dh` with its k lowest bits inverted: exactly hamming k away."""
    out = f"{int(dh, 16) ^ ((1 << k) - 1):0{len(dh)}x}"
    assert hamming(dh, out) == k and can_compare_dhash(out), (dh, out, k)
    return out


def _library_record(dh: str, note: str = "") -> Record:
    """A confirmed record for a library copy the deck does not hold byte-for-byte."""
    return Record(
        sha256="ab" * 32,
        dhash=dh,
        doi=DOI,
        citation=CITE,
        short_cite="Shiragaki et al. 2020",
        authors=["Shiragaki, K."],
        year=2020,
        title="A figure",
        container="Horticulturae",
        license_url="https://creativecommons.org/licenses/by/4.0/",
        reuse="open",
        source_kind="pdf-crop",
        source_detail={"page": 3},
        captured_utc="2020-01-01T00:00:00Z",
        confirmed=True,
        note=note,
    )


def _plain_picture(tmp_path):
    """A picture with no embedded record, and its library hash."""
    img = _figure(tmp_path / "fig.png")
    pic = _picture_from_saved_deck(tmp_path, img)
    assert pic.image.blob == img.read_bytes()  # python-pptx keeps the bytes as given
    return pic, dhash_bytes(pic.image.blob)


def test_a_perceptual_match_is_returned_as_an_unconfirmed_copy_with_its_distance(tmp_path):
    """Kills the whole perceptual route through the real store: the hash
    handed to the lookup (19, 24), the lookup itself (23), `confirmed =
    False` (32, 33) and the note (34, 35). Mutants 28-31 (`rec, dist = None`,
    `fuzzy = None`, `from_dict(None)`, `asdict(None)`) raise TypeError on
    this route, so any call that reaches it kills them; that the answer is a
    copy is the next test's."""
    pic, dh = _plain_picture(tmp_path)
    stored = _library_record(_flip(dh, 3), note="cropped from fig. 2")
    store.put(stored)

    got, how = deck.match_picture(pic, store.all_records())

    assert how == "manifest-dhash(d=3)"
    assert asdict(got) == {
        **asdict(stored),
        "confirmed": False,
        "note": (
            "cropped from fig. 2 [matched perceptually, hamming=3; the deck's copy was re-encoded]"
        ),
    }


def test_the_perceptual_answer_is_a_copy_and_the_lookups_record_is_left_alone(
    tmp_path, monkeypatch
):
    """Without `Record.from_dict(asdict(rec))` (`fuzzy = rec`), the record the
    lookup holds is marked unconfirmed and gets the note appended in place,
    so the library's own entry reads as a guess from then on. The stand-in
    keeps the one object it returns, which the real store does not, and is
    bound to `find_similar`'s real signature, so it also pins what the
    matcher hands it: this picture's hash, the distance asked for, and the
    manifest it was given (not the store, which the matcher was not handed)."""
    pic, dh = _plain_picture(tmp_path)
    held = _library_record(_flip(dh, 2), note="cropped from fig. 2")
    before = asdict(held)
    calls = []
    real = inspect.signature(store.find_similar)

    def find_similar(*args, **kwargs):
        bound = real.bind(*args, **kwargs)
        bound.apply_defaults()
        calls.append(dict(bound.arguments))
        return held, 2

    monkeypatch.setattr(store, "find_similar", find_similar)

    got, how = deck.match_picture(pic, {}, fuzzy_distance=4)

    assert calls == [{"dh": dh, "max_distance": 4, "manifest": {}}]
    assert how == "manifest-dhash(d=2)"
    assert got is not held
    assert asdict(got) == {
        **before,
        "confirmed": False,
        "note": (
            "cropped from fig. 2 [matched perceptually, hamming=2; the deck's copy was re-encoded]"
        ),
    }
    assert asdict(held) == before, "the lookup's own record was changed in place"


def test_a_perceptual_match_on_a_record_with_no_note_has_no_leading_space(tmp_path):
    """The note is stripped: an empty note yields the bracket alone."""
    pic, dh = _plain_picture(tmp_path)
    store.put(_library_record(_flip(dh, 1)))

    got, how = deck.match_picture(pic, store.all_records())

    assert how == "manifest-dhash(d=1)"
    assert got.note == "[matched perceptually, hamming=1; the deck's copy was re-encoded]"
    assert got.confirmed is False


def test_the_default_distance_is_six(tmp_path):
    """`fuzzy_distance: int = 6` survived `-> 7` (mutant 1): no test called
    the matcher with its default at a distance of 6 or 7. Six still matches
    (the positive control); seven is refused."""
    pic, dh = _plain_picture(tmp_path)

    store.put(_library_record(_flip(dh, 7)))
    assert deck.match_picture(pic, store.all_records()) == (None, "no match")

    # Same sha256, so the newer line replaces the seven-away record.
    store.put(_library_record(_flip(dh, 6)))
    got, how = deck.match_picture(pic, store.all_records())
    assert how == "manifest-dhash(d=6)"
    assert got.doi == DOI and got.confirmed is False


def test_the_distance_asked_for_is_the_distance_used(tmp_path):
    """`find_similar(dh, max_distance=fuzzy_distance)` survived dropping the
    keyword (mutant 27), because only the default, which equals the lookup's
    own default, was ever passed. Asked for 7 a record seven away matches;
    asked for 2 a record three away does not."""
    pic, dh = _plain_picture(tmp_path)

    store.put(_library_record(_flip(dh, 7)))
    got, how = deck.match_picture(pic, store.all_records(), fuzzy_distance=7)
    assert how == "manifest-dhash(d=7)"
    assert got.doi == DOI

    store.put(_library_record(_flip(dh, 3)))
    assert deck.match_picture(pic, store.all_records(), fuzzy_distance=2) == (None, "no match")
    got, how = deck.match_picture(pic, store.all_records(), fuzzy_distance=3)
    assert how == "manifest-dhash(d=3)"


def test_with_no_manifest_named_the_store_is_read(tmp_path):
    """`store.all_records() if manifest is None else manifest` survived
    `(manifest is None) and False` (mutant 11): every caller passed a
    manifest, so none saw a call without one die on `sha in None`."""
    pic, dh = _plain_picture(tmp_path)
    exact = Record(
        sha256=sha256_bytes(pic.image.blob),
        dhash=dh,
        doi=DOI,
        citation=CITE,
        short_cite="Shiragaki et al. 2020",
        source_kind="pdf-crop",
        confirmed=True,
    )
    store.put(exact)

    got, how = deck.match_picture(pic)

    assert how == "manifest-sha256"
    assert asdict(got) == asdict(exact)


def test_bytes_that_are_not_an_image_are_reported_as_unhashable(tmp_path):
    """The label survived case and padding mutants (21, 22): its test looked
    for a substring. Positive control in the same test: a real picture with
    nothing on file gets the plain "no match"."""

    class _NotAnImage:
        class image:
            blob = b"this is not an image at all"

    assert deck.match_picture(_NotAnImage(), {}) == (
        None,
        "no match (image could not be hashed)",
    )

    pic, _ = _plain_picture(tmp_path)
    assert deck.match_picture(pic, {}) == (None, "no match")


def test_a_really_re_encoded_figure_is_matched_by_audit(tmp_path):
    """The perceptual route end to end, with no hash set by hand: a figure is
    filed, then put in a deck re-encoded (other bytes, no embedded record,
    the same pixels), and `audit` reports the filed record, unconfirmed, at
    distance 0. Lossless on purpose: a JPEG's distance depends on the libjpeg
    build, and the lossy distances are set exactly in the tests above."""
    raw = _shapes(tmp_path / "raw.png")
    filed = embed(
        raw,
        tmp_path / "filed.png",
        Record(doi=DOI, citation=CITE, short_cite="S 2020", confirmed=True, source_kind="pdf-crop"),
    )
    store.put(filed)

    buf = io.BytesIO()
    Image.open(tmp_path / "filed.png").convert("RGB").save(buf, "BMP")
    copy = tmp_path / "reencoded.bmp"
    copy.write_bytes(buf.getvalue())
    assert sha256_bytes(copy.read_bytes()) != filed.sha256  # not the filed bytes
    assert read_embedded(copy.read_bytes()) is None  # nothing embedded to find

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(str(copy), Inches(1), Inches(1), width=Inches(3))
    path = tmp_path / "re.pptx"
    prs.save(str(path))

    (row,) = deck.audit(path)["rows"]

    assert row["matched_by"] == "manifest-dhash(d=0)"
    assert asdict(row["record"]) == {
        **asdict(filed),
        "confirmed": False,
        "note": f"[matched perceptually, hamming=0; {NOTE_TAIL}",
    }
