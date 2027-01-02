"""Read and write provenance inside a .pptx.

Matching an image on a slide back to a record is tried in three passes:
  1. exact sha256 against the manifest
  2. metadata still embedded in the media bytes
  3. perceptual dhash against the manifest (catches PowerPoint recompression)

The manifest's record goes first: a JPEG's EXIF carries only a citation and
reads back unconfirmed, while the manifest holds the whole, newest record.

Pass 3 results are reported as fuzzy and treated as unconfirmed.
"""

from __future__ import annotations

import csv
import json
import math
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any, Iterator, Optional

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

from . import store
from .provenance import Record, dhash_bytes, read_embedded, sha256_bytes

CAPTION_PREFIX = "figcite-caption"
CREDITS_MARKER = "figcite-credits-marker"
# What `apply` writes into alt text starts here; anything before it is the
# author's own description, which is kept.
ALT_MARK = "Source (figcite): "
ALT_JOIN = " — "
# Alt text nobody wrote: the file name PowerPoint and python-pptx fill in.
_FILE_NAME = re.compile(r"[^\n]*\.(?:png|jpe?g|gif|tiff?|bmp|webp|svg|emf|wmf|heic)", re.I)
NO_SOURCE_ALT = "Source not recorded (figcite found no provenance for this image)."
# How alt text from a figcite older than ALT_MARK ends: `Record.display()`, then
# the license.
_OLD_ALT = re.compile(
    r"(?:https://doi\.org/10\.\S+\]?|  \[UNCONFIRMED\])(?: License: \S+ \([a-z-]+\))?\Z"
)
CAPTION_PT = 8
CREDITS_TITLE_PT = 24
CREDITS_BODY_PT = 11
CREDITS_PER_SLIDE = 8

# The characters XML 1.0 cannot hold, escaped or not; lxml refuses any string
# with one in it. A record's text is whatever was pasted or read out of a file,
# and Office puts a vertical tab in copied text for a soft line break.
_NOT_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _xml_text(s: str) -> str:
    """`s` with each character XML cannot hold read as a space.

    Every string from a record goes through this on its way into the deck.
    python-pptx escapes the C0 controls in a run (as `_x000B_`) but not U+FFFE
    or U+FFFF, and an attribute such as alt text gets no escape at all, so
    `set_alt_text` failed the whole `apply` with lxml's "All strings must be
    XML compatible". A space is what a soft line break reads as on one line.
    """
    return _NOT_XML.sub(" ", s)


# ------------------------------------------------------------- traversal


def _tag(shape) -> str:
    """Local name of the shape's XML element: 'pic', 'sp', 'grpSp', ..."""
    return shape._element.tag.rsplit("}", 1)[-1]


def iter_pictures(slide) -> Iterator[tuple[Any, Any]]:
    """Yield (picture_shape, container) including pictures nested in groups.

    Dispatch is on the ELEMENT TAG, not on shape_type. python-pptx reports
    shape_type == PLACEHOLDER for a picture that occupies a layout placeholder,
    so a shape_type filter silently drops every image in a deck built on the
    stock theme layouts -- measured on a real 81-slide deck: 61 pictures, 0
    detected. The tag answers "is this a picture element", which is the actual
    question; shape_type answers "what role does this shape play in the layout",
    which is a different one.
    """

    def walk(shapes, container):
        for sh in shapes:
            t = _tag(sh)
            if t == "grpSp":
                yield from walk(sh.shapes, sh)
            elif t == "pic":
                yield sh, container

    yield from walk(slide.shapes, slide)


_EMU_PER_IN = 914400


def _slide_box(shape) -> tuple[int, int, int, int]:
    """(left, top, width, height) of `shape` on the SLIDE, in EMU.

    A shape inside a group stores its position in the group's child
    coordinate space; the group's `a:xfrm` maps that space onto its parent's:

        x' = off.x + (x - chOff.x) * ext.cx / chExt.cx

    PowerPoint moves a group by rewriting only its `a:off`, and resizes it by
    rewriting only `a:ext`, so reading a grouped picture's own numbers as
    slide positions puts its caption where the picture used to be. Each
    enclosing group is applied, innermost first. A group with no transform,
    or with a zero child extent, applies no offset or scale on that axis.
    Rotation and flips are not modelled: the box is the unrotated one.
    """
    x, y = shape.left or 0, shape.top or 0
    w, h = shape.width or 0, shape.height or 0
    el = shape._element.getparent()
    while el is not None and el.tag == qn("p:grpSp"):
        xfrm = el.find(f"{qn('p:grpSpPr')}/{qn('a:xfrm')}")
        parts = (
            None
            if xfrm is None
            else [xfrm.find(qn(t)) for t in ("a:off", "a:ext", "a:chOff", "a:chExt")]
        )
        if parts is not None and all(p is not None for p in parts):
            off, ext, ch_off, ch_ext = parts
            ccx, ccy = int(ch_ext.get("cx")), int(ch_ext.get("cy"))
            sx = int(ext.get("cx")) / ccx if ccx else 1.0
            sy = int(ext.get("cy")) / ccy if ccy else 1.0
            x = int(off.get("x")) + (x - int(ch_off.get("x"))) * sx
            y = int(off.get("y")) + (y - int(ch_off.get("y"))) * sy
            w, h = w * sx, h * sy
        el = el.getparent()
    return round(x), round(y), round(w), round(h)


