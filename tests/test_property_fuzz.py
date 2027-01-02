"""Property-based tests over figcite's public entry points.

Each property is one a user, the CLI or the web UI relies on, checked over
generated input rather than the handful of values a hand-written test picks:
round-trips (a record through JSON and through an image file), bounds (a crop
is a non-empty image, a dhash distance is at most its bit count), and "the
only failure is the deliberate one" (a library's own ValueError or KeyError,
never a raw IndexError or a dropped connection).

Three defects were found this way and are pinned on their own, with their
reasons, in `test_pdfdeck_line_breaks.py`, `test_deck_xml_characters.py` and
`test_web_get_failures.py`. The properties that found them are kept here so
the class stays covered, not only the examples.

Deterministic and fast on purpose: `derandomize=True` (the same examples every
run, so a failure here is a failure on every machine), no example database, a
bounded `max_examples`, and nothing reaches the network or Windows (the
conftest guards both; collaborators that would are replaced per test).
"""

from __future__ import annotations

import io
import json
import re
import socket
import struct
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

import fitz
import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from figcite import (
    _actions,
    autostart,
    bibtex,
    browser,
    cli,
    clipboard,
    crossref,
    deck,
    pdfdeck,
    pdfgrab,
    provenance,
    session_tabs,
    store,
    web,
    zotero,
)
from figcite.provenance import Record


def _fast(n: int):
    return settings(
        max_examples=n,
        derandomize=True,
        database=None,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
    )


json_leaf = (
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=20)
)
json_value = st.recursive(
    json_leaf,
    lambda c: st.lists(c, max_size=4) | st.dictionaries(st.text(max_size=10), c, max_size=4),
    max_leaves=12,
)
FIELDS = sorted(Record.__dataclass_fields__)

records = st.builds(
    Record,
    doi=st.none() | st.text(max_size=20),
    url=st.none() | st.text(max_size=20),
    citation=st.text(max_size=60),
    short_cite=st.text(max_size=20),
    authors=st.lists(st.text(max_size=15), max_size=3),
    year=st.none() | st.integers(1000, 2100),
    title=st.text(max_size=30),
    container=st.text(max_size=20),
    license_url=st.none() | st.text(max_size=20),
    reuse=st.text(max_size=12),
    retracted=st.booleans(),
    source_kind=st.sampled_from(["clipboard", "pdf-crop", "generated", "download", "manual"]),
    source_detail=st.dictionaries(st.text(max_size=8), json_value, max_size=3),
    captured_local=st.text(max_size=25),
    confirmed=st.booleans(),
)


@contextmanager
def _private_store():
    with tempfile.TemporaryDirectory() as d, pytest.MonkeyPatch.context() as mp:
        mp.setattr(store, "MANIFEST", Path(d) / "manifest.jsonl")
        mp.setattr(store, "DATA_DIR", Path(d))
        yield Path(d)


def _noise_png(path, size=(160, 120), seed=0):
    Image.effect_noise(size, 60 + seed % 40).convert("RGB").save(path)
    return path


# ------------------------------------------------------------- provenance


@_fast(300)
@given(
    st.dictionaries(st.sampled_from(FIELDS) | st.text(max_size=8), json_value, max_size=8)
    | json_value
)
def test_a_record_from_any_json_is_a_record_or_a_valueerror(d):
    """Sidecars, manifest lines and PNG chunks are JSON figcite may not have
    written. `from_dict` promises ValueError for anything it cannot stand on,
    and a Record it does return renders and survives its own round-trip."""
    try:
        rec = Record.from_dict(d)
    except ValueError:
        if isinstance(d, dict) and not (set(d) & set(FIELDS)):
            pytest.fail(f"a dict with no known field was refused: {d!r}")
        return
    assert isinstance(rec.display(), str)
    assert isinstance(rec.context_line(), str)
    assert Record.from_dict(json.loads(rec.to_json())) == rec


@_fast(300)
@given(st.binary(max_size=400))
def test_reading_a_record_out_of_any_bytes_never_raises(blob):
    got = provenance.read_embedded(blob)
    assert got is None or isinstance(got, Record)


