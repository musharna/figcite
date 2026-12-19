"""Error reporting, read from the public entry points.

Every test here drives a refusal or failure through `figcite.cli.main` (what a
person at a terminal sees), the HTTP routes in `figcite.web` (what the browser
UI sees), or the public function a front end calls. Each asserts the
exception type or the exit status, the exact message (which must name the bad
input), and that nothing was written or deleted on the way out. Each also
runs, in the same test, the legitimate request beside it and checks that it
succeeds, so a harness that refuses everything cannot pass.

Nothing here reaches the network: CrossRef and Zotero are answered by
stand-ins at `requests.get` / `crossref.throttled_get`, and conftest blocks
every socket that is not loopback besides. The web tests open a real server
on 127.0.0.1 only. No test starts PowerShell, PowerPoint or a GUI.

Tests marked `xfail(strict=True)` reproduce a defect that is still in the
code. Their reasons name it in one line; the PR that added this file lists
each with file:line, the input and what the caller sees.
"""

from __future__ import annotations

import http.client
import json
import os
import threading
from pathlib import Path

import pytest
from PIL import Image

from figcite import cli, crossref, service, store, web, zotero
from figcite.provenance import Record

pymupdf = pytest.importorskip("pymupdf")


# --------------------------------------------------------------- fixtures


@pytest.fixture
def iso(tmp_path, monkeypatch):
    """A store of this test's own: manifest, library, staging, scratch."""
    home = tmp_path / "home"
    monkeypatch.setattr(store, "DATA_DIR", home)
    monkeypatch.setattr(store, "MANIFEST", home / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", home / "staging")
    monkeypatch.setattr(store, "LIBRARY", home / "library")
    return home


@pytest.fixture
def staging(tmp_path, monkeypatch):
    d = tmp_path / "clip-staging"
    d.mkdir()
    monkeypatch.setattr(service.clipboard, "staging_dirs", lambda: (None, d))
    return d


def _stage(staging: Path, inference: dict, name: str = "clip-1") -> Path:
    png = staging / f"{name}.png"
    Image.new("RGB", (8, 8), (30, 90, 140)).save(png)
    (staging / f"{name}.pending.json").write_text(
        json.dumps(
            {
                "png": str(png),
                "capture": {"process": "firefox", "title": "A paper"},
                "inference": inference,
            }
        ),
        encoding="utf-8",
    )
    return png


def _fake_record_for(seen: list):
    """`record_for` without CrossRef: a DOI resolves to a fixed citation."""

    def record_for(doi, cite, url, confirmed, kind, detail, adapted_from=None, note=""):
        seen.append((doi, cite))
        return Record(
            doi=doi or None,
            citation=(f"Cited {doi}" if doi else (cite or "")),
            short_cite=(f"Cited {doi}" if doi else (cite or "")),
            source_kind=kind,
            source_detail=detail,
            captured_utc="2026-12-01T09:15:00+00:00",
            captured_local="2026-12-01T04:15:00-05:00",
            confirmed=confirmed if (doi or cite) else False,
            note=note,
        )

    return record_for


def _run(capsys, *argv: str) -> tuple[int, str, str]:
    rc = cli.main(list(argv))
    out, err = capsys.readouterr()
    return rc, out, err


HINT = f"  ({cli.TRACEBACK_ENV}=1 for the full traceback)\n"


class _Resp:
    """The parts of a `requests.Response` the callers here read."""

    def __init__(self, status: int, payload=None, text: str | None = None):
        self.status_code = status
        self._payload = payload
        self._text = text
        self.headers: dict = {}

    def json(self):
        if self._text is not None:
            return json.loads(self._text)
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f"{self.status_code} Error for url")


WORK = {
    "DOI": "10.1234/good",
    "title": ["A good paper"],
    "author": [{"family": "Okafor", "given": "Ada"}],
    "issued": {"date-parts": [[2020]]},
    "container-title": ["Journal of Tests"],
    "publisher": "Test Press",
    "type": "journal-article",
}


@pytest.fixture
def crossref_stub(monkeypatch, tmp_path):
    """CrossRef answers per DOI from `answers`; anything else is a test bug."""
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "crossref-cache")
    answers: dict[str, object] = {}

    def get(url, **kw):
        doi = url.rsplit("/works/", 1)[-1]
        a = answers[doi]
        if isinstance(a, BaseException):
            raise a
        return a

    monkeypatch.setattr(crossref, "throttled_get", get)
    return answers


# ------------------------------------------------------ cli: tag / register


def test_tag_names_a_missing_image_and_writes_nothing(iso, tmp_path, capsys, monkeypatch):
    seen: list = []
    monkeypatch.setattr(cli, "_record_for", _fake_record_for(seen))
    missing = tmp_path / "nope.png"

    assert _run(capsys, "tag", str(missing), "--cite", "Okafor 2020") == (
        2,
        "",
        f"no such image: {missing}\n",
    )
    assert seen == []
    assert not store.MANIFEST.exists()

    # Positive control: the same command on a real image files it.
    img = tmp_path / "fig.png"
    Image.new("RGB", (8, 8), (200, 10, 10)).save(img)
    rc, out, err = _run(capsys, "tag", str(img), "--cite", "Okafor 2020")
    assert (rc, err) == (0, "")
    assert out.startswith("tagged -> ")
    assert seen == [(None, "Okafor 2020")]
    assert [r.citation for r in store.all_records().values()] == ["Okafor 2020"]


