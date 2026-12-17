"""`figcite.provenance`, function by function, compared whole.

The nightly mutation run (issue #19) left 91 of this module's 481 mutants
alive, because its tests asked whether a record came back and read one field
of it: whether a DOI was somewhere in the XMP packet, whether a JPEG's
citation contained a surname, whether a sidecar parsed. So no packet, no text
chunk's key, no EXIF value, no error message and no timestamp was compared,
and nothing ran in a process whose locale is not UTF-8.

Every test here compares the exact value: the string, the bytes or the record.
A test that asserts a refusal also asserts, in the same test, that a valid
input is accepted.
"""

from __future__ import annotations

import io
import json
import os
import time
from datetime import datetime, timezone

import pytest
from PIL import Image

from figcite import provenance as P


# ------------------------------------------------------------- now_stamps


# 2026-07-04 16:05:09.123456 UTC: summer, so New York is UTC-4, and a non-zero
# microsecond, so a stamp that kept it would be longer.
_SUMMER = datetime(2026, 7, 4, 16, 5, 9, 123456, tzinfo=timezone.utc)
# 2026-01-15 03:30:00.5 UTC: winter (UTC-5), and before midnight in New York,
# so the local stamp's DATE differs from the UTC one.
_WINTER = datetime(2026, 1, 15, 3, 30, 0, 500000, tzinfo=timezone.utc)


def _freeze(monkeypatch, instant):
    """Replace `provenance.datetime` with one whose clock reads `instant`.

    `now(tz)` behaves as the real one does: an aware time in `tz`, or with no
    `tz` a NAIVE time on the host's local clock. That last case is what a
    mutant asking for `datetime.now(None)` gets, so it must be modelled, not
    rejected: a stand-in that raised there would kill the mutant for a reason
    the real clock does not have.
    """

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return instant.astimezone().replace(tzinfo=None)
            return instant.astimezone(tz)

    monkeypatch.setattr(P, "datetime", Frozen)


@pytest.fixture
def host_in_tokyo(monkeypatch):
    """The host's own zone set to neither UTC nor New York.

    The local stamp is New York time by design, whatever the host's zone. On a
    host that is itself in New York (figcite's author's) or in UTC (CI), a
    stamp taken in the HOST's zone reads the same as one of the two, so the
    host is moved somewhere both would differ.
    """
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize(
    "instant,utc,local",
    [
        (_SUMMER, "2026-07-04T16:05:09+00:00", "2026-07-04T12:05:09-04:00"),
        (_WINTER, "2026-01-15T03:30:00+00:00", "2026-01-14T22:30:00-05:00"),
    ],
    ids=["summer-edt", "winter-est-previous-day"],
)
def test_now_stamps_are_utc_and_new_york_to_the_second(
    monkeypatch, host_in_tokyo, instant, utc, local
):
    """`datetime.now(None)` (a naive host-local time, no offset) and
    `astimezone(None)` (the HOST's zone, here +09:00, not New York's)
    both survived: nothing compared a stamp."""
    _freeze(monkeypatch, instant)

    assert P.now_stamps() == (utc, local)


def test_now_stamps_on_the_real_clock_name_one_instant_in_both_zones(host_in_tokyo):
    """Positive control on the real clock: the two stamps parse, carry their
    offsets, and name the same second."""
    before = datetime.now(timezone.utc).replace(microsecond=0)
    utc, local = P.now_stamps()
    after = datetime.now(timezone.utc)

    u = datetime.fromisoformat(utc)
    loc = datetime.fromisoformat(local)
    assert u.utcoffset().total_seconds() == 0
    assert loc.utcoffset() == u.astimezone(P.LOCAL_TZ).utcoffset()
    assert loc.utcoffset().total_seconds() in (-4 * 3600, -5 * 3600)
    assert u == loc
    assert before <= u <= after
    assert u.microsecond == 0 and len(utc) == len("2026-07-04T16:05:09+00:00")


