"""The local figure index.

One row per figure of one paper, so that "which paper is this figure from?"
and "does this figure also appear elsewhere?" are two queries over one table.

Keyed by (pmcid, label) rather than a surrogate id because the build is
resumable and will re-visit articles it already holds: a natural key makes a
re-run overwrite instead of duplicating every figure.
"""

from __future__ import annotations

import io
import sqlite3
import string
from dataclasses import dataclass, fields
from pathlib import Path

from PIL import Image

from . import pmc, store
from .match import DHASH_THRESHOLD
from .provenance import dhash_bytes

CORPUS_DIR = store.DATA_DIR / "corpus"
DB_PATH = CORPUS_DIR / "figures.sqlite"
IMAGE_DIR = CORPUS_DIR / "images"
DESCRIPTOR_DIR = CORPUS_DIR / "descriptors"

_HEX = frozenset(string.hexdigits)

SCHEMA = """
CREATE TABLE IF NOT EXISTS figures (
    pmcid      TEXT NOT NULL,
    doi        TEXT NOT NULL,
    label      TEXT NOT NULL,
    caption    TEXT NOT NULL DEFAULT '',
    licence    TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    dhash      TEXT NOT NULL DEFAULT '',
    width      INTEGER NOT NULL DEFAULT 0,
    height     INTEGER NOT NULL DEFAULT 0,
    image_path TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (pmcid, label)
);
"""


@dataclass
class FigureRow:
    pmcid: str
    doi: str
    label: str
    caption: str
    licence: str
    source_url: str
    dhash: str
    width: int
    height: int
    image_path: str


def connect() -> sqlite3.Connection:
    """Open the index, creating it if this is the first run."""
    Path(CORPUS_DIR).mkdir(parents=True, exist_ok=True)
    Path(IMAGE_DIR).mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.executescript(SCHEMA)
    except BaseException:
        conn.close()
        raise
    return conn


def read_all() -> list[FigureRow]:
    """Every indexed row, with the index opened and closed around the read.

    `with sqlite3.connect(...)` commits but does NOT close, and an unclosed
    connection sits in a reference cycle (its statement cache points back at
    it) until some later garbage collection, which then warns "unclosed
    database" from wherever it happens to run.
    """
    conn = connect()
    try:
        return all_rows(conn)
    finally:
        conn.close()


_COLS = [f.name for f in fields(FigureRow)]


def upsert(conn: sqlite3.Connection, row: FigureRow) -> None:
    placeholders = ",".join("?" for _ in _COLS)
    conn.execute(
        f"INSERT OR REPLACE INTO figures ({','.join(_COLS)}) VALUES ({placeholders})",
        [getattr(row, c) for c in _COLS],
    )
    conn.commit()


def all_rows(conn: sqlite3.Connection) -> list[FigureRow]:
    """Every row, in primary-key order.

    Ordered, not in whatever order SQLite yields: `whereis` names the first
    of one paper's equally near figures and `duplicates` prints its hits as found, so
    a bare SELECT made both answers follow the order the corpus was BUILT in,
    and two indexes holding the same rows answered differently.
    """
    cur = conn.execute(f"SELECT {','.join(_COLS)} FROM figures ORDER BY pmcid, label")  # nosec B608 - _COLS is a constant
    return [FigureRow(*r) for r in cur.fetchall()]


def count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM figures").fetchone()[0]


@dataclass
class BuildOutcome:
    doi: str
    pmcid: str
    status: str  # indexed | not-in-europe-pmc | no-pmc-copy | not-open-access | past-limit | failed
    detail: str = ""


def _download(url: str) -> bytes:
    return pmc._get(url, headers={"User-Agent": pmc.USER_AGENT})


def _plain_name(name: str, what: str) -> str:
    """`name`, if it names one entry inside a folder on every platform figcite runs on.

    The pmcid comes from Europe PMC's JSON and the file name from the
    article's XML, and both are joined onto IMAGE_DIR (and DESCRIPTOR_DIR) to
    say where a download is written. A "/" or ".." in either climbs out of the
    folder; on Windows so does a "\\", and a ":" names a drive or an NTFS
    stream. Raised as ValueError inside `build`'s per-paper boundary, so the
    paper carrying it is reported failed and the rest of the build goes on.
    """
    if name in ("", ".", "..") or any(c in name for c in "/\\:\0"):
        raise ValueError(f"refusing to store a figure under the {what} {name!r}: not a plain name")
    return name


