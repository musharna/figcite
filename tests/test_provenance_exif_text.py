"""The citation `read_embedded` recovers from a JPEG's EXIF ImageDescription,
however the software that wrote it typed the tag.

`embed` writes it as ASCII (TIFF type 2), which Pillow returns as `str`.
Other software writes BYTE (1) or UNDEFINED (7), which Pillow returns as
`bytes`; `str()` over those made the citation the Python literal
"b'M\\xc3\\xbcller 2020'", and the credits slide printed it.
"""

from __future__ import annotations

import io
import struct

import pytest
from PIL import Image

from figcite.provenance import EXIF_IMAGE_DESCRIPTION, read_embedded


def _jpeg_with_raw_exif(entry: bytes, payload: bytes = b"") -> bytes:
    """A JPEG whose EXIF IFD0 holds exactly one entry, built by hand so the
    tag type is the one given, not the one Pillow would choose."""
    tiff = b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", 1) + entry + b"\x00" * 4
    b = io.BytesIO()
    Image.effect_noise((40, 32), 60).convert("RGB").save(
        b, "JPEG", exif=b"Exif\x00\x00" + tiff + payload
    )
    return b.getvalue()


def _description(tagtype: int, payload: bytes) -> bytes:
    # The value lives after the 26 bytes of header + one-entry IFD.
    entry = struct.pack("<HHII", EXIF_IMAGE_DESCRIPTION, tagtype, len(payload), 26)
    return _jpeg_with_raw_exif(entry, payload)


@pytest.mark.parametrize("tagtype", [1, 7])
def test_an_exif_description_stored_as_bytes_reads_as_its_text(tagtype):
    payload = "Müller 2020".encode("utf-8")
    # Positive control: the ASCII-typed entry, as `embed` writes it.
    ascii_got = read_embedded(_description(2, payload + b"\x00"))
    assert ascii_got is not None and ascii_got.citation == "Müller 2020"

    blob = _description(tagtype, payload + b"\x00")
    assert isinstance(Image.open(io.BytesIO(blob)).getexif()[EXIF_IMAGE_DESCRIPTION], bytes)
    got = read_embedded(blob)
    assert got is not None
    assert got.citation == "Müller 2020"
    assert got.confirmed is False


def test_bytes_that_are_not_utf8_keep_the_latin1_reading():
    """The same fallback the ASCII path has: an 8-bit code page reads as latin-1."""
    got = read_embedded(_description(7, "Müller".encode("latin-1")))
    assert got is not None and got.citation == "Müller"


def test_an_exif_description_that_is_not_text_is_not_a_citation():
    """A SHORT-typed ImageDescription is a number: `str(5)` made "5" the
    recovered citation of a picture with no source."""
    entry = struct.pack("<HHIHH", EXIF_IMAGE_DESCRIPTION, 3, 1, 5, 0)
    blob = _jpeg_with_raw_exif(entry)
    assert Image.open(io.BytesIO(blob)).getexif().get(EXIF_IMAGE_DESCRIPTION) == 5
    assert read_embedded(blob) is None
    # Positive control: text in the same tag is still a citation.
    got = read_embedded(_description(2, b"Harris 2020\x00"))
    assert got is not None and got.citation == "Harris 2020"


def test_an_empty_bytes_description_is_no_citation():
    assert read_embedded(_description(7, b"\x00" * 6)) is None