# ---------------------------------------------------------- Record.to_json


def test_to_json_is_sorted_and_keeps_non_ascii_text_as_itself():
    """`ensure_ascii=True` (or None, or dropped) and `sort_keys=False` (or
    None, or dropped) all survived: no test read the text.

    This text IS the sidecar file and the PNG's `figcite` chunk, byte for byte,
    so its form is a file format: keys sorted at every depth (the nested
    `source_detail` was handed over b-before-a), and `Gómez` written as itself,
    not as `G\\u00f3mez`, which a person opening the sidecar cannot read.
    """
    rec = P.Record(
        doi="10.1234/ü",
        authors=["Gómez, A", "Ng, B"],
        year=2020,
        source_detail={"b": 1, "a": "é"},
        confirmed=True,
    )

    assert rec.to_json() == (
        '{"adapted_from": null, "authors": ["Gómez, A", "Ng, B"], '
        '"captured_local": "", "captured_utc": "", "citation": "", '
        '"confirmed": true, "container": "", "dhash": "", "dismissed": "", '
        '"doi": "10.1234/ü", "license_url": null, "note": "", '
        '"retracted": false, "reuse": "unknown", "sha256": "", '
        '"short_cite": "", "source_detail": {"a": "é", "b": 1}, '
        '"source_kind": "unknown", "title": "", "url": null, "year": 2020}'
    )
    # ...and it is a record: it reads back as the one written.
    assert P.Record.from_dict(json.loads(rec.to_json())) == rec


# ------------------------------------------------------ Record.__post_init__


def test_a_field_of_the_wrong_type_is_refused_by_name_type_and_value():
    """The message's type name survived being read off `None` instead of the
    value (`not NoneType`), because the tests matched a word of it.

    The message is what a person reads when a sidecar or PNG chunk is
    refused, so it names the field, what it wants, what it got and the value,
    cut at 60 characters of its repr.
    """
    with pytest.raises(ValueError) as e:
        P.Record(doi=["10.1/x"])
    assert str(e.value) == "Record.doi must be a string or null, not list: ['10.1/x']"

    with pytest.raises(ValueError) as e:
        P.Record(year=True)
    assert str(e.value) == "Record.year must be an integer or null, not bool: True"

    with pytest.raises(ValueError) as e:
        P.Record(title=7 * 10**70)
    assert str(e.value) == ("Record.title must be a string, not int: " + repr(7 * 10**70)[:60])

    # Positive control: the same fields with values of their own types.
    rec = P.Record(doi="10.1/x", year=2020, title="T")
    assert (rec.doi, rec.year, rec.title) == ("10.1/x", 2020, "T")


# ---------------------------------------------------------- Record.from_dict


def test_from_dict_refuses_a_non_object_by_its_type_and_reads_an_object():
    """`not {type(None).__name__}` survived: the message was matched by a
    word. JSON that parses to a list or a string is not a record, and the
    message says which it was."""
    with pytest.raises(ValueError) as e:
        P.Record.from_dict(["doi", "10.1/x"])
    assert str(e.value) == "a record must be a JSON object, not list"

    with pytest.raises(ValueError) as e:
        P.Record.from_dict("10.1/x")
    assert str(e.value) == "a record must be a JSON object, not str"

    # Positive control: an object reads, an unknown key is dropped, and a
    # null in a field with no null form takes that field's default.
    got = P.Record.from_dict({"doi": "10.1/x", "title": None, "extra": 1, "url": None})
    assert got == P.Record(doi="10.1/x")


# ------------------------------------------------------ Record.context_line

_TITLE = "A" * 70 + "B" + "C" * 9  # 80 characters; the 71st is the B
_PAGE = "https://example.org/" + "p" * 70 + "XYZ"  # 93; the 91st is the X


