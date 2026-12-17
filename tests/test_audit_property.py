"""Cross-module properties: what one module writes, the next one reads back.

Each test here spans at least two modules and states one invariant over that
seam -- a round-trip (a record filed by `_actions`/`store` is the record that
`provenance`, `deck` and `service` read back), idempotence (normalising a DOI
twice, applying a deck twice), ordering (a verdict or a credits slide must not
depend on the order its inputs arrive in) or conservation (every matched
figure is counted once, a work is one credit and one BibTeX entry).

Tests marked `xfail(strict=True)` reproduce a defect found by this audit; each
reason names it in one line. Strict, so a fix turns the suite red until the
mark comes off, and `raises=AssertionError`, so the test can only "pass as
xfail" by failing on the property it states, not on some unrelated crash.

Nothing here reaches the network (CrossRef is replaced by `_fake_crossref`;
the conftest blocks sockets) or Windows, and every store, library and corpus
is the per-test private one `conftest._private_store` sets up. Hypothesis runs
derandomized with no example database, as in `test_property_fuzz.py`, so a
failure is the same failure on every machine.
"""

from __future__ import annotations

import io
import random
import re
import shutil
from dataclasses import asdict
from pathlib import Path

import pymupdf
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches

from figcite import _actions, bibtex, crossref, deck, match, pdfdeck, service, store
from figcite.corpus import FigureRow
from figcite.provenance import Record, dhash_bytes, read_embedded, read_sidecar, sha256_bytes


def _fast(n: int):
    return settings(
        max_examples=n,
        derandomize=True,
        database=None,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
    )


def _bug(reason: str):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason)


def _figure(seed: int, fmt: str = "PNG") -> bytes:
    """A structured opaque figure whose dhash carries signal (not all 0s or 1s)."""
    rng = random.Random(seed)
    im = Image.new("RGB", (260, 180), (250, 250, 248))
    d = ImageDraw.Draw(im)
    for _ in range(28):
        x0, y0 = rng.randrange(200), rng.randrange(120)
        col = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        d.rectangle([x0, y0, x0 + rng.randrange(20, 60), y0 + rng.randrange(15, 60)], fill=col)
    buf = io.BytesIO()
    im.save(buf, fmt)
    return buf.getvalue()


def _deck(path: Path, images: list[Path]) -> Path:
    """One picture per slide, each 4 inches wide (never decorative)."""
    prs = Presentation()
    for img in images:
        s = prs.slides.add_slide(prs.slide_layouts[6])
        s.shapes.add_picture(str(img), Inches(1), Inches(1), Inches(4))
    prs.save(str(path))
    return path


class _Reply:
    status_code = 200

    def __init__(self, doi: str):
        self._doi = doi

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {
            "message": {
                "DOI": self._doi,
                "title": ["A figure of record"],
                "container-title": ["J. Tests"],
                "author": [{"family": "Smith", "given": "J."}],
                "issued": {"date-parts": [[2020]]},
                "license": [{"URL": "https://creativecommons.org/licenses/by/4.0/"}],
            }
        }


def _fake_crossref(monkeypatch, tmp: Path, seen: list[str] | None = None):
    """Fake only the HTTP GET, so the real `fetch_work` (its normalising, its
    empty-DOI refusal, its cache) runs; record each works URL requested."""
    prefix = "https://api.crossref.org/works/"

    def get(url, **kw):
        assert url.startswith(prefix), url
        if seen is not None:
            seen.append(url[len(prefix) :])
        return _Reply(url[len(prefix) :])

    monkeypatch.setattr(crossref, "throttled_get", get)
    monkeypatch.setattr(crossref, "CACHE", tmp / "crossref-cache")


def _reset_store() -> None:
    """Hypothesis runs many examples inside ONE test's private store; start each clean."""
    if store.MANIFEST.exists():
        store.MANIFEST.unlink()
    if store.LIBRARY.exists():
        shutil.rmtree(store.LIBRARY)