def test_tag_with_no_source_is_refused_before_any_lookup(iso, tmp_path, capsys, monkeypatch):
    seen: list = []
    monkeypatch.setattr(cli, "_record_for", _fake_record_for(seen))
    img = tmp_path / "fig.png"
    Image.new("RGB", (8, 8), (200, 10, 10)).save(img)

    assert _run(capsys, "tag", str(img)) == (2, "", "need at least one of --doi, --cite, --url\n")
    assert seen == []
    assert not store.MANIFEST.exists()

    rc, _out, err = _run(capsys, "tag", str(img), "--doi", "10.1234/good")
    assert (rc, err) == (0, "")
    assert seen == [("10.1234/good", None)]


def test_register_names_a_missing_image(iso, tmp_path, capsys):
    missing = tmp_path / "gone.png"
    assert _run(capsys, "register", str(missing), "--this-work") == (
        2,
        "",
        f"no such image: {missing}\n",
    )
    assert not store.MANIFEST.exists()

    img = tmp_path / "mine.png"
    Image.new("RGB", (8, 8), (1, 2, 3)).save(img)
    rc, out, err = _run(capsys, "register", str(img), "--this-work")
    assert (rc, err) == (0, "")
    assert out.splitlines()[0] == f"registered (file unmodified): {img}"


# ------------------------------------------------------------- cli: resolve


def test_resolve_a_doi_crossref_does_not_know_names_it(iso, capsys, crossref_stub):
    crossref_stub["10.1234/absent"] = _Resp(404)
    crossref_stub["10.1234/good"] = _Resp(200, {"message": WORK})

    assert _run(capsys, "resolve", "10.1234/absent") == (
        1,
        "",
        "error: DOI not found in CrossRef: 10.1234/absent\n" + HINT,
    )

    rc, out, err = _run(capsys, "resolve", "10.1234/good")
    assert (rc, err) == (0, "")
    assert out.splitlines()[1] == "  short: Okafor 2020"


def test_resolve_when_crossref_is_unreachable_says_so_and_names_the_doi(iso, capsys, crossref_stub):
    import requests

    crossref_stub["10.1234/down"] = requests.ConnectionError("connection refused")
    crossref_stub["10.1234/good"] = _Resp(200, {"message": WORK})

    with pytest.raises(RuntimeError) as e:
        crossref.fetch_work("10.1234/down")
    assert e.value.args == ("CrossRef request failed for 10.1234/down: connection refused",)
    assert isinstance(e.value.__cause__, requests.ConnectionError)

    assert _run(capsys, "resolve", "10.1234/down") == (
        1,
        "",
        "error: CrossRef request failed for 10.1234/down: connection refused\n" + HINT,
    )
    # A failed lookup is not cached as an answer: nothing was written.
    assert not crossref.CACHE.exists()

    assert crossref.fetch_work("10.1234/good")["DOI"] == "10.1234/good"


def test_a_crossref_reply_with_no_work_in_it_is_reported_as_a_failed_lookup(
    iso, capsys, crossref_stub
):
    crossref_stub["10.1234/odd"] = _Resp(200, {"status": "ok"})
    crossref_stub["10.1234/good"] = _Resp(200, {"message": WORK})

    # Positive control first, so the stub is known to serve a good answer.
    assert crossref.fetch_work("10.1234/good")["DOI"] == "10.1234/good"

    # Same contract as `search_bibliographic`, which already wraps this case.
    with pytest.raises(RuntimeError) as e:
        crossref.fetch_work("10.1234/odd", use_cache=False)
    assert "10.1234/odd" in str(e.value)

    rc, _out, err = _run(capsys, "resolve", "10.1234/odd")
    assert rc == 1
    assert "10.1234/odd" in err.splitlines()[0]


def test_search_failure_is_reported_not_returned_as_no_candidates(capsys, monkeypatch):
    import requests

    def down(url, **kw):
        raise requests.ConnectionError("dns failure")

    monkeypatch.setattr(crossref, "throttled_get", down)
    assert _run(capsys, "search", "pollen tubes") == (
        1,
        "",
        "error: CrossRef search failed: dns failure\n" + HINT,
    )

    item = dict(WORK, score=12.34)
    monkeypatch.setattr(
        crossref,
        "throttled_get",
        lambda url, **kw: _Resp(200, {"message": {"items": [item]}}),
    )
    rc, out, err = _run(capsys, "search", "pollen tubes")
    assert (rc, err) == (0, "")
    assert out.splitlines()[0] == "[0] score   12.3  10.1234/good"


# ---------------------------------------------------------------- cli: grab


def _pdf(path: Path, pages: int = 1) -> Path:
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page(width=200, height=200)
    doc.save(str(path))
    doc.close()
    return path


def test_grab_names_a_missing_pdf(iso, tmp_path, capsys, monkeypatch):
    seen: list = []
    monkeypatch.setattr(cli, "_record_for", _fake_record_for(seen))
    missing = tmp_path / "nope.pdf"

    assert _run(capsys, "grab", str(missing), "--page", "1", "--doi", "10.1/x") == (
        2,
        "",
        f"no such pdf: {missing}\n",
    )

    pdf = _pdf(tmp_path / "paper.pdf")
    rc, out, err = _run(capsys, "grab", str(pdf), "--page", "1", "--doi", "10.1/x")
    assert (rc, err) == (0, "")
    assert out.splitlines()[0] == "DOI 10.1/x  (found in given on the command line)"
    assert seen == [("10.1/x", None)]