def _cnvpr(shape):
    el = shape._element
    for attr in ("_nvXxPr", "nvPicPr", "nvSpPr", "nvGrpSpPr"):
        nv = getattr(el, attr, None)
        if nv is not None and getattr(nv, "cNvPr", None) is not None:
            return nv.cNvPr
    return None


def get_alt_text(shape) -> str:
    c = _cnvpr(shape)
    return (c.get("descr") or "") if c is not None else ""


def set_alt_text(shape, descr: str, title: str = "") -> bool:
    c = _cnvpr(shape)
    if c is None:
        return False
    c.set("descr", _xml_text(descr))
    if title:
        c.set("title", _xml_text(title))
    return True


def _own_alt_text(shape, source: str) -> str:
    """The description the deck's author gave a picture, without figcite's part.

    `source` is the picture's own source in full, which is all an older figcite
    wrote there.
    """
    descr = get_alt_text(shape).strip()
    if ALT_MARK in descr:
        return descr[: descr.index(ALT_MARK)].strip().removesuffix(ALT_JOIN.strip()).strip()
    if _FILE_NAME.fullmatch(descr):
        return ""
    c = _cnvpr(shape)
    title = (c.get("title") or "") if c is not None else ""
    # Under a title of figcite's own the text may still be the author's, typed
    # over the credit since.
    if title.startswith("figcite") and (
        descr in (NO_SOURCE_ALT, _xml_text(source).strip()) or _OLD_ALT.search(descr)
    ):
        return ""
    return descr


def _credit_alt_text(shape, credit: str, title: str, source: str = "") -> None:
    """Put `credit` after the author's own description, replacing an earlier one.

    An empty `credit` (no recorded source) leaves a described picture with the
    author's words alone. A title the author gave is kept too. `source` is what
    `_own_alt_text` needs.
    """
    c = _cnvpr(shape)
    if c is None:
        return
    own = _own_alt_text(shape, source)
    if credit:
        descr = (own + ALT_JOIN if own else "") + ALT_MARK + credit
    elif own:
        descr, title = own, ""
    else:
        descr = NO_SOURCE_ALT
    if (c.get("title") or "").startswith("figcite"):
        del c.attrib["title"]
    set_alt_text(shape, descr, "" if c.get("title") else title)


# ------------------------------------------------------------- matching


def match_picture(
    shape, manifest: Optional[dict[str, Record]] = None, fuzzy_distance: int = 6
) -> tuple[Optional[Record], str]:
    """(record, how it was matched)."""
    try:
        blob = shape.image.blob
    except Exception as e:
        return None, f"unreadable image ({e})"
    manifest = store.all_records() if manifest is None else manifest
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
        fuzzy.confirmed = False
        fuzzy.note = (
            fuzzy.note + f" [matched perceptually, hamming={dist}; the deck's copy was re-encoded]"
        ).strip()
        return fuzzy, f"manifest-dhash(d={dist})"
    return None, "no match"


# ------------------------------------------------------------- audit


def audit(pptx_path: str | Path, min_inches: float = 1.0) -> dict:
    prs = Presentation(str(pptx_path))
    manifest = store.all_records()
    rows: list[dict] = []
    for si, slide in enumerate(prs.slides, start=1):
        for pic, _ in iter_pictures(slide):
            _, _, w, h = _slide_box(pic)
            w_in, h_in = w / _EMU_PER_IN, h / _EMU_PER_IN
            rec, how = match_picture(pic, manifest)
            rows.append(
                {
                    "slide": si,
                    "shape": pic.name,
                    "size_in": [round(w_in, 2), round(h_in, 2)],
                    "decorative": w_in < min_inches and h_in < min_inches,
                    "matched_by": how,
                    "record": rec,
                    "alt_text": get_alt_text(pic),
                }
            )
    tagged = [r for r in rows if r["record"] is not None]
    unconfirmed = [r for r in tagged if not r["record"].confirmed]
    untagged = [r for r in rows if r["record"] is None and not r["decorative"]]
    return {
        "pptx": str(pptx_path),
        "pictures": len(rows),
        "tagged": len(tagged),
        "unconfirmed": len(unconfirmed),
        "untagged_substantive": len(untagged),
        "rows": rows,
    }


