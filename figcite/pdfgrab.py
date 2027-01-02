"""Crop a figure out of a paper PDF, with the paper's own DOI attached.

The DOI here is read out of the PDF being cropped. One in the file's metadata is
the document's own. One printed on a page may be a paper the document cites, so
it counts only when the document carries that paper's title as its heading
(`own_doi`). That is why this path is allowed to mark records confirmed. What it
CANNOT know is whether the figure was itself reproduced from an earlier paper;
use --adapted-from for that.
"""

from __future__ import annotations

import html
import math
import os
import re
import struct
import unicodedata
from collections import Counter
from pathlib import Path
from typing import NamedTuple, Optional

try:
    # PyMuPDF's own name. `fitz` is its deprecated alias: importing it prints
    # a deprecation notice (stdout on 1.2x, a FutureWarning on 2.x) above every
    # command's output. tests/test_pymupdf_import_name.py
    import pymupdf as fitz
except ImportError as no_pymupdf:  # PyMuPDF older than 1.24, which pyproject still allows
    try:
        import fitz  # noqa: TID251 -- PyMuPDF 1.23 has no other name
    except ModuleNotFoundError as e:
        if e.name != "fitz":
            raise
        # Neither name: PyMuPDF is not installed. Say so by the name to install;
        # the alias's "No module named 'fitz'" points at `pip install fitz`, an
        # unrelated package. tests/test_audit_optionaldeps.py
        raise no_pymupdf from None

from .crossref import fetch_work, find_dois

# MuPDF's coordinates and matrices are C floats, so a finite Python float past
# FLT_MAX is out of range in native code (OverflowError from its SWIG layer).
_FLT_MAX = struct.unpack("<f", b"\xff\xff\x7f\x7f")[0]
# MuPDF refuses a pixmap of more samples than this (fitz/color.h) with
# FzErrorLimit "Overly large image". Its own value where the binding exposes it.
_MAX_SAMPLES = getattr(getattr(fitz, "mupdf", None), "FZ_MAX_SAMPLES", 1 << 30)
# MuPDF's pixel coordinates are clamped to +/- this (MAX_SAFE_INT in fz_round_rect,
# fitz/geometry.c; not in any header). A crop whose edge lands past it is not
# the crop asked for: cut short, or with both edges clamped, 0 pixels wide and
# refused by the PNG writer (FzErrorArgument). tests/test_pdfgrab_mupdf_limits.py
_MAX_PIXEL = 1 << 24


def _info_string(doc, key: str) -> str:
    """A string entry of a PDF's Info dictionary, or "" when it has none.

    `doc.metadata` shows only the standard Info keys; a publisher's own entry
    (Elsevier writes `/doi`) is read from the dictionary itself.
    """
    if not doc.is_pdf:
        return ""
    kind, ref = doc.xref_get_key(-1, "Info")
    if kind != "xref":
        return ""
    kind, value = doc.xref_get_key(int(ref.split()[0]), key)
    return value if kind == "string" else ""


def discover_doi(pdf: str | os.PathLike, scan_pages: int = 2) -> tuple[Optional[str], str]:
    """(doi, where it was found). Returns (None, reason) when nothing is found."""
    doc = fitz.open(str(pdf))
    try:
        meta = dict(doc.metadata or {})
        # PyMuPDF's metadata never has a "doi" key, so without this the first
        # key below matched nothing in any real PDF. tests/test_pdfgrab_info_doi.py
        meta["doi"] = meta.get("doi") or _info_string(doc, "doi")
        for k in ("doi", "subject", "keywords", "title", "producer"):
            v = meta.get(k) or ""
            hits = find_dois(v)
            if hits:
                return hits[0], f"pdf metadata field '{k}'"
        # The packet's TEXT. `xref_xml_metadata()` is its xref number, an int,
        # which this step once read and lost in the handler below (issue #19).
        # Only the library call is guarded: PyMuPDF can raise reading it, and
        # the page text may still hold the DOI. tests/test_pdf_xmp_doi.py
        try:
            xmp = doc.get_xml_metadata()
        except Exception:
            xmp = ""
        # Markup to spaces, then entities decoded. A DOI may hold `<` and `>`
        # (SICI DOIs do), so read raw, `<prism:doi>10.1/x</prism:doi>` is the
        # "DOI" `10.1/x</prism:doi>`; in XML a literal `<` or `>` is markup,
        # and one inside a value is written `&lt;`/`&gt;`, which decodes after.
        hits = find_dois(html.unescape(re.sub(r"[<>\"']", " ", xmp)))
        if hits:
            return hits[0], "pdf XMP packet"
        for pno in range(min(scan_pages, doc.page_count)):
            hits = find_dois(str(doc[pno].get_text()))
            if hits:
                return hits[0], f"text of page {pno + 1}"
        return None, f"no DOI in metadata, XMP, or the first {scan_pages} pages of text"
    finally:
        doc.close()


