"""Provenance for PDF output -- the format every design tool can produce.

Affinity, Illustrator, InDesign, Google Slides, Keynote and LaTeX all export
PDF, so this is the seam that covers them without parsing anyone's proprietary
document format.

Measured behaviour of a PDF export (see tests): it STRIPS embedded image
metadata and re-encodes the pixels, so sha256 no longer matches. The perceptual
hash does survive -- on two real figures from one paper, the exported copy
matched the correct figure at hamming 0 and the other at 23. That is why layer 3
exists, and here it is the only layer left.
"""

from __future__ import annotations

import csv
import functools
import json
import unicodedata
from dataclasses import asdict
from pathlib import Path
from typing import Any, Iterator, Optional

try:
    # PyMuPDF's own name; see pdfgrab.py for why not its `fitz` alias.
    import pymupdf as fitz
except ImportError as no_pymupdf:  # PyMuPDF older than 1.24, which pyproject still allows
    try:
        import fitz  # noqa: TID251 -- PyMuPDF 1.23 has no other name
    except ModuleNotFoundError as e:
        if e.name != "fitz":
            raise
        raise no_pymupdf from None  # PyMuPDF absent: name it, not its alias (see pdfgrab.py)

from . import store
from .provenance import Record, dhash_bytes, hamming, read_embedded, sha256_bytes

CAPTION_PT = 7
CREDITS_TITLE_PT = 16
CREDITS_BODY_PT = 9
GRAY = (0.4, 0.4, 0.4)
RED = (0.69, 0.25, 0.25)

# How far from a filed figure's hash a picture may be and still BE that figure.
# 240 real figures exported through Ghostscript: 0 at print quality, at most 2
# for 92% at ebook and 77% at screen quality. Among 1,214 figures of 208
# papers, no two from different papers were closer than 4. Past this a match
# is shown as unconfirmed, as every perceptual match is in a deck.
SAME_FIGURE_DISTANCE = 2

# A private key `apply` sets on what it adds: each content stream a caption
# was drawn in, and each credits page. PDF readers ignore keys they do not
# know, and a key names our own output exactly where text or a page title
# would only guess at it (a user's own "Image credits" slide, say).
MARK = "FigciteOwn"


def iter_pdf_images(doc) -> Iterator[dict[str, Any]]:
    """Every raster image placed on a page, with its bytes and placement.

    An image PyMuPDF cannot extract is still yielded, with `blob` None and
    `error` saying why, so the audit counts it and the credits page names
    its page. Skipping it made a picture the deck shows vanish from both,
    and a credits page with nothing missing read as a complete one.

    Soft masks are excluded. A transparent figure is stored as two objects -- the
    colour image and a greyscale alpha channel -- and some writers emit that mask
    as a top-level image rather than a child of the image it belongs to. Counting
    it as a figure inflates "substantive but unsourced" with an object that is
    not a figure and can never have provenance, sending you looking for a source
    that does not exist.

    Measured 2026-08-16 on real exporter output: ImageMagick keeps the mask as a
    child (4 objects for 4 figures) while Ghostscript promotes it (6 objects for
    the same 4 figures), so the same document audits differently depending on
    which tool wrote it. `get_images(full=True)` reports each image's own smask
    xref in field 1, so the masks can be identified exactly rather than guessed
    at from colourspace or size.
    """
    for pno in range(doc.page_count):
        page = doc[pno]
        seen: set[int] = set()
        infos = list(page.get_images(full=True))
        masks = {info[1] for info in infos if info[1]}
        for info in infos:
            xref = info[0]
            if xref in seen or xref in masks:
                continue
            seen.add(xref)
            error = None
            try:
                blob = doc.extract_image(xref)["image"]
            except Exception as e:
                blob, error = None, f"{type(e).__name__}: {e}"
            try:
                rects = page.get_image_rects(xref)
            except Exception:
                rects = []
            item = {
                "page": pno + 1,
                "xref": xref,
                "blob": blob,
                "rects": [fitz.Rect(r) for r in rects],
            }
            if error is not None:
                item["error"] = error
            yield item