# Text that has broken a seam before: U+2028 (manifest line splitting), a
# vertical tab (pptx XML), non-ASCII (EXIF), TeX specials (BibTeX).
_text = st.text(
    alphabet=st.sampled_from(list("abcXYZ09 .,&%_{}#~-") + [" ", "\x0b", "ü", "é", "—"]),
    max_size=30,
)
_doi = st.from_regex(r"10\.[0-9]{4,6}/[A-Za-z0-9]{1,8}(\.[a-z0-9]{1,6})?", fullmatch=True)
# Repeats of one work, in two spellings of its case, so dedupe paths are reached.
_same_work = st.sampled_from(["10.5555/AB.1", "10.5555/ab.1", "10.5555/cd.2"])
records = st.builds(
    Record,
    doi=st.none() | _same_work | _doi,
    citation=_text,
    short_cite=_text,
    authors=st.lists(_text, max_size=3),
    year=st.none() | st.integers(1900, 2030),
    title=_text,
    container=_text,
    license_url=st.none() | st.just("https://creativecommons.org/licenses/by/4.0/"),
    reuse=st.sampled_from(sorted(crossref.REUSE_VERDICTS) + ["unknown"]),
    retracted=st.booleans(),
    source_kind=st.sampled_from(["clipboard", "pdf-crop", "manual", "generated"]),
    source_detail=st.dictionaries(st.sampled_from(["url", "pdf", "app"]), _text, max_size=2),
    captured_local=st.sampled_from(["", "2024-05-06T07:08:09-04:00"]),
    confirmed=st.booleans(),
    note=_text,
)


# ------------------------------------------------- store: round-trip, ordering


@_fast(40)
@given(st.lists(st.tuples(st.sampled_from("abc"), records), min_size=1, max_size=8))
def test_the_manifest_reads_back_the_last_record_put_for_each_sha(puts):
    """store.put -> provenance.Record.to_json -> JSONL -> store.all_records.

    Round-trip and ordering over two modules: every record put comes back
    field for field, and for a sha put more than once the LAST put wins, which
    is the contract `service.dismiss`/`undismiss`/`_confirm_filed` build on.
    Negative control in the same test: a record with no sha is refused and
    leaves the manifest exactly as it was.
    """
    _reset_store()
    expected: dict[str, dict] = {}
    for key, rec in puts:
        rec.sha256 = key * 64
        store.put(rec)
        expected[rec.sha256] = asdict(rec)

    got = {sha: asdict(r) for sha, r in store.all_records().items()}
    assert got == expected
    assert list(got) == list(dict.fromkeys(k * 64 for k, _ in puts))

    before = store.MANIFEST.read_bytes()
    with pytest.raises(ValueError, match="no sha256"):
        store.put(Record(doi="10.1/x"))
    assert store.MANIFEST.read_bytes() == before


# ------------------------------- _actions.finalize -> provenance -> service


@_fast(12)
@given(records, st.integers(0, 3))
def test_a_filed_png_carries_the_manifest_record_in_every_layer(rec, seed):
    """_actions.finalize -> provenance.embed -> store.put, read back three ways.

    The bytes in the library, the sidecar beside them and the manifest line
    must all be the same record, and `service._library_path_for` must find the
    file `finalize` said it wrote from the sha alone -- that pointer is how
    `service.thumbnail("filed:<sha>")` reaches the image.
    """
    _reset_store()
    src = store.STAGING / f"cap-{seed}.png"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(_figure(seed))

    written = _actions.finalize(src, rec, None)
    blob = written.read_bytes()

    assert rec.sha256 == sha256_bytes(blob)
    assert rec.dhash == dhash_bytes(blob)
    filed = store.get(rec.sha256)
    assert filed is not None
    assert asdict(filed) == asdict(rec)
    assert asdict(read_embedded(blob)) == asdict(filed)
    assert asdict(read_sidecar(written)) == asdict(filed)
    assert service._library_path_for(rec.sha256) == written

    with pytest.raises(service.LibraryFileMissing):
        service._library_path_for("0" * 64)


