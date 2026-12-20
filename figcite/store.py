"""Central sha256-keyed manifest. Append-only JSONL, last write wins."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Iterator, Optional

from .provenance import Record, hamming

# A variable set but empty is unset, as everywhere else in figcite: read with
# `get(name, default)` it was `Path("")`, the current directory.
DATA_DIR = Path(os.environ.get("FIGCITE_HOME") or Path.home() / ".local" / "share" / "figcite")
MANIFEST = DATA_DIR / "manifest.jsonl"
STAGING = DATA_DIR / "staging"
LIBRARY = Path(os.environ.get("FIGCITE_LIBRARY") or DATA_DIR / "library")


def _ensure() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STAGING.mkdir(parents=True, exist_ok=True)
    LIBRARY.mkdir(parents=True, exist_ok=True)


def _ends_mid_line() -> bool:
    """Whether the manifest's last line has no newline yet.

    A write cut short (a crash, a full disk, a killed process) or a hand edit
    saved without a final newline leaves one, and appending straight after
    it glued the next record onto that line, where `iter_records` could not
    parse either, so the record just filed was dropped without a word.
    """
    try:
        with open(MANIFEST, "rb") as fh:
            if fh.seek(0, os.SEEK_END) == 0:
                return False
            fh.seek(-1, os.SEEK_END)
            return fh.read(1) != b"\n"
    except FileNotFoundError:
        return False


def put(rec: Record) -> None:
    if not rec.sha256:
        raise ValueError("refusing to store a record with no sha256")
    _ensure()
    # Ending an unfinished last line costs only that line, which was never
    # a whole record unless it parses on its own, and then it still does.
    line = ("\n" if _ends_mid_line() else "") + rec.to_json() + "\n"
    with open(MANIFEST, "a", encoding="utf-8") as fh:
        fh.write(line)


def iter_records() -> Iterator[Record]:
    if not MANIFEST.exists():
        return
    # Split on "\n" alone, the separator `put` writes. `splitlines()` also
    # breaks at U+2028, U+2029 and U+0085, which `to_json` (ensure_ascii=False)
    # leaves raw inside a JSON string, so a record whose title held one was
    # cut in two and silently dropped. Split as bytes and decode each line
    # alone: decoding the whole file first let one byte that is not UTF-8
    # raise out of every read of the store, where a bad line should cost only
    # itself. No UTF-8 letter holds the byte 0x0A; `strip` drops a "\r".
    for raw in MANIFEST.read_bytes().split(b"\n"):
        try:
            line = raw.decode("utf-8").strip()
        except UnicodeDecodeError:
            continue
        if not line:
            continue
        try:
            yield Record.from_dict(json.loads(line))
        except Exception:
            continue


def all_records() -> dict[str, Record]:
    """sha256 -> newest record."""
    out: dict[str, Record] = {}
    for r in iter_records():
        out[r.sha256] = r
    return out


def get(sha: str) -> Optional[Record]:
    return all_records().get(sha)


def find_similar(
    dh: str, max_distance: int = 6, manifest: Optional[dict[str, Record]] = None
) -> Optional[tuple[Record, int]]:
    """Perceptual fallback for images PowerPoint has re-encoded or rescaled.

    `manifest` (sha256 -> record, as `all_records` returns it) is searched
    instead of the store when given. A deck or PDF audit takes one snapshot
    and hands it here for every picture that misses sha256: reading the store
    again per picture made an audit cost a full manifest parse per image, and
    let the dhash pass answer from records the caller had not handed over.
    """
    # Same rule the matcher and the duplicate check apply: a featureless image
    # hashes to all zeros, so without this a blank picture in a deck is linked
    # to whatever blank record the manifest happens to hold, and reported as
    # provenance at `manifest-dhash(d=0)`.
    from .corpus import can_compare_dhash

    if not can_compare_dhash(dh):
        return None
    best, best_d = None, 999
    for r in (all_records() if manifest is None else manifest).values():
        if not can_compare_dhash(r.dhash):
            continue
        d = hamming(dh, r.dhash)
        if d < best_d:
            best, best_d = r, d
    if best is not None and best_d <= max_distance:
        return best, best_d
    return None


def finalize_into_library(src, rec: Record, out=None) -> Path:
    """Embed the record into the image and register it. Returns the final path.

    Shared by `figcite tag/grab/confirm` and by the watcher's auto-confirm path
    so there is exactly one definition of "tagged and filed": that definition
    is `_actions.finalize`, and this is it. This function used to hold its
    own copy of the naming and filing code, and the copy kept a bug the
    original had been fixed for: it returned the name it asked `embed` for,
    while `embed` writes a WebP, GIF, TIFF or BMP as a PNG beside that name.
    """
    # Imported here: `_actions` imports this module at its top.
    from ._actions import finalize

    return finalize(Path(src), rec, out)


def register_existing(path, rec: Record) -> Record:
    """Record provenance for a file WITHOUT rewriting it.

    Retro-fitting an existing deck must not modify figures that live in someone
    else's project tree. The file is hashed as-is and the record is stored under
    those hashes, so a deck containing that exact image still matches by sha256,
    and a re-encoded copy still matches perceptually.
    """
    from pathlib import Path as _P
    from .provenance import dhash_bytes, sha256_bytes

    blob = _P(path).read_bytes()
    rec.sha256 = sha256_bytes(blob)
    rec.dhash = dhash_bytes(blob)
    put(rec)
    return rec
