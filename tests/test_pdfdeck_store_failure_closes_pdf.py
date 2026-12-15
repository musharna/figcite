"""`pdfdeck.audit` and `apply` close the PDF they opened when the store fails.

Both opened the PDF, then read the record store, and only then entered the
`try` whose `finally` closes the document. A store that could not be read
(an unreadable manifest, a full disk mid-read) raised between the two, so the
document was never closed: on Windows that leaves the user's PDF locked by
the process until it exits.

The PDFs are real PyMuPDF documents; only the store read is made to fail.
"""

from __future__ import annotations

import pymupdf as fitz
import pytest

from figcite import pdfdeck, store


@pytest.fixture(autouse=True)
def empty_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "MANIFEST", tmp_path / "manifest.jsonl")


@pytest.fixture
def opened(monkeypatch):
    """Every document `pdfdeck` opens, in order."""
    docs: list = []
    real_open = fitz.open

    def recording_open(*a, **k):
        doc = real_open(*a, **k)
        docs.append(doc)
        return doc

    monkeypatch.setattr(pdfdeck.fitz, "open", recording_open)
    return docs


def _pdf(path):
    doc = fitz.open()
    doc.new_page()
    doc.save(str(path))
    doc.close()
    return path


class StoreUnreadable(OSError):
    pass


def _fail():
    raise StoreUnreadable("manifest.jsonl: permission denied")


@pytest.mark.parametrize(
    "run",
    [
        lambda pdf, out: pdfdeck.audit(pdf),
        lambda pdf, out: pdfdeck.apply(pdf, out),
    ],
    ids=["audit", "apply"],
)
def test_a_store_that_cannot_be_read_leaves_no_pdf_open(tmp_path, monkeypatch, opened, run):
    pdf = _pdf(tmp_path / "deck.pdf")
    out = tmp_path / "deck.cited.pdf"
    opened.clear()  # the document `_pdf` built is not the one under test

    # Positive control: with a readable store the run succeeds and closes
    # the one document it opened.
    run(pdf, out)
    assert [d.is_closed for d in opened] == [True]
    opened.clear()

    monkeypatch.setattr(store, "all_records", _fail)
    with pytest.raises(StoreUnreadable):
        run(pdf, out)
    # Either the store was read before the PDF was opened, or the PDF was
    # closed on the way out; both leave nothing open.
    assert all(d.is_closed for d in opened), [d.is_closed for d in opened]
