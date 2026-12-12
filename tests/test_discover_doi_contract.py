"""`pdfgrab.discover_doi` compared whole: the DOI AND where it says it found it.

Its tests read `"metadata" in where` or `"page 1" in where`, so the exact
wording `figcite grab` prints as the DOI's provenance, the page number it
names (`pno + 1`), which hit wins inside the XMP packet, and the scope of the
"not found" message went unread (issue #19, surviving mutants of the function).

Every fixture is a real PDF written by PyMuPDF and read back by it.
"""

import pymupdf
import pytest

from figcite import pdfgrab
from figcite.pdfgrab import discover_doi

OWN = "10.1234/this-paper"
CITED = "10.5555/a-paper-it-cites"
NOTHING = "no DOI in metadata, XMP, or the first {} pages of text"


def _pdf(path, pages, *, meta=None, xmp=None):
    """`pages` is the text of each page, in order."""
    doc = pymupdf.open()
    for text in pages:
        doc.new_page().insert_text((72, 90), text)
    if meta:
        doc.set_metadata(meta)
    if xmp is not None:
        doc.set_xml_metadata(xmp)
    doc.save(path)
    doc.close()
    return path


@pytest.mark.parametrize("field", ["subject", "keywords", "title", "producer"])
def test_each_metadata_field_is_named_exactly(tmp_path, field):
    pdf = _pdf(tmp_path / "m.pdf", ["no identifier"], meta={field: f"doi:{OWN} and {CITED}"})

    assert discover_doi(pdf) == (OWN, f"pdf metadata field '{field}'")


def test_the_first_doi_in_the_xmp_packet_wins(tmp_path):
    packet = (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF'
        ' xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about=""'
        ' xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/"'
        ' xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"<prism:doi>{OWN}</prism:doi><dc:relation>doi:{CITED}</dc:relation>"
        "</rdf:Description></rdf:RDF></x:xmpmeta>"
    )
    pdf = _pdf(tmp_path / "x.pdf", ["no identifier"], xmp=packet)

    assert discover_doi(pdf) == (OWN, "pdf XMP packet")


def test_a_doi_on_page_two_is_reported_as_page_two(tmp_path):
    pdf = _pdf(tmp_path / "p2.pdf", ["title page", f"https://doi.org/{OWN}", "references"])

    assert discover_doi(pdf) == (OWN, "text of page 2")
    # The scan stops where it was told to, and says so.
    assert discover_doi(pdf, scan_pages=1) == (None, NOTHING.format(1))


def test_page_one_wins_over_page_two(tmp_path):
    pdf = _pdf(tmp_path / "p.pdf", [f"https://doi.org/{OWN}", f"https://doi.org/{CITED}"])

    assert discover_doi(pdf) == (OWN, "text of page 1")


@pytest.mark.parametrize("scan_pages", [2, 5])
def test_nothing_found_names_the_scope_it_searched(tmp_path, scan_pages):
    """`scan_pages` past the end of a one-page file is not an error: the
    message still names what was asked for. Positive control: the same file
    with a DOI printed on its page is found."""
    blank = _pdf(tmp_path / "blank.pdf", ["no identifier"])
    found = _pdf(tmp_path / "found.pdf", [f"https://doi.org/{OWN}"])

    assert discover_doi(blank, scan_pages=scan_pages) == (None, NOTHING.format(scan_pages))
    assert discover_doi(found, scan_pages=scan_pages) == (OWN, "text of page 1")


def test_the_default_scan_is_two_pages(tmp_path):
    pdf = _pdf(tmp_path / "late.pdf", ["x", "y", f"https://doi.org/{OWN}"])

    assert discover_doi(pdf) == (None, NOTHING.format(2))
    assert discover_doi(pdf, scan_pages=3) == (OWN, "text of page 3")


def test_the_document_is_closed_on_every_route(tmp_path, monkeypatch):
    routes = [
        (_pdf(tmp_path / "a.pdf", ["x"], meta={"subject": OWN}), OWN),
        (_pdf(tmp_path / "b.pdf", [f"https://doi.org/{OWN}"]), OWN),
        (_pdf(tmp_path / "c.pdf", ["x"]), None),
    ]
    opened = []
    real_open = pdfgrab.fitz.open

    def recording_open(*a, **k):
        doc = real_open(*a, **k)
        opened.append(doc)
        return doc

    monkeypatch.setattr(pdfgrab.fitz, "open", recording_open)
    for pdf, want in routes:
        assert discover_doi(str(pdf))[0] == want

    assert [d.is_closed for d in opened] == [True, True, True]
