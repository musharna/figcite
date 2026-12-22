"""`service.whereis` and `service.duplicates`, compared whole.

Both front ends print these dicts as they come: the verdict line, each
candidate's source, score and its label, DOI, caption, and the reason a
search learned nothing.

mutmut left 26 of `whereis`'s 142 mutants alive and 17 of `duplicates`'s 42
(issue #19). The tests before these read the verdict and a DOI or caption,
always passed a file path, gave the dhash matcher scores with one decimal
place, and stood `by_orb` in with a lambda that took any arguments. So a ref
in place of a path, the arguments ORB is handed, the rounding of a score, a
caption's 120-character cut, the empty `year`, a tab's `score_label`, the
reason on a match and every word `duplicates` returns went unread.

Here each result is compared as a whole dict, `by_orb` and
`corpus.duplicates_of` are replaced by spies bound to the real functions'
signatures, and two tests run the real matcher and the real corpus over real
images on this test's private sqlite file.
"""

from __future__ import annotations

import inspect
import io
import random

import pytest
from PIL import Image, ImageDraw

from figcite import corpus, match, service, session_tabs, store
from figcite.provenance import Record, dhash_bytes, write_sidecar


def _textured(seed, size=(96, 96)) -> bytes:
    rnd = random.Random(seed)
    im = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(im)
    for _ in range(40):
        x, y = rnd.randrange(size[0] - 20), rnd.randrange(size[1] - 20)
        col = (rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
        d.rectangle([x, y, x + rnd.randrange(4, 18), y + rnd.randrange(4, 18)], fill=col)
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def _row(pmcid, label, caption, doi="10.1/x", blob=b"", licence="CC BY"):
    return corpus.FigureRow(
        pmcid=pmcid,
        doi=doi,
        label=label,
        caption=caption,
        licence=licence,
        source_url="",
        dhash=dhash_bytes(blob) if blob else "0f" * 8,
        width=96,
        height=96,
        image_path="",
    )


def _query(tmp_path, blob=None):
    q = tmp_path / "q.png"
    q.write_bytes(blob or _textured(7))
    return q


@pytest.fixture
def no_tabs(monkeypatch):
    monkeypatch.setattr(session_tabs, "tab_candidates", lambda path=None: [])


@pytest.fixture
def rows(monkeypatch):
    """The corpus `whereis` reads, as a list it is handed by `all_rows`."""
    held: list = [_row("PMC1", "Figure 1", "a caption")]
    monkeypatch.setattr(corpus, "all_rows", lambda conn: held)
    return held


@pytest.fixture
def orb_calls(monkeypatch):
    """`by_orb` as a spy bound to its real signature; answers `answer[0]`."""
    sig = inspect.signature(match.by_orb)
    seen: list[dict] = []
    answer: list = [match.NoMatch()]

    def spy(*a, **kw):
        bound = sig.bind(*a, **kw)
        bound.apply_defaults()
        seen.append(dict(bound.arguments))
        return answer[0]

    monkeypatch.setattr(match, "by_orb", spy)
    return seen, answer


def _dhash_says(monkeypatch, verdict):
    monkeypatch.setattr(match, "by_dhash", lambda b, rows: verdict)


# ------------------------------------------------------------------ whereis


def test_a_dhash_match_is_reported_whole(tmp_path, monkeypatch, rows, no_tabs, orb_calls):
    rows[:] = [
        _row("PMC9", "Figure 1", "WRONG: same paper, other figure"),
        _row("PMC9", "Figure 3", "C" * 119 + "DE"),  # cut at 120 characters
    ]
    _dhash_says(
        monkeypatch,
        match.Match("10.1/found", "PMC9", "Figure 3", "dhash", 2.345, 9.0, "hamming 2"),
    )

    assert service.whereis(str(_query(tmp_path))) == {
        "verdict": "match",
        "reason": "",
        "matches": [
            {
                "source": "dhash",
                "score": 2.3,
                "score_label": "hamming 2",
                "doi": "10.1/found",
                "title": "C" * 119 + "D",
                "container": "PMC9",
                "year": "",
                "type": "figure",
                "evidence": True,
            }
        ],
    }
    assert orb_calls[0] == [], "a dhash match needs no second opinion"


def test_open_tabs_follow_a_match_as_leads_with_no_score_label(
    tmp_path, monkeypatch, rows, orb_calls
):
    _dhash_says(
        monkeypatch, match.Match("10.1/px", "PMC1", "Figure 1", "orb", 31.0, 4.0, "31 inliers")
    )
    tab = {
        "source": "open-tab",
        "score": "",
        "score_label": "a tab's own words",
        "doi": "10.1/tab",
        "title": "A paper",
        "container": "example.org",
        "year": "2020",
        "type": "journal-article",
    }
    monkeypatch.setattr(session_tabs, "tab_candidates", lambda path=None: [dict(tab)])

    got = service.whereis(str(_query(tmp_path)))

    assert got["matches"][1:] == [{**tab, "score_label": "", "evidence": False}]
    assert got["matches"][0]["score"] == 31.0
    assert (got["verdict"], got["reason"]) == ("match", "")


def test_a_corpus_row_with_no_caption_or_label_reads_as_having_none(
    tmp_path, monkeypatch, rows, no_tabs
):
    """Rows are read with `getattr` defaults: a row object missing a field is
    a row without that field, not a crash. A row that has the container but
    no label is not the matched figure; one with both and no caption gives an
    empty title (not the label, which is the no-row fallback)."""

    class Bare:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    rows[:] = [Bare(pmcid="PMC9"), Bare(pmcid="PMC9", label="Figure 3")]
    _dhash_says(monkeypatch, match.Match("10.1/found", "PMC9", "Figure 3", "dhash", 0.0, 9.0))

    (m,) = service.whereis(str(_query(tmp_path)))["matches"]
    assert (m["title"], m["score_label"]) == ("", "")

    # Positive control: with no row for it at all, the title is the label.
    rows[:] = [Bare(pmcid="PMC9")]
    (m,) = service.whereis(str(_query(tmp_path)))["matches"]
    assert m["title"] == "Figure 3"


def test_orb_is_asked_with_the_query_the_rows_and_both_corpus_folders(
    tmp_path, monkeypatch, rows, no_tabs, orb_calls
):
    seen, answer = orb_calls
    blob = _textured(3)
    _dhash_says(monkeypatch, match.CouldNotDecide("no perceptual-hash hit"))
    answer[0] = match.Match("10.1/crop", "PMC1", "Figure 1", "orb", 44.0, 6.0, "44 inliers")

    got = service.whereis(str(_query(tmp_path, blob)))

    assert seen == [
        {
            "query_bytes": blob,
            "rows": rows,
            "image_root": corpus.IMAGE_DIR,
            "descriptor_dir": corpus.DESCRIPTOR_DIR,
        }
    ]
    assert seen[0]["rows"] is rows
    assert got == {
        "verdict": "match",
        "reason": "",
        "matches": [
            {
                "source": "orb",
                "score": 44.0,
                "score_label": "44 inliers",
                "doi": "10.1/crop",
                "title": "a caption",
                "container": "PMC1",
                "year": "",
                "type": "figure",
                "evidence": True,
            }
        ],
    }


def test_an_orb_no_match_is_a_no_match_with_no_reason(
    tmp_path, monkeypatch, rows, no_tabs, orb_calls
):
    _dhash_says(monkeypatch, match.CouldNotDecide("no perceptual-hash hit"))

    assert service.whereis(str(_query(tmp_path))) == {
        "verdict": "no-match",
        "matches": [],
        "reason": "",
    }


def test_two_could_not_decides_give_both_reasons(tmp_path, monkeypatch, rows, no_tabs, orb_calls):
    _dhash_says(monkeypatch, match.CouldNotDecide("dhash cannot see a crop"))
    orb_calls[1][0] = match.CouldNotDecide("opencv is not installed")

    assert service.whereis(str(_query(tmp_path))) == {
        "verdict": "could-not-decide",
        "matches": [],
        "reason": "dhash cannot see a crop; opencv is not installed",
    }


def test_a_tie_between_papers_is_reported_and_not_put_to_orb(
    tmp_path, monkeypatch, rows, no_tabs, orb_calls
):
    """With the real `by_dhash`. ORB finding nothing would turn "in your corpus
    twice" into "not in your corpus"; ORB finding one paper would hide the other."""
    seen, answer = orb_calls
    blob = _textured(3)
    rows[:] = [
        _row("PMC8", "Figure 3", "the reprint", doi="10.1/reprint", blob=blob),
        _row("PMC7", "Figure 1", "the original", doi="10.1/original", blob=blob),
    ]
    tie = {
        "verdict": "could-not-decide",
        "matches": [],
        "reason": "2 papers hold a figure equally close to this one (hamming 0): "
        "10.1/original, 10.1/reprint",
    }
    for orb in (
        match.NoMatch(),
        match.Match("10.1/reprint", "PMC8", "Figure 3", "orb", 44.0, 6.0, "44 inliers"),
    ):
        answer[0] = orb
        assert service.whereis(str(_query(tmp_path, blob))) == tie
    assert seen == []

    # Positive control: held by one paper only, it is that paper's.
    del rows[0]
    got = service.whereis(str(_query(tmp_path, blob)))
    assert (got["verdict"], [m["doi"] for m in got["matches"]]) == ("match", ["10.1/original"])


def test_an_empty_corpus_gives_the_matcher_s_reason_or_says_it_is_empty(
    tmp_path, monkeypatch, rows, no_tabs, orb_calls
):
    """The real `by_dhash` says why for itself; a verdict that carries no
    reason over an empty corpus is reported as "the corpus is empty", and
    ORB is not run over nothing."""
    rows[:] = []

    assert service.whereis(str(_query(tmp_path))) == {
        "verdict": "could-not-decide",
        "matches": [],
        "reason": "the corpus is empty -- run `figcite corpus build`",
    }

    for verdict in (match.NoMatch(), match.Match("10.1/x", "PMC1", "Figure 1", "dhash", 0.0, 1.0)):
        _dhash_says(monkeypatch, verdict)
        assert service.whereis(str(_query(tmp_path))) == {
            "verdict": "could-not-decide",
            "matches": [],
            "reason": "the corpus is empty",
        }
    assert orb_calls[0] == []


def _in_library(blob, sha="6b" * 32):
    store.LIBRARY.mkdir(parents=True, exist_ok=True)
    img = store.LIBRARY / "filed.png"
    img.write_bytes(blob)
    rec = Record(sha256=sha, dhash=dhash_bytes(blob), source_kind="clipboard", confirmed=True)
    write_sidecar(img, rec)
    store.put(rec)
    return sha


def test_a_ref_is_looked_up_and_its_file_searched_for(tmp_path, monkeypatch, rows, no_tabs):
    """Not a path on disk: the ref names a filed capture, whose bytes are
    the query."""
    blob = _textured(11)
    sha = _in_library(blob)
    asked: list[bytes] = []
    monkeypatch.setattr(
        match,
        "by_dhash",
        lambda b, r: (
            asked.append(b) or match.Match("10.1/f", "PMC1", "Figure 1", "dhash", 0.0, 9.0)
        ),
    )

    assert service.whereis(f"sha:{sha}")["verdict"] == "match"
    assert service.whereis(f"filed:{sha}")["verdict"] == "match"
    assert asked == [blob, blob]

    with pytest.raises(KeyError) as e:
        service.whereis(f"sha:{'00' * 32}")
    assert e.value.args == (f"no manifest record 'sha:{'00' * 32}'",)


def test_the_real_matcher_finds_a_real_indexed_figure(tmp_path, no_tabs):
    """Real corpus, real dhash: the indexed figure, queried with its own
    bytes, is a hamming-0 match carrying its row's caption."""
    blob = _textured(5)
    conn = corpus.connect()
    corpus.upsert(
        conn, _row("PMC5", "Figure 2", "Root hairs at day 5.", doi="10.1/real", blob=blob)
    )
    corpus.upsert(conn, _row("PMC6", "Figure 1", "Unrelated.", doi="10.1/other", blob=_textured(6)))
    conn.close()

    got = service.whereis(str(_query(tmp_path, blob)))

    assert got["verdict"] == "match"
    assert got["reason"] == ""
    assert got["matches"] == [
        {
            "source": "dhash",
            "score": 0.0,
            "score_label": "hamming 0",
            "doi": "10.1/real",
            "title": "Root hairs at day 5.",
            "container": "PMC5",
            "year": "",
            "type": "figure",
            "evidence": True,
        }
    ]


# --------------------------------------------------------------- duplicates

FLAT_REASON = (
    "this image has too little gradient to compare -- a flat fill hashes the "
    "same as any other flat fill, so a match would mean nothing"
)


@pytest.fixture
def dup_calls(monkeypatch):
    sig = inspect.signature(corpus.duplicates_of)
    real = corpus.duplicates_of
    seen: list[dict] = []

    def spy(*a, **kw):
        bound = sig.bind(*a, **kw)
        bound.apply_defaults()
        seen.append(dict(bound.arguments))
        return real(*a, **kw)

    monkeypatch.setattr(corpus, "duplicates_of", spy)
    return seen


def _index_shared_figure(blob):
    conn = corpus.connect()
    for pmcid, doi, lic in (("PMC1", "10.1/credited", "CC BY"), ("PMC2", "10.1/elsewhere", "CC0")):
        corpus.upsert(conn, _row(pmcid, "Figure 1", "", doi=doi, blob=blob, licence=lic))
    conn.close()


def test_a_figure_in_another_paper_is_reported_whole(tmp_path, dup_calls):
    blob = _textured(1)
    _index_shared_figure(blob)
    q = _query(tmp_path, blob)

    assert service.duplicates(str(q), credited_doi="10.1/credited") == {
        "others": [
            {"doi": "10.1/elsewhere", "pmcid": "PMC2", "label": "Figure 1", "licence": "CC0"}
        ],
        "reason": "",
    }
    assert dup_calls == [{"image_bytes": blob, "credited_doi": "10.1/credited"}]


def test_with_no_credited_doi_every_paper_is_another(tmp_path, dup_calls):
    blob = _textured(1)
    _index_shared_figure(blob)

    got = service.duplicates(str(_query(tmp_path, blob)))

    assert [o["doi"] for o in got["others"]] == ["10.1/credited", "10.1/elsewhere"]
    assert dup_calls == [{"image_bytes": blob, "credited_doi": ""}]


def test_no_other_paper_says_so(tmp_path, dup_calls):
    _index_shared_figure(_textured(1))

    assert service.duplicates(str(_query(tmp_path, _textured(2)))) == {
        "others": [],
        "reason": "no other indexed paper carries this figure",
    }


def test_a_flat_image_is_not_compared_and_says_why(tmp_path, dup_calls):
    _index_shared_figure(_textured(1))
    flat = io.BytesIO()
    Image.new("RGB", (64, 64), "red").save(flat, "PNG")

    assert service.duplicates(str(_query(tmp_path, flat.getvalue()))) == {
        "others": [],
        "reason": FLAT_REASON,
    }
    assert dup_calls == []


def test_a_ref_is_looked_up_and_its_file_compared(tmp_path, dup_calls):
    blob = _textured(1)
    _index_shared_figure(blob)
    sha = _in_library(blob)

    for ref in (f"sha:{sha}", f"filed:{sha}"):
        got = service.duplicates(ref, credited_doi="10.1/credited")
        assert [o["doi"] for o in got["others"]] == ["10.1/elsewhere"]
    assert [c["image_bytes"] for c in dup_calls] == [blob, blob]

    with pytest.raises(KeyError) as e:
        service.duplicates("staged:nothing.png")
    assert e.value.args == ("no staged capture 'staged:nothing.png'",)