def test_grab_rect_with_the_wrong_number_of_parts_is_a_usage_error(
    iso, tmp_path, capsys, monkeypatch
):
    seen: list = []
    monkeypatch.setattr(cli, "_record_for", _fake_record_for(seen))
    pdf = _pdf(tmp_path / "paper.pdf")

    for rect in ("1,2,3", "1,2,3,4,5"):
        assert _run(capsys, "grab", str(pdf), "--page", "1", "--rect", rect) == (
            2,
            "",
            "--rect wants x0,y0,x1,y1\n",
        )
    assert seen == []
    assert list(iso.glob("tmp-crop-*")) == []

    rc, _out, err = _run(
        capsys, "grab", str(pdf), "--page", "1", "--rect", "0,0,100,100", "--doi", "10.1/x"
    )
    assert (rc, err) == (0, "")
    assert seen == [("10.1/x", None)]


def test_grab_a_page_past_the_end_names_both_numbers_and_leaves_no_scratch_file(
    iso, tmp_path, capsys, monkeypatch
):
    seen: list = []
    monkeypatch.setattr(cli, "_record_for", _fake_record_for(seen))
    pdf = _pdf(tmp_path / "paper.pdf", pages=2)

    assert _run(capsys, "grab", str(pdf), "--page", "3", "--doi", "10.1/x") == (
        1,
        "",
        "error: page 3 out of range (pdf has 2)\n" + HINT,
    )
    assert seen == []
    assert list(iso.glob("tmp-crop-*")) == []

    # A failure AFTER the crop was written: the DOI lookup. The scratch crop
    # belongs to this run alone, so the failure deletes it, and says why.
    def unknown(doi, *a, **kw):
        seen.append((doi, None))
        raise LookupError(f"DOI not found in CrossRef: {doi}")

    with monkeypatch.context() as m:
        m.setattr(cli, "_record_for", unknown)
        assert _run(capsys, "grab", str(pdf), "--page", "1", "--doi", "10.1/absent") == (
            1,
            "",
            "error: DOI not found in CrossRef: 10.1/absent\n" + HINT,
        )
    assert seen == [("10.1/absent", None)]
    assert list(iso.glob("tmp-crop-*")) == []
    seen.clear()

    rc, _out, err = _run(capsys, "grab", str(pdf), "--page", "2", "--doi", "10.1/x")
    assert (rc, err) == (0, "")
    assert list(iso.glob("tmp-crop-*")) == []
    assert seen == [("10.1/x", None)]


def test_grab_an_inverted_rect_is_refused_by_value(iso, tmp_path, capsys, monkeypatch):
    seen: list = []
    monkeypatch.setattr(cli, "_record_for", _fake_record_for(seen))
    pdf = _pdf(tmp_path / "paper.pdf")

    assert _run(
        capsys, "grab", str(pdf), "--page", "1", "--rect", "100,100,0,0", "--doi", "10.1/x"
    ) == (
        1,
        "",
        "error: rect wants x0 < x1 and y0 < y1, got (100.0, 100.0, 0.0, 0.0)\n" + HINT,
    )
    assert seen == []
    assert list(iso.glob("tmp-crop-*")) == []

    rc, _out, err = _run(
        capsys, "grab", str(pdf), "--page", "1", "--rect", "0,0,100,100", "--doi", "10.1/x"
    )
    assert (rc, err) == (0, "")


def test_images_a_page_past_the_end_is_refused_by_value(tmp_path, capsys):
    pdf = _pdf(tmp_path / "paper.pdf")
    assert _run(capsys, "images", str(pdf), "--page", "0") == (
        1,
        "",
        "error: page 0 out of range (pdf has 1)\n" + HINT,
    )
    assert _run(capsys, "images", str(pdf), "--page", "1") == (0, "", "")


# ------------------------------------------------ cli: confirm / dismiss


def test_confirm_an_index_with_no_item_names_it_and_the_count(iso, staging, capsys, monkeypatch):
    seen: list = []
    monkeypatch.setattr(service, "record_for", _fake_record_for(seen))
    _stage(staging, {"doi": "10.1234/good", "grounded": True, "candidates": []})

    for idx in ("1", "x", "m0"):
        rc, out, err = _run(capsys, "confirm", idx)
        assert (rc, out) == (2, "")
        have = 0 if idx == "m0" else 1
        assert err == f"no pending item {idx} (have {have})\n"
    assert seen == []
    assert (staging / "clip-1.pending.json").exists()

    rc, out, err = _run(capsys, "confirm", "0")
    assert (rc, err) == (0, "")
    assert seen == [("10.1234/good", None)]
    assert not (staging / "clip-1.pending.json").exists()


def test_confirm_a_guessed_doi_is_refused_in_cli_words(iso, staging, capsys, monkeypatch):
    seen: list = []
    monkeypatch.setattr(service, "record_for", _fake_record_for(seen))
    _stage(staging, {"doi": "10.1234/guess", "grounded": False, "candidates": []})

    assert _run(capsys, "confirm", "0") == (
        2,
        "",
        "that DOI was only guessed; name it explicitly to accept it\n",
    )
    assert seen == []
    assert (staging / "clip-1.pending.json").exists()

    rc, _out, err = _run(capsys, "confirm", "0", "--doi", "10.1234/guess")
    assert (rc, err) == (0, "")
    assert seen == [("10.1234/guess", None)]