def test_context_line_cuts_the_window_title_at_70_and_the_address_at_90():
    """`title[:71]` and `url[:91]` survived: every title and address in the
    tests was shorter than its cut."""
    rec = P.Record(
        source_detail={
            "clipboard_capture": {
                "process": "firefox.exe",
                "title": "  " + _TITLE + "  ",
                "captured_local": "2026-07-04T12:05:09-04:00",
            },
            "url": _PAGE,
            "pdf": "paper.pdf",
        }
    )

    assert rec.context_line() == (
        "captured from firefox.exe"
        ' — window: "' + "A" * 70 + '"'
        " — https://example.org/" + "p" * 70 + " — pdf: paper.pdf"
        " — 2026-07-04 12:05:09"
    )


def test_context_line_keeps_a_title_and_address_that_fit_whole():
    """Positive control for the cuts: a 70-character title and a 90-character
    address are kept to their last character."""
    title, page = "A" * 70, _PAGE[:90]
    rec = P.Record(
        url=page,
        source_detail={"clipboard_capture": {"title": title}, "app": "Snipping Tool"},
    )

    assert rec.context_line() == ('captured from Snipping Tool — window: "' + title + '" — ' + page)


# ----------------------------------------------------------- Record.display


def test_display_with_no_citation_shows_the_capture_context():
    """`ctx = None` and `if ctx and False` survived: no test displayed a
    record that had context but no citation, so "no citation resolved" was
    never read. It is the line a person sees for most unresolved captures."""
    rec = P.Record(source_detail={"app": "Snipping Tool"})

    assert rec.display() == "no citation resolved (captured from Snipping Tool)  [UNCONFIRMED]"
    # Positive control: with neither a citation nor any context, the line
    # says so, rather than printing an empty pair of brackets.
    assert P.Record().display() == "(no citation)  [UNCONFIRMED]"
    # ...and a citation, when there is one, is what is shown.
    assert P.Record(citation="Ng (2020).", confirmed=True).display() == "Ng (2020)."


# ------------------------------------------------------------- dhash_bytes


