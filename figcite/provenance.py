"""Provenance records: the thing that travels with an image.

Storage strategy, most durable last:
  1. embedded in the image bytes (PNG tEXt/iTXt-XMP, JPEG EXIF)
  2. a sidecar <image>.figcite.json next to the file
  3. the central manifest, keyed by sha256 AND by a perceptual dhash

Layer 1 dies if anything re-encodes the image (clipboard paste, PowerPoint's
"Compress Pictures"). Layer 3 is what survives that, which is why the dhash
fallback exists.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import stat
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Optional, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PIL import Image, PngImagePlugin

TEXT_KEY = "figcite"
XMP_KEY = "XML:com.adobe.xmp"


def _capture_zone() -> Optional[ZoneInfo]:
    """The zone `captured_local` is written in; None means this machine's own.

    `ZoneInfo(...)` ran at import, and Windows Python ships no time zone
    database -- zoneinfo finds one only through the `tzdata` package, which
    figcite does not depend on -- so `import figcite` raised
    ZoneInfoNotFoundError there, though the README says everything but the
    clipboard watcher runs anywhere. Without the database the stamp is in
    the machine's zone, which `astimezone(None)` gives with no database at
    all; the stamp carries its UTC offset either way.
    """
    try:
        return ZoneInfo("America/New_York")
    except ZoneInfoNotFoundError:
        return None


LOCAL_TZ = _capture_zone()

# EXIF tags used for JPEG (JPEG cannot hold the full record; it gets the
# human-readable cite only, and the full record lives in the sidecar/manifest).
EXIF_IMAGE_DESCRIPTION = 0x010E
EXIF_COPYRIGHT = 0x8298


def now_stamps() -> tuple[str, str]:
    u = datetime.now(timezone.utc)
    return u.isoformat(timespec="seconds"), u.astimezone(LOCAL_TZ).isoformat(timespec="seconds")


@dataclass
class Record:
    """Everything known about where one image came from."""

    sha256: str = ""
    dhash: str = ""
    doi: Optional[str] = None
    url: Optional[str] = None
    citation: str = ""  # full formatted citation
    short_cite: str = ""  # "Harris et al. 2020"
    authors: list[str] = field(default_factory=list)
    year: Optional[int] = None
    title: str = ""
    container: str = ""
    license_url: Optional[str] = None
    reuse: str = "unknown"  # see crossref.classify_reuse
    retracted: bool = False
    adapted_from: Optional[str] = None  # DOI of an upstream figure source
    source_kind: str = "unknown"  # clipboard|pdf-crop|generated|download|manual
    source_detail: dict[str, Any] = field(default_factory=dict)
    captured_utc: str = ""
    captured_local: str = ""
    confirmed: bool = False  # False => a machine guessed this; never auto-cite it
    # Why this capture is resolved as NOT attributable; "" means it is not
    # dismissed. A reason rather than a bool, because a dismissal with no
    # stated reason is indistinguishable from a mistake six months later.
    # Deliberately NOT a form of `confirmed`: a dismissed record carries no
    # citation and must never read as sourced.
    dismissed: str = ""
    note: str = ""

    def to_json(self) -> str:
        """The record as one line of JSON that `from_dict` reads back as this record.

        The fields are checked again here: a dataclass lets anyone assign
        `rec.year = "2020"` after `__post_init__` ran, and that record was
        written -- to the manifest, a sidecar, a PNG chunk -- and then dropped
        by `from_dict` on every read, so it was lost without a word. Raising
        ValueError here refuses it before anything is written.

        Text stays raw (ensure_ascii=False) except a lone surrogate, which
        `json.loads` makes of an unpaired `\\ud835` escape and which UTF-8
        cannot encode: written raw, every UTF-8 write of the line raised.
        It is written as the same escape, which reads back as the same text.

        A high surrogate directly followed by a low one, as two characters,
        has no such form: escaped, `json.loads` joins the two escapes into the
        one character they encode (`"\\ud83d\\ude00"` reads back as one emoji),
        and raw, UTF-8 cannot hold them. No JSON reads back as that text, so
        it raises ValueError rather than write a different record. `json.loads`
        never makes such a pair, so text read from JSON never holds one.
        """
        self._check_types()
        text = json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)
        pair = _SPLIT_PAIR.search(text)
        if pair:
            raise ValueError(
                f"Record holds the surrogates {pair.group()!a} as two characters, which "
                "JSON reads back as the one character they encode: refusing to write it"
            )
        return _LONE_SURROGATE.sub(lambda m: f"\\u{ord(m.group()):04x}", text)

    def __post_init__(self) -> None:
        self._check_types()

    def _check_types(self) -> None:
        # A Record is the type every renderer trusts: `cite_key` splits
        # `authors[0]`, `display` concatenates `url`, `context_line` slices
        # `captured_local`. The annotations promised those types and nothing
        # enforced them, so a sidecar or PNG chunk holding `"doi": [null]`
        # reached `.lower()` and crashed there (issue #11, items 3/4/7/8/9).
        # Checking where the object is made and again where it is written is
        # what lets every consumer keep trusting its annotations instead of
        # each re-checking them.
        for name, (ok, want) in _FIELD_TYPES.items():
            v = getattr(self, name)
            if not ok(v):
                raise ValueError(f"Record.{name} must be {want}, not {type(v).__name__}: {v!r:.60}")

    @classmethod
    def from_dict(cls, d: dict) -> "Record":
        """Build a Record from parsed JSON -- a sidecar, a manifest line, a PNG chunk.

        That JSON was not necessarily written by figcite, so it is checked:
        a value of the wrong type raises ValueError (via __post_init__), the
        same outcome as JSON that does not parse. Every caller reading
        untrusted input already treats that as "no record here".

        JSON null in a field that has no None form reads as the field being
        absent and takes the default, because null is how JSON says "no
        value" -- and a manifest line written with one must not vanish from
        the store over it.
        """
        if not isinstance(d, dict):
            raise ValueError(f"a record must be a JSON object, not {type(d).__name__}")
        known = cls.__dataclass_fields__
        kwargs: dict[str, Any] = {
            k: v
            for k, v in d.items()
            if k in known and not (v is None and not _FIELD_TYPES[k][0](None))
        }
        return cls(**kwargs)

    @property
    def doi_url(self) -> Optional[str]:
        return f"https://doi.org/{self.doi}" if self.doi else None

    def context_line(self) -> str:
        """Where this image was captured from, regardless of whether a DOI resolved.

        This is an observation -- what app was in front, what the window said,
        when -- so it is safe to show even when no citation could be established.
        "At least some track" is the point: a capture with no DOI still knows it
        came from Firefox showing a particular page at a particular minute.
        """
        # `source_detail` is free-form by design (dict[str, Any]: each capture
        # path files what it knows), so __post_init__ can only promise it is a
        # dict. The keys read here are this method's own assumption about its
        # shape, and a value of another type means "not the thing I read",
        # not a crash (issue #11: `{"clipboard_capture": 1}` raised here).
        d = self.source_detail
        cap = d.get("clipboard_capture")
        cap = cap if isinstance(cap, dict) else {}
        bits = []
        app = _text(cap.get("process")) or _text(d.get("app"))
        if app:
            bits.append(f"captured from {app}")
        title = _text(cap.get("title")).strip()
        if title:
            bits.append(f'window: "{title[:70]}"')
        url = _text(d.get("url")) or self.url
        if url and not (self.doi and url.endswith(self.doi)):
            bits.append(url[:90])
        pdf = _text(d.get("pdf"))
        if pdf:
            bits.append(f"pdf: {pdf}")
        when = _text(cap.get("captured_local")) or self.captured_local
        if when:
            bits.append(when[:19].replace("T", " "))
        return " — ".join(bits)

    def display(self) -> str:
        """One-line human form, honest about unconfirmed guesses."""
        base = self.citation or self.short_cite or self.url or ""
        if not base:
            ctx = self.context_line()
            base = f"no citation resolved ({ctx})" if ctx else "(no citation)"
        if self.doi and self.doi not in base:
            base = f"{base} https://doi.org/{self.doi}"
        if self.adapted_from:
            base += f" [figure adapted from https://doi.org/{self.adapted_from}]"
        if self.retracted:
            base = "RETRACTED — " + base
        if not self.confirmed:
            base += "  [UNCONFIRMED]"
        return base


_LONE_SURROGATE = re.compile(r"[\ud800-\udfff]")
_SPLIT_PAIR = re.compile(r"[\ud800-\udbff][\udc00-\udfff]")

# The characters XML 1.0 cannot hold, escaped or not: C0 controls but tab,
# LF and CR; surrogates; U+FFFE and U+FFFF. The same set as `deck._NOT_XML`,
# which imports this module and so cannot be imported here.
_NOT_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _text(v: Any) -> str:
    """A free-form value as text when it IS text, else ''."""
    return v if isinstance(v, str) else ""


def _str(v: Any) -> bool:
    return isinstance(v, str)


def _opt_str(v: Any) -> bool:
    return v is None or isinstance(v, str)


def _opt_int(v: Any) -> bool:
    # bool is an int subclass; `"year": true` is not a year.
    return v is None or (isinstance(v, int) and not isinstance(v, bool))


def _bool(v: Any) -> bool:
    return isinstance(v, bool)


def _str_list(v: Any) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def _dict(v: Any) -> bool:
    return isinstance(v, dict)


# field -> (accepts value?, what it wants). One entry per Record field; the
# check below makes a new field without an entry fail at import, not pass
# unvalidated.
_FIELD_TYPES: dict[str, tuple[Any, str]] = {
    "sha256": (_str, "a string"),
    "dhash": (_str, "a string"),
    "doi": (_opt_str, "a string or null"),
    "url": (_opt_str, "a string or null"),
    "citation": (_str, "a string"),
    "short_cite": (_str, "a string"),
    "authors": (_str_list, "a list of strings"),
    "year": (_opt_int, "an integer or null"),
    "title": (_str, "a string"),
    "container": (_str, "a string"),
    "license_url": (_opt_str, "a string or null"),
    "reuse": (_str, "a string"),
    "retracted": (_bool, "true or false"),
    "adapted_from": (_opt_str, "a string or null"),
    "source_kind": (_str, "a string"),
    "source_detail": (_dict, "an object"),
    "captured_utc": (_str, "a string"),
    "captured_local": (_str, "a string"),
    "confirmed": (_bool, "true or false"),
    "dismissed": (_str, "a string"),
    "note": (_str, "a string"),
}
if set(_FIELD_TYPES) != set(Record.__dataclass_fields__):
    raise RuntimeError(
        "provenance._FIELD_TYPES and Record's fields disagree: "
        f"{sorted(set(_FIELD_TYPES) ^ set(Record.__dataclass_fields__))}"
    )


# ---------------------------------------------------------------- hashing


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(path: str | os.PathLike) -> str:
    with open(path, "rb") as fh:
        return sha256_bytes(fh.read())


def dhash_bytes(b: bytes, size: int = 8) -> str:
    """Difference hash: survives re-encoding and mild rescaling.

    Pure-PIL so there is no imagehash dependency. Returns hex, always
    ceil(size * size / 4) digits: the width was `size * size // 4`, which
    rounds down, so at an odd size a hash whose top bit was set came out one
    digit longer than one whose was not, and `hamming` calls hashes of
    different lengths incomparable. At the default size 8 nothing changes.
    """
    im = Image.open(io.BytesIO(b)).convert("L").resize((size + 1, size), Image.Resampling.LANCZOS)
    px = im.tobytes()  # mode "L" => one byte per pixel, row-major
    bits = []
    for row in range(size):
        for col in range(size):
            left = px[row * (size + 1) + col]
            right = px[row * (size + 1) + col + 1]
            bits.append("1" if left > right else "0")
    return f"{int(''.join(bits), 2):0{(size * size + 3) // 4}x}"


_HEX = frozenset("0123456789abcdefABCDEF")


def hamming(a: str, b: str) -> int:
    """Bit distance between two dhashes; 999 when they cannot be compared.

    "Cannot be compared" was checked as empty-or-different-length only, so an
    equal-length non-hex value (a hand-edited `dhash`) reached `int(x, 16)`
    and raised (issue #11, item 5). A hash is comparable when it is hex, and
    that is now the test -- by character set, not by `int()` succeeding,
    because `int()` also accepts "0x", "_" and surrounding whitespace.
    """
    if not a or not b or len(a) != len(b) or not (_HEX.issuperset(a) and _HEX.issuperset(b)):
        return 999
    return bin(int(a, 16) ^ int(b, 16)).count("1")


# ---------------------------------------------------------------- embedding


def _xmp_packet(rec: Record) -> str:
    def esc(s: str) -> str:
        # A character XML cannot hold reads as a space, as `deck._xml_text`
        # reads it: Office pastes a soft line break as U+000B, and one left
        # raw made the whole packet -- DOI and licence too -- not XML.
        s = _NOT_XML.sub(" ", s or "")
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    return (
        '<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:xmpRights="http://ns.adobe.com/xap/1.0/rights/">'
        f"<dc:source>{esc(rec.doi_url or rec.url or '')}</dc:source>"
        f"<dc:rights><rdf:Alt><rdf:li xml:lang='x-default'>{esc(rec.citation)}</rdf:li></rdf:Alt></dc:rights>"
        f"<dc:title><rdf:Alt><rdf:li xml:lang='x-default'>{esc(rec.title)}</rdf:li></rdf:Alt></dc:title>"
        f"<xmpRights:WebStatement>{esc(rec.license_url or '')}</xmpRights:WebStatement>"
        '</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>'
    )


def embed(src: str | os.PathLike, dst: str | os.PathLike, rec: Record) -> Record:
    """Write the record into the image file. Returns rec with sha/dhash of the OUTPUT.

    The image is encoded in memory and then replaces `dst` whole: Pillow
    opens its output for writing before it encodes, so a save that failed
    (a mode the format cannot hold) left whatever was at `dst` -- the source
    itself, when `-o` names it -- as zero bytes.

    A record `to_json` refuses (a field no longer of its type, text JSON
    cannot read back as itself) raises ValueError before either file is
    touched: a JPEG's sidecar is serialised only after the image is written,
    so the record is serialised once here first.
    """
    rec.to_json()  # raises before any file is touched; the sidecar re-serialises
    dst = str(dst)
    out = io.BytesIO()
    with Image.open(src) as im:
        fmt = (im.format or "").upper()
        if fmt == "PNG" or dst.lower().endswith(".png"):
            meta = PngImagePlugin.PngInfo()
            meta.add_text(TEXT_KEY, rec.to_json())
            if rec.doi_url or rec.url:
                meta.add_text("Source", rec.doi_url or rec.url or "")
            if rec.citation:
                meta.add_text("Copyright", rec.citation)
            if rec.title:
                meta.add_text("Title", rec.title)
            meta.add_itxt(XMP_KEY, _xmp_packet(rec))
            _storable(im, "PNG").save(out, "PNG", pnginfo=meta)
        elif fmt in ("JPEG", "JPG") or dst.lower().endswith((".jpg", ".jpeg")):
            exif = im.getexif()
            # As UTF-8 bytes: Pillow writes a `str` EXIF value as ASCII with
            # "replace", so `Müller` was stored as `M?ller`. Cut by characters
            # first, so the cut never splits a character's bytes.
            exif[EXIF_IMAGE_DESCRIPTION] = (rec.citation or rec.short_cite)[:900].encode("utf-8")
            exif[EXIF_COPYRIGHT] = (rec.citation or "")[:900].encode("utf-8")
            _storable(im, "JPEG").save(out, "JPEG", exif=exif.tobytes(), quality=95, subsampling=0)
        else:
            # Anything else gets converted to PNG so it can carry metadata at all.
            dst = os.path.splitext(dst)[0] + ".png"
            return embed_image(im, dst, rec)

    blob = out.getvalue()
    _replace_with(dst, blob)
    rec.sha256 = sha256_bytes(blob)
    rec.dhash = dhash_bytes(blob)
    write_sidecar(dst, rec)
    return rec


# The modes Pillow's writer for each format stores as they are: its
# PngImagePlugin._OUTMODES and JpegImagePlugin.RAWMODE, less the bit-packed
# raw modes no opened image has. tests/test_provenance_target_modes.py saves
# each one through Pillow, so a Pillow that drops one fails there.
_WRITES = {
    "PNG": frozenset({"1", "L", "LA", "I;16", "I;16B", "P", "RGB", "RGBA"}),
    "JPEG": frozenset({"1", "L", "RGB", "RGBX", "CMYK", "YCbCr"}),
}


def _has_alpha(im: Image.Image) -> bool:
    # A palette image's transparent index ("transparency") is alpha too.
    return any(b in ("A", "a") for b in im.getbands()) or "transparency" in im.info


def _storable(im: Image.Image, fmt: str) -> Image.Image:
    """`im` in a mode the `fmt` writer stores, converted only without loss of what it shows.

    `embed` saved the source's mode unchanged, so `figcite tag fig.gif -o
    out.jpg` (palette into JPEG) or a print figure's CMYK JPEG bound for a
    .png name crashed in Pillow with "cannot write mode P as JPEG". Two
    conversions would change what the figure shows, and are refused with
    the reason instead: dropping alpha into JPEG (which is what turned
    transparent figures black in `embed_image`), and squeezing more than 8
    bits a channel into 8, which Pillow does by clipping -- a 16-bit
    micrograph reads as a white square.
    """
    if im.mode in _WRITES[fmt]:
        return im
    alpha = _has_alpha(im)
    if fmt == "JPEG" and alpha:
        raise OSError(
            f"cannot store a {im.mode} image with transparency as JPEG, which has no "
            "alpha channel: give the output a .png name"
        )
    if im.mode.startswith(("I", "F")):
        # One band, so one (min, max) pair; Pillow types it for every mode at once.
        lo, hi = cast(tuple[float, float], im.getextrema())
        if fmt == "PNG" and im.mode == "I" and 0 <= lo and hi <= 0xFFFF:
            return im.convert("I;16")
        raise OSError(
            f"cannot store a {im.mode} image as {fmt} without clipping its values "
            "to 8 bits: convert it to an 8-bit (or, for PNG, 16-bit) image first"
        )
    return im.convert("RGBA" if alpha else "RGB")


def embed_image(im: Image.Image, dst: str, rec: Record) -> Record:
    tmp = dst + ".tmp.png"
    # PNG holds alpha, so keep it: converting a transparent WebP or TIFF to
    # RGB turned its background opaque black.
    im.convert("RGBA" if _has_alpha(im) else "RGB").save(tmp, "PNG")
    try:
        return embed(tmp, dst, rec)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def read_embedded(blob: bytes) -> Optional[Record]:
    """Pull a record back out of raw image bytes, if one is in there."""
    try:
        im = Image.open(io.BytesIO(blob))
        # INSIDE the try: a PNG's `.text` decodes the whole image to reach
        # chunks after IDAT, so a header that opens fine over a corrupt or
        # truncated pixel stream raised OSError here, uncaught (issue #11,
        # item 6). Bytes that do not decode hold no record we can stand on.
        txt = getattr(im, "text", None) or {}
    except Exception:
        return None
    if TEXT_KEY in txt:
        try:
            r = Record.from_dict(json.loads(txt[TEXT_KEY]))
        except Exception:
            r = None
        if r is not None:
            # The record was serialised into this file BEFORE the file's final
            # bytes existed, so the embedded copy cannot carry its own hashes.
            # The reader has the bytes, so the record it returns names them --
            # exactly as the JPEG branch below already does.
            return _identified(r, blob)
    # JPEG fallback: only the human-readable cite is recoverable from EXIF.
    try:
        exif = im.getexif()
    except Exception:
        exif = {}
    desc = _exif_text(exif.get(EXIF_IMAGE_DESCRIPTION)) if exif else ""
    if desc:
        r = Record(
            citation=desc,
            confirmed=False,
            note="recovered from JPEG EXIF; full record not embeddable in JPEG",
        )
        return _identified(r, blob)
    return None


def _identified(r: Record, blob: bytes) -> Optional[Record]:
    """`r` named by the hashes of the bytes it was read from; None if they do not decode.

    A JPEG's EXIF sits in its header, so it reads back from a file whose
    scan data is cut short -- and `dhash_bytes`, which decodes the pixels,
    then raised OSError out of a function whose callers (`deck.match_picture`,
    `pdfdeck.match_image`) were promised a Record or None, ending a whole
    audit over one damaged picture. A PNG's text is read by decoding the file
    (see above), so that branch never got this far. Both now give the same
    answer: bytes that do not decode hold no record we can stand on.
    """
    try:
        r.dhash = dhash_bytes(blob)
    except Exception:
        return None
    r.sha256 = sha256_bytes(blob)
    return r


def _exif_text(v: Any) -> str:
    """An EXIF ASCII value as the text it was written as.

    Pillow decodes the value's bytes as latin-1, one character per byte, so
    `encode("latin-1")` gives back exactly the stored bytes. `embed` stores
    UTF-8, as most programs that write EXIF do; bytes that are not valid
    UTF-8 were written in some 8-bit code page and keep Pillow's latin-1
    reading.

    Software that writes the tag as BYTE or UNDEFINED rather than ASCII gets
    it back from Pillow as `bytes`, and `str()` of those made the citation
    the Python literal "b'M\\xc3\\xbcller'". They are the stored bytes
    themselves, so they take the same reading, less the NUL terminator an
    ASCII value would have had stripped. Any other value (a number written
    as SHORT) is not text, and is no citation: "".
    """
    if isinstance(v, bytes):
        s = v.decode("latin-1").rstrip("\x00")
    elif isinstance(v, str):
        s = v
    else:
        return ""
    try:
        return s.encode("latin-1").decode("utf-8")
    except UnicodeError:
        return s


def sidecar_path(image_path: str | os.PathLike) -> str:
    return str(image_path) + ".figcite.json"


def write_sidecar(image_path: str | os.PathLike, rec: Record) -> str:
    """Write `rec` beside the image, replacing any sidecar there whole.

    The record is serialised before the file is touched: `source_detail` is
    free-form, and a value json cannot encode raised AFTER `open(p, "w")` had
    already truncated the previous sidecar, so the image was left with no
    record at all.
    """
    p = sidecar_path(image_path)
    _replace_with(p, rec.to_json().encode("utf-8"))
    return p


def _replace_with(path: str, data: bytes) -> None:
    """Make the file at `path` hold `data`, or leave it as it was.

    Written to a fresh file in the same directory, then renamed over `path`,
    which is atomic on one filesystem; a failure at any step removes the
    temporary file and leaves `path` untouched.

    Truncating in place kept the file's inode, so a retag left its owner,
    group and permission bits alone, and wrote through a symlink. A rename
    gives the path a new inode, so all of that is carried across: the link
    is resolved first, and the owner, group and bits are copied from the
    file being replaced (`_keep_owner` says what happens when the owner
    cannot be kept).
    """
    path = os.path.realpath(path)
    tmp = os.path.join(
        os.path.dirname(os.path.abspath(path)),
        f".{os.path.basename(path)}.{secrets.token_hex(6)}.tmp",
    )
    try:
        old: Optional[os.stat_result] = os.stat(path)
    except FileNotFoundError:
        old = None
    try:
        with open(tmp, "xb") as fh:
            fh.write(data)
        if old is not None:
            # Owner first: chown can clear the set-id bits that chmod restores.
            _keep_owner(tmp, old)
            os.chmod(tmp, stat.S_IMODE(old.st_mode))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass
        raise


def _keep_owner(tmp: str, old: os.stat_result) -> None:
    """Give `tmp` the owner and group of the file it is about to replace, where allowed.

    Setting another user's owner needs root (CAP_CHOWN); without it the
    group alone is kept if the writer belongs to it, and otherwise the file
    is the writer's, as every new file is. That last case is a deliberate
    choice, not a failure: refusing the write would make a file someone else
    created impossible to retag, and the content is what the retag is for.
    Windows has no POSIX owner to carry (`os.chown` does not exist there).
    """
    chown = getattr(os, "chown", None)
    if chown is None:
        return
    for uid, gid in ((old.st_uid, old.st_gid), (-1, old.st_gid)):
        try:
            chown(tmp, uid, gid)
            return
        except OSError:  # EPERM, or a filesystem with no owners (WSL's drvfs)
            continue


def read_sidecar(image_path: str | os.PathLike) -> Optional[Record]:
    p = sidecar_path(image_path)
    if not os.path.exists(p):
        return None
    try:
        # "utf-8-sig" also reads a file that opens with a byte order mark,
        # as Windows PowerShell 5 and older Notepad save UTF-8. json rejects
        # the mark ("Unexpected UTF-8 BOM"), and that read as no sidecar:
        # a hand-corrected record silently stopped existing.
        with open(p, encoding="utf-8-sig") as fh:
            return Record.from_dict(json.load(fh))
    except Exception:
        return None
