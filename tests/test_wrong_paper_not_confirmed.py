"""A figure is never credited, as confirmed, to a paper it did not come from.

Each test here pairs a case figcite used to confirm wrongly with the nearest
case that has to stay confirmed: a guard that refuses everything would pass
half of each and fail the other half.

Only CrossRef's answers, the Zotero library and the Firefox history are made
up. The PDFs are read by the real MuPDF and found by the real `find`.
"""

from __future__ import annotations

import io
import shutil
import sqlite3
import time

import fitz
import pytest
from PIL import Image

from figcite import browser, cli, clipboard, crossref, pdfdeck, pdfgrab, zotero
from figcite.provenance import Record, dhash_bytes, hamming

CITED = "10.5555/cited"
OWN = "10.5555/own"
WORKS = {
    CITED: {"title": ["A survey of <i>Arabidopsis</i> root hairs &amp; drought"]},
    OWN: {"title": ["Root hairs of forty wild tomatoes"], "subtitle": ["A field study"]},
    "10.5555/short": {"title": ["Obituar"]},
}
CITED_TITLE = "A survey of Arabidopsis root hairs & drought"
OWN_TITLE = "Root hairs of forty wild tomatoes"
BODY = "The plants were grown in sand for three weeks before the roots were photographed."


@pytest.fixture(autouse=True)
def crossref_works(monkeypatch):
    """CrossRef, holding WORKS and nothing else."""
    monkeypatch.setattr(pdfgrab, "fetch_work", WORKS.get)