@_fast(40)
@given(records, st.sampled_from(["png", "webp", "gif", "tiff", "bmp"]))
def test_a_record_embedded_in_an_image_reads_back_whole(rec, fmt):
    """Layers 1 and 2 of the README's table: the bytes and the sidecar each
    give back the record `embed` returned, hashes of the written file included."""
    with tempfile.TemporaryDirectory() as d:
        src = _noise_png(Path(d) / f"src.{fmt}")
        out = provenance.embed(src, Path(d) / f"out.{fmt}", rec)
        written = Path(d) / "out.png"
        blob = written.read_bytes()
        assert provenance.read_embedded(blob) == out
        assert provenance.read_sidecar(written) == out
        assert out.sha256 == provenance.sha256_bytes(blob)


@_fast(40)
@given(st.text(max_size=80), st.text(max_size=20))
def test_a_jpeg_carries_its_citation_letter_for_letter(citation, short):
    with tempfile.TemporaryDirectory() as d:
        src = _noise_png(Path(d) / "src.jpg")
        provenance.embed(src, Path(d) / "out.jpg", Record(citation=citation, short_cite=short))
        got = provenance.read_embedded((Path(d) / "out.jpg").read_bytes())
    want = (citation or short)[:900]
    if want and "\x00" not in want:
        assert got is not None and got.citation == want
        assert got.confirmed is False


@_fast(300)
@given(st.text(max_size=20), st.text(max_size=20))
def test_hamming_is_a_symmetric_bounded_distance(a, b):
    d = provenance.hamming(a, b)
    assert d == provenance.hamming(b, a)
    assert d == 999 or 0 <= d <= 4 * len(a)
    if d != 999:
        assert provenance.hamming(a, a) == 0


@_fast(60)
@given(st.integers(1, 60), st.integers(1, 60), st.sampled_from(["RGB", "L", "RGBA", "P", "1"]))
def test_a_dhash_is_sixteen_hex_digits_for_any_image(w, h, mode):
    buf = io.BytesIO()
    Image.new(mode, (w, h)).save(buf, "PNG")
    assert re.fullmatch(r"[0-9a-f]{16}", provenance.dhash_bytes(buf.getvalue()))


# ---------------------------------------------------------------- crossref


@_fast(300)
@given(st.text(max_size=200))
def test_every_doi_found_in_text_is_already_normal(text):
    found = crossref.find_dois(text)
    assert len({d.lower() for d in found}) == len(found)
    for doi in found:
        assert doi.startswith("10.") and "/" in doi
        assert crossref.normalize_doi(doi) == doi


@_fast(200)
@given(st.lists(st.text(max_size=40), max_size=4))
def test_every_licence_list_gets_a_known_verdict(urls):
    lic, verdict = crossref.classify_reuse(urls)
    assert verdict in crossref.REUSE_VERDICTS
    assert lic is None if not any(urls) else lic in urls


crossref_author = st.fixed_dictionaries(
    {},
    optional={
        "family": st.text(max_size=12),
        "given": st.text(max_size=12),
        "name": st.text(max_size=12),
    },
)
crossref_message = st.fixed_dictionaries(
    {},
    optional={
        "author": st.lists(crossref_author, max_size=4),
        "title": st.lists(st.text(max_size=40), max_size=2),
        "container-title": st.lists(st.text(max_size=20), max_size=2),
        "volume": st.text(max_size=5),
        "page": st.text(max_size=8),
        "publisher": st.text(max_size=12),
        "issued": st.fixed_dictionaries(
            {
                "date-parts": st.lists(
                    st.lists(st.integers(1000, 2100), min_size=1, max_size=3),
                    min_size=1,
                    max_size=2,
                )
            }
        ),
        "license": st.lists(st.fixed_dictionaries({"URL": st.text(max_size=30)}), max_size=2),
        "update-to": st.lists(st.fixed_dictionaries({"type": st.text(max_size=10)}), max_size=2),
    },
)


@_fast(200)
@given(crossref_message, st.booleans())
def test_a_record_built_from_any_crossref_message_is_valid(msg, confirmed):
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(crossref, "fetch_work", lambda doi, use_cache=True: msg)
        rec = crossref.record_from_doi("10.1234/x", confirmed=confirmed)
    assert rec.doi == "10.1234/x" and rec.confirmed is confirmed
    assert rec.reuse in crossref.REUSE_VERDICTS
    full, short = crossref.format_citation(msg)
    assert (rec.citation, rec.short_cite) == (full, short)


# ------------------------------------------------------------------ bibtex