def _placement(rects: list, min_inches: float) -> tuple[Optional[Any], float, float, bool]:
    """(rect, width in, height in, decorative) for an image's placements on a page.

    A PDF stores an image once and may draw it several times on a page (a
    figure and its thumbnail share one object). Reading only the first
    placement called a full-size figure decorative whenever its thumbnail
    was drawn first, so it dropped out of the unsourced count, and its
    caption went under the thumbnail. The largest placement (by area) is the
    figure: it gives the size and takes the caption. An image is decorative
    only if every placement is small; a long thin placement can be the
    smaller by area and still not be small, so each one is checked. An image
    placed nowhere has no size and is not decorative.
    """
    if not rects:
        return None, 0.0, 0.0, False
    r = max(rects, key=lambda x: x.width * x.height)
    decorative = all(x.width / 72 < min_inches and x.height / 72 < min_inches for x in rects)
    return r, r.width / 72, r.height / 72, decorative


def _match_item(im: dict[str, Any], manifest: dict[str, Record]) -> tuple[Optional[Record], str]:
    """`match_image` for one item `iter_pdf_images` yielded, readable or not."""
    if im["blob"] is None:
        return None, f"unreadable image ({im['error']})"
    return match_image(im["blob"], manifest)


def match_image(
    blob: bytes, manifest: dict[str, Record], fuzzy_distance: int = 6
) -> tuple[Optional[Record], str]:
    # sha256 first, as in `deck.match_picture`: PyMuPDF keeps a JPEG's bytes,
    # and its EXIF holds only a citation that reads back unconfirmed.
    sha = sha256_bytes(blob)
    if sha in manifest:
        return manifest[sha], "manifest-sha256"
    rec = read_embedded(blob)
    if rec is not None and (rec.doi or rec.citation):
        return rec, "embedded-metadata"
    try:
        dh = dhash_bytes(blob)
    except Exception:
        return None, "no match (image could not be hashed)"
    hit = store.find_similar(dh, max_distance=fuzzy_distance, manifest=manifest)
    if hit:
        rec, dist = hit
        fuzzy = Record.from_dict(asdict(rec))
        fuzzy.note = (
            fuzzy.note + f" [matched perceptually, hamming={dist}; PDF export "
            "re-encodes images so sha256 cannot match]"
        ).strip()
        if dist > SAME_FIGURE_DISTANCE or _claimed_by_another(dh, rec, manifest):
            fuzzy.confirmed = False
        return fuzzy, f"manifest-dhash(d={dist})"
    return None, "no match"


def _claimed_by_another(dh: str, rec: Record, manifest: dict[str, Record]) -> bool:
    """Whether a figure this close is also filed, confirmed, under another source."""

    def source(r: Record) -> str:
        return (r.doi or r.citation or r.short_cite or "").lower()

    return any(
        r.confirmed
        and source(r)
        and source(r) != source(rec)
        and hamming(dh, r.dhash) <= SAME_FIGURE_DISTANCE
        for r in manifest.values()
    )


def audit(pdf_path: str | Path, min_inches: float = 1.0) -> dict:
    # The store is read before the PDF is opened: a store that cannot be read
    # raised between the two, outside the `try` that closes the document, and
    # left the user's PDF open (on Windows, locked) until the process exited.
    manifest = store.all_records()
    doc = fitz.open(str(pdf_path))
    rows: list[dict] = []
    try:
        for im in iter_pdf_images(doc):
            r, w_in, h_in, decorative = _placement(im["rects"], min_inches)
            rec, how = _match_item(im, manifest)
            rows.append(
                {
                    "page": im["page"],
                    "xref": im["xref"],
                    "size_in": [round(w_in, 2), round(h_in, 2)],
                    "decorative": decorative,
                    "matched_by": how,
                    "record": rec,
                }
            )
    finally:
        doc.close()
    tagged = [r for r in rows if r["record"] is not None]
    return {
        "file": str(pdf_path),
        "pictures": len(rows),
        "tagged": len(tagged),
        "unconfirmed": len([r for r in tagged if not r["record"].confirmed]),
        "untagged_substantive": len(
            [r for r in rows if r["record"] is None and not r["decorative"]]
        ),
        "rows": rows,
    }


