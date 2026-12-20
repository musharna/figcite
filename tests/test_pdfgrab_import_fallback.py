"""`pdfgrab` falls back to the `fitz` name on a PyMuPDF that has no other.

pyproject allows PyMuPDF >= 1.23, and 1.23 is importable only as `fitz`. The
`except ImportError` branch that handles it was never run: the locked
PyMuPDF has `pymupdf`. Here the `pymupdf` name is made unimportable and the
module loaded afresh from its file, so the branch runs for real; the module
bound to `fitz` is today's PyMuPDF standing in for 1.23's (same API), since
installing 1.23 would mean changing the lockfile.
"""

import importlib.util
import sys

import pymupdf
import pytest

from figcite import pdfgrab


def _load_fresh():
    spec = importlib.util.spec_from_file_location("figcite._pdfgrab_fallback", pdfgrab.__file__)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_without_the_pymupdf_name_the_fitz_name_is_used(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "pymupdf", None)  # `import pymupdf` now raises
    monkeypatch.setitem(sys.modules, "fitz", pymupdf)

    mod = _load_fresh()

    assert mod.fitz is pymupdf
    doc = pymupdf.open()
    doc.new_page(width=288, height=36).insert_text((5, 20), "doi:10.1038/nature12373")
    doc.save(tmp_path / "p.pdf")
    doc.close()
    assert mod.discover_doi(tmp_path / "p.pdf") == ("10.1038/nature12373", "text of page 1")
    assert mod.crop(tmp_path / "p.pdf", 1, tmp_path / "c.png", dpi=72)["pixels"] == [288, 36]

    # Neither name: the ImportError reaches the caller, not a half-loaded
    # module, and names PyMuPDF, the package to install, not its `fitz` alias
    # (tests/test_audit_optionaldeps.py).
    monkeypatch.setitem(sys.modules, "fitz", None)
    with pytest.raises(ImportError, match="pymupdf"):
        _load_fresh()