@_fast(25)
@given(
    st.text(min_size=1, max_size=40).filter(lambda s: s.strip()),
    st.text(alphabet=" \t\n", max_size=3),
)
def test_dismiss_then_undismiss_is_the_identity_on_the_manifest(reason, blank):
    """service.dismiss/undismiss over store: a round-trip that must lose nothing.

    The item leaves the pending queue and appears among the dismissed with its
    reason stripped, then comes back exactly as it was. Negative controls: a
    blank reason and a confirmed record are both refused, and neither writes
    a manifest line.
    """
    _reset_store()
    rec = Record(
        sha256="d" * 64,
        dhash="0f" * 8,
        source_kind="clipboard",
        source_detail={"url": "https://example.org/fig"},
        captured_local="2024-05-06T07:08:09-04:00",
        note="filed unconfirmed",
    )
    store.put(rec)
    ref = f"filed:{rec.sha256}"
    original = asdict(rec)

    out = service.dismiss(ref, reason=blank + reason + blank)
    assert out.dismissed == reason.strip()
    assert out.confirmed is False and out.doi is None and out.citation == ""
    assert [i.ref for i in service.pending_items()] == []
    assert [(i.ref, i.note) for i in service.dismissed_items()] == [(ref, reason.strip())]

    back = service.undismiss(ref)
    assert asdict(back) == original
    assert asdict(store.get(rec.sha256)) == original
    assert [i.ref for i in service.pending_items()] == [ref]
    assert service.dismissed_items() == []

    lines = store.MANIFEST.read_bytes().count(b"\n")
    with pytest.raises(ValueError, match="needs a reason"):
        service.dismiss(ref, reason=blank)
    store.put(Record(**{**original, "confirmed": True, "citation": "Smith 2020"}))
    with pytest.raises(ValueError, match="already confirmed"):
        service.dismiss(ref, reason=reason)
    assert store.MANIFEST.read_bytes().count(b"\n") == lines + 1


# --------------------------------------- crossref: DOI normalisation seams


_PREFIXES = ["", "doi:", "DOI: ", "https://doi.org/", "http://dx.doi.org/", "  doi:"]


@_fast(60)
@given(_doi, st.sampled_from(_PREFIXES), st.sampled_from(["", ".", ")", " ", ","]))
def test_one_doi_spelling_is_one_doi_through_find_normalize_and_record(
    monkeypatch, tmp_path_factory, doi, prefix, tail
):
    """crossref.find_dois / normalize_doi -> crossref.record_from_doi -> bibtex.

    Every single-prefix spelling of a DOI normalises to the bare DOI in one
    step, a second step changes nothing, `find_dois` pulls the same DOI out of
    prose, and the record built from it names that DOI in `doi`, in `url` and
    in its BibTeX entry. Negative control: text with no DOI yields none, and
    an empty DOI is refused before CrossRef is asked anything.
    """
    seen: list[str] = []
    _fake_crossref(monkeypatch, tmp_path_factory.mktemp("cr"), seen)
    spelled = f"{prefix}{doi}{tail}"

    assert crossref.normalize_doi(spelled) == doi
    assert crossref.normalize_doi(crossref.normalize_doi(spelled)) == doi
    assert crossref.find_dois(f"see {spelled} for details") == [doi]

    rec = crossref.record_from_doi(spelled, confirmed=True)
    assert (rec.doi, rec.url, seen) == (doi, f"https://doi.org/{doi}", [doi])
    assert f"  doi = {{{doi}}}," in bibtex.records_to_bibtex([rec])["bibtex"]

    assert crossref.find_dois("no identifier here, only 10.12/x") == []
    with pytest.raises(LookupError, match="DOI not found"):
        crossref.record_from_doi("doi: ", confirmed=True)
    assert seen == [doi]


