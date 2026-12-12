"""Tasks A and B: find the DOI of a PDF, and of a web address.

Each adapter takes one input and returns an `Answer`. Adapters call each
tool's own public entry point with its offline-safe settings; anything a tool
does on the network goes through mocknet and is logged there.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Callable, Optional

from cases import PDF_CASES, URL_CASES, PdfCase, UrlCase


@dataclass
class Answer:
    doi: Optional[str] = None
    other: Optional[str] = None  # a non-DOI identifier (arXiv id, PMID, PMCID)
    note: str = ""
    error: Optional[str] = None


def _norm(d: Optional[str]) -> Optional[str]:
    return d.strip().lower() if d else None


def score(expected: Optional[str], ans: Answer, other_expected: Optional[str] = None) -> str:
    """ok | partial | miss | WRONG | error.

    A DOI other than the key is WRONG, including any DOI where the key says
    there is none. A non-DOI id ("type:value") is held to the key's
    `other_expected` the same way: one that differs from it, or any where the
    key has none, is WRONG. The right non-DOI id is "partial" when the paper
    also has a DOI the tool did not give, and "ok" when it has none."""
    if ans.error:
        return "error"
    if ans.doi:
        return "ok" if _norm(ans.doi) == _norm(expected) else "WRONG"
    if ans.other:
        if _norm(ans.other) != _norm(other_expected):
            return "WRONG"
        return "ok" if expected is None else "partial"
    if expected is None:
        return "ok"
    return "miss"


def _quiet():
    for name in ("pdf2doi", "metapub", "pypdf", "PyPDF2", "pdfminer", "eutils", "urllib3"):
        logging.getLogger(name).setLevel(logging.CRITICAL)


# ------------------------------------------------------------------- PDF


def figcite_pdf(path: Path, verify: bool) -> Answer:
    from figcite.crossref import fetch_work
    from figcite.pdfgrab import discover_doi

    doi, where = discover_doi(path)
    if not doi or not verify:
        return Answer(doi=doi, note=where)
    # what `figcite grab` does next: crossref.record_from_doi -> fetch_work
    if fetch_work(doi) is None:
        return Answer(note=f"{doi} rejected: not found in CrossRef")
    return Answer(doi=doi, note=where)


def pdf2doi_pdf(path: Path, verify: bool) -> Answer:
    import pdf2doi

    pdf2doi.config.set("verbose", False)
    pdf2doi.config.set("websearch", False)  # Google search: a live fetch, never mocked
    pdf2doi.config.set("save_identifier_metadata", False)  # never write into the input
    pdf2doi.config.set("webvalidation", verify)
    r = pdf2doi.pdf2doi(str(path)) or {}
    ident, kind = r.get("identifier"), (r.get("identifier_type") or "")
    if not ident:
        return Answer(note="no identifier")
    if kind.lower() == "doi":
        return Answer(doi=ident, note=r.get("method") or "")
    kind = kind.lower()
    other = ident if ident.lower().startswith(f"{kind}:") else f"{kind}:{ident}"
    return Answer(other=other, note=f"{kind} via {r.get('method')}")


def pydfdoi_pdf(path: Path, verify: bool) -> Answer:
    from pydfdoi.crossref import fetch_crossref_item
    from pydfdoi.pdf import extract_doi

    doi = extract_doi(path)
    if not doi or not verify:
        return Answer(doi=doi)
    # pydfdoi's own next step (pdf.extract_pdf_metadata) asks CrossRef
    if fetch_crossref_item(doi) is None:
        return Answer(note=f"{doi} rejected: not found in CrossRef")
    return Answer(doi=doi)


PDF_TOOLS: dict[str, Callable[[Path, bool], Answer]] = {
    "figcite": figcite_pdf,
    "pdf2doi": pdf2doi_pdf,
    "pydfdoi": pydfdoi_pdf,
}


def build_pdfs(root: Path) -> dict[str, Path]:
    out = {}
    for c in PDF_CASES:
        p = root / f"{c.id}.pdf"
        c.build(p)
        out[c.id] = p
    return out


def run_pdf(net, pdfs: dict[str, Path], repeats: int) -> dict:
    _quiet()
    res: dict = {"cases": [], "timing_ms": {}}
    scratch = Path(tempfile.mkdtemp(prefix="figcite-bench-pdf-"))
    try:
        for c in PDF_CASES:
            row = {"id": c.id, "what": c.what, "expected": c.doi, "tools": {}}
            for name, fn in PDF_TOOLS.items():
                for verify in (False, True):
                    key = f"{name}{'+verify' if verify else ''}"
                    # Each tool reads its own copy: no tool can see another's writes.
                    copy = scratch / key / f"{c.id}.pdf"
                    copy.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(pdfs[c.id], copy)
                    mark = net.mark()
                    with net.as_tool(key):
                        try:
                            ans = fn(copy, verify)
                        except Exception as e:  # a crash is a result, recorded as such
                            ans = Answer(error=f"{type(e).__name__}: {e}")
                    row["tools"][key] = {
                        **ans.__dict__,
                        "score": score(c.doi, ans, c.other_id),
                        "refused": net.refused_since(mark),
                    }
                    if copy.read_bytes() != pdfs[c.id].read_bytes():
                        row["tools"][key]["note"] += " [MODIFIED THE INPUT FILE]"
            res["cases"].append(row)

        # speed: extraction only (verify=False), so no tool's number includes
        # a network round trip that the mock makes free
        for name, fn in PDF_TOOLS.items():
            per_case = []
            for c in PDF_CASES:
                copy = scratch / name / f"{c.id}.pdf"
                shutil.copyfile(pdfs[c.id], copy)  # what the correctness pass left is not the input
                ts = []
                for _ in range(repeats):
                    t0 = time.perf_counter()
                    with net.as_tool(name):
                        try:
                            fn(copy, False)
                        except Exception:
                            pass
                    ts.append((time.perf_counter() - t0) * 1000)
                per_case.append(median(ts))
            res["timing_ms"][name] = {"median": median(per_case), "max": max(per_case)}
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return res


# ------------------------------------------------------------------- URL


def figcite_url(url: str) -> Answer:
    from figcite.browser import url_to_doi

    doi, evidence = url_to_doi(url)
    return Answer(doi=doi, note=evidence[:140])


def figcite_url_offline(url: str) -> Answer:
    from figcite.browser import doi_from_publisher_pattern, doi_from_url_text

    return Answer(doi=doi_from_url_text(url) or doi_from_publisher_pattern(url), note="no lookup")


def metapub_url(url: str) -> Answer:
    from metapub.urlreverse.urlreverse import get_article_info_from_url

    info = get_article_info_from_url(url)
    fmt = info.get("format")
    if fmt == "doi":
        return Answer(doi=info.get("doi"), note=getattr(info.get("method"), "__name__", ""))
    if fmt in ("pmid", "pmcid"):
        return Answer(other=f"{fmt}:{info.get(fmt)}", note=fmt)
    if fmt == "vip":
        vip = "/".join(str(info.get(k)) for k in ("volume", "issue", "first_page"))
        return Answer(other=f"vip:{vip}", note="vip")
    return Answer(note=str(fmt))


def citation_url_url(url: str) -> Answer:
    import citation_url

    r = citation_url.parse(url)
    prefix = getattr(r, "prefix", None)
    if prefix is None:
        return Answer(note=str(r))
    if prefix == "doi":
        return Answer(doi=r.identifier)
    return Answer(other=f"{prefix}:{r.identifier}")


def regex_url(url: str) -> Answer:
    from urllib.parse import unquote

    from pydfdoi.doi import find_doi

    return Answer(doi=find_doi(unquote(url)), note="plain DOI regex")


URL_TOOLS: dict[str, Callable[[str], Answer]] = {
    "figcite": figcite_url,
    "figcite (URL text only)": figcite_url_offline,
    "metapub": metapub_url,
    "citation-url": citation_url_url,
    "regex baseline": regex_url,
}
# whether the tool checks a candidate against a registry before answering
URL_VERIFIES = {
    "figcite": "every answer (CrossRef)",
    "figcite (URL text only)": "no",
    "metapub": "some publishers (doi.org)",
    "citation-url": "no",
    "regex baseline": "no",
}


def run_url(net) -> dict:
    _quiet()
    res: dict = {"cases": [], "timing_ms": {}}
    totals = {name: [] for name in URL_TOOLS}
    for c in URL_CASES:
        row = {
            "id": c.id,
            "url": c.url,
            "expected": c.doi,
            "source": c.source,
            "note": c.note,
            "tools": {},
        }
        for name, fn in URL_TOOLS.items():
            mark = net.mark()
            t0 = time.perf_counter()
            with net.as_tool(name):
                try:
                    ans = fn(c.url)
                except Exception as e:
                    ans = Answer(error=f"{type(e).__name__}: {e}")
            totals[name].append((time.perf_counter() - t0) * 1000)
            row["tools"][name] = {
                **ans.__dict__,
                "score": score(c.doi, ans, c.other_id),
                "refused": net.refused_since(mark),
            }
        res["cases"].append(row)
    for name, ts in totals.items():
        res["timing_ms"][name] = {"median": median(ts), "max": max(ts)}
    return res


__all__ = ["PdfCase", "UrlCase", "run_pdf", "run_url", "build_pdfs", "score", "Answer"]