def test_confirm_with_nothing_to_confirm_with_speaks_in_flags(iso, staging, capsys, monkeypatch):
    seen: list = []
    monkeypatch.setattr(service, "record_for", _fake_record_for(seen))
    _stage(staging, {"kind": "unenriched", "candidates": []})

    assert _run(capsys, "confirm", "0") == (
        2,
        "",
        "nothing to confirm with: pass --doi, --pick N, --cite, or --own-work\n",
    )
    assert seen == []
    assert (staging / "clip-1.pending.json").exists()

    rc, _out, err = _run(capsys, "confirm", "0", "--cite", "Okafor 2020")
    assert (rc, err) == (0, "")
    assert seen == [(None, "Okafor 2020")]


def test_confirm_two_selectors_is_refused_with_the_count(iso, staging, capsys, monkeypatch):
    seen: list = []
    monkeypatch.setattr(service, "record_for", _fake_record_for(seen))
    _stage(staging, {"candidates": [{"doi": "10.1234/a"}]})

    assert _run(capsys, "confirm", "0", "--doi", "10.1234/a", "--own-work") == (
        2,
        "",
        "confirm takes at most one of --doi, --pick N, --cite, --own-work (got 2)\n",
    )
    assert seen == []

    rc, _out, err = _run(capsys, "confirm", "0", "--pick", "0")
    assert (rc, err) == (0, "")
    assert seen == [("10.1234/a", None)]


def test_confirm_a_candidate_that_is_not_there_names_it_without_repr_quotes(
    iso, staging, capsys, monkeypatch
):
    seen: list = []
    monkeypatch.setattr(service, "record_for", _fake_record_for(seen))
    _stage(staging, {"candidates": [{"doi": "10.1234/a"}]})

    assert _run(capsys, "confirm", "0", "--pick", "5") == (
        2,
        "",
        "no candidate 5 on staged:clip-1.png\n",
    )
    assert seen == []
    assert (staging / "clip-1.pending.json").exists()

    rc, _out, err = _run(capsys, "confirm", "0", "--pick", "0")
    assert (rc, err) == (0, "")
    assert seen == [("10.1234/a", None)]


# Was a strict xfail until the fix landed: service.confirm (staged) guards with `is None`, so --pick
# of a Zotero candidate with doi '' files an uncited record, deletes the pending.json and exits 0
def test_picking_a_candidate_with_no_doi_is_refused_not_filed_uncited(
    iso, staging, capsys, monkeypatch
):
    """`zotero._candidate` writes `"doi": ""` for a library item that has no DOI,
    and `resolve_title` offers exactly that item as a candidate when its title
    matches. The filed-capture path refuses an empty DOI; the staged one does not."""
    seen: list = []
    monkeypatch.setattr(service, "record_for", _fake_record_for(seen))
    inference = {
        "candidates": [
            {"doi": "", "title": "No-DOI item", "source": "zotero"},
            {"doi": "10.1234/a", "title": "Has a DOI", "source": "zotero"},
        ]
    }
    _stage(staging, inference, name="clip-1")
    _stage(staging, inference, name="clip-2")

    # Positive control: the candidate that has a DOI is filed and cited.
    rc, _out, err = _run(capsys, "confirm", "1", "--pick", "1")
    assert (rc, err) == (0, "")
    assert seen == [("10.1234/a", None)]
    assert not (staging / "clip-2.pending.json").exists()

    rc, out, err = _run(capsys, "confirm", "0", "--pick", "0")
    # What the caller should see: a refusal, and the capture still pending
    # with the candidates it was showing.
    assert (staging / "clip-1.pending.json").exists(), (rc, out)
    assert (rc, out) == (2, "")
    assert len(store.all_records()) == 1


# Was a strict xfail until the fix landed: service.confirm (staged) accepts doi='' and cite='': it
# files a record with no citation and deletes the capture's pending.json instead of refusing
@pytest.mark.parametrize("kwargs", [{"doi": ""}, {"cite": ""}])
def test_an_empty_doi_or_cite_on_a_staged_capture_is_refused(iso, staging, monkeypatch, kwargs):
    seen: list = []
    monkeypatch.setattr(service, "record_for", _fake_record_for(seen))
    _stage(staging, {"candidates": [{"doi": "10.1234/a"}]}, name="clip-1")
    _stage(staging, {"candidates": [{"doi": "10.1234/a"}]}, name="clip-2")

    # Positive control: a real DOI on the same kind of capture is filed and cited.
    res = service.confirm("staged:clip-2.png", doi="10.1234/good")
    assert (res.record.doi, res.record.confirmed) == ("10.1234/good", True)
    seen.clear()

    # The filed-capture path refuses exactly these (test_service_confirm_filed_contract).
    with pytest.raises(ValueError) as e:
        service.confirm("staged:clip-1.png", **kwargs)
    assert e.value.args == ("nothing to confirm with: pass doi=, pick=, cite=, or own_work=True",)
    assert seen == []
    assert (staging / "clip-1.pending.json").exists()