@_bug(
    "crossref.normalize_doi strips one prefix, so 'doi: https://doi.org/<doi>' "
    "files a Record whose doi is the URL and whose url is doi.org twice"
)
@pytest.mark.parametrize(
    "spelled",
    ["doi: https://doi.org/10.1234/abc.5", "https://doi.org/doi:10.1234/abc.5"],
)
def test_a_doubly_prefixed_doi_is_filed_as_the_bare_doi(monkeypatch, tmp_path, spelled):
    """A DOI pasted with a label AND a resolver ("doi: https://doi.org/...", as
    many reference managers print it) reaches `record_from_doi` from
    `figcite tag --doi` unchanged. `fetch_work` normalises again and finds the
    work, so the lookup succeeds -- and the record keeps the half-normalised
    string. Positive control first: the single-prefix spelling files the bare
    DOI.
    """
    _fake_crossref(monkeypatch, tmp_path)
    assert crossref.record_from_doi("https://doi.org/10.1234/abc.5", confirmed=True).doi == (
        "10.1234/abc.5"
    )

    assert crossref.normalize_doi(crossref.normalize_doi(spelled)) == crossref.normalize_doi(
        spelled
    )
    rec = crossref.record_from_doi(spelled, confirmed=True)
    assert (rec.doi, rec.url) == ("10.1234/abc.5", "https://doi.org/10.1234/abc.5")


# ------------------------------------------------ bibtex: conservation, keys


@_fast(40)
@given(st.lists(records, max_size=10), st.booleans())
def test_bibtex_accounts_for_every_record_and_emits_one_entry_per_work(recs, include):
    """bibtex.records_to_bibtex over Records as crossref/store produce them.

    Conservation: included + every skip + the same-work repeats folded into
    an earlier entry is the number of records handed in. One entry per DOI,
    case-insensitively (DOIs are case-insensitive, and the corpus and
    `find_dois` already treat them so). Keys are unique and made of the
    characters a BibTeX key may hold.
    """
    rep = bibtex.records_to_bibtex(recs, include_unconfirmed=include)
    eligible = [
        r for r in recs if r.source_kind != "generated" and r.doi and (r.confirmed or include)
    ]
    works = list(dict.fromkeys(r.doi.lower() for r in eligible))
    assert rep["included"] == len(works)
    assert rep["included"] + rep["skipped_unconfirmed"] + rep["skipped_no_doi"] + rep[
        "skipped_own_work"
    ] + (len(eligible) - len(works)) == len(recs)
    keys = re.findall(r"^@article\{([^,\n]*),$", rep["bibtex"], flags=re.M)
    assert len(keys) == len(set(keys)) == len(works)
    assert all(re.fullmatch(r"[a-z]+(\d+|nd)[a-z]*", k) for k in keys)


# Was a strict xfail until the fix landed: bibtex.cite_key runs past 'z' to chr(123): the 27th
# same-author-year key is 'wang2020{'
def test_more_than_26_works_by_one_author_in_one_year_get_valid_keys():
    """A lab's own deck can cite more than 26 papers by its PI in one year.
    `cite_key` suffixes a, b, c ... with `chr(ord('a') + n)` and no bound, so
    the 27th is '{' and the 28th '|' -- an unbalanced brace in the key, which
    breaks every entry after it for any BibTeX parser. Positive control: the
    first 26 keys are valid and distinct.
    """
    recs = [
        Record(doi=f"10.5555/wang.{i}", authors=["Wang, L."], year=2020, confirmed=True)
        for i in range(28)
    ]
    rep = bibtex.records_to_bibtex(recs)
    keys = re.findall(r"^@article\{([^,\n]*),$", rep["bibtex"], flags=re.M)
    assert rep["included"] == 28
    assert keys[:3] == ["wang2020", "wang2020a", "wang2020b"]
    assert all(re.fullmatch(r"wang2020[a-z]?", k) for k in keys[:26])

    assert len(set(keys)) == 28
    assert all(re.fullmatch(r"[a-z]+\d+[a-z]*", k) for k in keys), keys[26:]


