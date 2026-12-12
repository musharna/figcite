"""Task D: does a source record embedded in the image file survive the trip?

figcite writes its record into PNG text chunks (layer 1 of three). C2PA
Content Credentials (c2pa-python, the CAI's reference library) is the
standard for the same job: a signed manifest embedded in the file. Both are
given the same figures and the same handling, and read back afterwards.

For c2pa a throwaway CA and signing certificate are generated in memory for
each run, so the signature verifies but the credential is "untrusted" -- as it
would be for anyone not on the C2PA trust list. No timestamp authority and no
remote manifest are configured.

figcite's records are read back through `deck.match_picture` on a real .pptx
written by python-pptx, i.e. the path `figcite audit` takes, with an empty
manifest so only the embedded layer can answer. Its manifest-hash fallback
(layer 3) is measured separately, in Task C.
"""

from __future__ import annotations

import datetime
import io
import json
import struct
import time
import zlib
from pathlib import Path
from statistics import median
from typing import Callable, Optional

from PIL import Image

from image_tasks import _jpeg, _open, _pdf_roundtrip, _png, _scale

REPO = Path(__file__).resolve().parent.parent


# --------------------------------------------------------------- PNG chunks


def _chunks(png: bytes) -> list[tuple[bytes, bytes]]:
    assert png[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    out, i = [], 8
    while i < len(png):
        (n,) = struct.unpack(">I", png[i : i + 4])
        out.append((png[i + 4 : i + 8], png[i + 8 : i + 8 + n]))
        i += 12 + n
    return out


def _assemble(chunks: list[tuple[bytes, bytes]]) -> bytes:
    body = b"".join(
        struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
        for t, d in chunks
    )
    return b"\x89PNG\r\n\x1a\n" + body


def transplant(donor: bytes, pixels: bytes) -> bytes:
    """`pixels`' image with every ancillary chunk of `donor` (its metadata)."""
    meta = [(t, d) for t, d in _chunks(donor) if t[:1].islower()]
    base = [(t, d) for t, d in _chunks(pixels) if not t[:1].islower()]
    ihdr, rest = base[0], base[1:]
    return _assemble([ihdr, *meta, *rest])


# ------------------------------------------------------------------ figcite


def figcite_embed(png: bytes, doi: str, work: Path) -> bytes:
    from figcite.provenance import Record, embed

    src, dst = work / "src.png", work / "out.png"
    src.write_bytes(png)
    embed(src, dst, Record(doi=doi, citation=f"Example (2020) doi:{doi}", confirmed=True))
    return dst.read_bytes()


def _pptx_roundtrip(blob: bytes) -> bytes:
    """Insert into a slide with python-pptx, save, reopen, read the picture back."""
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(io.BytesIO(blob), Inches(1), Inches(1), width=Inches(4))
    buf = io.BytesIO()
    prs.save(buf)
    pic = Presentation(io.BytesIO(buf.getvalue())).slides[0].shapes[0]
    return pic.image.blob


def figcite_read(blob: bytes) -> tuple[Optional[str], str]:
    """(doi, how) through the same call `figcite audit` makes per picture."""
    from pptx import Presentation
    from pptx.util import Inches

    from figcite.deck import match_picture

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    pic = slide.shapes.add_picture(io.BytesIO(blob), Inches(1), Inches(1), width=Inches(4))
    rec, how = match_picture(pic, manifest={})
    return (rec.doi if rec else None), how


# --------------------------------------------------------------------- c2pa


def _c2pa_signer():
    import c2pa
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    def name(cn):
        return x509.Name(
            [
                x509.NameAttribute(NameOID.COMMON_NAME, cn),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "bench"),
            ]
        )

    def usage(ca: bool):
        return x509.KeyUsage(
            digital_signature=True,
            content_commitment=False,
            key_encipherment=False,
            data_encipherment=False,
            key_agreement=False,
            key_cert_sign=ca,
            crl_sign=ca,
            encipher_only=False,
            decipher_only=False,
        )

    now = datetime.datetime.now(datetime.timezone.utc)
    span = (now - datetime.timedelta(days=1), now + datetime.timedelta(days=7))
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca = (
        x509.CertificateBuilder()
        .subject_name(name("bench CA"))
        .issuer_name(name("bench CA"))
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(span[0])
        .not_valid_after(span[1])
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(usage(True), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    leaf = (
        x509.CertificateBuilder()
        .subject_name(name("bench signer"))
        .issuer_name(ca.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(span[0])
        .not_valid_after(span[1])
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(usage(False), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.EMAIL_PROTECTION]), critical=False
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    chain = leaf.public_bytes(pem) + ca.public_bytes(pem)
    pk = key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return c2pa.Signer.from_info(c2pa.C2paSignerInfo(b"es256", chain, pk, None))


def c2pa_embed(png: bytes, doi: str, signer) -> bytes:
    import c2pa

    manifest = {
        "claim_generator_info": [{"name": "figcite-bench", "version": "0"}],
        "title": "figure.png",
        "assertions": [
            {
                "label": "c2pa.actions",
                "data": {
                    "actions": [
                        {
                            "action": "c2pa.created",
                            "digitalSourceType": "http://cv.iptc.org/newscodes/digitalsourcetype/digitalCapture",
                        }
                    ]
                },
            },
            {"label": "org.figcite-bench.citation", "data": {"doi": doi}},
        ],
    }
    out = io.BytesIO()
    c2pa.Builder(json.dumps(manifest)).sign(signer, "image/png", io.BytesIO(png), out)
    return out.getvalue()


def c2pa_read(blob: bytes) -> tuple[Optional[str], str]:
    import c2pa

    fmt = "image/png" if blob[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
    try:
        r = c2pa.Reader(fmt, io.BytesIO(blob))
        j = json.loads(r.json())
    except Exception as e:
        return None, type(e).__name__.lstrip("_")
    state = j.get("validation_state", "?")
    codes = sorted({s.get("code", "") for s in j.get("validation_status", []) or []})
    doi = None
    active = j.get("manifests", {}).get(j.get("active_manifest", ""), {})
    for a in active.get("assertions", []):
        if a.get("label") == "org.figcite-bench.citation":
            doi = a.get("data", {}).get("doi")
    return doi, f"{state}: {', '.join(codes)}"


# ---------------------------------------------------------------- the task

HANDLING: dict[str, Callable[[bytes], bytes]] = {
    "file copied unchanged": lambda b: b,
    "inserted into .pptx (python-pptx), saved, extracted": _pptx_roundtrip,
    "re-saved as PNG (pixels re-encoded)": lambda b: _png(_open(b)),
    "JPEG q90": lambda b: _jpeg(_open(b), 90),
    "downscaled 50%": lambda b: _png(_scale(_open(b), 0.5)),
    "PDF export, re-rasterised 96dpi": _pdf_roundtrip,
}


def run_provenance(work: Path) -> dict:
    import skimage

    data = Path(skimage.__file__).parent / "data"
    figs = {
        "capsicum (repo)": _png(_open((REPO / "demo" / "capsicum-traits.png").read_bytes())),
        **{
            f"skimage:{n}": _png(Image.open(data / n).convert("RGB"))
            for n in ("astronaut.png", "coffee.png", "ihc.png", "rocket.jpg")
        },
    }
    dois = {fid: f"10.5555/bench.{i}" for i, fid in enumerate(figs)}
    signer = _c2pa_signer()
    work.mkdir(parents=True, exist_ok=True)

    embedded: dict[str, dict[str, bytes]] = {"figcite": {}, "c2pa": {}}
    t_embed: dict[str, list[float]] = {"figcite": [], "c2pa": []}
    t_read: dict[str, list[float]] = {"figcite": [], "c2pa": []}
    for fid, png in figs.items():
        t0 = time.perf_counter()
        embedded["figcite"][fid] = figcite_embed(png, dois[fid], work)
        t_embed["figcite"].append((time.perf_counter() - t0) * 1000)
        t0 = time.perf_counter()
        embedded["c2pa"][fid] = c2pa_embed(png, dois[fid], signer)
        t_embed["c2pa"].append((time.perf_counter() - t0) * 1000)

    readers = {"figcite": figcite_read, "c2pa": c2pa_read}
    res: dict = {"figures": len(figs), "rows": {}, "transplant": {}, "timing_ms": {}}
    for h, fn in HANDLING.items():
        row = {}
        for tool, read in readers.items():
            ok, notes = 0, set()
            for fid in figs:
                t0 = time.perf_counter()
                doi, how = read(fn(embedded[tool][fid]))
                t_read[tool].append((time.perf_counter() - t0) * 1000)
                ok += doi == dois[fid]
                notes.add(how)
            row[tool] = {"read": ok, "n": len(figs), "how": sorted(notes)}
        res["rows"][h] = row

    # A record moved onto pixels it does not describe: figure A's metadata
    # chunks spliced byte-for-byte into figure B's file.
    ids = list(figs)
    for tool, read in readers.items():
        claimed, flagged, notes = 0, 0, set()
        for i, a in enumerate(ids):
            b = ids[(i + 1) % len(ids)]
            spliced = transplant(embedded[tool][a], figs[b])
            doi, how = read(spliced)
            notes.add(how)
            claimed += doi == dois[a]
            flagged += tool == "c2pa" and how.lower().startswith("invalid")
        res["transplant"][tool] = {
            "claims_donor_doi": claimed,
            "flagged_invalid": flagged,
            "n": len(ids),
            "how": sorted(notes),
        }

    for tool in readers:
        res["timing_ms"][tool] = {
            "embed_median": median(t_embed[tool]),
            "read_median": median(t_read[tool]),
        }
    return res
