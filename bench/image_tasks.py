"""Task C: given a figure that went through an export, which registered figure is it?

Corpus ("registered"): the repo's real figure (demo/capsicum-traits.png),
public-domain/CC0 sample images bundled in the scikit-image wheel, and
deterministic chart-like figures drawn here. A second set of images and charts
is never registered: any answer for those is a false match.

Each registered figure is pushed through the transforms a figure meets on its
way into and out of a slide deck. Every matcher sees the same corpus and the
same queries, and answers with a figure id or nothing.
"""

from __future__ import annotations

import io
import random
import time
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from types import SimpleNamespace
from typing import Callable, Optional

from PIL import Image, ImageDraw, ImageOps

REPO = Path(__file__).resolve().parent.parent

# Files bundled in the scikit-image wheel (skimage/data/), read directly so
# nothing is downloaded. Licences are in each skimage.data function's
# docstring: public domain or CC0, except page and moon, which state none.
# They are read at run time and never committed here.
SKIMAGE_REGISTERED = [
    "astronaut.png",
    "camera.png",
    "coffee.png",
    "coins.png",
    "ihc.png",
    "page.png",
    "rocket.jpg",
    "chelsea.png",
    "moon.png",
    "brick.png",
]
SKIMAGE_UNREGISTERED = [
    "grass.png",
    "gravel.png",
    "horse.png",
    "retina.jpg",
    "text.png",
    "microaneurysms.png",
    "hubble_deep_field.jpg",
    "cell.png",
]
N_CHARTS_REGISTERED = 6
N_CHARTS_UNREGISTERED = 4