def _pdf(path, *pages):
    """A PDF whose pages are lists of lines; a line is text, or (text, size)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    for lines in pages:
        page, y = doc.new_page(), 60
        for line in lines:
            text, size = line if isinstance(line, tuple) else (line, 10)
            page.insert_text((50, y), text, fontsize=size)
            y += size * 1.25
    doc.save(str(path))
    doc.close()
    return path


# --------------------------------------------------- a DOI printed in a PDF


CITING = {
    "in its references": [
        ("Supplementary Figure 3", 16),
        *[BODY] * 4,
        f"1. Smith J. {CITED_TITLE}. Plant J. 2019. https://doi.org/{CITED}",
    ],
    "alone on a line, far down in body type": [
        ("Supplementary Figure 3", 16),
        *[BODY] * 4,
        CITED_TITLE,
        f"https://doi.org/{CITED}",
    ],
    "at the top, inside a sentence": [
        f"This figure extends {CITED_TITLE}.",
        f"https://doi.org/{CITED}",
        *[BODY] * 4,
    ],
    "as the first line of a longer heading": [
        (CITED_TITLE, 16),
        ("in forty wild tomatoes", 16),
        f"https://doi.org/{CITED}",
        *[BODY] * 4,
    ],
    "as part of a longer heading": [
        (f"{CITED_TITLE}: ten years on", 16),
        f"https://doi.org/{CITED}",
        *[BODY] * 4,
    ],
}


@pytest.mark.parametrize("where", CITING)
def test_a_paper_a_pdf_only_cites_is_not_its_own(tmp_path, where):
    """Of 54 real PDFs whose DOI was read off a page, 7 named a paper they
    cite: five supplementary figures, a report and a review. Each was
    credited, confirmed, to that paper."""
    got = pdfgrab.own_doi(_pdf(tmp_path / "s3.pdf", CITING[where]))
    assert (got.doi, got.own, got.title) == (CITED, False, CITED_TITLE)
    assert got.where == (
        f"text of page 1, but this document is not headed {CITED_TITLE!r}; "
        "it may only cite that paper"
    )

    own = pdfgrab.own_doi(
        _pdf(tmp_path / "own.pdf", [(CITED_TITLE, 16), f"https://doi.org/{CITED}", *[BODY] * 4])
    )
    assert own == (CITED, "text of page 1", True, CITED_TITLE)


@pytest.mark.parametrize(
    "lines",
    [
        [("Root hairs of forty", 16), ("wild tomatoes", 16), BODY],
        [("Root hairs of forty", 16), ("wild tomatoes1[OA]", 16), BODY],
        [("RESEARCH ARTICLE", 16), ("ROOT HAIRS OF FORTY WILD TOMATOES", 16), BODY],
        [(OWN_TITLE, 16), ("A field study", 16), BODY],
        ["Plant Journal 12 (2024)", OWN_TITLE, BODY],
        [*[BODY] * 9, (OWN_TITLE, 16), BODY],
    ],
    ids=["two-lines", "footnotes", "capitals", "subtitle", "top-in-body-type", "low-on-the-page"],
)
def test_a_paper_is_known_by_its_heading_however_it_is_set(tmp_path, lines):
    got = pdfgrab.own_doi(_pdf(tmp_path / "p.pdf", [*lines, f"https://doi.org/{OWN}", *[BODY] * 9]))
    assert got == (OWN, "text of page 1", True, OWN_TITLE)
    # The same page over another paper's DOI is not that paper.
    got = pdfgrab.own_doi(_pdf(tmp_path / "q.pdf", [*lines, f"https://doi.org/{CITED}", BODY]))
    assert (got.doi, got.own) == (CITED, False)


def test_a_printed_doi_that_cannot_be_checked_is_not_taken_as_the_pdfs_own(tmp_path, monkeypatch):
    def doi_of(doi, title, **kw):
        return pdfgrab.own_doi(_pdf(tmp_path / "p.pdf", [(title, 16), f"https://doi.org/{doi}"]))

    got = doi_of("10.5555/unknown", OWN_TITLE)
    assert got == ("10.5555/unknown", "text of page 1; CrossRef has no such DOI", False, "")
    # Too short a title to tell one paper from another.
    assert doi_of("10.5555/short", "Obituar").own is False

    def down(doi):
        raise RuntimeError(f"CrossRef request failed for {doi}: timed out")

    with monkeypatch.context() as mp:
        mp.setattr(pdfgrab, "fetch_work", down)
        got = doi_of(OWN, OWN_TITLE)
        assert (got.doi, got.own) == (OWN, False)
        assert got.where == (
            "text of page 1; could not check that it is this document's own: "
            f"CrossRef request failed for {OWN}: timed out"
        )
        # A DOI in the file's metadata is the document's own, and asks nobody.
        doc = fitz.open(str(tmp_path / "p.pdf"))
        doc.set_metadata({"subject": f"doi:{OWN}"})
        doc.save(str(tmp_path / "meta.pdf"))
        doc.close()
        assert pdfgrab.own_doi(tmp_path / "meta.pdf")[:3] == (
            OWN,
            "pdf metadata field 'subject'",
            True,
        )

    assert doi_of(OWN, OWN_TITLE).own is True


def test_grab_does_not_file_a_crop_under_a_paper_the_pdf_only_cites(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(crossref, "fetch_work", WORKS.get)
    filed = []
    monkeypatch.setattr(
        cli, "_finalize", lambda tmp, rec, out: filed.append((rec.doi, rec.confirmed))
    )
    citing = _pdf(tmp_path / "s3.pdf", CITING["in its references"])
    argv = ["--page", "1", "--dpi", "36", "-o", str(tmp_path / "crop.png")]

    assert cli.main(["grab", str(citing), *argv]) == 1
    out = capsys.readouterr().out.splitlines()
    assert filed == []
    assert out[0].startswith(
        f"DOI {CITED} not used: text of page 1, but this document is not headed"
    )
    assert out[1:] == [
        f"cropped image left at {tmp_path / 'crop.png'}",
        "re-run with --doi 10.xxxx/yyyy to attach a citation",
    ]

    # Typed, it is the user's word; printed under its own title, the PDF's.
    assert cli.main(["grab", str(citing), *argv, "--doi", CITED]) == 0
    own = _pdf(tmp_path / "own.pdf", [(OWN_TITLE, 16), f"https://doi.org/{OWN}", BODY])
    assert cli.main(["grab", str(own), *argv]) == 0
    assert filed == [(CITED, True), (OWN, True)]


# ----------------------------------------------- the PDF a window title names


needs_find = pytest.mark.skipif(shutil.which("find") is None, reason="no find binary")


@pytest.fixture
def downloads(tmp_path, monkeypatch):
    """The only folder searched for a PDF; no browser, library or network."""
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: None)
    root = tmp_path / "Downloads"
    root.mkdir()
    monkeypatch.setattr(clipboard, "SEARCH_ROOTS", [root])
    return root


def _snip(title, process="acrobat"):
    return clipboard.infer_source({"process": process, "title": title})


@needs_find
def test_a_snip_from_a_pdf_that_only_cites_a_paper_waits_for_a_person(downloads):
    path = _pdf(downloads / "s3.pdf", CITING["in its references"])
    out = _snip("s3.pdf - Adobe Acrobat Reader")
    assert (out["doi"], out["grounded"], out["pdf"]) == (CITED, False, str(path))
    assert "it may only cite that paper" in out["doi_evidence"]
    assert [(c["doi"], c["title"], c["source"]) for c in out["candidates"]] == [
        (CITED, CITED_TITLE, "pdf")
    ]

    _pdf(downloads / "own.pdf", [(OWN_TITLE, 16), f"https://doi.org/{OWN}", BODY])
    out = _snip("own.pdf - Adobe Acrobat Reader")
    assert (out["doi"], out["grounded"], out["candidates"]) == (OWN, True, [])


@needs_find
def test_two_papers_in_files_of_one_name_are_told_apart_by_a_person(downloads):
    """`main.pdf`, `printable.pdf` and the like are every publisher's name for
    a download. The first file `find` listed was credited, confirmed."""
    own = [(OWN_TITLE, 16), f"https://doi.org/{OWN}", BODY]
    other = [(CITED_TITLE, 16), f"https://doi.org/{CITED}", BODY]
    first = _pdf(downloads / "a" / "main.pdf", own)

    # One paper, however many copies of its file, and however they were saved.
    (downloads / "b").mkdir()
    shutil.copy(first, downloads / "b" / "main.pdf")
    out = _snip("main.pdf - Adobe Acrobat Reader")
    assert (out["doi"], out["grounded"], out["doi_evidence"]) == (OWN, True, "text of page 1")
    _pdf(downloads / "c" / "main.pdf", [*own, "Downloaded on Tuesday"])
    out = _snip("main.pdf - Adobe Acrobat Reader")
    assert (out["doi"], out["grounded"], out["candidates"]) == (OWN, True, [])
    assert out["doi_evidence"] == "text of page 1; 2 files named 'main.pdf' agree"

    second = _pdf(downloads / "d" / "main.pdf", other)
    out = _snip("main.pdf - Adobe Acrobat Reader")
    assert (out["doi"], out["grounded"]) == (None, False)
    assert sorted(c["doi"] for c in out["candidates"]) == [CITED, OWN]
    assert out["doi_evidence"].startswith(
        "3 different files are named 'main.pdf' and the window title does not say which: "
    )
    assert f"{second} ({CITED}, text of page 1)" in out["doi_evidence"]


@needs_find
def test_a_second_file_of_that_name_that_cannot_be_read_leaves_it_open(downloads):
    """It may be the one on screen."""
    _pdf(downloads / "a" / "main.pdf", [(OWN_TITLE, 16), f"https://doi.org/{OWN}", BODY])
    assert _snip("main.pdf - Adobe Acrobat Reader")["grounded"] is True

    broken = downloads / "b" / "main.pdf"
    broken.parent.mkdir()
    broken.write_bytes(b"%PDF-1.7 truncated garbage")
    out = _snip("main.pdf - Adobe Acrobat Reader")
    assert (out["doi"], out["grounded"]) == (OWN, False)
    assert out["error"].startswith(f"could not read {broken}: ")
    assert [c["doi"] for c in out["candidates"]] == [OWN]


# ------------------------------------------------- a window titled like a paper


NUMPY = "Array programming with NumPy"
NUMPY_DOI = "10.1038/s41586-020-2649-2"


@pytest.fixture
def numpy_in_library(monkeypatch):
    item = {
        "key": "K1",
        "title": NUMPY,
        "doi": NUMPY_DOI,
        "doi_source": "doi-field",
        "url": "",
        "date": "2020",
        "itemType": "journalArticle",
        "creators": ["Harris"],
    }
    short = {**item, "key": "K2", "title": "Deep learning", "doi": "10.1038/nature14539"}
    monkeypatch.setattr(zotero, "library", lambda max_age_hours=None: [item, short])
    asked = []

    def fetch_work(doi):
        asked.append(doi)
        return {
            "container-title": ["Nature"],
            "short-container-title": ["Nature"],
            "publisher": "Springer Science and Business Media LLC",
        }

    monkeypatch.setattr(zotero, "fetch_work", fetch_work)
    return asked


@pytest.mark.parametrize(
    "shown_in",
    [
        " - Google Search",
        " - Google Scholar",
        " - YouTube",
        " - Wikipedia",
        " - Google Slides",
        " - PowerPoint",
        " | Nature - Google Search",
        " - Google Search | Nature",
        " | PNAS",
    ],
)
def test_a_page_about_a_paper_is_not_the_paper(numpy_in_library, shown_in):
    """`<title> - Google Search` and `<title> - Nature` have one shape, and
    both were credited, confirmed, to the paper."""
    r = zotero.resolve_page_title(NUMPY + shown_in)
    assert (r["doi"], r["grounded"]) == (None, False)
    assert [c["doi"] for c in r["candidates"]] == [NUMPY_DOI]
    assert "which is not where that paper was published" in r["evidence"]

    for page in (NUMPY, NUMPY + " | Nature", NUMPY + " - PubMed", NUMPY + " | Nature - PMC"):
        r = zotero.resolve_page_title(page)
        assert (r["doi"], r["grounded"]) == (NUMPY_DOI, True), page


def test_a_longer_title_is_not_the_paper_it_begins_with(numpy_in_library):
    r = zotero.resolve_page_title("Deep learning - a primer | Nature")
    assert (r["doi"], r["grounded"]) == (None, False)
    assert "'a primer'" in r["evidence"]
    assert zotero.resolve_page_title("Deep learning | Nature")["grounded"] is True


def test_a_journal_that_cannot_be_checked_is_not_assumed(numpy_in_library, monkeypatch):
    assert zotero.resolve_page_title(NUMPY + " | Nature")["grounded"] is True
    # A reader or an index known to show papers needs no asking.
    asked = list(numpy_in_library)
    assert zotero.resolve_page_title(NUMPY + " - ScienceDirect")["grounded"] is True
    assert numpy_in_library == asked

    def down(doi):
        raise RuntimeError("CrossRef request failed: timed out")

    monkeypatch.setattr(zotero, "fetch_work", down)
    r = zotero.resolve_page_title(NUMPY + " | Nature")
    assert (r["doi"], r["grounded"]) == (None, False)
    assert r["evidence"].endswith(
        "could not check whether 'Nature' is where it was published: "
        "CrossRef request failed: timed out"
    )


@pytest.mark.parametrize(
    ("tail", "name", "want"),
    [
        ("PNAS", "Proceedings of the National Academy of Sciences", True),
        ("Frontiers", "Frontiers in Plant Science", True),
        ("The Plant Journal", "Plant Journal", True),
        ("Plant Journal", "The Plant Journal", True),
        ("Journal", "Plant Journal", False),
        ("PN", "Proceedings of the National Academy of Sciences", False),
        ("PNASX", "Proceedings of the National Academy of Sciences", False),
        ("Nature Methods", "Nature", False),
        ("The", "The Plant Journal", False),
        ("Nature", "", False),
    ],
)
def test_what_counts_as_a_journals_name(tail, name, want):
    assert zotero._is_short_for(tail, name) is want


# ------------------------------------------- a DOI in the address of a page


def _history(profile, rows):
    profile.mkdir()
    con = sqlite3.connect(profile / "places.sqlite")
    con.execute(
        "create table moz_places (id integer primary key, url text, title text,"
        " last_visit_date integer, visit_count integer)"
    )
    now = int(time.time() * 1e6)
    con.executemany(
        "insert into moz_places (url, title, last_visit_date, visit_count) values (?, ?, ?, 1)",
        [(url, title, now) for url, title in rows],
    )
    con.commit()
    con.close()
    return profile


@pytest.mark.parametrize(
    ("url", "is_the_page"),
    [
        (f"https://scholar.google.com/scholar?q={NUMPY_DOI}", False),
        (f"https://scholar.google.com/scholar_lookup?doi={NUMPY_DOI}", False),
        ("https://www.google.com/search?q=figure+10.1038%2Fs41586-020-2649-2", False),
        (f"https://doi.org/{NUMPY_DOI}", True),
        ("https://link.springer.com/article/10.1038%2Fs41586-020-2649-2", True),
        ("https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0000217", True),
    ],
)
def test_a_search_for_a_doi_is_not_the_paper(tmp_path, monkeypatch, url, is_the_page):
    profile = _history(tmp_path / "p", [(url, "The page on screen")])
    monkeypatch.setattr(browser, "firefox_profiles", lambda: [profile])
    known = {NUMPY_DOI: {}, "10.1371/journal.pone.0000217": {}}
    monkeypatch.setattr(browser, "fetch_work", known.get)

    r = browser.resolve_from_capture(
        {"process": "firefox", "title": "The page on screen — Mozilla Firefox"}, allow_fetch=False
    )

    assert r["doi"] in known
    assert r["grounded"] is is_the_page
    assert r["evidence"].endswith("only searches for this DOI -- confirm before citing]") is (
        not is_the_page
    )


# -------------------------------------------- a picture that looks like another


def _picture():
    im = Image.new("L", (90, 80))
    im.putdata([(x * 37 + y * 91 + x * y) % 256 for y in range(80) for x in range(90)])
    buf = io.BytesIO()
    im.resize((360, 320)).convert("RGB").save(buf, "PNG")
    return buf.getvalue()


def _bits_off(dhash, n):
    """`dhash` with its `n` lowest bits flipped."""
    return f"{int(dhash, 16) ^ ((1 << n) - 1):0{len(dhash)}x}"


def _record(dhash, n, doi, **kw):
    return Record(
        sha256=f"{doi}-{n}", dhash=_bits_off(dhash, n), doi=doi, confirmed=True, citation=doi, **kw
    )


def test_a_picture_in_a_pdf_is_confirmed_only_as_the_same_figure():
    """A PDF re-encodes its pictures, so they are matched by how they look. A
    figure of an eLife paper, 4 bits from one of a PNAS paper, was credited to
    it, confirmed; a deck marks any such match unconfirmed."""
    blob = _picture()
    dh = dhash_bytes(blob)
    assert hamming(dh, _bits_off(dh, 3)) == 3

    for n, confirmed in [(0, True), (2, True), (3, False), (6, False)]:
        rec, how = pdfdeck.match_image(blob, {"x": _record(dh, n, "10.5555/x")})
        assert (rec.doi, rec.confirmed, how) == (
            "10.5555/x",
            confirmed,
            f"manifest-dhash(d={n})",
        )
    assert pdfdeck.match_image(blob, {"x": _record(dh, 7, "10.5555/x")}) == (None, "no match")


def test_a_picture_filed_under_two_papers_is_confirmed_as_neither():
    blob = _picture()
    dh = dhash_bytes(blob)
    mine = _record(dh, 0, "10.5555/x")

    def confirmed(other):
        rec, _ = pdfdeck.match_image(blob, {"x": mine, "other": other})
        assert rec.doi == "10.5555/x"
        return rec.confirmed

    assert confirmed(_record(dh, 2, "10.5555/rival")) is False
    # Not rivals: the paper's own second copy, another figure, a mere guess,
    # and a capture with no source at all.
    assert confirmed(_record(dh, 1, "10.5555/X")) is True
    assert confirmed(_record(dh, 3, "10.5555/rival")) is True
    guess = _record(dh, 1, "10.5555/rival")
    guess.confirmed = False
    assert confirmed(guess) is True
    assert confirmed(Record(sha256="bare", dhash=dh, confirmed=True)) is True
    assert mine.confirmed is True  # the stored record itself is left alone


# ------------------------------------------------------------- retractions


# CrossRef's own words (2027-01-02), cut to the fields read here.
RETRACTED = {
    "10.1126/science.1197258": ["retraction", "expression_of_concern", "retraction"],
    "10.1038/nature12968": ["retraction", "retraction"],
    "10.1016/s0140-6736(97)11096-0": ["correction", "retraction"],
}


def test_a_retracted_paper_is_called_retracted():
    """The paper carries `updated-by`, its notice `update-to`. Only the notice's
    field was read, so these three were filed as sound."""
    for doi, updates in RETRACTED.items():
        work = {"DOI": doi, "type": "journal-article"}
        work["updated-by"] = [{"type": t} for t in updates]
        assert crossref.is_retracted(work) is True, doi
    notice = {"type": "journal-article", "update-to": [{"type": "retraction"}]}
    assert crossref.is_retracted(notice) is True

    for kinds in ([], ["correction"], ["erratum", "expression_of_concern"]):
        work = {"type": "journal-article", "updated-by": [{"type": t} for t in kinds]}
        assert crossref.is_retracted(work) is False, kinds
    assert crossref.is_retracted({"type": "journal-article", "updated-by": None}) is False