def test_dismiss_without_a_reason_is_refused_and_writes_nothing(iso, staging, capsys):
    sha = "ab" * 32
    store.put(Record(sha256=sha, source_kind="clipboard", confirmed=False))
    before = store.MANIFEST.read_bytes()

    for reason in ("", "   "):
        assert _run(capsys, "dismiss", "m0", "--reason", reason) == (
            2,
            "",
            "a dismissal needs a reason: say why this is not attributable\n",
        )
    assert store.MANIFEST.read_bytes() == before

    assert _run(capsys, "dismiss", "m0", "--reason", " blank region ") == (
        0,
        "dismissed m0: blank region\n"
        "  (no citation was written; `figcite dismiss --undo` puts it back)\n",
        "",
    )
    assert store.get(sha).dismissed == "blank region"


def test_dismiss_and_undo_name_an_index_that_is_not_there(iso, staging, capsys):
    sha = "cd" * 32
    store.put(Record(sha256=sha, source_kind="clipboard", confirmed=False))

    assert _run(capsys, "dismiss", "m3", "--reason", "blank") == (
        2,
        "",
        "no pending item m3 (have 1)\n",
    )
    assert _run(capsys, "dismiss", "d0", "--undo") == (
        2,
        "",
        "no dismissed item d0 (have 0)\n",
    )
    assert store.get(sha).dismissed == ""

    assert _run(capsys, "dismiss", "m0", "--reason", "blank")[0] == 0
    assert _run(capsys, "dismiss", "d0", "--undo") == (
        0,
        "restored d0 to the pending queue\n",
        "",
    )
    assert store.get(sha).dismissed == ""


def test_dismissing_a_confirmed_record_is_refused_with_its_citation(iso):
    sha = "ef" * 32
    store.put(Record(sha256=sha, citation="Okafor 2020", source_kind="clipboard", confirmed=True))

    with pytest.raises(ValueError) as e:
        service.dismiss(f"filed:{sha}", reason="blank")
    assert e.value.args == (
        f"filed:{sha} is already confirmed as 'Okafor 2020'; "
        "dismissing it would discard a citation someone accepted",
    )
    assert store.get(sha).dismissed == ""

    with pytest.raises(KeyError) as e:
        service.dismiss("filed:" + "00" * 32, reason="blank")
    assert e.value.args == (f"no filed record {'filed:' + '00' * 32!r}",)

    store.put(Record(sha256="12" * 32, source_kind="clipboard", confirmed=False))
    assert service.dismiss("filed:" + "12" * 32, reason="blank").dismissed == "blank"


# ------------------------------------------------- cli: whereis / main()


def test_main_keeps_the_traceback_one_variable_away(iso, tmp_path, capsys, monkeypatch):
    """The catch-all prints the message; it does not lose the stack."""
    missing = str(tmp_path / "nosuch.png")

    monkeypatch.delenv(cli.TRACEBACK_ENV, raising=False)
    rc, out, err = _run(capsys, "whereis", missing)
    assert (rc, out) == (1, "")
    assert err.endswith(HINT)
    assert "Traceback" not in err

    monkeypatch.setenv(cli.TRACEBACK_ENV, "1")
    rc, out, err = _run(capsys, "whereis", missing)
    assert (rc, out) == (1, "")
    assert "Traceback (most recent call last):" in err
    assert "KeyError" in err
    assert HINT not in err

    # Positive control: a command that succeeds prints no error at all.
    assert _run(capsys, "pending")[0] == 0


@pytest.mark.xfail(
    strict=True,
    reason="cli.main prints str(KeyError), so `figcite whereis <missing file>` shows "
    "the message wrapped in repr quotes: error: \"unrecognized ref '...'\"",
)
def test_a_keyerror_reaching_main_prints_its_message_not_its_repr(
    iso, tmp_path, capsys, monkeypatch
):
    monkeypatch.delenv(cli.TRACEBACK_ENV, raising=False)
    missing = str(tmp_path / "nosuch.png")

    # Positive control: an exception with a plain message prints it bare.
    def broken(ref):
        raise OSError(f"cannot read {ref}")

    with monkeypatch.context() as m:
        m.setattr(service, "whereis", broken)
        assert _run(capsys, "whereis", missing) == (
            1,
            "",
            f"error: cannot read {missing}\n" + HINT,
        )

    rc, out, err = _run(capsys, "whereis", missing)
    first = err.splitlines()[0]
    assert (rc, out) == (1, "")
    assert missing in first
    # The commands that catch KeyError themselves print `e.args[0]` for this
    # reason (cli.cmd_confirm, cli.cmd_dismiss); main does not.
    assert not first.startswith('error: "'), first


# ------------------------------------------------------------------ cli: bib


def test_bib_names_a_missing_source_and_check_needs_an_output(iso, tmp_path, capsys):
    missing = tmp_path / "talk.json"
    assert _run(capsys, "bib", str(missing)) == (
        1,
        "",
        f"error: no such file: {missing}\n" + HINT,
    )

    from figcite import bibtex

    header = bibtex.records_to_bibtex([], include_unconfirmed=False)["bibtex"]
    man = tmp_path / "talk.cited.json"
    man.write_text("[]", encoding="utf-8")
    rc, out, err = _run(capsys, "bib", str(man), "--check")
    assert (rc, out) == (2, header + "\n")
    assert err == "  0 entr(ies) written\nerror: --check needs -o to write a file first\n"

    # Positive control: the same manifest with an output is written.
    bib = tmp_path / "out.bib"
    rc, out, _err = _run(capsys, "bib", str(man), "-o", str(bib))
    assert (rc, out) == (0, f"wrote {bib}\n")
    assert bib.read_text(encoding="utf-8") == header