class PdfDoi(NamedTuple):
    """The DOI read out of a PDF, and whether it is the document's own."""

    doi: Optional[str]
    where: str  # where it was found; why it is not the document's own, if it is not
    own: bool
    title: str = ""  # of the work it names, where that had to be looked up


# A title stands in type at least this much larger than the text around it ...
_HEADING_SCALE = 1.15
# ... or starts within this many letters of the top of the first page.
_TOP_LETTERS = 150
# Footnote marks run on from a title's last word ("Protoplasts1[C][OA]").
_FOOTNOTE_LETTERS = 5
# A shorter title ("Obituary") says too little to tell one paper from another.
_MIN_TITLE_LETTERS = 8


def own_doi(pdf: str | os.PathLike) -> PdfDoi:
    """`discover_doi`, and whether that DOI belongs to this document.

    The first DOI printed in a supplement, a report or a page of references is
    often a paper it cites. Of 54 real PDFs whose DOI was read off a page, 7
    gave another work's, and all 7 are refused; 45 gave their own, and 43 are kept.
    """
    doi, where = discover_doi(pdf)
    if not doi or not where.startswith("text of page"):
        return PdfDoi(doi, where, bool(doi))
    try:
        work = fetch_work(doi)
    except (RuntimeError, OSError) as e:  # a requests error is an OSError
        why = f"{where}; could not check that it is this document's own: {e}"
        return PdfDoi(doi, why, False)
    if work is None:
        return PdfDoi(doi, f"{where}; CrossRef has no such DOI", False)
    title = _plain((work.get("title") or [""])[0])
    subtitle = _plain((work.get("subtitle") or [""])[0])
    if _is_headed(pdf, {_letters(title), _letters(title + subtitle)}):
        return PdfDoi(doi, where, True, title)
    why = f"{where}, but this document is not headed {title[:80]!r}; it may only cite that paper"
    return PdfDoi(doi, why, False, title)


def _plain(s: str) -> str:
    """A CrossRef title without its markup (`<i>`, `&amp;`)."""
    return re.sub(r"<[^<>]{1,40}>", "", html.unescape(str(s or "")))


def _letters(s: str) -> str:
    """Letters and digits only: spacing, case and dashes vary between copies."""
    return "".join(c for c in unicodedata.normalize("NFKD", s).casefold() if c.isalnum())


def _is_headed(pdf: str | os.PathLike, titles: set[str]) -> bool:
    """Whether one of `titles` stands on lines of its own, as a heading or at the top."""
    titles = {t for t in titles if len(t) >= _MIN_TITLE_LETTERS}
    lines: list[_Line] = []
    sizes: Counter = Counter()
    doc = fitz.open(str(pdf))
    try:
        for pno in range(min(2, doc.page_count)):
            for n, block in enumerate(doc[pno].get_text("dict")["blocks"]):
                for line in block.get("lines", []):
                    spans = [s for s in line["spans"] if s["text"].strip()]
                    text = _letters("".join(s["text"] for s in spans))
                    if text:
                        size = round(max(s["size"] for s in spans), 1)
                        lines.append(_Line(text, size, (pno, n)))
                        sizes[size] += len(text)
    finally:
        doc.close()
    if not titles or not lines:
        return False
    large = sizes.most_common(1)[0][0] * _HEADING_SCALE
    headings = [line for line in lines if line.size >= large]
    if any(_starts_with_a_title(headings[i:], titles, large) for i in range(len(headings))):
        return True
    above = 0
    for i, line in enumerate(lines):
        if above > _TOP_LETTERS:
            return False
        if _starts_with_a_title(lines[i:], titles, large):
            return True
        above += len(line.text)
    return False