@_fast(200)
@given(st.lists(records, max_size=8), st.booleans())
def test_bibtex_counts_every_record_once_and_keys_are_unique(recs, include_unconfirmed):
    out = bibtex.records_to_bibtex(recs, include_unconfirmed=include_unconfirmed)
    assert out["bibtex"].count("\n@article{") == out["included"]
    skipped = out["skipped_unconfirmed"] + out["skipped_no_doi"] + out["skipped_own_work"]
    assert out["included"] + skipped <= len(recs)
    keys = re.findall(r"^@article\{([^,]*),$", out["bibtex"], flags=re.M)
    assert len(keys) == len(set(keys)) == out["included"]


# ------------------------------------------------------- titles and names


@_fast(300)
@given(st.text(max_size=120))
def test_title_and_name_helpers_return_what_they_promise(t):
    assert isinstance(browser.strip_browser_suffix(t), str)
    assert isinstance(clipboard.clean_browser_title(t), str)
    once = zotero.normalize_title(t)
    assert zotero.normalize_title(once) == once
    assert all(v and v == v.strip() for v in zotero.title_variants(t))
    assert isinstance(zotero.title_from_pdf_name(t), str)
    name = clipboard.pdf_name_from_title(t)
    assert name is None or (name.lower().endswith(".pdf") and name in t)
    s = _actions.slug(t)
    assert s and len(s) <= 60 and re.fullmatch(r"[A-Za-z0-9._-]+", s)
    for doi in (browser.doi_from_url_text(t), browser.doi_from_publisher_pattern(t)):
        assert doi is None or isinstance(doi, str)


@_fast(200)
@given(st.text(max_size=60))
def test_a_vbscript_literal_reads_back_as_the_string(s):
    q = autostart.vbs_quote(s)
    inner = q[1:-1]
    assert q[0] == q[-1] == '"'
    assert '"' not in inner.replace('""', "")
    assert inner.replace('""', '"') == s


zotero_item = st.fixed_dictionaries(
    {
        "key": st.text(max_size=5),
        "title": st.text(max_size=30),
        "doi": st.sampled_from(["", "10.1/a", "10.1/A", "10.2/b"]),
        "date": st.text(max_size=8),
        "itemType": st.text(max_size=5),
        "creators": st.lists(st.text(max_size=5), max_size=3),
    }
)


@_fast(200)
@given(st.text(max_size=50), st.lists(zotero_item, max_size=6))
def test_zotero_grounds_only_on_a_doi_the_library_holds(title, items):
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(zotero, "library", lambda max_age_hours=None: items)
        r = zotero.resolve_page_title(title)
    assert isinstance(r["evidence"], str)
    if r["grounded"]:
        assert r["doi"] in {i["doi"] for i in items if i["doi"]}


@_fast(150)
@given(
    st.text(max_size=80),
    st.sampled_from(["firefox", "chrome", "msedge", "snippingtool", "acrobat", "", "FIREFOX.EXE"]),
)
def test_inferring_a_source_from_any_capture_never_grounds_without_a_doi(title, proc):
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(browser, "firefox_profiles", lambda: [])
        mp.setattr(clipboard, "find_pdfs_on_disk", lambda name, *a, **k: [])
        mp.setattr(clipboard, "search_bibliographic", lambda q, rows=5: [])
        mp.setattr(session_tabs, "tab_candidates", lambda path=None: [])
        mp.setattr(zotero, "library", lambda max_age_hours=None: [])
        out = clipboard.infer_source({"title": title, "process": proc})
    assert isinstance(out["doi_evidence"], str)
    assert not out["grounded"] or out["doi"]


# ------------------------------------------------------------ open tabs