def _row_label(fig: pmc.FigureRef, taken: dict[str, str]) -> str:
    """The label a figure is stored under, unique within its paper.

    The row key is (pmcid, label), but a label is not unique: `figures_of`
    gives "" for every <fig> without a <label> (a graphical abstract, a figure
    in a box), and two <fig>s can share one. Stored as given, each wrote the
    same row and only the last image of them was indexed. The image's file name
    is unique within a paper and the same on every run, so it names an
    unlabelled figure and tells apart two that share a label, and a re-run
    still overwrites rather than duplicates. The same image referenced twice is
    one figure and keeps one row.

    `taken` maps each label already stored for this paper to its file name.
    """
    label = fig.label or fig.filename
    while taken.get(label, fig.filename) != fig.filename:
        label = f"{label} ({fig.filename})"
    taken[label] = fig.filename
    return label


def build(dois: list[str], limit: int | None = None) -> list[BuildOutcome]:
    """Index the open-access subset of `dois`.

    EVERY doi produces an outcome, including the ones that cannot be indexed.
    A coverage count without the reasons is the number that hides the bug: you
    cannot tell "not in PMC" from "the fetch broke" from "I forgot to run it".

    One article's failure never stops the rest -- a build that aborts on the
    first bad article is not resumable in any useful sense.
    """
    conn = connect()
    try:
        return _build(conn, dois, limit)
    finally:
        conn.close()


def _build(conn: sqlite3.Connection, dois: list[str], limit: int | None) -> list[BuildOutcome]:
    try:
        result = pmc.lookup_dois(dois)
    except Exception as e:
        # A TOTAL failure -- DNS gone, or something unforeseen. Europe PMC's
        # /search endpoint 404'd every query mid-run once; letting that
        # propagate loses every outcome already gathered and reports a
        # traceback where the user needs a per-DOI status they can act on.
        # Per-REQUEST failures no longer arrive here: `lookup_dois` survives
        # them and names the DOIs it could not reach, because one 504 on
        # batch 3 of 67 used to mark all 535 DOIs failed.
        return [BuildOutcome(d, "", "failed", f"DOI lookup failed: {e}") for d in dois]
    found = {r.doi: r for r in result.records}
    outcomes: list[BuildOutcome] = []
    indexed_papers = 0

    for doi in dois:
        # Order matters: an unreachable DOI must never fall through to
        # "not-in-europe-pmc", which asserts we asked and it was not there.
        why = result.unreachable.get(doi.lower())
        if why:
            outcomes.append(BuildOutcome(doi, "", "failed", why))
            continue
        rec = found.get(doi.lower())
        if rec is None:
            outcomes.append(BuildOutcome(doi, "", "not-in-europe-pmc"))
            continue
        if not rec.pmcid:
            outcomes.append(BuildOutcome(doi, "", "no-pmc-copy"))
            continue
        if not rec.is_open_access:
            outcomes.append(BuildOutcome(doi, rec.pmcid, "not-open-access"))
            continue
        if limit is not None and indexed_papers >= limit:
            # Recorded, not `break`: every DOI still gets its outcome, and the
            # ones before this check (not-open-access, ...) keep theirs.
            outcomes.append(BuildOutcome(doi, rec.pmcid, "past-limit", f"--limit {limit} reached"))
            continue
        try:
            _plain_name(rec.pmcid, "pmcid")
            figures = pmc.figures_of(rec.pmcid)
            urls = pmc.image_urls(rec.pmcid)
            licence = pmc.licence_of(rec.pmcid)
            taken: dict[str, str] = {}
            for fig in figures:
                url = urls.get(fig.filename)
                if not url:
                    continue
                rel = f"{rec.pmcid}/{_plain_name(fig.filename, 'file name')}"
                blob = _download(url)
                # Decoded and hashed BEFORE anything is written. Written first,
                # bytes that are not an image (an error page served as 200, a
                # download cut short) replaced a good figure already on disk,
                # under a row that still described the old one, and were left
                # behind for a new one. `dhash_bytes` reads every pixel, so it
                # refuses a truncated image whose header alone would open.
                img = Image.open(io.BytesIO(blob))
                dh = dhash_bytes(blob)
                dest = Path(IMAGE_DIR) / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(blob)
                # Compute once here rather than on every query: a query would
                # otherwise re-decode the whole corpus.
                write_descriptors(rel, blob)
                upsert(
                    conn,
                    FigureRow(
                        pmcid=rec.pmcid,
                        doi=rec.doi,
                        label=_row_label(fig, taken),
                        caption=fig.caption,
                        licence=licence,
                        source_url=url,
                        dhash=dh,
                        width=img.width,
                        height=img.height,
                        image_path=rel,
                    ),
                )
        except Exception as e:
            outcomes.append(BuildOutcome(doi, rec.pmcid, "failed", str(e)))
            continue
        indexed_papers += 1
        outcomes.append(BuildOutcome(doi, rec.pmcid, "indexed"))
    return outcomes