class _Line(NamedTuple):
    text: str  # as `_letters` reads it
    size: float
    block: tuple[int, int]  # page, block: MuPDF keeps a heading's lines in one


def _starts_with_a_title(lines: list[_Line], titles: set[str], large: float) -> bool:
    """Whether the first lines, taken whole, are one of `titles`.

    Whole lines, and not followed by more of the same heading, so that a cited
    "Deep learning" is not found in the heading "Deep learning for plant
    genomics", on one line or two.
    """
    so_far = ""
    for i, line in enumerate(lines):
        so_far += line.text
        goes_on = (
            line.size >= large
            and i + 1 < len(lines)
            and (lines[i + 1].size, lines[i + 1].block) == (line.size, line.block)
        )
        if not goes_on and any(
            so_far.startswith(t) and len(so_far) - len(t) <= _FOOTNOTE_LETTERS for t in titles
        ):
            return True
        if not any(t.startswith(so_far) for t in titles):
            return False
    return False


def list_images(pdf: str | os.PathLike, page: int) -> list[dict]:
    """Embedded raster images on a 1-based page, with their bboxes in points."""
    doc = fitz.open(str(pdf))
    try:
        if not (1 <= page <= doc.page_count):
            raise ValueError(f"page {page} out of range (pdf has {doc.page_count})")
        out = []
        for i, info in enumerate(doc[page - 1].get_image_info(xrefs=True)):
            b = info.get("bbox")
            out.append(
                {
                    "index": i,
                    "xref": info.get("xref"),
                    "bbox": [round(v, 1) for v in b] if b else None,
                    "width": info.get("width"),
                    "height": info.get("height"),
                }
            )
        return out
    finally:
        doc.close()


