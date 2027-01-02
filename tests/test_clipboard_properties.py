"""Property tests for `figcite/clipboard.py`'s main invariants.

- `clean_browser_title` answers exactly what the shipped patterns answered
  (they are kept here as the oracle, on inputs short enough that their
  quadratic cost is nothing), and only ever cuts a prefix and a suffix.
- `find_pdfs_on_disk`, over the real `find`, finds any file by its own name.
- `list_pending` and the aggregate built on it list every staged capture once,
  whatever JSON sits in its pending files.
- `_filed_copy_of` finds the filed copy whatever JSON sits in other sidecars.
- `infer_source` never raises when a collaborator does, never grounds a DOI no
  grounded source gave it, and never sets one for a capture tool.
- `_handback` writes one protocol line whose caption decodes back to itself.

No test here reaches the network or Windows: every collaborator that would is
replaced, and `find` is the only process started.
"""

from __future__ import annotations

import base64
import json
import re
import shutil
import tempfile
from pathlib import Path

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from PIL import Image

from figcite import clipboard, pdfgrab, service, session_tabs, store, zotero


def _fast(n: int):
    return settings(
        max_examples=n,
        derandomize=True,
        database=None,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
    )


json_leaf = (
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=12)
)
json_value = st.recursive(
    json_leaf,
    lambda c: st.lists(c, max_size=3) | st.dictionaries(st.text(max_size=8), c, max_size=3),
    max_leaves=8,
)


# ------------------------------------------------- clean_browser_title


def _shipped_clean_browser_title(title):
    """The patterns as shipped before the linear rewrite: the oracle."""
    t = title or ""
    t = re.sub(
        r"\s+[-—|]\s+(Google Chrome|Microsoft\s*Edge|Mozilla Firefox|Brave|Opera|Vivaldi)\s*$",
        "",
        t,
        flags=re.I,
    )
    t = re.sub(r"\s+and \d+ more pages?.*$", "", t, flags=re.I)
    t = re.sub(r"^\(\d+\)\s*", "", t)
    t = re.sub(
        r"\s*[-—|]\s*(ScienceDirect|PubMed|Nature|bioRxiv|PMC|Wiley Online Library|SpringerLink)\s*$",
        "",
        t,
        flags=re.I,
    )
    return t.strip()


TITLE_TOKENS = [
    " ", "\t", "\n", "\u00a0", "\u3000", "-", "—", "|", "(", ")", "3", "x", "Paper",
    "Google Chrome", "Microsoft Edge", "MicrosoftEdge", "mozilla firefox", "Brave",
    "and 2 more pages", "and 1 more page", "PubMed", "Nature", "PMC", "bioRxiv",
    "Wiley Online Library",
]  # fmt: skip
titles = st.lists(st.sampled_from(TITLE_TOKENS), max_size=14).map("".join)


@_fast(3000)
@given(titles)
@example("(3) Paper | PubMed - Mozilla Firefox")
@example("Paper  \u00a0 - Google Chrome")
@example("Paper and 3 more pages - Microsoft Edge")
def test_clean_browser_title_gives_the_shipped_answer(title):
    assert clipboard.clean_browser_title(title) == _shipped_clean_browser_title(title)


@_fast(500)
@given(titles | st.text(max_size=60))
def test_clean_browser_title_only_cuts_a_prefix_and_a_suffix(title):
    out = clipboard.clean_browser_title(title)
    assert out in title
    assert out == out.strip()


# ------------------------------------------------- find_pdfs_on_disk

# Any character a Linux file name may hold except "/" and NUL, which no name
# can, and "\n" and "\r", which end a line of `find`'s output once text mode
# has translated "\r" (a window title, where these names come from, holds
# neither).
name_chars = st.characters(blacklist_categories=("Cs",), blacklist_characters="/\x00\n\r")
pdf_names = (
    st.text(name_chars, min_size=1, max_size=30)
    .map(lambda s: s + ".pdf")
    .filter(lambda n: len(n.encode("utf-8")) <= 255)
)