# ------------------------------------------------------------- writing


def _blank_layout(prs):
    for lay in prs.slide_layouts:
        if "blank" in (lay.name or "").lower():
            return lay
    return min(prs.slide_layouts, key=lambda lay: len(lay.placeholders))


def _drop_existing_figcite_shapes(prs) -> int:
    """Make apply() idempotent: strip captions/credits from a previous run."""
    n = 0

    def drop_captions(shapes) -> int:
        # Into groups too: the first thing done with a figure and its caption
        # is Ctrl+G, and a grouped caption left behind stacks a second copy.
        dropped = 0
        for sh in list(shapes):
            if _tag(sh) == "grpSp":
                dropped += drop_captions(sh.shapes)
            elif (sh.name or "").startswith(CAPTION_PREFIX):
                sh._element.getparent().remove(sh._element)
                dropped += 1
        return dropped

    for slide in prs.slides:
        n += drop_captions(slide.shapes)
    # remove old credits slides
    id_list = prs.slides._sldIdLst
    for sld_id in list(id_list):
        rid = sld_id.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
        slide = prs.slides.part.related_part(rid)
        names = [(sh.name or "") for sh in slide.slide.shapes]
        if any(nm.startswith(CREDITS_MARKER) for nm in names):
            # A slide that links to this one keeps its part in the file, so it
            # gives up its slide name: two parts may not share one.
            slide.partname = slide.package.next_partname("/ppt/slides/figcite-old-credits%d.xml")
            id_list.remove(sld_id)
            prs.slides.part.drop_rel(rid)
            n += 1
    # python-pptx names a new slide by the number of slides, so a gap left by a
    # credits slide that was not last gave the new one the last slide's name,
    # and one of the two was lost on saving.
    prs.part.rename_slide_parts([sld_id.rId for sld_id in id_list])
    return n


def _add_caption(slide, pic, text: str, index: int, prs) -> None:
    gap = Emu(int(0.04 * 914400))
    cap_h = Emu(int(0.26 * 914400))
    # The caption is added at slide level, so it takes the picture's SLIDE box,
    # which for a picture inside a moved or resized group is not its own.
    left, pic_top, width, pic_h = _slide_box(pic)
    # PowerPoint turns a picture about its centre, so the box it is drawn in
    # is the bounding box of the rotated one; the stored box is the unrotated
    # one, and a caption placed from it lands across a turned picture.
    turn = math.radians(pic.rotation or 0.0)
    cos, sin = abs(math.cos(turn)), abs(math.sin(turn))
    drawn_w, drawn_h = width * cos + pic_h * sin, width * sin + pic_h * cos
    left, pic_top = round(left + (width - drawn_w) / 2), round(pic_top + (pic_h - drawn_h) / 2)
    width, pic_h = round(drawn_w), round(drawn_h)
    top = pic_top + pic_h + gap
    if top + cap_h > prs.slide_height:
        # No room below: sit on the foot of the image as shown, which for a
        # picture that runs off the slide is the slide's own foot.
        top = min(pic_top + pic_h, prs.slide_height) - cap_h
    top = max(top, 0)
    tb = slide.shapes.add_textbox(Emu(left), Emu(top), Emu(width), cap_h)
    tb.name = f"{CAPTION_PREFIX}-{index}"
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    p = tf.paragraphs[0]
    run = p.add_run()
    run.text = _xml_text(text)
    run.font.size = Pt(CAPTION_PT)
    run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
    run.font.italic = True


