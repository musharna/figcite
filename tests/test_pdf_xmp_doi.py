"""`discover_doi` reads a DOI out of the PDF's XMP packet.

It called `doc.xref_xml_metadata()`, which returns the XMP stream's xref
NUMBER (an int, 0 when there is none), and handed that to `find_dois`. The
int raised TypeError inside a bare `except Exception: pass`, so the XMP step
never found anything, while every "not found" message went on saying XMP had
been searched. Publishers commonly stamp the DOI there (`prism:doi`,
`dc:identifier`) and nowhere else in the file's metadata, so a PDF whose first
two pages do not print it lost its DOI.

Found from the surviving mutants of `discover_doi` (issue #19): no mutant of
the XMP line could be killed, because no input reached it.
"""

import pymupdf
import pytest

from figcite import pdfgrab
from figcite.pdfgrab import discover_doi

XMP_DOI = "10.1016/j.cell.2024.01.001"
TEXT_DOI = "10.5555/printed-on-page-one"


def _xmp(doi: str) -> str:
    return (
        '<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about=""'
        ' xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/">'
        f"<prism:doi>{doi}</prism:doi>"
        "</rdf:Description></rdf:RDF></x:xmpmeta>"
        '<?xpacket end="w"?>'
    )


def _pdf(path, *, xmp=None, text="no identifier printed here"):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 90), text)
    if xmp is not None:
        doc.set_xml_metadata(xmp)
    doc.save(path)
    doc.close()
    return path


def test_a_doi_only_in_the_xmp_packet_is_found(tmp_path):
    with_xmp = _pdf(tmp_path / "xmp.pdf", xmp=_xmp(XMP_DOI))
    without = _pdf(tmp_path / "plain.pdf")

    assert discover_doi(with_xmp) == (XMP_DOI, "pdf XMP packet")
    # Positive control: the same file without the packet has nothing to find.
    assert discover_doi(without) == (
        None,
        "no DOI in metadata, XMP, or the first 2 pages of text",
    )


SICI_DOI = "10.1002/(SICI)1097-4636(199709)36:3<291::AID-JBM1>3.0.CO;2-L"


@pytest.mark.parametrize(
    "packet,want",
    [
        # The element form: the closing tag follows the DOI with no space,
        # and `<`/`>` are DOI characters, so read raw this is `...001</prism:doi>...`.
        (_xmp(XMP_DOI), XMP_DOI),
        # The attribute form, which Adobe's serializer writes for a simple property.
        (
            '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF'
            ' xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            '<rdf:Description rdf:about=""'
            ' xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/"'
            f" prism:doi='{XMP_DOI}'/></rdf:RDF></x:xmpmeta>",
            XMP_DOI,
        ),
        # dc:identifier as a `doi:` string in an rdf:Bag.
        (
            '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF'
            ' xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f"<dc:identifier><rdf:Bag><rdf:li>doi:{XMP_DOI}</rdf:li></rdf:Bag></dc:identifier>"
            "</rdf:Description></rdf:RDF></x:xmpmeta>",
            XMP_DOI,
        ),
        # A SICI DOI holds `<` and `>`, which XML escapes; they decode back.
        (_xmp(SICI_DOI.replace("<", "&lt;").replace(">", "&gt;")), SICI_DOI),
    ],
    ids=["element", "attribute", "dc-identifier", "sici-escaped"],
)
def test_the_doi_is_read_out_of_the_packet_markup_exactly(tmp_path, packet, want):
    pdf = _pdf(tmp_path / "p.pdf", xmp=packet)

    assert discover_doi(pdf) == (want, "pdf XMP packet")


def test_the_xmp_packet_is_read_before_the_page_text(tmp_path):
    """The function's own order: what the publisher stamped into the file
    beats what is scraped off a page, which also prints the DOIs it cites."""
    pdf = _pdf(tmp_path / "both.pdf", xmp=_xmp(XMP_DOI), text=f"https://doi.org/{TEXT_DOI}")
    text_only = _pdf(tmp_path / "text.pdf", text=f"https://doi.org/{TEXT_DOI}")

    assert discover_doi(pdf) == (XMP_DOI, "pdf XMP packet")
    assert discover_doi(text_only) == (TEXT_DOI, "text of page 1")