def status() -> dict:
    rows = read_all()
    return {
        "figures": len(rows),
        "papers": len({r.pmcid for r in rows}),
    }


def descriptor_path(rel: str) -> Path:
    return Path(DESCRIPTOR_DIR) / (rel + ".npz")


def write_descriptors(rel: str, blob: bytes) -> bool:
    """Cache what a query needs so it does not re-decode the whole corpus.

    Stores the descriptors AND the keypoint coordinates. Descriptors alone are
    not enough: RANSAC fits a homography from point pairs, and those points are
    not recoverable from the descriptors, so a descriptor-only cache would
    force every candidate back through a full decode anyway.

    Returns False when opencv is absent, or when the image is too smooth to
    yield features -- both are valid states, not errors.
    """
    from . import match

    if not match.opencv_available():
        return False
    import cv2
    import numpy as np

    img = match._decode(blob)
    if img is None:
        return False
    kp, desc = cv2.ORB.create(nfeatures=match.ORB_FEATURES).detectAndCompute(img, None)
    if desc is None or not kp:
        return False
    dest = descriptor_path(rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    np.savez(
        str(dest),
        desc=desc,
        pts=np.asarray([k.pt for k in kp], dtype=np.float32).reshape(-1, 2),
    )
    return True


def can_compare_dhash(dh: str) -> bool:
    """Whether a dhash carries enough signal to mean anything.

    A flat fill has no gradients at all, so its dhash is all zeros -- a red
    square and a blue square hash IDENTICALLY. Comparing such an image would
    report every other featureless figure as a duplicate of it, which is a
    confident and wrong accusation about someone's citation. An all-ones hash
    is the same degeneracy from the other end.

    Same rule as the ORB keypoint floor: refuse rather than guess. The
    predicate lives on the HASH rather than the bytes because that is what it
    was always really about, and because callers holding a stored hash (an
    audit row) must be able to apply the guard without re-reading the image.

    Hex by character set, not by `int()` succeeding: `int(x, 16)` also reads
    a sign, "0x", "_", surrounding whitespace and non-ASCII digits, none of
    which `dhash_bytes` writes (`provenance.hamming` applies the same test).
    And "all ones" means all ones FOR THIS WIDTH: a fixed 64 called a 256-bit
    hash (`dhash_bytes(size=16)`) featureless once 64 of its bits were set.
    """
    if not dh or not _HEX.issuperset(dh):
        return False
    bits = bin(int(dh, 16)).count("1")
    return 0 < bits < 4 * len(dh)


def can_compare(image_bytes: bytes) -> bool:
    """`can_compare_dhash` for a caller holding the image itself."""
    from .provenance import dhash_bytes

    return can_compare_dhash(dhash_bytes(image_bytes))


def duplicates_of_dhash(dh: str, credited_doi: str = "") -> list[FigureRow]:
    """Corpus figures matching this hash but carrying a different DOI.

    dhash only, deliberately. A figure republished elsewhere is normally the
    same image re-encoded or rescaled, which dhash sees exactly; ORB would also
    fire on a figure that merely CONTAINS a similar panel, and a false "you
    credited this wrongly" is far more damaging than a missed duplicate.

    Reporting is the whole job. Nothing here rewrites a record: a hit is a
    question for the user, not a correction.
    """
    from .provenance import hamming

    if not can_compare_dhash(dh):
        return []
    credited = (credited_doi or "").strip().lower()
    out = []
    for row in read_all():
        if credited and row.doi.strip().lower() == credited:
            continue
        if can_compare_dhash(row.dhash) and hamming(dh, row.dhash) <= DHASH_THRESHOLD:
            out.append(row)
    return out


def duplicates_of(image_bytes: bytes, credited_doi: str = "") -> list[FigureRow]:
    """`duplicates_of_dhash` for a caller holding the image itself."""
    from .provenance import dhash_bytes

    return duplicates_of_dhash(dhash_bytes(image_bytes), credited_doi)