@pytest.mark.skipif(shutil.which("find") is None, reason="no find binary")
@_fast(60)
@given(pdf_names)
@example("Smith [2019] review.pdf")
@example("a*b?.pdf")
@example("back\\slash.pdf")
@example("Line\u2028two.pdf")
@example("-name.pdf")
def test_any_pdf_is_found_on_disk_by_its_own_name(name):
    with tempfile.TemporaryDirectory() as d, pytest.MonkeyPatch.context() as mp:
        mp.setattr(clipboard, "_win_userprofile", lambda: None)
        root = Path(d) / "root"
        (root / "a").mkdir(parents=True)
        (root / "a" / name).write_bytes(b"%PDF-1.4")
        # A decoy every glob reading of the name would also match.
        (root / "decoy.pdf").write_bytes(b"%PDF-1.4")

        assert clipboard.find_pdfs_on_disk(name, roots=[root]) == [str(root / "a" / name)]


# ------------------------------------------------- list_pending


@_fast(150)
@given(
    st.lists(
        st.tuples(st.booleans(), st.booleans(), json_value | st.just("<record>")),
        max_size=5,
    )
)
def test_every_staged_capture_is_listed_once_whatever_its_pending_file_holds(items):
    """Each item: is a capture staged, does it have a pending file, and what
    JSON the file holds ("<record>" for the shape `enrich` writes)."""
    with tempfile.TemporaryDirectory() as d, pytest.MonkeyPatch.context() as mp:
        folder = Path(d)
        mp.setattr(clipboard, "staging_dirs", lambda: (r"C:\s", folder))
        staged = set()
        for i, (has_png, has_pending, doc) in enumerate(items):
            base = f"clip-{i}-{i:08X}"
            if has_png:
                (folder / f"{base}.png").write_bytes(b"\x89PNG stand-in")
                staged.add(f"{base}.png")
            if has_pending:
                if doc == "<record>":
                    doc = {"png": str(folder / f"{base}.png"), "capture": {}, "inference": {}}
                (folder / f"{base}.pending.json").write_text(json.dumps(doc), encoding="utf-8")

        listed = clipboard.list_pending()
        for it in listed:
            assert isinstance(it["png"], str)
            assert isinstance(it.get("capture"), (dict, type(None)))
            assert isinstance(it.get("inference"), (dict, type(None)))
        names = [Path(it["png"]).name for it in listed]
        assert staged <= set(names)
        assert len(names) == len(set(names))

        # And the aggregate the CLI and the web UI render from.
        refs = [i.ref for i in service.pending_items() if i.kind == "staged"]
        assert sorted(refs) == sorted(f"staged:{n}" for n in names)


# ------------------------------------------------- _filed_copy_of

MD5 = "0123456789ABCDEF0123456789ABCDEF"


@_fast(150)
@given(st.lists(json_value, max_size=4))
def test_the_filed_copy_is_found_whatever_other_sidecars_hold(others):
    with tempfile.TemporaryDirectory() as d, pytest.MonkeyPatch.context() as mp:
        library = Path(d)
        mp.setattr(store, "LIBRARY", library)
        for i, doc in enumerate(others):
            (library / f"a{i}.png").write_bytes(b"x")
            (library / f"a{i}.png.figcite.json").write_text(json.dumps(doc), encoding="utf-8")
            # The same document one level down, where the field is read.
            (library / f"b{i}.png").write_bytes(b"x")
            (library / f"b{i}.png.figcite.json").write_text(
                json.dumps({"source_detail": {"clipboard_capture": doc}}), encoding="utf-8"
            )
        good = library / "z-good.png"
        Image.new("RGB", (4, 3)).save(good)
        cap = {"png": rf"C:\s\clip-1-{MD5[:8]}.png", "width": 4, "height": 3}
        (library / "z-good.png.figcite.json").write_text(
            json.dumps({"source_detail": {"clipboard_capture": cap}}), encoding="utf-8"
        )

        assert clipboard._filed_copy_of(MD5, "4", "3") == good


# ------------------------------------------------- infer_source

KEYS = {"kind", "doi", "doi_evidence", "candidates", "pdf", "url", "grounded", "error"}
dois = st.sampled_from([None, "", "10.1/a", "10.2/b"])
answer = st.fixed_dictionaries(
    {"doi": dois, "grounded": st.booleans(), "evidence": st.text(max_size=10)},
    optional={"url": st.none() | st.just("https://example.org/x"), "candidates": st.just([])},
)


def _answers(values):
    """A collaborator that gives `values` (a dict, or an exception to raise)."""

    def call(*args, **kwargs):
        if isinstance(values, BaseException):
            raise values
        return values

    return call