def test_a_damaged_xmp_stream_falls_through_to_the_page_text(tmp_path):
    """A real file whose packet stream cannot be decoded: MuPDF warns and
    PyMuPDF hands back an empty packet, so the page text is still read."""
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 90), f"https://doi.org/{TEXT_DOI}")
    doc.set_xml_metadata(_xmp(XMP_DOI))
    doc.xref_set_key(doc.xref_xml_metadata(), "Filter", "/FlateDecode")  # not deflated
    doc.save(tmp_path / "damaged.pdf")
    doc.close()

    assert discover_doi(tmp_path / "damaged.pdf") == (TEXT_DOI, "text of page 1")
    intact = _pdf(tmp_path / "intact.pdf", xmp=_xmp(XMP_DOI), text=f"https://doi.org/{TEXT_DOI}")
    assert discover_doi(intact) == (XMP_DOI, "pdf XMP packet")  # positive control


def test_an_xmp_read_that_raises_falls_through_to_the_page_text(tmp_path, monkeypatch):
    """PyMuPDF raises from its own checks and from native code (a closed
    document is a ValueError). That must not cost the page-text step."""
    pdf = _pdf(tmp_path / "p.pdf", xmp=_xmp(XMP_DOI), text=f"https://doi.org/{TEXT_DOI}")

    def refuse(self):
        raise ValueError("document closed or encrypted")

    monkeypatch.setattr(pdfgrab.fitz.Document, "get_xml_metadata", refuse)
    assert discover_doi(pdf) == (TEXT_DOI, "text of page 1")

    monkeypatch.undo()
    assert discover_doi(pdf) == (XMP_DOI, "pdf XMP packet")  # positive control


def test_an_xmp_step_that_hands_find_dois_a_non_string_is_not_swallowed(tmp_path, monkeypatch):
    """The class of the original bug: the XMP step's own mistake was caught by
    the handler meant for PyMuPDF's errors. Only the library call is guarded."""
    pdf = _pdf(tmp_path / "p.pdf", xmp=_xmp(XMP_DOI))

    monkeypatch.setattr(pdfgrab.fitz.Document, "get_xml_metadata", lambda self: 5)
    with pytest.raises(TypeError, match="expected string or bytes-like object"):
        discover_doi(pdf)

    monkeypatch.undo()
    assert discover_doi(pdf) == (XMP_DOI, "pdf XMP packet")  # positive control


class _Work:
    """CrossRef's reply to `/works/{doi}`, the network replaced."""

    status_code = 200

    def __init__(self, doi):
        self._doi = doi

    def raise_for_status(self):
        return None

    def json(self):
        return {
            "status": "ok",
            "message-type": "work",
            "message": {
                "DOI": self._doi,
                "type": "journal-article",
                "title": ["A paper whose DOI is in its XMP"],
                "author": [{"given": "Ada", "family": "Okafor"}],
                "issued": {"date-parts": [[2024]]},
                "container-title": ["Journal of Provenance"],
            },
        }


def test_figcite_grab_files_the_xmp_doi_confirmed(tmp_path, monkeypatch, capsys):
    """Through the command a user runs: the XMP DOI is the one CrossRef is
    asked about and the one filed, with its evidence. Positive control and
    refusal: the same page with no packet still exits 1, "no DOI found"."""
    from figcite import cli, crossref
    from figcite.provenance import read_embedded

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(cli.TRACEBACK_ENV, raising=False)
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "crossref-cache")
    asked = []

    def fake_get(url, **kw):
        asked.append(url)
        return _Work(url.rpartition("/works/")[2])

    monkeypatch.setattr(crossref, "throttled_get", fake_get)
    _pdf(tmp_path / "xmp.pdf", xmp=_xmp(XMP_DOI))
    _pdf(tmp_path / "plain.pdf")

    rc = cli.main(["grab", "xmp.pdf", "--page", "1", "--dpi", "72", "-o", "fig.png"])
    out, err = capsys.readouterr()

    assert (rc, err) == (0, ""), out
    assert out.splitlines()[0] == f"DOI {XMP_DOI}  (found in pdf XMP packet)"
    assert asked == [f"https://api.crossref.org/works/{XMP_DOI}"]
    rec = read_embedded((tmp_path / "fig.png").read_bytes())
    assert rec is not None
    assert (rec.doi, rec.confirmed, rec.source_kind, rec.source_detail["doi_evidence"]) == (
        XMP_DOI,
        True,
        "pdf-crop",
        "pdf XMP packet",
    )

    rc = cli.main(["grab", "plain.pdf", "--page", "1", "--dpi", "72", "-o", "plain.png"])
    out, err = capsys.readouterr()

    assert (rc, err) == (1, "")
    assert out.splitlines()[0] == (
        "no DOI found: no DOI in metadata, XMP, or the first 2 pages of text"
    )
    assert asked == [f"https://api.crossref.org/works/{XMP_DOI}"]