def test_bib_check_without_ghostcite_is_an_error_not_a_clean_result(
    iso, tmp_path, capsys, monkeypatch
):
    from figcite import bibtex

    monkeypatch.setattr(bibtex, "ghostcite_available", lambda: None)
    man = tmp_path / "talk.cited.json"
    rec = Record(sha256="aa" * 32, doi="10.1234/good", citation="Okafor 2020", confirmed=True)
    man.write_text(json.dumps([{"record": json.loads(rec.to_json())}]), encoding="utf-8")
    bib = tmp_path / "out.bib"

    rc, _out, err = _run(capsys, "bib", str(man), "-o", str(bib), "--check")
    assert rc == 1
    assert err.splitlines()[-2] == (
        "error: ghostcite is not on PATH; install it with `pipx install ghostcite` "
        "(a missing checker is not a clean bibliography)"
    )

    # Positive control: with ghostcite answering clean, the same run exits 0.
    monkeypatch.setattr(
        bibtex,
        "run_ghostcite",
        lambda path: {"summary": {"total": 1, "with_doi": 1, "findings": 0}, "findings": []},
    )
    rc, out, _err = _run(capsys, "bib", str(man), "-o", str(bib), "--check")
    assert rc == 0
    assert out.splitlines()[-1] == "ghostcite: 1 entr(ies), 1 with a DOI, 0 finding(s)"


@pytest.mark.parametrize("content", ["not json", '{"record": {}}'])
def test_a_malformed_apply_manifest_is_named_in_the_error(
    iso, tmp_path, capsys, monkeypatch, content
):
    monkeypatch.delenv(cli.TRACEBACK_ENV, raising=False)
    good = tmp_path / "good.cited.json"
    good.write_text("[]", encoding="utf-8")
    assert _run(capsys, "bib", str(good))[0] == 0  # positive control

    bad = tmp_path / "talk.cited.json"
    bad.write_text(content, encoding="utf-8")
    rc, out, err = _run(capsys, "bib", str(bad))
    assert (rc, out) == (1, "")
    assert str(bad) in err.splitlines()[0], err


@pytest.mark.parametrize("content", ['["row"]', "[[]]"])
def test_a_manifest_list_of_non_object_rows_is_named_in_the_error(
    iso, tmp_path, capsys, monkeypatch, content
):
    """A JSON list is the right outer shape, so only the per-row check can
    refuse it; read without one, `r.get` raised an AttributeError that named
    no file."""
    monkeypatch.delenv(cli.TRACEBACK_ENV, raising=False)
    good = tmp_path / "good.cited.json"
    good.write_text('[{"slide": 1, "record": null}]', encoding="utf-8")
    rc, out, err = _run(capsys, "bib", str(good))  # positive control
    assert (rc, err) == (0, "  0 entr(ies) written\n")
    assert out.startswith("% Generated by `figcite bib`."), out

    bad = tmp_path / "talk.cited.json"
    bad.write_text(content, encoding="utf-8")
    rc, out, err = _run(capsys, "bib", str(bad))
    assert (rc, out) == (1, "")
    assert err.splitlines()[0] == (
        f"error: could not read {bad} as an apply manifest: "
        "expected the JSON list of rows `figcite apply` writes"
    ), err


# --------------------------------------------------------------- cli: zotero


def test_zotero_status_unconfigured_says_so_and_exits_1(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(zotero, "CONFIG_FILE", tmp_path / "zotero.json")
    rc, out, err = _run(capsys, "zotero", "status")
    assert (rc, err) == (1, "")
    assert out.splitlines()[0] == "Zotero: NOT CONFIGURED"

    # Positive control: credentials from the environment are reported.
    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "k")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", "42")
    monkeypatch.setattr(zotero, "library", lambda *a, **kw: [])
    rc, out, _err = _run(capsys, "zotero", "status")
    assert rc == 0
    assert out.splitlines()[0] == "Zotero: configured  -> users/42"


def test_a_world_readable_key_file_is_refused_by_name(tmp_path, monkeypatch):
    cfg = tmp_path / "zotero.json"
    monkeypatch.setattr(zotero, "CONFIG_FILE", cfg)
    zotero.save_credentials("k", "42", "group")
    assert zotero.credentials() == ("k", "42", "group")  # positive control

    for mode in (0o640, 0o604):  # group-readable, then world-readable
        os.chmod(cfg, mode)
        with pytest.raises(zotero.NotConfigured) as e:
            zotero.credentials()
        assert e.value.args == (
            f"{cfg} is mode {mode:o} and holds a live API key; refusing to read it. "
            f"Fix with: chmod 600 {cfg}",
        )
        assert zotero.configured() is False


def test_an_unparsable_key_file_is_reported_with_its_path(tmp_path, monkeypatch):
    cfg = tmp_path / "zotero.json"
    monkeypatch.setattr(zotero, "CONFIG_FILE", cfg)
    cfg.write_text("{not json", encoding="utf-8")
    os.chmod(cfg, 0o600)

    with pytest.raises(zotero.NotConfigured) as e:
        zotero.credentials()
    assert str(e.value).startswith(f"could not read {cfg}: ")
    assert isinstance(e.value.__cause__, json.JSONDecodeError)

    zotero.save_credentials("k", "42", "user")
    assert zotero.credentials() == ("k", "42", "user")