def _add_credits_slides(prs, entries: list[str], missing_note: str) -> int:
    lay = _blank_layout(prs)
    chunks = [
        entries[i : i + CREDITS_PER_SLIDE] for i in range(0, len(entries), CREDITS_PER_SLIDE)
    ] or [[]]
    made = 0
    for ci, chunk in enumerate(chunks):
        slide = prs.slides.add_slide(lay)
        made += 1
        m = Emu(int(0.6 * 914400))
        # An extent is ST_PositiveCoordinate (never below 0); on a slide
        # narrower than the two margins, or shorter than the body's top and
        # bottom margins, the fixed layout came out negative and invalid.
        width = Emu(max(0, prs.slide_width - 2 * m))
        title = slide.shapes.add_textbox(m, m, width, Emu(int(0.7 * 914400)))
        title.name = f"{CREDITS_MARKER}-{ci}"
        tp = title.text_frame.paragraphs[0]
        tr = tp.add_run()
        tr.text = "Image credits" + (f" ({ci + 1}/{len(chunks)})" if len(chunks) > 1 else "")
        tr.font.size = Pt(CREDITS_TITLE_PT)
        tr.font.bold = True

        body = slide.shapes.add_textbox(
            m,
            m + Emu(int(0.9 * 914400)),
            width,
            Emu(max(0, prs.slide_height - m - Emu(int(1.5 * 914400)))),
        )
        body.name = f"{CREDITS_MARKER}-body-{ci}"
        tf = body.text_frame
        tf.word_wrap = True
        first = True
        for line in chunk:
            p = tf.paragraphs[0] if first else tf.add_paragraph()
            first = False
            r = p.add_run()
            r.text = _xml_text(line)
            r.font.size = Pt(CREDITS_BODY_PT)
        if ci == len(chunks) - 1 and missing_note:
            # A credits list with no entries (every picture unsourced) has not
            # used the frame's own first paragraph yet; adding one left it empty.
            p = tf.paragraphs[0] if first else tf.add_paragraph()
            r = p.add_run()
            r.text = missing_note
            r.font.size = Pt(CREDITS_BODY_PT)
            r.font.italic = True
            r.font.color.rgb = RGBColor(0xB0, 0x40, 0x40)
    return made


def _credit_line(n: int, rec: Record, allow_unconfirmed: bool) -> str:
    """Credits entry `n`, written from `rec`."""
    if rec.confirmed or allow_unconfirmed:
        line = f"[{n}] {rec.display()}"
        # A license read off an unconfirmed source is unreliable too,
        # so it only ships alongside a citation we are willing to print.
        if rec.license_url:
            line += f"  License: {rec.license_url} ({rec.reuse})"
        elif rec.reuse and rec.reuse != "unknown":
            line += f"  Reuse: {rec.reuse}"
        return line
    # The candidate name is deliberately withheld from the deck: a
    # deck gets presented and forwarded, and a labelled guess still
    # reads as an attribution once it is on a screen. It stays
    # visible in `figcite pending` and in the manifest.
    return f"[{n}] SOURCE UNCONFIRMED — resolve with `figcite pending` before this deck leaves your hands"


def apply(
    pptx_path: str | Path,
    out_path: str | Path,
    *,
    captions: bool = True,
    credits: bool = True,
    caption_own_work: bool = False,
    manifest_path: Optional[str | Path] = None,
    allow_unconfirmed: bool = False,
    min_inches: float = 1.0,
) -> dict:
    """Write provenance into a deck. Returns a summary dict."""
    prs = Presentation(str(pptx_path))
    manifest = store.all_records()

    removed = _drop_existing_figcite_shapes(prs)

    numbering: dict[str, int] = {}
    credited: dict[str, Record] = {}  # key -> the record its entry is written from
    entry_counts: dict[int, int] = {}
    entries: list[str] = []
    rows: list[dict] = []
    missing: list[int] = []
    next_n = 1

    for si, slide in enumerate(prs.slides, start=1):
        for pic, _ in iter_pictures(slide):
            _, _, w, h = _slide_box(pic)
            w_in, h_in = w / _EMU_PER_IN, h / _EMU_PER_IN
            decorative = w_in < min_inches and h_in < min_inches
            rec, how = match_picture(pic, manifest)

            if rec is None:
                if not decorative:
                    missing.append(si)
                    _credit_alt_text(pic, "", "figcite: unsourced")
                rows.append(
                    {
                        "slide": si,
                        "shape": pic.name,
                        "matched_by": how,
                        "n": None,
                        "record": None,
                    }
                )
                continue

            # Dedupe by what the credit will SAY. Keying on the per-image hash
            # gave a real deck 15 separate entries all reading "This work".
            # A DOI is case-insensitive, and CrossRef and a hand-typed `--doi`
            # spell the same one differently.
            key = (rec.doi or "").lower() or rec.citation or rec.short_cite or rec.sha256
            if key not in numbering:
                numbering[key] = next_n
                next_n += 1
                credited[key] = rec
            elif rec.confirmed and not credited[key].confirmed:
                # The entry is about the SOURCE. Once any figure of it is
                # confirmed the citation may be printed, whichever slide that
                # figure is on: taking the first figure met withheld it when an
                # unconfirmed (e.g. perceptually matched) copy came first.
                credited[key] = rec
            n = numbering[key]
            entry_counts[n] = entry_counts.get(n, 0) + 1

            source = rec.display()
            if rec.license_url:
                source += f" License: {rec.license_url} ({rec.reuse})"
            # A guess is withheld here for the reason `_credit_line` gives: alt
            # text travels with the deck and is read aloud.
            shown = rec.confirmed or allow_unconfirmed
            alt = source if shown else "unconfirmed, see `figcite pending`"
            _credit_alt_text(pic, alt, f"figcite [{n}]", source)

            own_work = rec.source_kind == "generated"
            if captions and not (own_work and not caption_own_work):
                if rec.confirmed or allow_unconfirmed:
                    cap = f"[{n}] {rec.short_cite or rec.citation[:60]}"
                    if rec.doi:
                        cap += f" · doi:{rec.doi}"
                else:
                    cap = f"[{n}] source unconfirmed"
                _add_caption(slide, pic, cap, n, prs)

            rows.append(
                {
                    "slide": si,
                    "shape": pic.name,
                    "matched_by": how,
                    "n": n,
                    "record": rec,
                }
            )

    for key, n in numbering.items():
        line = _credit_line(n, credited[key], allow_unconfirmed)
        if entry_counts[n] > 1:
            line += f"  ({entry_counts[n]} figures)"
        entries.append(line)
    missing_note = ""
    if missing:
        uniq = sorted(set(missing))
        missing_note = (
            f"⚠ {len(missing)} image(s) on slide(s) "
            f"{', '.join(map(str, uniq))} have no recorded source."
        )
    if credits:
        _add_credits_slides(prs, entries, missing_note)

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_path))

    written = None
    if manifest_path:
        written = _write_manifest(manifest_path, rows)

    return {
        "out": str(out_path),
        "pictures": len(rows),
        "cited": len(entries),
        "unsourced": len(missing),
        "removed_prior_figcite_shapes": removed,
        "manifest": written,
        "entries": entries,
        "rows": rows,
    }