def apply(
    pdf_path: str | Path,
    out_path: str | Path,
    *,
    captions: bool = True,
    credits: bool = True,
    caption_own_work: bool = False,
    manifest_path: Optional[str | Path] = None,
    allow_unconfirmed: bool = False,
    min_inches: float = 1.0,
) -> dict:
    """Stamp captions + a credits page onto an exported PDF.

    Idempotent, as `deck.apply` is: what an earlier run drew (see `MARK`) is
    taken off first, so a cited PDF re-run gets one caption per figure and
    one credits page, not a second of each.
    """
    manifest = store.all_records()  # before the open; see `audit`
    doc = fitz.open(str(pdf_path))
    numbering: dict[tuple[bool, str], int] = {}
    entry_counts: dict[int, int] = {}
    entries: list[str] = []
    rows: list[dict] = []
    missing: list[int] = []
    next_n = 1

    try:
        _drop_own_output(doc)
        for im in iter_pdf_images(doc):
            page = doc[im["page"] - 1]
            r, _, _, decorative = _placement(im["rects"], min_inches)
            rec, how = _match_item(im, manifest)

            if rec is None:
                if not decorative:
                    missing.append(im["page"])
                rows.append({"page": im["page"], "matched_by": how, "n": None, "record": None})
                continue

            # Dedupe by what the credit will SAY. Keying on the per-image hash
            # gave a real deck 15 separate entries all reading "This work".
            # Whether the record is confirmed is part of what it says (withheld,
            # or marked [UNCONFIRMED]): left out, the first figure of a DOI
            # wrote the credit for every figure of it, so a confirmed caption
            # pointed at a SOURCE UNCONFIRMED line, or a machine's guess was
            # counted into a confirmed credit.
            key = (rec.confirmed, rec.doi or rec.citation or rec.short_cite or rec.sha256)
            if key not in numbering:
                numbering[key] = next_n
                next_n += 1
                entries.append(_credit_line(numbering[key], rec, allow_unconfirmed))
            n = numbering[key]
            entry_counts[n] = entry_counts.get(n, 0) + 1

            own_work = rec.source_kind == "generated"
            if captions and r is not None and not (own_work and not caption_own_work):
                _caption(page, r, _caption_text(n, rec, allow_unconfirmed))
            rows.append({"page": im["page"], "matched_by": how, "n": n, "record": rec})

        entries = [
            e
            + (
                f"  ({entry_counts.get(i + 1, 1)} figures)"
                if entry_counts.get(i + 1, 1) > 1
                else ""
            )
            for i, e in enumerate(entries)
        ]
        note = ""
        if missing:
            uniq = sorted(set(missing))
            note = (
                f"{len(missing)} image(s) on page(s) "
                f"{', '.join(map(str, uniq))} have no recorded source."
            )
        if credits:
            _credits_pages(doc, entries, note)

        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(out_path))
    finally:
        doc.close()

    written = _write_manifest(manifest_path, rows) if manifest_path else None
    return {
        "out": str(out_path),
        "pictures": len(rows),
        "cited": len(entries),
        "unsourced": len(missing),
        "manifest": written,
        "entries": entries,
        "rows": rows,
    }


def _mark(doc, xref: int) -> None:
    doc.xref_set_key(xref, MARK, "true")


def _is_marked(doc, xref: int) -> bool:
    return doc.xref_get_key(xref, MARK) == ("bool", "true")


def _drop_own_output(doc) -> None:
    """Take off the captions and credits pages an earlier `apply` added.

    A caption is drawn in content streams of its own (`_caption` marks every
    stream drawing it added, the graphics-state wrap around the page's own
    content included), so unlinking those from /Contents leaves the page
    drawing what it drew as exported. The credits pages are deleted, only
    when there are any: asked to delete none, PyMuPDF prints "nothing to
    delete" to stdout, into the CLI's output.
    """
    credits = [p.number for p in doc if _is_marked(doc, p.xref)]
    if credits:
        doc.delete_pages(credits)
    for page in doc:
        contents = page.get_contents()
        keep = [x for x in contents if not _is_marked(doc, x)]
        if len(keep) != len(contents):
            doc.xref_set_key(page.xref, "Contents", "[" + " ".join(f"{x} 0 R" for x in keep) + "]")


def _caption_text(n: int, rec: Record, allow_unconfirmed: bool) -> str:
    if rec.confirmed or allow_unconfirmed:
        t = f"[{n}] {rec.short_cite or rec.citation[:60]}"
        return t + (f" · doi:{rec.doi}" if rec.doi else "")
    return f"[{n}] source unconfirmed"


