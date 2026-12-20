"""`embed` refuses a record whose fields lost their types before it writes anything.

`Record.__post_init__` checks every field, but a dataclass lets a caller
assign `rec.authors = "Smith, J"` afterwards. `to_json` now checks again and
raises ValueError, which refuses the PNG branch before its save (the record is
serialised into the chunk first). The JPEG branch serialises nothing until
`write_sidecar`, after the new image has replaced `dst`: without a check up
front, the image was retagged and then the call raised, leaving a JPEG whose
sidecar was never updated.
"""

from __future__ import annotations

import pytest
from PIL import Image

from figcite.provenance import Record, embed, read_embedded, read_sidecar, sidecar_path


@pytest.mark.parametrize("ext", [".jpg", ".png"])
def test_embed_of_a_mutated_record_leaves_the_output_and_its_sidecar_untouched(tmp_path, ext):
    src = tmp_path / f"src{ext}"
    Image.new("RGB", (16, 16), (90, 30, 200)).save(src)

    # Positive control: a well-typed record is written and its sidecar reads back.
    ok_dst = tmp_path / f"ok{ext}"
    written = embed(src, ok_dst, Record(citation="Smith 2020", authors=["Smith, J"]))
    assert read_sidecar(ok_dst) == written
    assert read_embedded(ok_dst.read_bytes()).citation == "Smith 2020"

    dst = tmp_path / f"out{ext}"
    dst.write_bytes(b"the previous output")
    rec = Record(citation="Smith 2020")
    rec.authors = "Smith, J"  # a str where a list belongs, after __post_init__ ran
    with pytest.raises(ValueError) as e:
        embed(src, dst, rec)
    assert str(e.value) == "Record.authors must be a list of strings, not str: 'Smith, J'"
    assert dst.read_bytes() == b"the previous output"
    assert not (tmp_path / sidecar_path(dst.name)).exists()
