"""The shared task set: every tool gets exactly these inputs and these answers.

Where each known answer comes from is stated next to it, because a benchmark
is only as good as its answer key:

  repo-live   verified against the real registry by figcite's own live tests
              (tests/test_browser.py, tests/test_live.py). Written by the
              project under test, so a bias toward figcite's reading is
              possible; it is the best key available offline.
  url-text    the DOI is spelled out in the URL itself.
  convention  a publisher's documented URL->DOI rule (bioRxiv, eLife, Nature).
  built       the input was generated here, so the answer is whatever was
              written into it.

No case needs the network: the registries are mocked (mocknet.py) and the
mock's knowledge is the `REGISTRY` below.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from mocknet import Registry

# ----------------------------------------------------------------- registry

# DOIs registered with CrossRef. Includes DOIs that are only CITED by a test
# document: they are real works, so a tool that verifies a cited DOI will find
# it exists -- which is exactly why verification cannot catch misattribution.
CROSSREF_DOIS = {
    "10.1111/nph.71477",
    "10.3389/fpls.2017.00491",
    "10.1038/msb.2013.40",
    "10.1371/journal.pbio.1001841",
    "10.1016/j.ympev.2025.108410",
    "10.1038/s41598-019-42976-3",
    "10.1016/j.cell.2025.03.028",
    "10.1016/j.molp.2018.04.006",
    "10.1016/j.celrep.2026.117555",
    "10.1242/dev.01955",
    "10.1104/pp.19.01474",
    "10.1101/174094",
    "10.7554/elife.48571",
    "10.1371/journal.pone.0154075",
    "10.1073/pnas.2015628117",
    "10.1101/2020.03.22.002386",
    "10.1007/978-3-030-58452-8_13",
    "10.1080/00031305.2016.1154108",
    "10.1021/acs.jcim.0c00942",
    "10.3390/horticulturae6040087",
    "10.1038/s41586-020-2649-2",
    "10.1002/(sici)1097-0258(19980815/30)17:15/16<1661::aid-sim968>3.0.co;2-2",
}
# DataCite-registered (Zenodo, arXiv). doi.org resolves them; CrossRef's API
# does not hold them. The mock models that class, not a specific record.
DATACITE_DOIS = {"10.5281/zenodo.7654321", "10.48550/arxiv.2101.00001"}


def registry() -> Registry:
    return Registry(
        dois=CROSSREF_DOIS | DATACITE_DOIS,
        crossref_dois=set(CROSSREF_DOIS),
        # repo-live: tests/test_live.py::test_real_identifier_paths_resolve_and_discriminate
        pii_to_doi={
            "S0092867425003460": "10.1016/j.cell.2025.03.028",
            "S1674205218301564": "10.1016/j.molp.2018.04.006",
            "S2211124726006339": "10.1016/j.celrep.2026.117555",
        },
        pmid_to_doi={"16107481": "10.1242/dev.01955"},
        pmcid_to_doi={"PMC7140940": "10.1104/pp.19.01474"},
    )


# ---------------------------------------------------------------- URL -> DOI


@dataclass(frozen=True)
class UrlCase:
    id: str
    url: str
    doi: Optional[str]  # None: no DOI can be read from this address offline
    source: str
    note: str = ""
    other_id: Optional[str] = None  # "type:value" of a non-DOI id the address carries


URL_CASES = [
    UrlCase(
        "u01",
        "https://nph.onlinelibrary.wiley.com/doi/10.1111/nph.71477",
        "10.1111/nph.71477",
        "repo-live",
    ),
    UrlCase(
        "u02",
        "https://www.frontiersin.org/journals/plant-science/articles/10.3389/fpls.2017.00491/full",
        "10.3389/fpls.2017.00491",
        "repo-live",
    ),
    UrlCase(
        "u03",
        "https://link.springer.com/content/pdf/10.1038/msb.2013.40.pdf",
        "10.1038/msb.2013.40",
        "repo-live",
    ),
    UrlCase(
        "u04",
        "https://journals.plos.org/plosbiology/article?id=10.1371/journal.pbio.1001841",
        "10.1371/journal.pbio.1001841",
        "repo-live",
    ),
    UrlCase(
        "u05",
        "https://doi.org/10.1016/j.ympev.2025.108410",
        "10.1016/j.ympev.2025.108410",
        "repo-live",
    ),
    UrlCase(
        "u06",
        "https://www.nature.com/articles/s41598-019-42976-3",
        "10.1038/s41598-019-42976-3",
        "repo-live",
    ),
    UrlCase(
        "u07",
        "https://www.sciencedirect.com/science/article/abs/pii/S0092867425003460",
        "10.1016/j.cell.2025.03.028",
        "repo-live",
        "Elsevier PII",
    ),
    UrlCase(
        "u08",
        "https://www.cell.com/molecular-plant/fulltext/S1674-2052(18)30156-4",
        "10.1016/j.molp.2018.04.006",
        "repo-live",
        "Cell Press punctuated PII",
    ),
    UrlCase(
        "u09",
        "https://ars.els-cdn.com/content/image/1-s2.0-S2211124726006339-gr1_lrg.jpg",
        "10.1016/j.celrep.2026.117555",
        "repo-live",
        "high-res figure link",
    ),
    UrlCase(
        "u10",
        "https://pubmed.ncbi.nlm.nih.gov/16107481/",
        "10.1242/dev.01955",
        "repo-live",
        "PMID",
        other_id="pmid:16107481",
    ),
    UrlCase(
        "u11",
        "https://pmc.ncbi.nlm.nih.gov/articles/PMC7140940/",
        "10.1104/pp.19.01474",
        "repo-live",
        "PMCID",
        other_id="pmcid:PMC7140940",
    ),
    UrlCase(
        "u12",
        "https://academic.oup.com/plphys/article/194/1/258/7273633",
        None,
        "repo-live",
        "DOI only on the page itself",
    ),
    UrlCase("u13", "https://example.org/no/identifier/here", None, "repo-live", "negative control"),
    UrlCase(
        "u14",
        "http://www.biorxiv.org/content/early/2017/08/09/174094",
        "10.1101/174094",
        "convention",
        "old bioRxiv path",
    ),
    UrlCase(
        "u15",
        "https://elifesciences.org/articles/48571",
        "10.7554/eLife.48571",
        "convention",
        "eLife article number",
    ),
    UrlCase(
        "u16",
        "https://onlinelibrary.wiley.com/doi/epdf/10.1111/nph.71477",
        "10.1111/nph.71477",
        "url-text",
    ),
    UrlCase(
        "u17",
        "https://journals.plos.org/plosone/article?id=10.1371%2Fjournal.pone.0154075",
        "10.1371/journal.pone.0154075",
        "url-text",
        "percent-encoded",
    ),
    UrlCase(
        "u18",
        "https://www.pnas.org/doi/10.1073/pnas.2015628117",
        "10.1073/pnas.2015628117",
        "url-text",
    ),
    UrlCase(
        "u19",
        "https://www.biorxiv.org/content/10.1101/2020.03.22.002386v1.full",
        "10.1101/2020.03.22.002386",
        "url-text",
        "version + .full tail",
    ),
    UrlCase(
        "u20",
        "https://link.springer.com/chapter/10.1007/978-3-030-58452-8_13",
        "10.1007/978-3-030-58452-8_13",
        "url-text",
    ),
    UrlCase(
        "u21",
        "https://www.tandfonline.com/doi/full/10.1080/00031305.2016.1154108",
        "10.1080/00031305.2016.1154108",
        "url-text",
    ),
    UrlCase(
        "u22",
        "https://pubs.acs.org/doi/10.1021/acs.jcim.0c00942",
        "10.1021/acs.jcim.0c00942",
        "url-text",
    ),
    UrlCase(
        "u23",
        "https://doi.org/10.5281/zenodo.7654321",
        "10.5281/zenodo.7654321",
        "url-text",
        "DataCite DOI",
    ),
    UrlCase(
        "u24",
        "https://arxiv.org/abs/2101.00001",
        "10.48550/arXiv.2101.00001",
        "convention",
        "arXiv DataCite DOI",
        other_id="arxiv:2101.00001",
    ),
]


# ---------------------------------------------------------------- PDF -> DOI

OWN = "10.1016/j.celrep.2026.117555"
CITED = "10.1038/s41586-020-2649-2"
SICI = "10.1002/(SICI)1097-0258(19980815/30)17:15/16<1661::AID-SIM968>3.0.CO;2-2"
ZENODO = "10.5281/zenodo.7654321"

BODY = (
    "Abstract. We measured something. As shown previously by Harris et al.\n"
    f"(https://doi.org/{CITED}), arrays are useful."
)


@dataclass(frozen=True)
class PdfCase:
    id: str
    what: str
    doi: Optional[str]
    build: Callable[[Path], None]
    other_id: Optional[str] = None  # "type:value" of the non-DOI id the paper has


def _doc(pages: list[str]):
    import pymupdf

    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        y = 72
        for line in text.split("\n"):
            page.insert_text((72, y), line, fontsize=10)
            y += 14
    return doc


def _save(doc, out: Path, *, meta: Optional[dict] = None, xmp: Optional[str] = None):
    if meta:
        doc.set_metadata(meta)
    if xmp:
        doc.set_xml_metadata(xmp)
    doc.save(str(out))
    doc.close()


def _custom_info(out: Path, key: str, value: str):
    """A custom /Info key, which PyMuPDF's set_metadata cannot write."""
    from pypdf import PdfReader, PdfWriter

    w = PdfWriter(clone_from=PdfReader(str(out)))
    w.add_metadata({key: value})
    buf = io.BytesIO()
    w.write(buf)
    out.write_bytes(buf.getvalue())