def _credit_line(n: int, rec: Record, allow_unconfirmed: bool) -> str:
    if rec.confirmed or allow_unconfirmed:
        line = f"[{n}] {rec.display()}"
        if rec.license_url:
            line += f"  License: {rec.license_url} ({rec.reuse})"
        return line
    # Withheld from the page for the same reason as in a deck: a labelled guess
    # still reads as an attribution. The capture context is safe to show -- it is
    # an observation, not a citation.
    ctx = rec.context_line()
    return (
        f"[{n}] SOURCE UNCONFIRMED"
        + (f" — {ctx}" if ctx else "")
        + " — resolve with `figcite pending`"
    )


def _fit_textbox(
    page,
    rect,
    text: str,
    fontsize: float,
    fontname: str = "helv",
    color=None,
    min_fontsize: float = 5.0,
    rotate: int = 0,
) -> float:
    """insert_textbox that cannot fail silently.

    PyMuPDF returns a NEGATIVE float when the text does not fit and draws
    nothing at all -- no exception. That silently dropped the credits-page
    heading. Here the return value is checked, the font is stepped down to make
    it fit, and running out of room raises instead of vanishing.

    Returns the vertical space consumed.

    The text is drawn as the words `_measure` reads, one space apart.
    `insert_textbox` starts a new line at every line break, while `_measure`
    sizes a box from `str.split()` words, which have none, so a citation
    pasted with `\\r\\n` at each visual line needed four lines in a box sized
    for one, and no font size removes a line break. A credit or caption is one
    paragraph; its breaks and runs of spaces are how it was copied, not
    layout.

    `rotate` turns the text as `insert_textbox`'s does (a caption on a
    /Rotate page). The space consumed is then not measured down the box's
    height, and no caller of a turned box reads it.
    """
    text = " ".join(text.split())
    fontname, text = _font_for(page, text, fontname)
    fs = fontsize
    while fs >= min_fontsize:
        rc = page.insert_textbox(
            rect, text, fontsize=fs, fontname=fontname, color=color, rotate=rotate
        )
        if rc >= 0:
            return rect.height - rc
        fs -= 0.5
    raise ValueError(
        f"text does not fit in {rect.height:.0f}pt even at {min_fontsize}pt: {text[:60]!r}"
    )


@functools.lru_cache(maxsize=None)
def _font(name: str):
    return fitz.Font(name)


def _font_for(page, text: str, fontname: str) -> tuple[str, str]:
    """The font name to draw `text` with on `page`, embedding one if it must,
    and the text to draw.

    A built-in name (`helv`, `hebo`) is written as a simple font in a Latin-1
    encoding, and `insert_textbox` turns every other character into "?": an
    en dash in a page range, the Greek in "TGF-β", a curly quote, this
    module's own em dashes, an author's name in Cyrillic or Chinese. Text
    within Latin-1 keeps the built-in font, as before. Other text is drawn
    with the same face embedded whole (Nimbus Sans, which has Greek, Cyrillic
    and typographic punctuation), or, when that face lacks a character MuPDF's
    CJK fallback has, with that fallback. An embedded font is added to the
    document once and shared by every page that uses it; the CJK one is about
    3.5 MB, paid only by a PDF whose credits need it.

    The CJK fallback lacks a few characters the face has (the micro sign,
    which it drew as a NUL); each is drawn as its compatibility form (NFKC:
    µ -> μ) when the fallback has that.
    """
    name, font, text = _face(text, fontname)
    if name != fontname:
        page.insert_font(fontname=name, fontbuffer=font.buffer)
    return name, text


def _face(text: str, fontname: str) -> tuple[str, Any, str]:
    """(name, font, text) `_font_for` draws `text` with, without touching a page.

    `_measure` sizes text with this same font: a credit drawn in the CJK
    fallback but measured in Helvetica, whose Latin letters are narrower,
    got a box too short for it and was drawn stepped down below 9pt.
    """
    font = _font(fontname)
    if all(ord(c) <= 0xFF for c in text):
        return fontname, font, text
    missing = [c for c in text if not font.has_glyph(ord(c))]
    if not (missing and any(_font("cjk").has_glyph(ord(c)) for c in missing)):
        return f"figcite-{fontname}", font, text
    cjk = _font("cjk")
    return "figcite-cjk", cjk, "".join(_drawable(c, cjk) for c in text)