def test_a_key_file_that_is_not_an_object_is_not_configured(tmp_path, monkeypatch):
    cfg = tmp_path / "zotero.json"
    monkeypatch.setattr(zotero, "CONFIG_FILE", cfg)
    zotero.save_credentials("k", "42", "user")
    assert zotero.credentials() == ("k", "42", "user")  # positive control

    cfg.write_text("[]", encoding="utf-8")  # mode stays 0600
    assert zotero.configured() is False
    with pytest.raises(zotero.NotConfigured) as e:
        zotero.credentials()
    assert str(cfg) in str(e.value)


def test_configure_rejects_a_library_type_by_name(tmp_path, monkeypatch):
    cfg = tmp_path / "zotero.json"
    monkeypatch.setattr(zotero, "CONFIG_FILE", cfg)

    with pytest.raises(ValueError) as e:
        zotero.save_credentials("k", "42", "team")
    assert e.value.args == ("library type must be 'user' or 'group', got 'team'",)
    assert not cfg.exists()

    assert zotero.save_credentials("k", "42", "group") == cfg
    assert json.loads(cfg.read_text(encoding="utf-8"))["library_type"] == "group"


@pytest.mark.parametrize(
    "status, message",
    [
        (403, "Zotero refused the API key (403). The key may lack access to this library."),
        (429, "Zotero returned 429; try again later"),
        (503, "Zotero returned 503; try again later"),
        (404, "Zotero returned 404 for /users/42/items"),
    ],
)
def test_a_zotero_http_failure_is_unavailable_never_a_miss(monkeypatch, status, message):
    import requests

    answer = {"status": status}
    monkeypatch.setattr(requests, "get", lambda *a, **kw: _Resp(answer["status"]))

    with pytest.raises(zotero.LookupUnavailable) as e:
        zotero._get("/users/42/items", "k")
    assert e.value.args == (message,)

    # Through the public resolver, the failure is carried as "unavailable".
    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "k")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", "42")
    monkeypatch.setattr(zotero, "library", lambda *a, **kw: zotero._get("/users/42/items", "k"))
    r = zotero.resolve("Some title")
    assert (r["available"], r["doi"], r["grounded"]) == (False, None, False)
    assert r["evidence"] == f"Zotero unreachable ({message}) -- this is NOT a miss"

    # Positive control: a 200 is handed back.
    answer["status"] = 200
    assert zotero._get("/users/42/items", "k").status_code == 200


def test_a_zotero_network_error_names_the_cause(monkeypatch):
    import requests

    def down(*a, **kw):
        raise requests.ConnectionError("no route to host")

    monkeypatch.setattr(requests, "get", down)
    with pytest.raises(zotero.LookupUnavailable) as e:
        zotero._get("/users/42/items", "k")
    assert e.value.args == ("Zotero request failed: no route to host",)
    assert isinstance(e.value.__cause__, requests.ConnectionError)

    monkeypatch.setattr(requests, "get", lambda *a, **kw: _Resp(200))
    assert zotero._get("/users/42/items", "k").status_code == 200


# ------------------------------------------------------- service: apply