def _stripes(period: int, w: int = 90, h: int = 40) -> bytes:
    im = Image.new("L", (w, h))
    im.putdata([255 if (x // period) % 2 else 0 for _y in range(h) for x in range(w)])
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "PNG")
    return buf.getvalue()


def test_dhash_of_fine_stripes_is_the_lanczos_hash():
    """`resize(..., None)` and `resize(...)` (Pillow's default filter,
    bicubic) survived: every test image was flat or a ramp, which every
    filter shrinks alike.

    Stripes 7 pixels wide, shrunk from 90 to 9 columns, alias differently
    under each filter: bicubic gives 3333333333333333, 24 bits from the
    Lanczos hash. Every dhash in an existing manifest and corpus was made
    with Lanczos, so a hash made any other way stops matching them.
    """
    assert P.dhash_bytes(_stripes(7)) == "5151515151515151"
    # The same picture hashed the same way again: the value is the picture's.
    assert P.dhash_bytes(_stripes(7)) == "5151515151515151"
    # Positive control that the stripes are what is read: another width
    # hashes to another value.
    assert P.dhash_bytes(_stripes(6)) == "4141414141414141"


# ------------------------------------------------------------- _xmp_packet

_XMP_HEAD = (
    '<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>'
    '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
    '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
    '<rdf:Description rdf:about="" '
    'xmlns:dc="http://purl.org/dc/elements/1.1/" '
    'xmlns:xmpRights="http://ns.adobe.com/xap/1.0/rights/">'
)
_XMP_TAIL = '</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>'


def _xmp_body(source, rights, title, statement):
    return (
        f"<dc:source>{source}</dc:source>"
        f"<dc:rights><rdf:Alt><rdf:li xml:lang='x-default'>{rights}</rdf:li></rdf:Alt></dc:rights>"
        f"<dc:title><rdf:Alt><rdf:li xml:lang='x-default'>{title}</rdf:li></rdf:Alt></dc:title>"
        f"<xmpRights:WebStatement>{statement}</xmpRights:WebStatement>"
    )


_RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
_DC = "{http://purl.org/dc/elements/1.1/}"
_XR = "{http://ns.adobe.com/xap/1.0/rights/}"


def _xmp_fields(packet: str) -> dict:
    """What an XMP reader gets out of the packet: parsed as XML, read by
    namespace. The wrapper is the XMP spec's: `<?xpacket begin=BOM id=...?>`,
    `x:xmpmeta`, `rdf:RDF`, `rdf:Description`."""
    from defusedxml import ElementTree as ET

    root = ET.fromstring(packet)
    assert root.tag == "{adobe:ns:meta/}xmpmeta"
    (rdf,) = list(root)
    assert rdf.tag == _RDF + "RDF"
    (desc,) = list(rdf)
    assert desc.tag == _RDF + "Description" and desc.get(_RDF + "about") == ""
    alt = _RDF + "Alt/" + _RDF + "li"
    return {
        "source": desc.findtext(_DC + "source"),
        "rights": desc.findtext(_DC + "rights/" + alt),
        "title": desc.findtext(_DC + "title/" + alt),
        "statement": desc.findtext(_XR + "WebStatement"),
    }


def test_xmp_packet_whole_for_a_record_with_every_field_and_markup_in_each():
    """34 of `_xmp_packet`'s 51 mutants survived: the tests asked whether a
    DOI and a licence host were SOMEWHERE in the packet, so no tag, namespace,
    packet id, escape, or the citation and title themselves (`esc(None)`)
    was read.

    Each value carries `&`, `<` and `>`, so each escape is needed, and in
    order: escaping `&` after `<` would turn `&lt;` into `&amp;lt;`.
    """
    rec = P.Record(
        doi="10.1002/a<b>&c",
        url="https://ignored.example/page",
        citation="Ng & Lu (2020). <i>Cells</i> > 1.",
        title="Size > 1 & < 2",
        license_url="https://l.example/?a=1&b=2",
    )

    packet = P._xmp_packet(rec)

    assert packet == (
        _XMP_HEAD
        + _xmp_body(
            "https://doi.org/10.1002/a&lt;b&gt;&amp;c",
            "Ng &amp; Lu (2020). &lt;i&gt;Cells&lt;/i&gt; &gt; 1.",
            "Size &gt; 1 &amp; &lt; 2",
            "https://l.example/?a=1&amp;b=2",
        )
        + _XMP_TAIL
    )
    # ...and an XML parser reads each value back as it was given.
    assert _xmp_fields(packet) == {
        "source": "https://doi.org/10.1002/a<b>&c",
        "rights": "Ng & Lu (2020). <i>Cells</i> > 1.",
        "title": "Size > 1 & < 2",
        "statement": "https://l.example/?a=1&b=2",
    }


def test_xmp_packet_takes_the_page_address_when_there_is_no_doi():
    """`rec.doi_url or rec.url and ''` survived: no packet was made for a
    record with an address and no DOI, the usual web snip."""
    rec = P.Record(url="https://example.org/fig?id=1&v=2", citation="C", title="T")

    packet = P._xmp_packet(rec)

    assert packet == (
        _XMP_HEAD + _xmp_body("https://example.org/fig?id=1&amp;v=2", "C", "T", "") + _XMP_TAIL
    )
    assert _xmp_fields(packet)["source"] == "https://example.org/fig?id=1&v=2"


def test_xmp_packet_of_a_bare_record_leaves_every_value_empty():
    """`s or "XXXX"`, `or 'XXXX'` on the source and on the licence survived:
    no packet was made for a record missing them, so what fills an absent
    value was never read. It is nothing."""
    packet = P._xmp_packet(P.Record())

    assert packet == _XMP_HEAD + _xmp_body("", "", "", "") + _XMP_TAIL
    assert _xmp_fields(packet) == {"source": "", "rights": "", "title": "", "statement": ""}


# ------------------------------------------------------------------- embed


def _src(tmp_path, name, fmt, color=(40, 90, 140), size=(24, 16)):
    p = tmp_path / name
    Image.new("RGB", size, color).save(p, fmt)
    return p


def _chunks(path):
    with Image.open(path) as im:
        return dict(im.text)


def _exif(path):
    with Image.open(path) as im:
        ex = im.getexif()
        return {k: ex.get(k) for k in (P.EXIF_IMAGE_DESCRIPTION, P.EXIF_COPYRIGHT)}


def _hashes_and_sidecar_name_the_output(rec, out):
    blob = out.read_bytes()
    assert (rec.sha256, rec.dhash) == (P.sha256_bytes(blob), P.dhash_bytes(blob))
    sidecar = out.parent / (out.name + ".figcite.json")
    assert sidecar.read_bytes() == rec.to_json().encode("utf-8")


def test_embed_png_writes_each_text_chunk_under_its_own_key(tmp_path):
    """`"XXCopyrightXX"`, `"copyright"`, `"COPYRIGHT"` and the same three for
    `"Title"` survived: the tests read the `figcite` and `Source` chunks
    only. `Copyright` and `Title` are the keys other programs show (the PNG
    spec's predefined keywords), so a key in another case is a chunk nothing
    reads.
    """
    rec = P.Record(
        doi="10.1002/x.1",
        url="https://example.org/a",
        citation="Ng & Lu (2020). Cells 1: 2.",
        title="Cells <and> things",
        license_url="https://creativecommons.org/licenses/by/4.0/",
        confirmed=True,
    )
    as_handed = rec.to_json()
    packet = P._xmp_packet(rec)
    out = tmp_path / "out.png"

    got = P.embed(_src(tmp_path, "in.png", "PNG"), out, rec)

    assert got is rec
    assert _chunks(out) == {
        "figcite": as_handed,
        "Source": "https://doi.org/10.1002/x.1",
        "Copyright": "Ng & Lu (2020). Cells 1: 2.",
        "Title": "Cells <and> things",
        "XML:com.adobe.xmp": packet,
    }
    # Pillow's own XMP reader parses the packet the file carries.
    with Image.open(out) as im:
        desc = im.getxmp()["xmpmeta"]["RDF"]["Description"]
    assert desc["source"] == "https://doi.org/10.1002/x.1"
    assert desc["title"]["Alt"]["li"]["text"] == "Cells <and> things"
    _hashes_and_sidecar_name_the_output(rec, out)


def test_embed_png_writes_no_copyright_or_title_chunk_it_has_no_value_for(tmp_path):
    """Positive control for the keys above: absent values write no chunk."""
    rec = P.Record(url="https://example.org/a")
    out = tmp_path / "bare.png"

    P.embed(_src(tmp_path, "in.png", "PNG"), out, rec)

    assert sorted(_chunks(out)) == ["Source", "XML:com.adobe.xmp", "figcite"]


_LONG = ("Author A, Author B, " * 60)[:950]  # 950 ASCII characters


def _jpeg_tables(quality):
    buf = io.BytesIO()
    Image.new("RGB", (24, 16), (40, 90, 140)).save(buf, "JPEG", quality=quality)
    with Image.open(buf) as im:
        return im.quantization


def test_embed_jpeg_writes_the_citation_cut_at_900_at_quality_95_without_subsampling(tmp_path):
    """`[:901]` on both EXIF values, `citation and ""` for the copyright,
    `quality` dropped or 96, and `subsampling` dropped or 1 all survived: the
    JPEG test read whether the citation CONTAINED a surname.

    Quality 95 with no chroma subsampling is what keeps a figure's thin
    coloured lines and small text legible; Pillow's default is 75 with 4:2:0.
    """
    from PIL import JpegImagePlugin

    rec = P.Record(citation=_LONG, short_cite="A et al. 2020", confirmed=True)
    out = tmp_path / "out.jpg"

    got = P.embed(_src(tmp_path, "in.jpg", "JPEG"), out, rec)

    assert got is rec
    assert _exif(out) == {
        P.EXIF_IMAGE_DESCRIPTION: _LONG[:900],
        P.EXIF_COPYRIGHT: _LONG[:900],
    }
    with Image.open(out) as im:
        assert im.format == "JPEG"
        assert JpegImagePlugin.get_sampling(im) == 0
        assert im.quantization == _jpeg_tables(95)
    # The tables tell the qualities apart, so the comparison above can fail.
    assert _jpeg_tables(95) != _jpeg_tables(96)
    _hashes_and_sidecar_name_the_output(rec, out)


def test_embed_jpeg_with_only_a_short_cite_describes_it_and_claims_no_copyright(tmp_path):
    """`citation or "XXXX"` for the copyright survived: every JPEG under test
    had a citation. With only a short cite, the description is the short
    cite and the copyright is empty, not invented."""
    rec = P.Record(short_cite="Ng et al. 2020")
    out = tmp_path / "short.jpeg"

    P.embed(_src(tmp_path, "in.bmp", "BMP"), out, rec)

    assert _exif(out) == {P.EXIF_IMAGE_DESCRIPTION: "Ng et al. 2020", P.EXIF_COPYRIGHT: ""}
    _hashes_and_sidecar_name_the_output(rec, out)


# ------------------------------------------------------------- embed_image


def _palette(transparent: bool) -> Image.Image:
    im = Image.new("P", (12, 12), 1)
    im.putpalette([0, 0, 0, 200, 30, 30] + [0] * 762)
    if transparent:
        im.info["transparency"] = 0
    return im


@pytest.mark.parametrize(
    "make,mode",
    [
        (lambda: Image.new("RGB", (12, 12), (1, 2, 3)), "RGB"),
        (lambda: Image.new("L", (12, 12), 9), "RGB"),
        (lambda: _palette(transparent=False), "RGB"),
        (lambda: Image.new("RGBA", (12, 12), (1, 2, 3, 0)), "RGBA"),
        (lambda: Image.new("RGBa", (12, 12), (1, 2, 3, 0)), "RGBA"),
        (lambda: Image.new("LA", (12, 12), (9, 0)), "RGBA"),
        (lambda: _palette(transparent=True), "RGBA"),
    ],
    ids=["rgb", "grey", "palette", "rgba", "rgba-premultiplied", "grey-alpha", "palette-key"],
)
def test_embed_image_writes_rgba_only_for_an_image_with_transparency(tmp_path, make, mode):
    """`convert(None)` survived: nothing read the mode of the PNG written.
    An image is written as RGBA when it has an alpha band (upper- or
    lower-case: `RGBa` is premultiplied) or a transparent palette index,
    and as RGB otherwise."""
    dst = str(tmp_path / "out.png")

    rec = P.embed_image(make(), dst, P.Record(citation="C"))

    with Image.open(dst) as im:
        assert im.mode == mode
    assert P.read_embedded(open(dst, "rb").read()) == rec


def test_embed_image_stages_its_png_beside_the_destination_and_removes_it(tmp_path, monkeypatch):
    """`dst + "XX.tmp.pngXX"` and `dst + ".TMP.PNG"` survived: nothing saw
    where the intermediate PNG went. It goes beside the destination, on the
    same disk and in a folder the caller chose (never the shared /tmp), and
    is gone afterwards, whether or not embedding succeeds. The final image is
    encoded in memory and replaces `dst` whole (tests/test_provenance_atomic_writes.py)."""
    saved = []
    real_save = Image.Image.save

    def spy(self, fp, format=None, **kw):
        saved.append((str(fp) if isinstance(fp, (str, os.PathLike)) else "<memory>", format))
        return real_save(self, fp, format, **kw)

    monkeypatch.setattr(Image.Image, "save", spy)
    dst = str(tmp_path / "out.png")

    P.embed_image(Image.new("RGB", (12, 12)), dst, P.Record(citation="C"))

    assert saved == [(dst + ".tmp.png", "PNG"), ("<memory>", "PNG")]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out.png", "out.png.figcite.json"]

    # A failing embed removes it too: the record cannot be written.
    saved.clear()
    bad = P.Record(citation="C")
    bad.to_json = None  # type: ignore[method-assign]
    with pytest.raises(TypeError):
        P.embed_image(Image.new("RGB", (12, 12)), str(tmp_path / "bad.png"), bad)
    assert saved == [(str(tmp_path / "bad.png.tmp.png"), "PNG")]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out.png", "out.png.figcite.json"]


# ----------------------------------------------------------- read_embedded


def _png_with(chunk: str | None, description: str | None) -> bytes:
    from PIL import PngImagePlugin

    im = Image.new("RGB", (24, 16), (40, 90, 140))
    meta = PngImagePlugin.PngInfo()
    if chunk is not None:
        meta.add_text(P.TEXT_KEY, chunk)
    ex = im.getexif()
    if description is not None:
        ex[P.EXIF_IMAGE_DESCRIPTION] = description
    buf = io.BytesIO()
    im.save(buf, "PNG", pnginfo=meta, exif=ex.tobytes())
    return buf.getvalue()


def _recovered(citation: str, blob: bytes) -> P.Record:
    return P.Record(
        citation=citation,
        confirmed=False,
        note="recovered from JPEG EXIF; full record not embeddable in JPEG",
        sha256=P.sha256_bytes(blob),
        dhash=P.dhash_bytes(blob),
    )


def test_read_embedded_recovers_a_jpeg_citation_as_an_unconfirmed_record_of_its_bytes(tmp_path):
    """The note's wording and the record's hashes (`r.sha256 = None`,
    `r.dhash = None`) survived: the JPEG test read the citation, the flag and
    the word JPEG. The hashes are what lets the recovered record be matched
    to the file and to its re-encoded copies."""
    src = tmp_path / "in.jpg"
    Image.new("RGB", (24, 16), (200, 120, 40)).save(src, "JPEG")
    out = tmp_path / "out.jpg"
    P.embed(src, out, P.Record(citation="Ng (2020). Cells 1: 2.", confirmed=True))
    blob = out.read_bytes()

    assert P.read_embedded(blob) == _recovered("Ng (2020). Cells 1: 2.", blob)


@pytest.mark.parametrize(
    "chunk",
    ['{"doi": "10.1/x"', '{"doi": ["10.1/x"]}', '["not", "a", "record"]'],
    ids=["not-json", "wrong-type", "not-an-object"],
)
def test_read_embedded_falls_back_past_a_figcite_chunk_that_is_not_a_record(chunk):
    """`r = ""` in place of `r = None` after a chunk that does not parse
    survived (the next line then reads `"".sha256` and raises): no test
    embedded a broken chunk. A chunk that is not a record is no record, so
    the EXIF description, when there is one, is read instead."""
    with_desc = _png_with(chunk, "Ng (2020).")
    without = _png_with(chunk, None)

    assert P.read_embedded(with_desc) == _recovered("Ng (2020).", with_desc)
    assert P.read_embedded(without) is None
    # Positive control: a chunk that IS a record is read, and wins over EXIF.
    good = _png_with('{"doi": "10.1/x"}', "Ng (2020).")
    expected = P.Record(doi="10.1/x", sha256=P.sha256_bytes(good), dhash=P.dhash_bytes(good))
    assert P.read_embedded(good) == expected


# ------------------------------------------------- write_sidecar / read_sidecar

_SIDECAR_DRIVER = r"""
import json, locale, sys
from figcite import provenance as P

mode, path = sys.argv[1], sys.argv[2]
if mode == "write":
    P.write_sidecar(path, P.Record.from_dict(json.loads(sys.argv[3])))
    got = None
else:
    r = P.read_sidecar(path)
    got = None if r is None else json.loads(r.to_json())
print(json.dumps({
    "encoding": locale.getpreferredencoding(False),
    "utf8_mode": sys.flags.utf8_mode,
    "record": got,
}))
"""


def _sidecar_under_ascii_locale(*args: str) -> dict:
    """Run the driver against this checkout's `figcite` (under mutmut, the
    mutated copy, with the same mutant active) in a C locale with UTF-8 mode
    off: the locale a Windows code page or a bare container gives."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    env = {k: v for k, v in os.environ.items() if not k.startswith(("LC_", "PYTHON"))}
    env.update(
        LANG="C",
        LC_ALL="C",
        PYTHONUTF8="0",
        PYTHONCOERCECLOCALE="0",
        PYTHONPATH=str(Path(P.__file__).resolve().parents[1]),
    )
    # The timeout is only a hang guard; the driver touches no network.
    done = subprocess.run(
        [sys.executable, "-c", _SIDECAR_DRIVER, *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, f"the driver failed:\n{done.stderr}"
    out = json.loads(done.stdout)
    # The control that this ran where it matters.
    assert out["utf8_mode"] == 0
    assert "utf" not in out["encoding"].lower().replace("-", ""), out["encoding"]
    return out


_ACCENTED = P.Record(
    doi="10.1234/x",
    citation="Gómez, J. & Müller, Ö. (2020). Ökologie — 5: 1–9.",
    authors=["Gómez, J", "Müller, Ö"],
    confirmed=True,
)


def test_write_sidecar_writes_utf8_whatever_the_locale(tmp_path):
    """`encoding=None` and no encoding survived: every test ran in a UTF-8
    process. In a C locale they write the locale's encoding, which cannot
    hold `ó`: the write raises, and a JPEG's only full record is lost.

    Written there, the file is the record's JSON in UTF-8, byte for byte,
    and it reads back here.
    """
    image = tmp_path / "fig.jpg"
    expected = _ACCENTED.to_json().encode("utf-8")

    # In this process (which mutmut traces), the same call and bytes.
    assert P.write_sidecar(image, _ACCENTED) == str(image) + ".figcite.json"
    assert (tmp_path / "fig.jpg.figcite.json").read_bytes() == expected
    (tmp_path / "fig.jpg.figcite.json").unlink()

    out = _sidecar_under_ascii_locale("write", str(image), json.dumps(json.loads(expected)))
    assert out["record"] is None
    assert (tmp_path / "fig.jpg.figcite.json").read_bytes() == expected
    assert P.read_sidecar(image) == _ACCENTED


def test_read_sidecar_reads_utf8_whatever_the_locale(tmp_path):
    """`encoding=None` and no encoding survived. In a C locale they decode
    the UTF-8 file as ASCII, fail, and the failure is read as "no sidecar":
    the record is silently not found.

    Positive control in the same test: a missing sidecar and one that is
    not a record both read as None in both processes, and a present one
    reads as itself in both.
    """
    image = tmp_path / "fig.png"
    P.write_sidecar(image, _ACCENTED)
    absent = tmp_path / "absent.png"
    broken = tmp_path / "broken.png"
    (tmp_path / "broken.png.figcite.json").write_text('{"doi": [1]}', encoding="utf-8")

    assert P.read_sidecar(image) == _ACCENTED
    assert P.read_sidecar(absent) is None
    assert P.read_sidecar(broken) is None

    there = json.loads(_ACCENTED.to_json())
    assert _sidecar_under_ascii_locale("read", str(image))["record"] == there
    assert _sidecar_under_ascii_locale("read", str(absent))["record"] is None
    assert _sidecar_under_ascii_locale("read", str(broken))["record"] is None
