"""`read_sidecar` on a sidecar saved with a UTF-8 byte order mark.

Windows PowerShell 5's `Set-Content -Encoding UTF8` and Notepad before 2019
save UTF-8 with a BOM. json rejects it ("Unexpected UTF-8 BOM"), and
`read_sidecar` answers None for JSON it cannot parse, so a sidecar someone
corrected by hand on Windows silently stopped existing.
"""

from __future__ import annotations

from pathlib import Path

from figcite.provenance import Record, read_sidecar, sidecar_path


def test_a_sidecar_saved_with_a_byte_order_mark_still_reads(tmp_path):
    img = tmp_path / "fig.png"
    rec = Record(citation="Müller et al. 2020", doi="10.1/x", confirmed=True)
    side = Path(sidecar_path(img))

    side.write_text(rec.to_json(), encoding="utf-8")
    assert read_sidecar(img) == rec  # positive control: no BOM

    side.write_text(rec.to_json(), encoding="utf-8-sig")
    assert side.read_bytes().startswith(b"\xef\xbb\xbf")
    assert read_sidecar(img) == rec


def test_a_sidecar_that_is_not_a_record_is_still_none(tmp_path):
    """The BOM is the only thing now forgiven: JSON that is not a record,
    with or without one, and a missing sidecar, are still no record."""
    img = tmp_path / "fig.png"
    side = Path(sidecar_path(img))
    assert read_sidecar(img) is None
    for text in ("[1, 2]", '{"doi": [null]}', "{not json"):
        for enc in ("utf-8", "utf-8-sig"):
            side.write_text(text, encoding=enc)
            assert read_sidecar(img) is None, (text, enc)
    side.write_bytes(b"\xef\xbb\xbf\xef\xbb\xbf{}")  # two marks: the second is data
    assert read_sidecar(img) is None