# ------------------------------------- deck.apply: idempotence, conservation


def _file(seed: int, tmp: Path, **fields) -> tuple[Path, Record]:
    """Write a figure and put a manifest record under its exact bytes."""
    p = tmp / f"fig-{seed}.png"
    p.write_bytes(_figure(seed))
    rec = Record(sha256=sha256_bytes(p.read_bytes()), dhash=dhash_bytes(p.read_bytes()), **fields)
    store.put(rec)
    return p, rec


def _captions(pptx: Path) -> list[str]:
    prs = Presentation(str(pptx))
    return [
        sh.text_frame.text
        for slide in prs.slides
        for sh in slide.shapes
        if (sh.name or "").startswith(deck.CAPTION_PREFIX)
    ]


@_fast(8)
@given(
    st.lists(
        st.tuples(st.integers(0, 3), st.booleans(), st.sampled_from(["clipboard", "generated"])),
        min_size=1,
        max_size=6,
    )
)
def test_applying_a_deck_twice_writes_what_applying_it_once_did(tmp_path_factory, plan):
    """store -> deck.match_picture -> deck.apply, then deck.apply on its own output.

    Idempotence: the second run reports the same entries, the same rows and
    the same captions, and removes exactly the captions and credits slides
    the first one added. Conservation: each matched picture is counted under
    exactly one credit, and there is one credit per distinct work. Every
    picture here is filed under its exact bytes, so nothing is matched
    perceptually and the counts are exact.
    """
    _reset_store()
    tmp = tmp_path_factory.mktemp("deck")
    images, recs = [], []
    for i, (work, confirmed, kind) in enumerate(plan):
        p, rec = _file(
            100 + i,
            tmp,
            doi=f"10.5555/work.{work}",
            citation=f"Author{work}, A. (2020). Work {work}. J. Tests 1.",
            short_cite=f"Author{work} 2020",
            confirmed=confirmed,
            source_kind=kind,
        )
        images.append(p)
        recs.append(rec)

    src = _deck(tmp / "in.pptx", images)
    one = deck.apply(src, tmp / "once.pptx")
    two = deck.apply(tmp / "once.pptx", tmp / "twice.pptx")

    assert one["removed_prior_figcite_shapes"] == 0
    assert two["entries"] == one["entries"]
    assert [(r["n"], r["matched_by"]) for r in two["rows"]] == [
        (r["n"], r["matched_by"]) for r in one["rows"]
    ]
    assert _captions(tmp / "twice.pptx") == _captions(tmp / "once.pptx")
    n_captions = len(_captions(tmp / "once.pptx"))
    assert two["removed_prior_figcite_shapes"] == n_captions + 1  # + one credits slide
    assert len(Presentation(str(tmp / "twice.pptx")).slides) == len(plan) + 1

    works = list(dict.fromkeys(r.doi for r in recs))
    assert one["cited"] == len(works)
    assert [r["matched_by"] for r in one["rows"]] == ["manifest-sha256"] * len(plan)
    assert [r["n"] for r in one["rows"]] == [works.index(r.doi) + 1 for r in recs]
    per_credit = [
        int(m.group(1)) if m else 1
        for m in (re.search(r"\((\d+) figures\)$", e) for e in one["entries"])
    ]
    assert sum(per_credit) == len(plan)
    assert n_captions == sum(1 for r in recs if r.source_kind != "generated")