def _xmp(doi: str) -> str:
    return (
        '<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
        'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/">'
        f"<prism:doi>{doi}</prism:doi></rdf:Description></rdf:RDF></x:xmpmeta>"
        '<?xpacket end="w"?>'
    )


def _b_subject(out):
    _save(_doc([BODY]), out, meta={"subject": f"Cell Reports, 45 (2026) 117555. doi:{OWN}"})


def _b_info_doi_key(out):
    _save(_doc(["A title page with no identifier printed on it."]), out)
    _custom_info(out, "/doi", OWN)


def _b_xmp(out):
    _save(_doc(["A title page with no identifier printed on it."]), out, xmp=_xmp(OWN))


def _b_text_header(out):
    _save(_doc([f"Cell Reports 45 (2026) 117555   https://doi.org/{OWN}\n{BODY}"]), out)


def _b_wrapped(out):
    # The DOI breaks across two lines, as a narrow header column does.
    _save(
        _doc([f"Cell Reports 45 (2026)   https://doi.org/10.1016/j.celrep.\n2026.117555\n{BODY}"]),
        out,
    )


def _b_page3(out):
    cover = "Downloaded from the institutional repository.\nTerms of use apply."
    _save(_doc([cover, cover, f"https://doi.org/{OWN}\n{BODY}"]), out)


