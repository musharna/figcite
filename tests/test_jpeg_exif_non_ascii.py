"""A JPEG's EXIF citation keeps its non-ASCII letters.

A JPEG cannot hold figcite's record, so `embed` writes the citation into
EXIF ImageDescription and Copyright, and `read_embedded` recovers it from
there when the sidecar and manifest are gone. Pillow encodes a `str` EXIF
value as ASCII with "replace", so `Müller` was written as `M?ller` and
`Gómez`, `Ökologie` and every en dash went the same way: the one copy of the
citation that travels inside the file was wrong, silently, for most
non-English author names (found while killing `embed`'s JPEG-arm survivors,
issue #19). The values are now written as UTF-8 and read back as UTF-8.
"""

from __future__ import annotations

from PIL import Image

from figcite.provenance import EXIF_COPYRIGHT, EXIF_IMAGE_DESCRIPTION, Record, embed, read_embedded

CITE = "Müller, Ö. & Gómez, J. (2020). Ökologie — Band 5: 1–9."


def _raw_exif(path) -> dict:
    """The bytes each tag holds on disk. Pillow decodes an EXIF ASCII value
    as latin-1, which maps each byte to one character, so encoding it back
    to latin-1 gives the stored bytes exactly."""
    with Image.open(path) as im:
        ex = im.getexif()
        return {k: ex[k].encode("latin-1") for k in (EXIF_IMAGE_DESCRIPTION, EXIF_COPYRIGHT)}


def test_a_non_ascii_citation_is_stored_as_utf8_and_recovered_whole(tmp_path):
    src = tmp_path / "in.jpg"
    Image.new("RGB", (24, 16), (200, 120, 40)).save(src, "JPEG")
    out = tmp_path / "out.jpg"

    embed(src, out, Record(citation=CITE, confirmed=True))

    assert _raw_exif(out) == {
        EXIF_IMAGE_DESCRIPTION: CITE.encode("utf-8"),
        EXIF_COPYRIGHT: CITE.encode("utf-8"),
    }
    back = read_embedded(out.read_bytes())
    assert back is not None
    assert back.citation == CITE


def test_an_ascii_citation_reads_exactly_as_before(tmp_path):
    """Positive control: ASCII is its own UTF-8, so the bytes of every JPEG
    figcite wrote before this change are the bytes it writes now."""
    src = tmp_path / "in.jpg"
    Image.new("RGB", (24, 16), (200, 120, 40)).save(src, "JPEG")
    out = tmp_path / "out.jpg"
    cite = "Ng, A. & Lu, B. (2020). Cells 1: 2-9."

    embed(src, out, Record(citation=cite, confirmed=True))

    assert _raw_exif(out) == {
        EXIF_IMAGE_DESCRIPTION: cite.encode("ascii"),
        EXIF_COPYRIGHT: cite.encode("ascii"),
    }
    back = read_embedded(out.read_bytes())
    assert back is not None and back.citation == cite


def test_a_description_that_is_not_utf8_is_read_as_latin1_not_refused(tmp_path):
    """A JPEG written by another program may hold a latin-1 description,
    which is not valid UTF-8 (`Caf\\xe9`). It is read as it reads today,
    as latin-1, rather than lost; and a UTF-8 one beside it reads as UTF-8."""
    latin = tmp_path / "latin.jpg"
    im = Image.new("RGB", (24, 16), (10, 20, 30))
    ex = im.getexif()
    ex[EXIF_IMAGE_DESCRIPTION] = b"Caf\xe9 (1999)"
    im.save(latin, "JPEG", exif=ex.tobytes())

    utf8 = tmp_path / "utf8.jpg"
    ex[EXIF_IMAGE_DESCRIPTION] = "Café (1999)".encode("utf-8")
    im.save(utf8, "JPEG", exif=ex.tobytes())

    got_latin = read_embedded(latin.read_bytes())
    got_utf8 = read_embedded(utf8.read_bytes())
    assert got_latin is not None and got_latin.citation == "Café (1999)"
    assert got_utf8 is not None and got_utf8.citation == "Café (1999)"