def _drawable(c: str, font) -> str:
    """`c`, or its compatibility form when only that is in `font`."""
    if font.has_glyph(ord(c)):
        return c
    k = unicodedata.normalize("NFKC", c)
    return k if k and all(font.has_glyph(ord(x)) for x in k) else c


def _caption(page, rect, text: str) -> None:
    """A caption under the image, or just inside its lower edge if there is no room.

    Placed against the part of the image that is on the page, and kept on the
    page. An image can overhang it (a full-bleed photo), and PyMuPDF draws text
    off the page without a word, so a box taken from the image's own edges cut
    a caption short at the side, or left it below the page, unseen.

    "Under" is as the page is shown. `rect` is in unrotated page space (as
    PyMuPDF reports images) and `page.rect` is the page as shown, so on a
    /Rotate page the image is turned into shown space, the box laid out
    there, turned back to draw, and the text turned with the page. Laid out
    in unrotated space, the caption ran sideways along the image's edge.

    Every content stream the drawing adds is marked (`MARK`), so a later
    `apply` can take the caption off again.
    """
    pr = page.rect
    rect = fitz.Rect(rect) * page.rotation_matrix
    h = 2 * CAPTION_PT + 6  # room for two wrapped lines
    bottom = min(max(rect.y1, pr.y0), pr.y1)
    y0 = bottom + 1
    if y0 + h > pr.y1:
        y0 = max(bottom - h - 1, pr.y0)
    x0 = max(min(rect.x0, pr.x1 - 120), pr.x0)
    box = fitz.Rect(x0, y0, min(max(rect.x1, x0 + 120), pr.x1), y0 + h)
    box = box * page.derotation_matrix
    rot = page.rotation
    before = set(page.get_contents())
    try:
        _fit_textbox(page, box, text, CAPTION_PT, "helv", GRAY, rotate=rot)
    except ValueError:
        # Never let a caption failure be invisible; shorten rather than drop it.
        _fit_textbox(
            page, box, text[:60] + "...", CAPTION_PT, "helv", GRAY, min_fontsize=4.0, rotate=rot
        )
    for xref in page.get_contents():
        if xref not in before:
            _mark(page.parent, xref)


def _credits_pages(doc, entries: list[str], missing_note: str) -> int:
    """Append credits page(s). Entries are measured, so nothing is silently lost."""
    last = doc[doc.page_count - 1].rect if doc.page_count else fitz.Rect(0, 0, 612, 792)
    m = 48
    width = last.width - 2 * m
    bottom = last.height - m - 40
    pages = 0
    page = None
    y = 0.0

    def new_page(n):
        nonlocal page, y, pages
        page = doc.new_page(width=last.width, height=last.height)
        _mark(page.parent, page.xref)
        pages += 1
        title = "Image credits" + (f" (cont. {n})" if n > 1 else "")
        used = _fit_textbox(
            page, fitz.Rect(m, m, m + width, m + 40), title, CREDITS_TITLE_PT, "hebo"
        )
        y = m + used + 10

    def place(text: str, color=None) -> None:
        nonlocal y
        needed = _measure(text, width, CREDITS_BODY_PT)
        if y + needed > bottom:
            new_page(pages + 1)
        # Taller than the page itself even on a fresh one: its box ran past
        # the bottom edge, where nothing shows it. Draw the words that fit
        # and carry the rest onto the next page. A page with no room for one
        # word under its heading cannot be split onto and is drawn as before.
        while y + needed + 4 > last.height:
            head, rest = _split_to_fit(text, width, CREDITS_BODY_PT, bottom - y)
            if not head:
                break
            _fit_textbox(
                page,
                fitz.Rect(m, y, m + width, y + _measure(head, width, CREDITS_BODY_PT) + 4),
                head,
                CREDITS_BODY_PT,
                "helv",
                color,
            )
            new_page(pages + 1)
            text, needed = rest, _measure(rest, width, CREDITS_BODY_PT)
        used = _fit_textbox(
            page,
            fitz.Rect(m, y, m + width, y + needed + 4),
            text,
            CREDITS_BODY_PT,
            "helv",
            color,
        )
        y += used + 6

    new_page(1)
    for line in entries:
        place(line)
    if missing_note:
        place("! " + missing_note, RED)
    return pages