def crop(
    pdf: str | os.PathLike,
    page: int,
    out_path: str | os.PathLike,
    *,
    rect: Optional[tuple[float, float, float, float]] = None,
    frac: bool = False,
    dpi: int = 300,
    image_index: Optional[int] = None,
) -> dict:
    """Render a region of a page to PNG. rect is (x0,y0,x1,y1).

    frac=True treats rect as fractions of the page box, which is how a human
    eyeballs "the top-left quarter" without knowing PDF points.
    """
    # Checked before anything reaches MuPDF. `--rect` parses with float(), so
    # "nan", "inf" and "-inf" arrive here as numbers, and `--dpi` takes any
    # int. Unchecked, NaN/inf rects and negative dpi rendered a wrong image
    # and reported success, and dpi 0 or an empty/inverted rect raised a raw
    # FzErrorArgument from native code (issue #11, item 2).
    if not dpi > 0:
        raise ValueError(f"dpi must be positive, not {dpi}")
    if rect is not None and image_index is None:
        if not all(math.isfinite(v) for v in rect):
            raise ValueError(f"rect coordinates must be finite numbers, not {rect}")
        if not (rect[2] > rect[0] and rect[3] > rect[1]):
            raise ValueError(f"rect wants x0 < x1 and y0 < y1, got {rect}")
    doc = fitz.open(str(pdf))
    try:
        if not (1 <= page <= doc.page_count):
            raise ValueError(f"page {page} out of range (pdf has {doc.page_count})")
        pg = doc[page - 1]
        clip = None
        if image_index is not None:
            infos = pg.get_image_info(xrefs=True)
            if not (0 <= image_index < len(infos)):
                raise ValueError(
                    f"image index {image_index} out of range ({len(infos)} images on page {page})"
                )
            # `get_image_info` gives the bbox in the page's UNROTATED space;
            # the clip, like `pg.rect` and --rect, is in the rotated space the
            # reader sees. Unmapped, a crop on a /Rotate page rendered whatever
            # lay at the unrotated coordinates. tests/test_pdfgrab_page_geometry.py
            clip = fitz.Rect(infos[image_index]["bbox"]) * pg.rotation_matrix
        elif rect is not None:
            if frac:
                pr = pg.rect
                x0, y0, x1, y1 = rect
                points = (
                    pr.x0 + x0 * pr.width,
                    pr.y0 + y0 * pr.height,
                    pr.x0 + x1 * pr.width,
                    pr.y0 + y1 * pr.height,
                )
            else:
                points = tuple(rect)
            # Finite is not enough: MuPDF holds the clip in C floats. With
            # frac the page size scales the fractions first, so 1e38 overflows
            # too. Issue #19; tests/test_audit_issues.py
            if not all(abs(v) <= _FLT_MAX for v in points):
                scaled = " once scaled to the page" if frac else ""
                raise ValueError(
                    f"rect {rect} lies past MuPDF's coordinate range"
                    f" (+/-{_FLT_MAX:.7g} points{scaled})"
                )
            clip = fitz.Rect(*points)
        # An image's bbox can lie off the page as well as a --rect can (some
        # producers leave images outside the visible page): MuPDF answers an
        # empty clip with a raw FzErrorArgument, so both sources are checked.
        if clip is not None and (clip & pg.rect).is_empty:
            what = (
                f"rect {rect}"
                if image_index is None
                else f"image {image_index} at {[round(v, 1) for v in clip]}"
            )
            raise ValueError(f"{what} lies outside page {page} ({tuple(pg.rect)})")
        # dpi > 0 is not enough either. The zoom is a C float; the crop in
        # pixels (the clip met with the page, times the zoom -- MuPDF's own
        # sum, as get_pixmap does it) must lie within _MAX_PIXEL; and MuPDF
        # refuses a pixmap past _MAX_SAMPLES (FzErrorLimit). All three are
        # asked here, before anything is allocated.
        if dpi > 72 * _FLT_MAX:
            raise ValueError(f"dpi {dpi} is too large to render: the zoom passes MuPDF's range")
        matrix = fitz.Matrix(dpi / 72, dpi / 72)
        pixels = (pg.rect if clip is None else clip & pg.rect) * matrix
        edge = max(abs(v) for v in pixels)
        if not edge <= _MAX_PIXEL:  # `not`: a product past FLT_MAX is inf
            raise ValueError(
                f"dpi {dpi} is too large to render: the crop reaches pixel {edge:.7g},"
                f" past MuPDF's limit of {_MAX_PIXEL}; lower the dpi or crop a smaller rect"
            )
        box = pixels.round()
        # The lower limit. A rect with area in points can still round to no
        # pixels, and a pixmap 0 wide or high reached the PNG writer, which
        # raises a raw FzErrorArgument. `round()` is MuPDF's own rounding.
        if not (box.width > 0 and box.height > 0):
            size = " x ".join(f"{v:.3g}" for v in (pixels.width, pixels.height))
            raise ValueError(
                f"the crop is {size} pixels at dpi {dpi}, too small to render;"
                " raise the dpi or crop a larger rect"
            )
        if box.width * box.height * 3 > _MAX_SAMPLES:  # RGB, alpha=False below
            raise ValueError(
                f"dpi {dpi} is too large to render: {box.width} x {box.height} pixels"
                f" passes MuPDF's limit of {_MAX_SAMPLES} samples;"
                " lower the dpi or crop a smaller rect"
            )
        pix = pg.get_pixmap(matrix=matrix, clip=clip, alpha=False)
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        pix.save(str(out_path))
        return {
            "pdf": os.path.abspath(str(pdf)),
            "page": page,
            "rect_points": [round(v, 1) for v in (clip or pg.rect)],
            "dpi": dpi,
            "pixels": [pix.width, pix.height],
            "image_index": image_index,
        }
    finally:
        doc.close()
