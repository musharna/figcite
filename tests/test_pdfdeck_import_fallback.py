"""`pdfdeck` loads on a PyMuPDF that has only the `fitz` name.

pyproject allows PyMuPDF 1.23, which has no `pymupdf` module, so `pdfdeck`
falls back to `import fitz` there. Nothing in the suite loaded it that way:
the locked PyMuPDF has both names. Here a second copy of the module is loaded
with `pymupdf` made unimportable and `fitz` standing for the library, as on
1.23; the installed library's own `fitz` cannot stand in, because on 1.24+
it imports `pymupdf` itself.
"""

from __future__ import annotations

import importlib.util
import sys

import pymupdf

import figcite.pdfdeck


def _load_copy(name: str):
    spec = importlib.util.spec_from_file_location(name, figcite.pdfdeck.__file__)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[name]
    return module


def test_without_the_pymupdf_name_the_module_uses_fitz(monkeypatch):
    # Positive control: where `pymupdf` imports, that is what is used.
    assert _load_copy("figcite._pdfdeck_probe_new").fitz is pymupdf

    legacy = type(sys)("fitz")
    legacy.__dict__.update(pymupdf.__dict__)  # the same API under the old name
    monkeypatch.setitem(sys.modules, "pymupdf", None)  # `import pymupdf` raises
    monkeypatch.setitem(sys.modules, "fitz", legacy)

    copy = _load_copy("figcite._pdfdeck_probe_old")

    assert copy.fitz is legacy
    assert copy._placement([legacy.Rect(0, 0, 144, 72)], 1.0) == (
        legacy.Rect(0, 0, 144, 72),
        2.0,
        1.0,
        False,
    )