@_fast(400)
@given(
    title=st.sampled_from(["", "paper.pdf - Viewer", "A title long enough - Google Chrome"])
    | st.text(max_size=40),
    proc=st.sampled_from(
        ["firefox", "chrome.exe", "MSEDGE", "snippingtool", "ShareX", "acrobat", "", None]
    ),
    browser_answer=answer | st.just(RuntimeError("browser")),
    zotero_answer=answer | st.just(RuntimeError("zotero")),
    pdf_found=st.booleans(),
    pdf_doi=dois | st.just(RuntimeError("unreadable")),
    pdf_is_own=st.booleans(),
    crossref=st.just([]) | st.just(RuntimeError("crossref")),
    tabs=st.just([{"doi": "10.9/tab"}]) | st.just(RuntimeError("session store")),
)
def test_a_doi_is_grounded_only_where_a_grounded_source_gave_it(
    title, proc, browser_answer, zotero_answer, pdf_found, pdf_doi, pdf_is_own, crossref, tabs
):
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f, pytest.MonkeyPatch.context() as mp:
        pdf = f.name
        mp.setattr(clipboard, "browser_resolve", _answers(browser_answer))
        mp.setattr(zotero, "resolve", _answers(zotero_answer))
        mp.setattr(zotero, "resolve_page_title", _answers(zotero_answer))
        mp.setattr(clipboard, "find_pdfs_on_disk", lambda name: [pdf] if pdf_found else [])
        found = (
            pdf_doi
            if isinstance(pdf_doi, BaseException)
            else pdfgrab.PdfDoi(pdf_doi, "page 1", bool(pdf_doi) and pdf_is_own)
        )
        mp.setattr(clipboard, "own_doi", _answers(found))
        mp.setattr(clipboard, "search_bibliographic", _answers(crossref))
        mp.setattr(session_tabs, "tab_candidates", _answers(tabs))

        out = clipboard.infer_source({"title": title, "process": proc})

    assert set(out) == KEYS
    assert isinstance(out["doi_evidence"], str)
    name = re.sub(r"\.exe$", "", (proc or "").lower())
    if name in clipboard.CAPTURE_TOOLS:
        assert out["kind"] == "clipboard-from-capture-tool"
        assert (out["doi"], out["grounded"]) == (None, False)
        return
    if out["grounded"]:
        sources = set()
        if isinstance(browser_answer, dict) and browser_answer["grounded"]:
            sources.add(browser_answer["doi"])
        if isinstance(zotero_answer, dict) and zotero_answer["grounded"]:
            sources.add(zotero_answer["doi"])
        if pdf_found and pdf_is_own and isinstance(pdf_doi, str):
            sources.add(pdf_doi)
        assert out["doi"] and out["doi"] in sources
    # An error caught on the way is named, never swallowed.
    raised = [
        a
        for a in (browser_answer, zotero_answer, pdf_doi, crossref)
        if isinstance(a, BaseException)
    ]
    if out["error"] is not None:
        assert raised


# ------------------------------------------------- _handback


class _Stdin:
    def __init__(self):
        self.text = ""

    def write(self, s):
        self.text += s

    def flush(self):
        pass


@_fast(200)
@given(
    caption=st.none() | st.text(max_size=40),
    name=st.text(st.characters(blacklist_categories=("Cs", "Cc", "Zl", "Zp")), max_size=20),
)
def test_a_handback_is_one_line_whose_caption_decodes_back(caption, name):
    class _Proc:
        stdin = _Stdin()

    win_path = rf"C:\lib\{name} x.png"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(clipboard, "_paste_caption", lambda dest: caption)
        mp.setattr(clipboard, "wsl_to_win", lambda dest: win_path)
        captions: dict = {}
        clipboard._handback(_Proc, MD5, Path("/lib/x.png"), captions)

    line = _Proc.stdin.text
    assert line.endswith("\n") and line.count("\n") == 1
    verb, md5, b64, path = line[:-1].split(" ", 3)
    assert (verb, md5, path) == ("HANDBACK", MD5, win_path)
    if caption:
        assert base64.b64decode(b64, validate=True).decode("utf-8") == caption
        assert captions == {win_path: caption}
    else:
        assert b64 == "-"
        assert captions == {}