def _png(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _chart(seed: int) -> Image.Image:
    """A bar/line figure in one house style: the realistic near-duplicate case."""
    rng = random.Random(seed)  # nosec B311 - deterministic test data, not security
    w, h = 800, 560
    im = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(im)
    d.line([(70, 40), (70, h - 60), (w - 30, h - 60)], fill="black", width=3)
    kind = seed % 2
    n = 8
    vals = [rng.uniform(0.1, 1.0) for _ in range(n)]
    step = (w - 120) / n
    pts = []
    for i, v in enumerate(vals):
        x0 = 80 + i * step
        top = h - 60 - v * (h - 120)
        if kind == 0:
            d.rectangle([x0 + 8, top, x0 + step - 8, h - 62], fill=(40, 90, 160), outline="black")
        pts.append((x0 + step / 2, top))
        d.text((x0 + step / 3, h - 50), f"g{i}", fill="black")
    if kind == 1:
        d.line(pts, fill=(200, 60, 40), width=4)
        for x, y in pts:
            d.ellipse([x - 6, y - 6, x + 6, y + 6], fill=(200, 60, 40))
    d.text((w // 2 - 60, 10), f"Figure {seed}: response by group", fill="black")
    return im


def load_images() -> tuple[dict[str, bytes], dict[str, bytes]]:
    import skimage

    data = Path(skimage.__file__).parent / "data"

    def sk(name: str) -> bytes:
        return _png(Image.open(data / name).convert("RGB"))

    reg = {"capsicum (repo)": (REPO / "demo" / "capsicum-traits.png").read_bytes()}
    reg |= {f"skimage:{n}": sk(n) for n in SKIMAGE_REGISTERED}
    reg |= {f"chart{i}": _png(_chart(i)) for i in range(N_CHARTS_REGISTERED)}
    unreg = {f"skimage:{n}": sk(n) for n in SKIMAGE_UNREGISTERED}
    unreg |= {
        f"chart{i}": _png(_chart(i))
        for i in range(N_CHARTS_REGISTERED, N_CHARTS_REGISTERED + N_CHARTS_UNREGISTERED)
    }
    return reg, unreg


# ---------------------------------------------------------------- transforms


def _open(b: bytes) -> Image.Image:
    return Image.open(io.BytesIO(b)).convert("RGB")


def _jpeg(im: Image.Image, q: int, mode="RGB") -> bytes:
    buf = io.BytesIO()
    im.convert(mode).save(buf, "JPEG", quality=q)
    return buf.getvalue()


def _scale(im, f):
    return im.resize(
        (max(8, round(im.width * f)), max(8, round(im.height * f))), Image.Resampling.LANCZOS
    )


def _crop_frac(im, f):
    dx, dy = round(im.width * f), round(im.height * f)
    return im.crop((dx, dy, im.width - dx, im.height - dy))


def _pdf_roundtrip(b: bytes) -> bytes:
    """Placed 4 inches wide in a PDF page, then the page rasterised at 96 dpi."""
    import pymupdf

    im = _open(b)
    wpt = 288.0
    hpt = wpt * im.height / im.width
    doc = pymupdf.open()
    page = doc.new_page(width=wpt + 72, height=hpt + 72)
    rect = pymupdf.Rect(36, 36, 36 + wpt, 36 + hpt)
    page.insert_image(rect, stream=_jpeg(im, 85))
    pix = page.get_pixmap(dpi=96, clip=rect)
    out = pix.tobytes("png")
    doc.close()
    return out


def _snip_with_margin(im):
    """A screen snip that caught some slide around the figure."""
    m = round(max(im.width, im.height) * 0.12)
    return ImageOps.expand(im, border=m, fill="white")


TRANSFORMS: dict[str, Callable[[bytes], bytes]] = {
    "re-saved PNG": lambda b: _png(_open(b)),
    "downscaled 50%": lambda b: _png(_scale(_open(b), 0.5)),
    "thumbnail 160px wide": lambda b: _png(_scale(_open(b), 160 / _open(b).width)),
    "JPEG q75": lambda b: _jpeg(_open(b), 75),
    "JPEG q30": lambda b: _jpeg(_open(b), 30),
    "CMYK round trip": lambda b: _png(_open(_jpeg(_open(b), 90, "CMYK"))),
    "PDF export, re-rasterised 96dpi": _pdf_roundtrip,
    "snip with 12% slide margin": lambda b: _png(_snip_with_margin(_open(b))),
    "crop 10% each edge": lambda b: _png(_crop_frac(_open(b), 0.10)),
    "centre panel (middle 50%)": lambda b: _png(_crop_frac(_open(b), 0.25)),
    "rotated 90deg": lambda b: _png(_open(b).rotate(90, expand=True)),
    "mirrored": lambda b: _png(ImageOps.mirror(_open(b))),
}


# ------------------------------------------------------------------ matchers


@dataclass
class Index:
    build: Callable[[dict[str, bytes], Path], object]
    query: Callable[[object, bytes], Optional[str]]


def _figcite_index(reg: dict[str, bytes], work: Path, with_orb: bool):
    from figcite import corpus
    from figcite.provenance import dhash_bytes

    img_dir = work / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for i, (fid, blob) in enumerate(reg.items()):
        rel = f"fig{i}.png"
        (img_dir / rel).write_bytes(blob)
        if with_orb:
            corpus.write_descriptors(rel, blob)  # what `figcite corpus build` caches
        rows.append(
            SimpleNamespace(
                doi=fid, pmcid=f"PMC{i}", label=fid, dhash=dhash_bytes(blob), image_path=rel
            )
        )
    return SimpleNamespace(rows=rows, image_root=img_dir, descriptor_dir=corpus.DESCRIPTOR_DIR)


def figcite_dhash() -> Index:
    from figcite import match

    def q(ix, blob):
        v = match.by_dhash(blob, ix.rows)
        return v.doi if isinstance(v, match.Match) else None

    return Index(lambda reg, work: _figcite_index(reg, work, False), q)


def figcite_whereis() -> Index:
    """dhash, then ORB when dhash has no hit: the order service.whereis uses."""
    from figcite import match

    def q(ix, blob):
        v = match.by_dhash(blob, ix.rows)
        if not isinstance(v, match.Match):
            v = match.by_orb(blob, ix.rows, ix.image_root, ix.descriptor_dir)
        return v.doi if isinstance(v, match.Match) else None

    return Index(lambda reg, work: _figcite_index(reg, work, True), q)


def imagehash_nearest(fn_name: str, threshold: int) -> Index:
    """Nearest neighbour within a Hamming threshold. 10 is imagededup's
    documented default for hash methods; 6 is figcite's dhash threshold."""
    import imagehash

    fn = getattr(imagehash, fn_name)

    def build(reg, _work):  # Index.build's shape; hashes need no scratch dir
        return [(fid, fn(_open(b))) for fid, b in reg.items()]

    def q(ix, blob):
        h = fn(_open(blob))
        best_d, best = min(((h - hh, fid) for fid, hh in ix), key=lambda t: t[0])
        return best if best_d <= threshold else None

    return Index(build, q)


def imagehash_crop_resistant() -> Index:
    """imagehash.crop_resistant_hash with its documented default match test."""
    import imagehash

    def build(reg, _work):  # Index.build's shape; hashes need no scratch dir
        return [(fid, imagehash.crop_resistant_hash(_open(b))) for fid, b in reg.items()]

    def q(ix, blob):
        h = imagehash.crop_resistant_hash(_open(blob))
        hits = [(fid, hh) for fid, hh in ix if h.matches(hh)]
        if not hits:
            return None
        # rank by the library's own distance (lower is closer)
        return min(hits, key=lambda t: h - t[1])[0]

    return Index(build, q)


def matchers() -> dict[str, Index]:
    return {
        "figcite dhash": figcite_dhash(),
        "figcite whereis (dhash+ORB)": figcite_whereis(),
        "imagehash dhash <=6": imagehash_nearest("dhash", 6),
        "imagehash dhash <=10": imagehash_nearest("dhash", 10),
        "imagehash phash <=10": imagehash_nearest("phash", 10),
        "imagehash whash <=10": imagehash_nearest("whash", 10),
        "imagehash crop_resistant": imagehash_crop_resistant(),
    }


def outcome(expected: Optional[str], got: Optional[str]) -> str:
    """ok | miss | WRONG. Any answer for an unregistered image is WRONG."""
    if got is None:
        return "ok" if expected is None else "miss"
    return "ok" if got == expected else "WRONG"


def run_images(work: Path) -> dict:
    reg, unreg = load_images()
    queries: list[tuple[str, Optional[str], bytes]] = []  # (transform, expected id, bytes)
    for t, fn in TRANSFORMS.items():
        for fid, blob in reg.items():
            queries.append((t, fid, fn(blob)))
    real_crop = (REPO / "docs" / "img" / "whereis-query.png").read_bytes()
    queries.append(
        ("real crop from the repo (docs/img/whereis-query.png)", "capsicum (repo)", real_crop)
    )
    for fid, blob in unreg.items():
        queries.append(("unregistered image (any answer is false)", None, blob))
    for fid, blob in unreg.items():
        queries.append(("unregistered, JPEG q75", None, _jpeg(_open(blob), 75)))

    res: dict = {
        "corpus_size": len(reg),
        "unregistered": len(unreg),
        "by_transform": {},
        "totals": {},
        "timing_ms": {},
    }
    for name, m in matchers().items():
        t0 = time.perf_counter()
        ix = m.build(reg, work / name.replace(" ", "_"))
        build_ms = (time.perf_counter() - t0) * 1000
        times, tally = [], {"ok": 0, "WRONG": 0, "miss": 0}
        for t, exp, blob in queries:
            t1 = time.perf_counter()
            got = m.query(ix, blob)
            times.append((time.perf_counter() - t1) * 1000)
            out = outcome(exp, got)
            tally[out] += 1
            cell = (
                res["by_transform"]
                .setdefault(t, {})
                .setdefault(name, {"ok": 0, "WRONG": 0, "miss": 0, "n": 0})
            )
            cell[out] += 1
            cell["n"] += 1
        res["totals"][name] = tally
        res["timing_ms"][name] = {
            "index_total": build_ms,
            "query_median": median(times),
            "query_max": max(times),
        }
    return res