def _write_manifest(path: str | Path, rows: list[dict]) -> dict:
    path = Path(path)
    # As `apply` does for the deck: a manifest directory that does not exist
    # yet failed the command after the cited deck had already been written.
    path.parent.mkdir(parents=True, exist_ok=True)
    # `path` is the deck the manifest describes (apply's default), one of the
    # manifest's own two files, or the stem `apply --manifest` documents. Only
    # the first two carry a suffix to swap: cutting any suffix turned the stem
    # `talk.cited` into `talk`, and the manifest landed on the user's own
    # talk.csv / talk.json.
    stem = path.with_suffix("") if path.suffix.lower() in (".pptx", ".csv", ".json") else path
    csv_path = str(stem) + ".csv"
    json_path = str(stem) + ".json"
    cols = [
        "n",
        "slide",
        "shape",
        "matched_by",
        "confirmed",
        "doi",
        "short_cite",
        "citation",
        "license_url",
        "reuse",
        "retracted",
        "adapted_from",
        "source_kind",
        "sha256",
        "captured_local",
    ]
    # A record's text came from a file figcite may not have written: JSON can
    # spell a lone surrogate (as `os.fsdecode` makes of a non-UTF-8 name),
    # which strict UTF-8 refuses, failing the whole `apply` after the deck was
    # saved. `backslashreplace` writes it as `\udcff`, which in the JSON is
    # that character's own escape, so the record reads back exactly.
    with open(csv_path, "w", newline="", encoding="utf-8", errors="backslashreplace") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            rec: Optional[Record] = r["record"]
            w.writerow(
                {
                    "n": r["n"],
                    "slide": r["slide"],
                    "shape": r["shape"],
                    "matched_by": r["matched_by"],
                    "confirmed": getattr(rec, "confirmed", ""),
                    "doi": getattr(rec, "doi", "") or "",
                    "short_cite": getattr(rec, "short_cite", "") or "",
                    "citation": getattr(rec, "citation", "") or "",
                    "license_url": getattr(rec, "license_url", "") or "",
                    "reuse": getattr(rec, "reuse", "") or "",
                    "retracted": getattr(rec, "retracted", ""),
                    "adapted_from": getattr(rec, "adapted_from", "") or "",
                    "source_kind": getattr(rec, "source_kind", "") or "",
                    "sha256": getattr(rec, "sha256", "") or "",
                    "captured_local": getattr(rec, "captured_local", "") or "",
                }
            )
    with open(json_path, "w", encoding="utf-8", errors="backslashreplace") as fh:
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
    return {"csv": csv_path, "json": json_path}
