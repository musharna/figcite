"""`pdfgrab.discover_doi` reads a `/doi` entry in the PDF's Info dictionary.

Its first metadata key is "doi", and publishers do write one (Elsevier's
PDFs carry `/doi (10.1016/...)` in Info). But PyMuPDF's `doc.metadata` holds
only the standard Info keys -- title, author, subject, keywords, creator,
producer, the two dates, trapped -- so `meta.get("doi")` was "" for every real
PDF. The one test of that key handed `discover_doi` a stand-in document whose
`metadata` had a "doi" entry, which no PyMuPDF document has.

These PDFs are real: the Info entry is written with `xref_set_key`, as a
producer would, and read back through `pymupdf.open`.
"""

import pymupdf
import pytest

from figcite.pdfgrab import discover_doi


def _pdf(path, info=None, text=None, title="A paper"):
    doc = pymupdf.open()
    page = doc.new_page()
    if text:
        page.insert_text((72, 72), text)
    doc.set_metadata({"title": title})
    if info:
        kind, ref = doc.xref_get_key(-1, "Info")
        assert kind == "xref", (kind, ref)
        for key, raw in info.items():
            doc.xref_set_key(int(ref.split()[0]), key, raw)
    doc.save(path)
    doc.close()
    return path


@pytest.mark.parametrize(
    "raw",
    [
        "(10.1016/j.cell.2020.01.001)",  # a literal string, as Elsevier writes it
        "<31302E313031362F6A2E63656C6C2E323032302E30312E303031>",  # the same, hex
    ],
)
def test_a_doi_in_the_info_dictionary_is_found(tmp_path, raw):
    pdf = _pdf(tmp_path / "p.pdf", info={"doi": raw})
    # The premise: PyMuPDF's own metadata view does not show the entry.
    with pymupdf.open(pdf) as doc:
        assert "doi" not in doc.metadata

    assert discover_doi(pdf) == ("10.1016/j.cell.2020.01.001", "pdf metadata field 'doi'")


def test_the_info_doi_comes_first_as_the_key_list_says(tmp_path):
    # Page text cites another paper first; the Info entry names this one.
    pdf = _pdf(
        tmp_path / "p.pdf",
        info={"doi": "(10.1016/j.cell.2020.01.001)"},
        text="Adapted from doi:10.1038/nature12373",
    )
    assert discover_doi(pdf) == ("10.1016/j.cell.2020.01.001", "pdf metadata field 'doi'")


def test_without_an_info_doi_the_other_sources_answer_as_before(tmp_path):
    # Positive controls: no Info /doi (and an Info /doi that is not a string,
    # or holds no DOI) falls through to the next source unchanged.
    text_only = _pdf(tmp_path / "t.pdf", text="doi:10.1038/nature12373")
    assert discover_doi(text_only) == ("10.1038/nature12373", "text of page 1")

    not_a_string = _pdf(tmp_path / "n.pdf", info={"doi": "42"}, text="doi:10.1038/nature12373")
    assert discover_doi(not_a_string) == ("10.1038/nature12373", "text of page 1")

    no_doi = _pdf(tmp_path / "x.pdf", info={"doi": "(pending)"}, title="10.5555/in.title")
    assert discover_doi(no_doi) == ("10.5555/in.title", "pdf metadata field 'title'")

    nothing = _pdf(tmp_path / "z.pdf")
    assert discover_doi(nothing) == (
        None,
        "no DOI in metadata, XMP, or the first 2 pages of text",
    )


def test_a_pdf_with_no_info_dictionary_at_all(tmp_path):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "doi:10.1038/nature12373")
    path = tmp_path / "bare.pdf"
    doc.save(path)
    doc.close()
    with pymupdf.open(path) as d:
        assert d.xref_get_key(-1, "Info")[0] == "null"

    assert discover_doi(path) == ("10.1038/nature12373", "text of page 1")