def test_apply_refusals_name_the_path_and_touch_nothing(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(
        service.deck, "apply", lambda path, out, **kw: calls.append((path, out)) or {"rows": []}
    )
    deck_in = tmp_path / "talk.pptx"
    deck_in.write_bytes(b"deck")
    victim = tmp_path / "keep.pptx"
    victim.write_bytes(b"keep me")

    with pytest.raises(ValueError) as e:
        service.apply(str(deck_in), out=str(deck_in))
    assert e.value.args == ("apply refuses to overwrite its input",)

    with pytest.raises(ValueError) as e:
        service.apply(str(deck_in), out=str(tmp_path / "talk.pdf"))
    assert e.value.args == (
        "apply refuses an output suffix '.pdf' that does not match the input's '.pptx'",
    )

    with pytest.raises(ValueError) as e:
        service.apply(str(deck_in), out=str(victim))
    assert e.value.args == (f"{victim} already exists; pass force=True to overwrite it",)

    assert calls == []
    assert (deck_in.read_bytes(), victim.read_bytes()) == (b"deck", b"keep me")

    # Positive controls: a fresh output, and an existing one with force.
    assert service.apply(str(deck_in)) == {"rows": []}
    assert service.apply(str(deck_in), out=str(victim), force=True) == {"rows": []}
    assert calls == [
        (str(deck_in), str(tmp_path / "talk.cited.pptx")),
        (str(deck_in), str(victim)),
    ]


# --------------------------------------------------------- service: refs


def test_thumbnail_tells_an_unknown_ref_from_a_missing_file(iso, staging):
    sha = "77" * 32
    store.put(Record(sha256=sha, source_kind="clipboard"))

    with pytest.raises(KeyError) as e:
        service.thumbnail("staged:../../etc/passwd")
    assert e.value.args == ("no staged capture 'staged:../../etc/passwd'",)

    with pytest.raises(service.LibraryFileMissing) as e:
        service.thumbnail(f"filed:{sha}")
    assert e.value.args == (
        f"manifest has a record for sha256={sha!r} but no library file carries it",
    )
    assert not isinstance(e.value, KeyError)

    _stage(staging, {"candidates": []})
    blob, mime = service.thumbnail("staged:clip-1.png")
    assert (mime, blob[:8]) == ("image/png", b"\x89PNG\r\n\x1a\n")


def test_a_record_of_the_wrong_shape_is_refused_by_field(iso):
    with pytest.raises(ValueError) as e:
        Record.from_dict([1, 2])
    assert e.value.args == ("a record must be a JSON object, not list",)

    with pytest.raises(ValueError) as e:
        Record.from_dict({"sha256": "aa", "doi": ["x"]})
    assert e.value.args == ("Record.doi must be a string or null, not list: ['x']",)

    with pytest.raises(ValueError) as e:
        store.put(Record(citation="no hash"))
    assert e.value.args == ("refusing to store a record with no sha256",)
    assert not store.MANIFEST.exists()

    rec = Record.from_dict({"sha256": "aa", "doi": "10.1/x"})
    store.put(rec)
    assert store.get("aa").doi == "10.1/x"


# ------------------------------------------------------------------ web


def _post(port: int, path: str, payload) -> tuple[int, dict]:
    body = json.dumps(payload).encode()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request(
            "POST",
            path,
            body=body,
            headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
        )
        r = conn.getresponse()
        return r.status, json.loads(r.read())
    finally:
        conn.close()


@pytest.fixture
def port():
    srv = web.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


def test_web_confirm_errors_reach_the_browser_with_their_message(iso, staging, port, monkeypatch):
    seen: list = []
    monkeypatch.setattr(service, "record_for", _fake_record_for(seen))
    _stage(staging, {"doi": "10.1234/guess", "grounded": False, "candidates": []})

    assert _post(port, "/api/confirm", {"ref": "staged:clip-1.png"}) == (
        409,
        {
            "error": "that DOI was only guessed; name it explicitly to accept it",
            "kind": "not-grounded",
        },
    )
    assert _post(port, "/api/confirm", {"ref": "staged:clip-1.png", "out": "/tmp/x.png"}) == (
        400,
        {"error": "unknown field(s): out"},
    )
    assert _post(port, "/api/confirm", {"ref": "staged:nope.png", "doi": "10.1/x"}) == (
        400,
        {"error": "\"no pending item 'staged:nope.png'\""},
    )
    assert seen == []
    assert (staging / "clip-1.pending.json").exists()

    status, body = _post(port, "/api/confirm", {"ref": "staged:clip-1.png", "doi": "10.1234/guess"})
    assert (status, body["ok"], body["citation"]) == (200, True, "Cited 10.1234/guess")
    assert seen == [("10.1234/guess", None)]


def test_web_an_unreadable_capture_is_a_500_that_names_the_failure(iso, staging, port):
    """`list_pending` lists a cut-off PNG on purpose; its thumbnail must fail loud."""
    (staging / "clip-9.png").write_bytes(b"\x89PNG\r\n\x1a\n")  # signature only
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request("GET", "/api/thumb?ref=staged:clip-9.png")
        r = conn.getresponse()
        status, body = r.status, json.loads(r.read())
    finally:
        conn.close()
    assert status == 500
    assert body["error"].startswith("UnidentifiedImageError: cannot identify image file")
    assert "clip-9.png" in body["error"]

    _stage(staging, {"candidates": []})
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request("GET", "/api/thumb?ref=staged:clip-1.png")
        r = conn.getresponse()
        assert (r.status, r.read()[:4]) == (200, b"\x89PNG")
    finally:
        conn.close()


# Was a strict xfail until the fix landed: web.do_POST passes `bool(fields.get('force'))`, so
# /api/apply with force:"false" overwrites an existing output instead of refusing
def test_web_apply_a_non_boolean_force_does_not_overwrite(tmp_path, port, monkeypatch):
    monkeypatch.setattr(service.deck, "apply", lambda path, out, **kw: {"rows": []})
    deck_in = tmp_path / "talk.pptx"
    deck_in.write_bytes(b"deck")
    victim = tmp_path / "keep.pptx"
    victim.write_bytes(b"keep me")

    # Positive control: a real boolean is honoured both ways.
    assert _post(
        port, "/api/apply", {"path": str(deck_in), "out": str(victim), "force": False}
    ) == (400, {"error": f"{victim} already exists; pass force=True to overwrite it"})
    assert _post(port, "/api/apply", {"path": str(deck_in), "out": str(victim), "force": True}) == (
        200,
        {"rows": []},
    )

    status, body = _post(
        port, "/api/apply", {"path": str(deck_in), "out": str(victim), "force": "false"}
    )
    assert status == 400, body


# Was a strict xfail until the fix landed: service.confirm tests own_work for truthiness, so
# /api/confirm with own_work:"false" files the capture cited as 'This work'
def test_web_confirm_a_non_boolean_own_work_is_refused(iso, staging, port, monkeypatch):
    seen: list = []
    monkeypatch.setattr(service, "record_for", _fake_record_for(seen))
    _stage(staging, {"candidates": []}, name="clip-1")
    _stage(staging, {"candidates": []}, name="clip-2")

    # Positive control: a real `true` files the capture as the user's own.
    status, body = _post(port, "/api/confirm", {"ref": "staged:clip-2.png", "own_work": True})
    assert (status, body["citation"]) == (200, "This work")
    seen.clear()

    status, body = _post(port, "/api/confirm", {"ref": "staged:clip-1.png", "own_work": "false"})
    assert status == 400, body
    assert seen == []
    assert (staging / "clip-1.pending.json").exists()
