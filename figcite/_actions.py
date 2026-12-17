"""Record-building helpers shared by the CLI and the service layer.

Moved out of cli.py so the CLI and the service can both call the same code
for "build a Record" and "finalize it into the library" -- printing stays
with the CLI; this module never prints.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

from PIL import Image

from . import store
from .crossref import normalize_doi, record_from_doi
from .provenance import Record, embed, now_stamps, sidecar_path


def slug(s: str, n: int = 60) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", s or "").strip("-")[:n] or "image"


def library_dest(rec: Record, src: Path, n: int = 1) -> Path:
    """The `n`th library name for `rec`: `n` above 1 is appended as `-<n>`.

    The name alone is not unique (see `_claim_library_name`).
    """
    store._ensure()
    base = slug(rec.doi or rec.short_cite or src.stem)
    stamp = (rec.captured_local or "")[:19].replace(":", "").replace("-", "")
    again = f"-{n}" if n > 1 else ""
    return store.LIBRARY / f"{base}--{stamp or 'na'}{again}{src.suffix.lower() or '.png'}"


def _claim_library_name(rec: Record, src: Path) -> tuple[Path, Path]:
    """A library name no file holds yet, claimed by creating it empty.

    Returns `(dest, written)`: the name to hand `embed`, and the file embed
    writes for it (the claimed one). `library_dest` names a file by DOI or
    citation and the local clock to the second, so two figures from one paper
    filed in the same second, or an hour apart across a daylight-saving
    fall-back (the stamp drops the UTC offset), share a name, and the second
    used to be written over the first while the manifest kept both records.
    The claim is `O_CREAT | O_EXCL`, so two processes filing at once cannot
    both get the same name; a name that is taken is skipped for `-2`, `-3`...
    """
    n = 1
    while True:
        dest = library_dest(rec, src, n)
        written = _written_path(src, dest)
        try:
            os.close(os.open(written, os.O_WRONLY | os.O_CREAT | os.O_EXCL))
        except FileExistsError:
            n += 1
            continue
        return dest, written


def _written_path(src: Path, dest: Path) -> Path:
    """Where `embed(src, dest, ...)` writes the file.

    `embed` keeps a PNG or a JPEG, or anything bound for a name that says
    PNG or JPEG, at `dest`, and writes every other format as a PNG beside
    it, because only those two formats carry the record. `finalize` used to
    return `dest` whatever was written, so tagging a WebP printed the name
    of a file that does not exist. This repeats embed's own test;
    tests/test_finalize_names_the_file_it_wrote.py drives the real `embed`
    for each format, so the two cannot drift apart unseen. embed's own
    `(im.format or "").upper()` and its "JPG" are left out: Pillow names
    the format of every file it opens, in capitals, and never "JPG".
    """
    with Image.open(src) as im:
        kept = im.format in ("PNG", "JPEG")
    if kept or str(dest).lower().endswith((".png", ".jpg", ".jpeg")):
        return dest
    return Path(os.path.splitext(str(dest))[0] + ".png")


def finalize(src: Path, rec: Record, out: Optional[str]) -> Path:
    """Write `src` with `rec` embedded, file `rec`, and return the written path.

    With `out` the file goes exactly there, replacing what is there. Without
    it the file goes into the library under a name no other file holds; if
    writing or filing fails, the library file and sidecar this call made are
    removed, so the library never holds an image the manifest has no record of.
    """
    if out:
        dest = Path(out)
        # Read before `embed` runs: with `-o` naming the source, embed rewrites it.
        written = _written_path(src, dest)
        rec = embed(src, dest, rec)
        store.put(rec)
        return written
    dest, written = _claim_library_name(rec, src)
    try:
        rec = embed(src, dest, rec)
        store.put(rec)
    except BaseException:
        written.unlink(missing_ok=True)
        Path(sidecar_path(written)).unlink(missing_ok=True)
        raise
    return written


def record_for(
    doi: Optional[str],
    cite: Optional[str],
    url: Optional[str],
    confirmed: bool,
    kind: str,
    detail: dict,
    adapted_from: Optional[str] = None,
    note: str = "",
) -> Record:
    if doi:
        rec = record_from_doi(doi, confirmed=confirmed, source_kind=kind, source_detail=detail)
    else:
        u, loc = now_stamps()
        rec = Record(
            citation=cite or "",
            short_cite=(cite or "")[:40],
            url=url,
            source_kind=kind,
            source_detail=detail,
            captured_utc=u,
            captured_local=loc,
            confirmed=bool(cite or url),
        )
    if adapted_from:
        rec.adapted_from = normalize_doi(adapted_from)
    if note:
        rec.note = note
    return rec