def test_a_deck_audit_row_ref_resolves_to_the_filed_image(tmp_path):
    """_actions.finalize -> deck -> service.audit -> service.thumbnail.

    The `ref` an audit row hands the web UI is the key the UI later fetches
    the thumbnail with, so the two must meet: each matched row's ref resolves
    to the very file that was inserted. Negative control: an unfiled picture
    has no ref, and a made-up sha is a KeyError, not a path.
    """
    src = tmp_path / "cap.png"
    src.write_bytes(_figure(7))
    rec = Record(doi="10.5555/thumb.1", citation="Smith (2020).", confirmed=True)
    filed = _actions.finalize(src, rec, None)
    loose = tmp_path / "loose.png"
    loose.write_bytes(_figure(8))

    rep = service.audit(_deck(tmp_path / "d.pptx", [filed, loose]))
    assert [(r["status"], r["matched_by"], r["ref"]) for r in rep["rows"]] == [
        ("ok", "embedded-metadata", f"sha:{rec.sha256}"),
        ("no-source", "no match", ""),
    ]
    assert service._resolve_ref_to_path(rep["rows"][0]["ref"]) == filed
    png, mime = service.thumbnail(rep["rows"][0]["ref"])
    assert mime == "image/png" and png.startswith(b"\x89PNG\r\n\x1a\n")

    with pytest.raises(KeyError, match="no manifest record"):
        service.thumbnail("sha:" + "0" * 64)


# --------------------------------- bugs at the deck/pdf <-> manifest seam


@pytest.mark.parametrize(
    "ext",
    [
        "png",
        pytest.param(
            "jpg",
            marks=_bug(
                "deck.match_picture trusts a JPEG's EXIF citation (confirmed=False, no DOI) "
                "over the confirmed manifest record for the same sha256"
            ),
        ),
    ],
)
def test_a_confirmed_figure_inserted_as_filed_is_credited_in_the_deck(tmp_path, ext):
    """`figcite tag --doi` a figure, insert the tagged file, `figcite apply`.

    The README's own workflow. For a PNG the embedded record is the full one,
    so the credit is the citation. A JPEG can hold only the citation text in
    EXIF, which `read_embedded` returns as an UNCONFIRMED record with no DOI;
    `match_picture` stops at any embedded record with a citation, so the
    manifest's confirmed record under the same bytes is never consulted and
    the credits slide says SOURCE UNCONFIRMED for a figure its owner
    confirmed. The `png` case is the positive control.
    """
    src = tmp_path / f"fig.{ext}"
    src.write_bytes(_figure(11, "JPEG" if ext == "jpg" else "PNG"))
    rec = Record(
        doi="10.5555/fig.11",
        citation="Smith, J. (2020). Figure eleven. J. Tests 1.",
        short_cite="Smith 2020",
        confirmed=True,
        captured_local="2020-01-02T03:04:05",
    )
    filed = _actions.finalize(src, rec, None)
    assert filed.suffix == f".{ext}"
    assert store.get(rec.sha256).confirmed is True

    got, how = deck.match_picture(
        Presentation(str(_deck(tmp_path / "d.pptx", [filed]))).slides[0].shapes[0]
    )
    assert (got.confirmed, got.doi) == (True, "10.5555/fig.11"), how

    out = deck.apply(tmp_path / "d.pptx", tmp_path / "o.pptx")
    assert out["entries"] == [f"[1] {rec.display()}"]
    assert _captions(tmp_path / "o.pptx") == ["[1] Smith 2020 · doi:10.5555/fig.11"]