def _split_to_fit(text: str, width: float, fontsize: float, room: float) -> tuple[str, str]:
    """The longest run of `text`'s leading words `_measure` fits in `room`, and the rest.

    `_measure` never shrinks as words are added, so the cut is found by
    bisection. A word wider than a line is drawn broken across lines, so it is
    cut at one of those breaks when only some of its lines fit. The head is ""
    when not even the first line fits.
    """

    def most(n: int, head) -> int:
        """The largest k up to n for which `head(k)` fits."""
        lo, hi = 0, n
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if _measure(head(mid), width, fontsize) <= room:
                lo = mid
            else:
                hi = mid - 1
        return lo

    words = text.split()
    n = most(len(words), lambda k: " ".join(words[:k]))
    head, rest = words[:n], words[n:]
    if rest:
        pieces = _pieces(rest[0], width, fontsize, _face(text, "helv")[1])
        k = most(len(pieces) - 1, lambda k: " ".join([*head, "".join(pieces[:k])]))
        if k:
            head.append("".join(pieces[:k]))
            rest[0] = "".join(pieces[k:])
    return " ".join(head), " ".join(rest)


def _pieces(word: str, width: float, fontsize: float, font) -> list[str]:
    """`word` as `insert_textbox` puts it on lines: whole when a line holds it,
    otherwise cut between characters, each line filled before the next."""
    if font.text_length(word, fontsize=fontsize) <= width:
        return [word]
    pieces, cur = [""], 0.0
    for c in word:
        w = font.text_length(c, fontsize=fontsize)
        if pieces[-1] and cur + w > width:
            pieces.append("")
            cur = 0.0
        pieces[-1] += c
        cur += w
    return pieces


def _measure(text: str, width: float, fontsize: float, fontname: str = "helv") -> float:
    """Height one entry needs, from real glyph widths rather than a guess:
    those of the font `_fit_textbox` will draw it with (see `_face`)."""
    _, font, text = _face(" ".join((text or "").split()), fontname)
    lines, cur = 1, 0.0
    for word in text.split():
        # A word wider than a line (a long URL, a title in Chinese) takes as
        # many lines as it is broken into; counted as one line, its box was too
        # short at any font size and the whole deck failed.
        *full, word = _pieces(word, width, fontsize, font)
        if full:
            lines += len(full) + (cur > 0)
            cur = 0.0
        # PyMuPDF's stub says int; the C call takes a float and layout is in points.
        w = font.text_length(word + " ", fontsize=fontsize)  # pyright: ignore[reportArgumentType]
        if cur + w > width:
            lines += 1
            cur = w
        else:
            cur += w
    return lines * fontsize * 1.35 + 4


def _write_manifest(path: str | Path, rows: list[dict]) -> dict:
    # The deck, one of the manifest's own files, or a stem kept whole: see
    # deck._write_manifest (`--manifest talk.cited` lost `.cited`).
    path = Path(path)
    stem = str(path.with_suffix("") if path.suffix.lower() in (".pdf", ".csv", ".json") else path)
    cols = [
        "n",
        "page",
        "matched_by",
        "confirmed",
        "doi",
        "short_cite",
        "citation",
        "license_url",
        "reuse",
        "source_kind",
        "captured_local",
        "context",
    ]
    with open(stem + ".csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            rec = r["record"]
            w.writerow(
                {
                    "n": r["n"],
                    "page": r["page"],
                    "matched_by": r["matched_by"],
                    "confirmed": getattr(rec, "confirmed", ""),
                    "doi": getattr(rec, "doi", "") or "",
                    "short_cite": getattr(rec, "short_cite", "") or "",
                    "citation": getattr(rec, "citation", "") or "",
                    "license_url": getattr(rec, "license_url", "") or "",
                    "reuse": getattr(rec, "reuse", "") or "",
                    "source_kind": getattr(rec, "source_kind", "") or "",
                    "captured_local": getattr(rec, "captured_local", "") or "",
                    "context": rec.context_line() if rec else "",
                }
            )
    with open(stem + ".json", "w", encoding="utf-8") as fh:
        json.dump(
            [
                {
                    **{k: v for k, v in r.items() if k != "record"},
                    "record": asdict(r["record"]) if r["record"] else None,
                }
                for r in rows
            ],
            fh,
            ensure_ascii=False,
            indent=2,
        )
    return {"csv": stem + ".csv", "json": stem + ".json"}