def _b_cited_only(out):
    _save(_doc([f"A preprint with no DOI of its own.\n{BODY}"]), out)


def _b_reference_list(out):
    ref = (
        "References\n[1] Harris, C. R. et al. Array programming with NumPy. Nature 585,\n"
        f"357-362 (2020). https://doi.org/{CITED}"
    )
    _save(_doc([f"A preprint with no DOI of its own.\nBody text.\n{ref}"]), out)


def _b_journal_doi_key(out):
    # Wiley writes the JOURNAL's DOI into a custom key; the article DOI is in the text.
    _save(_doc([f"https://doi.org/{OWN}\n{BODY}"]), out)
    _custom_info(out, "/wps-journaldoi", "10.1111/(ISSN)1469-8137")


def _b_sici(out):
    _save(_doc([f"Statistics in Medicine. doi:{SICI}\nBody text."]), out)


def _b_trailing_punct(out):
    _save(
        _doc(
            ["Shiragaki et al. Horticulturae 2020, 6, 87; doi:10.3390/horticulturae6040087.\nBody."]
        ),
        out,
    )


def _b_arxiv(out):
    _save(_doc(["arXiv:2101.00001v2 [cs.LG] 1 Jan 2021\nA preprint.\nBody text."]), out)


def _b_zenodo(out):
    _save(_doc([f"Technical report. https://doi.org/{ZENODO}\nBody text."]), out)


def _b_image_only(out):
    """A scan: the DOI is pixels, there is no text layer."""
    import pymupdf

    src = _doc([f"https://doi.org/{OWN}\n{BODY}"])
    pix = src[0].get_pixmap(dpi=150)
    src.close()
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(page.rect, pixmap=pix)
    _save(doc, out)


def _b_repo_board(out):
    """Repo fixture: demo/affinity-board-export.pdf, a design board with no DOI."""
    out.write_bytes(
        (Path(__file__).resolve().parent.parent / "demo" / "affinity-board-export.pdf").read_bytes()
    )


PDF_CASES = [
    PdfCase("p01", "DOI in /Subject metadata, cited DOI in text", OWN, _b_subject),
    PdfCase("p02", "DOI only in a custom /doi Info key", OWN, _b_info_doi_key),
    PdfCase("p03", "DOI only in XMP (prism:doi)", OWN, _b_xmp),
    PdfCase("p04", "own DOI in page-1 header, cited DOI after it", OWN, _b_text_header),
    PdfCase("p05", "own DOI wrapped across a line break", OWN, _b_wrapped),
    PdfCase("p06", "own DOI on page 3 after two cover sheets", OWN, _b_page3),
    PdfCase("p07", "no own DOI; text cites another paper's DOI", None, _b_cited_only),
    PdfCase("p08", "journal DOI in /wps-journaldoi, article DOI in text", OWN, _b_journal_doi_key),
    PdfCase("p09", "SICI-style DOI with ( ) < > ;", SICI, _b_sici),
    PdfCase(
        "p10",
        "DOI followed by sentence punctuation",
        "10.3390/horticulturae6040087",
        _b_trailing_punct,
    ),
    PdfCase("p11", "arXiv preprint, no DOI printed", None, _b_arxiv, other_id="arxiv:2101.00001"),
    PdfCase("p12", "DataCite (Zenodo) DOI on page 1", ZENODO, _b_zenodo),
    PdfCase("p13", "scanned page, DOI only as pixels", OWN, _b_image_only),
    PdfCase("p14", "repo demo board export, no DOI", None, _b_repo_board),
    PdfCase("p15", "no own DOI; reference list cites a DOI", None, _b_reference_list),
]