@pytest.mark.parametrize(
    "fmt",
    [
        "PNG",
        pytest.param(
            "JPEG",
            marks=_bug(
                "pdfdeck.match_image trusts a JPEG's EXIF citation (confirmed=False, no DOI) "
                "over the confirmed manifest record for the same sha256"
            ),
        ),
    ],
)
def test_a_confirmed_figure_is_matched_confirmed_out_of_a_pdf(tmp_path, fmt):
    """The PDF twin of the test above, through PyMuPDF's real extraction.

    A JPEG placed in a PDF is stored as its DCT stream, so `extract_image`
    hands back the tagged file's own bytes, EXIF and all -- the sha256 matches
    the manifest, and the EXIF route answers first. PNG is the positive
    control: re-encoded by PyMuPDF, it is found perceptually and stays
    confirmed (`pdfdeck` keeps a perceptual match's confirmation by design).
    """
    blob = _figure(12, fmt)
    rec = Record(
        sha256=sha256_bytes(blob),
        dhash=dhash_bytes(blob),
        doi="10.5555/fig.12",
        citation="Smith, J. (2020). Figure twelve. J. Tests 1.",
        short_cite="Smith 2020",
        confirmed=True,
    )
    if fmt == "JPEG":
        src = tmp_path / "src.jpg"
        src.write_bytes(blob)
        _actions.finalize(src, rec, str(tmp_path / "tagged.jpg"))
        blob = (tmp_path / "tagged.jpg").read_bytes()
        assert store.get(sha256_bytes(blob)).confirmed is True
    else:
        store.put(rec)

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(pymupdf.Rect(72, 72, 372, 280), stream=blob)
    pdf = tmp_path / "talk.pdf"
    doc.save(str(pdf))
    doc.close()

    with pymupdf.open(str(pdf)) as d:
        (item,) = list(pdfdeck.iter_pdf_images(d))
    got, how = pdfdeck.match_image(item["blob"], store.all_records())
    if fmt == "PNG":
        # PyMuPDF stores a PNG's pixels Flate-encoded and extracts a new PNG,
        # so the PNG's own chunks and sha are gone and the match is perceptual.
        assert sha256_bytes(item["blob"]) != sha256_bytes(blob)
        assert how == "manifest-dhash(d=0)"
    else:
        assert sha256_bytes(item["blob"]) == sha256_bytes(blob)
    assert (got.confirmed, got.doi) == (True, "10.5555/fig.12"), how


# Was a strict xfail until the fix landed: deck.apply keys a credit on rec.doi case-sensitively, so
# one work filed as 10.5555/ABC.1 and 10.5555/abc.1 gets two credits while bibtex emits one entry
def test_a_work_is_one_credit_in_the_deck_as_it_is_one_bibtex_entry(tmp_path):
    """Conservation across deck and bibtex: the credits slide and the `.bib`
    handed to ghostcite must agree on how many works a deck cites. DOIs are
    case-insensitive; `bibtex`, `corpus.duplicates_of_dhash`, `find_dois` and
    the CrossRef cache all compare them lowercased, and `figcite tag --doi`
    keeps whatever case was typed. Positive control: the same two figures
    with the same DOI spelling are one credit, and bibtex counts one work in
    both cases.
    """

    def run(second_doi: str, sub: str):
        _reset_store()
        d = tmp_path / sub
        d.mkdir()
        a, ra = _file(21, d, doi="10.5555/ABC.1", citation="Smith (2020).", confirmed=True)
        b, rb = _file(22, d, doi=second_doi, citation="Smith (2020).", confirmed=True)
        out = deck.apply(_deck(d / "in.pptx", [a, b]), d / "out.pptx")
        return out["cited"], bibtex.records_to_bibtex([ra, rb])["included"]

    assert run("10.5555/ABC.1", "same") == (1, 1)
    assert run("10.5555/abc.1", "case") == (1, 1)