def _mozlz4(payload: bytes) -> bytes:
    """A literal-only LZ4 block in Mozilla's container: what Firefox writes,
    minus the compression."""
    n = len(payload)
    if n < 15:
        token = bytes([n << 4])
    else:
        rest = n - 15
        token = bytes([0xF0]) + b"\xff" * (rest // 255) + bytes([rest % 255])
    return session_tabs.MAGIC + struct.pack("<I", n) + token + payload


tab_entry = st.fixed_dictionaries(
    {
        "url": st.text(max_size=30)
        | st.sampled_from(
            ["https://doi.org/10.1234/abc", "https://www.nature.com/articles/s41586-020-2649-2"]
        )
        | st.just("http://127.0.0.1:8765/"),
        "title": st.text(max_size=10),
    }
)
tab = st.fixed_dictionaries(
    {"entries": st.lists(tab_entry, max_size=3)}, optional={"index": st.integers(-1, 4)}
)


@_fast(150)
@given(st.lists(st.fixed_dictionaries({"tabs": st.lists(tab, max_size=3)}), max_size=2))
def test_open_tab_candidates_come_from_the_tab_each_window_shows(windows):
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "recovery.jsonlz4"
        path.write_bytes(_mozlz4(json.dumps({"windows": windows}).encode()))
        tabs = session_tabs.open_tabs(path)
        cands = session_tabs.tab_candidates(path)
    shown = [t["url"] for t in tabs]
    assert len({c["doi"] for c in cands}) == len(cands)
    for c in cands:
        assert c["url"] in shown and c["url"].startswith(("http://", "https://"))
        assert c["doi"].startswith("10.")


# ------------------------------------------------------------------ pdfgrab


@pytest.fixture(scope="module")
def one_page_pdf(tmp_path_factory):
    path = tmp_path_factory.mktemp("pdf") / "paper.pdf"
    buf = io.BytesIO()
    Image.effect_noise((40, 20), 60).convert("RGB").save(buf, "PNG")
    doc = fitz.open()
    page = doc.new_page(width=200, height=100)
    page.insert_image(fitz.Rect(10, 10, 50, 30), stream=buf.getvalue())
    doc.save(str(path))
    doc.close()
    return path


coordinate = st.floats(allow_nan=True, allow_infinity=True) | st.floats(-50, 250)


@_fast(80)
@example(page=1, rect=(0.1, 0.1, 0.9, 0.9), frac=True, dpi=72, image_index=None)
@example(page=1, rect=None, frac=False, dpi=72, image_index=0)
@given(
    page=st.integers(-1, 2),
    rect=st.none() | st.tuples(coordinate, coordinate, coordinate, coordinate),
    frac=st.booleans(),
    dpi=st.integers(-2, 150),
    image_index=st.none() | st.integers(-1, 2),
)
def test_a_crop_is_a_nonempty_png_or_a_valueerror(one_page_pdf, page, rect, frac, dpi, image_index):
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "crop.png"
        try:
            detail = pdfgrab.crop(
                one_page_pdf, page, out, rect=rect, frac=frac, dpi=dpi, image_index=image_index
            )
        except ValueError:
            # The two explicit examples above are valid crops: refusing either
            # is the "refuse everything" build this property must not pass.
            assert (page, dpi) != (1, 72), (rect, frac, image_index)
            return
        with Image.open(out) as im:
            assert list(im.size) == detail["pixels"]
    assert detail["pixels"][0] >= 1 and detail["pixels"][1] >= 1


# ---------------------------------------------------------- writing decks


# PyMuPDF's `insert_textbox` builds a width table up to the highest code point
# in the text, on every call, so text from the whole of Unicode costs a second
# a draw and the step-down loop draws up to nine times. Every line break and
# control character is below U+3000, and so is every script a citation is
# likely to be in.
pdf_text = st.text(st.characters(max_codepoint=0x2FFF), max_size=160)


@_fast(60)
@given(st.lists(pdf_text, max_size=12), pdf_text)
def test_every_credit_lands_on_a_credits_page_whatever_it_holds(entries, note):
    """The property behind `test_pdfdeck_line_breaks.py`."""
    doc = fitz.open()
    doc.new_page(width=612, height=792)
    pages = pdfdeck._credits_pages(doc, entries, note)
    assert doc.page_count == 1 + pages
    text = " ".join(" ".join(doc[i].get_text().split()) for i in range(1, doc.page_count))
    for e in entries:
        # Helvetica draws Latin-1; text extraction gives back its printable part.
        words = [w for w in e.split() if w.isprintable() and all(ord(c) < 256 for c in w)]
        assert all(w in text for w in words), (e, text)


@_fast(60)
@example(text="Smith\nJ.\n2020\nNature")  # more breaks than the box has lines
@given(pdf_text)
def test_a_caption_is_drawn_whatever_it_holds(text):
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    pdfdeck._caption(page, fitz.Rect(60, 60, 400, 290), text)


@_fast(25)
@given(st.text(min_size=1, max_size=80), st.booleans())
def test_a_deck_takes_any_citation_text(citation, confirmed):
    """The property behind `test_deck_xml_characters.py`: whatever a record's
    text holds, `apply` writes the deck, and the alt text is that text, or
    names no source at all while the record is a guess."""
    with _private_store() as d:
        rec = provenance.embed(
            _noise_png(d / "raw.png"),
            d / "fig.png",
            Record(doi="10.1234/x", citation=citation, confirmed=confirmed),
        )
        store.put(rec)
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        slide.shapes.add_picture(str(d / "fig.png"), Inches(1), Inches(1), Inches(3), Inches(2))
        prs.save(str(d / "talk.pptx"))

        report = deck.apply(d / "talk.pptx", d / "out.pptx")

        pic = next(
            s for s in Presentation(str(d / "out.pptx")).slides[0].shapes if s.shape_type == 13
        )
    assert report["cited"] == 1
    shown = rec.display() if confirmed else "unconfirmed, see `figcite pending`"
    assert deck.get_alt_text(pic) == deck._xml_text("Source (figcite): " + shown)


# ------------------------------------------------------------------ web UI


@pytest.fixture(scope="module")
def ui_with_staging(tmp_path_factory):
    staging = tmp_path_factory.mktemp("staging")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(clipboard, "staging_dirs", lambda: (None, staging))
        srv = web.make_server(0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            yield srv.server_address[1], staging
        finally:
            srv.shutdown()


def _status_line(port: int, path: str) -> str:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(
            f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode()
        )
        data = b""
        try:
            while chunk := s.recv(65536):
                data += chunk
        except ConnectionResetError:
            pass
    return data.split(b"\r\n", 1)[0].decode()


_PNG = io.BytesIO()
Image.effect_noise((60, 40), 60).convert("RGB").save(_PNG, "PNG")


@_fast(40)
@example(blob=_PNG.getvalue(), ref="")
@given(
    st.binary(max_size=200)
    | st.integers(0, len(_PNG.getvalue())).map(lambda n: _PNG.getvalue()[:n]),
    st.text(max_size=20),
)
def test_every_thumbnail_request_gets_an_answer(ui_with_staging, blob, ref):
    """The property behind `test_web_get_failures.py`: whatever bytes a
    staged capture holds, and whatever ref a page asks for, the server
    answers, and only with a status the route documents."""
    port, staging = ui_with_staging
    (staging / "clip-fuzz.png").write_bytes(blob)
    status = _status_line(port, "/api/thumb?ref=staged:clip-fuzz.png")
    assert status in ("HTTP/1.0 200 OK", "HTTP/1.0 500 Internal Server Error"), status
    if blob == _PNG.getvalue():
        assert status == "HTTP/1.0 200 OK"  # the whole image is served, not refused
    other = _status_line(port, "/api/thumb?ref=" + quote(ref))
    assert other.split(" ")[1] in ("200", "404", "410", "500"), other


# --------------------------------------------------------------------- CLI

# Only commands that end on their own: `ui`, `watch` and `autostart` serve,
# poll or reach Windows, so they are never generated as the command word.
_COMMANDS = st.sampled_from(
    ["pending", "dismiss", "confirm", "bib", "audit", "whereis", "images", "grab", "tag"]
)
_TOKENS = st.sampled_from(
    [
        "--doi",
        "--cite",
        "--pick",
        "--undo",
        "--reason",
        "--rect",
        "--dpi",
        "--page",
        "-o",
        "0",
        "m0",
        "d0",
        "-1",
        "1,2,3,4",
        "nan,1,2,3",
        "--source",
        "manifest",
        "staged:clip-1.png",
        "filed:abc",
        "--own-work",
    ]
)


@_fast(120)
@given(_COMMANDS, st.lists(_TOKENS | st.text(max_size=8), max_size=4))
def test_the_cli_exits_with_a_status_and_a_sentence(command, args):
    """`cli.main` turns any failure into `error: <message>` and exit 1. The
    message has to be figcite's own words, not Python's about figcite."""
    with (
        pytest.MonkeyPatch.context() as mp,
        _private_store(),
        tempfile.TemporaryDirectory() as cwd,
    ):
        mp.chdir(cwd)
        mp.setattr(crossref, "fetch_work", lambda doi, use_cache=True: None)
        mp.setattr(clipboard, "staging_dirs", lambda: (None, Path(cwd) / "staging"))
        err = io.StringIO()
        mp.setattr("sys.stderr", err)
        mp.setattr("sys.stdout", io.StringIO())
        try:
            rc = cli.main([command, *args])
        except SystemExit as e:
            assert e.code in (0, 2), (command, args, e.code)
            return
    assert rc in (0, 1, 2)
    for internal in ("object has no attribute", "not subscriptable", "index out of range"):
        assert internal not in err.getvalue(), (command, args, err.getvalue())