# Was a strict xfail until the fix landed: deck.apply writes a work's credit from the FIRST picture
# matched, so an unconfirmed copy on an earlier slide withholds a confirmed citation
def test_the_credit_for_a_work_does_not_depend_on_slide_order(tmp_path):
    """Ordering. Two figures from one paper: one the user confirmed, one a
    capture still unconfirmed. Whichever slide comes first, the deck holds a
    confirmed figure from that work, its caption names it as `[1] Smith 2020`,
    and the credit `[1]` should cite it. With the unconfirmed copy first the
    credit reads "SOURCE UNCONFIRMED" while the confirmed figure's caption
    points at it. Positive control: confirmed-first gives the citation.
    """
    a, ra = _file(
        31,
        tmp_path,
        doi="10.5555/order.1",
        citation="Smith, J. (2020). Ordered. J. Tests 1.",
        short_cite="Smith 2020",
        confirmed=True,
    )
    b, _ = _file(
        32,
        tmp_path,
        doi="10.5555/order.1",
        citation="Smith, J. (2020). Ordered. J. Tests 1.",
        short_cite="Smith 2020",
        confirmed=False,
        source_kind="clipboard",
    )
    want = [f"[1] {ra.display()}  (2 figures)"]

    first = deck.apply(_deck(tmp_path / "ab.pptx", [a, b]), tmp_path / "ab.out.pptx")
    assert first["entries"] == want
    assert _captions(tmp_path / "ab.out.pptx") == [
        "[1] Smith 2020 · doi:10.5555/order.1",
        "[1] source unconfirmed",
    ]

    second = deck.apply(_deck(tmp_path / "ba.pptx", [b, a]), tmp_path / "ba.out.pptx")
    assert _captions(tmp_path / "ba.out.pptx") == [
        "[1] source unconfirmed",
        "[1] Smith 2020 · doi:10.5555/order.1",
    ]
    assert second["entries"] == want


# ------------------------------------------- match.by_dhash: ordering


def _row(doi: str, label: str, dh: str) -> FigureRow:
    return FigureRow(
        pmcid=f"PMC{label}",
        doi=doi,
        label=label,
        caption="",
        licence="",
        source_url="",
        dhash=dh,
        width=260,
        height=180,
        image_path="",
    )


def _flip(dh: str, k: int) -> str:
    return f"{int(dh, 16) ^ ((1 << k) - 1):016x}"


@_fast(20)
@given(st.integers(0, 6), st.integers(13, 40), st.permutations(range(3)))
def test_a_dhash_verdict_with_a_clear_nearest_figure_ignores_corpus_order(near, far, order):
    """corpus rows -> match.by_dhash -> service.whereis's verdict.

    With one figure strictly nearest, every ordering of the corpus names it,
    at its own distance and margin. Negative control: past the threshold the
    verdict is could-not-decide, never a match, in every order.
    """
    blob = _figure(51)
    dh = dhash_bytes(blob)
    rows = [
        _row("10.5555/near", "near", _flip(dh, near)),
        _row("10.5555/far", "far", _flip(dh, far)),
        _row("10.5555/farther", "farther", _flip(dh, min(far + 5, 63))),
    ]
    v = match.by_dhash(blob, [rows[i] for i in order])
    assert (v.doi, v.score, v.margin) == ("10.5555/near", float(near), float(far - near))

    off = [_row(r.doi, r.label, _flip(dh, 7 + i)) for i, r in enumerate(rows)]
    assert isinstance(match.by_dhash(blob, [off[i] for i in order]), match.CouldNotDecide)


@_bug(
    "match.by_dhash breaks an exact tie between two DOIs by corpus row order, "
    "asserting whichever paper was indexed first with margin 0"
)
def test_a_figure_published_in_two_papers_is_not_credited_by_index_order():
    """The same figure republished under two DOIs (exactly the case
    `corpus.duplicates_of` exists to surface) hashes identically in both. A
    verdict that depends on which was indexed first is not evidence about the
    figure; `by_orb` declines a winner without a margin (MIN_MARGIN), and
    `by_dhash` asserts one at margin 0. Positive control: a strict nearest
    figure is named in both orders.
    """
    blob = _figure(52)
    dh = dhash_bytes(blob)
    clear = [_row("10.5555/a", "a", dh), _row("10.5555/b", "b", _flip(dh, 20))]
    assert match.by_dhash(blob, clear).doi == match.by_dhash(blob, clear[::-1]).doi == "10.5555/a"

    tie = [_row("10.5555/a", "a", dh), _row("10.5555/b", "b", dh)]
    assert match.by_dhash(blob, tie) == match.by_dhash(blob, tie[::-1])
