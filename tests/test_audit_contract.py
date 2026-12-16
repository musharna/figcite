"""Public contract audit: what each entry point documents versus what it does.

Every test here drives a public surface -- `service.confirm`, `service.
dismissed_items`, the `figcite confirm` / `figcite dismiss` command lines, the
`/api/confirm` and `/api/apply` routes over a real loopback socket,
`crossref.classify_reuse` and `bibtex.cite_key` -- and compares the answer with
an exact value. Each test that expects a refusal also runs, first and in the
same test, the legitimate call that must still succeed.

The tests marked `xfail(strict=True)` reproduce a defect found by this audit.
Each fails today at the assertion its reason names (checked with
`pytest --runxfail`), and `strict=True` turns the fix into a visible XPASS so
the marker is removed with it.

Nothing here reaches the network: `record_for` (the only path to CrossRef) is
replaced by a stand-in that records the DOI or citation it was handed, and
conftest blocks every socket that is not loopback. The manifest, library and
staging folder are per-test directories under `tmp_path`.
"""

from __future__ import annotations

import http.client
import json
import re
import threading
from pathlib import Path

import pytest
from PIL import Image

from figcite import bibtex, cli, service, store, web
from figcite.crossref import classify_reuse
from figcite.provenance import Record, now_stamps

CC = "https://creativecommons.org/licenses"
NOTHING_TO_CONFIRM = "nothing to confirm with: pass doi=, pick=, cite=, or own_work=True"
FILED_NEEDS = "a filed capture needs doi=, pick=, cite=, or own_work=True"


# ------------------------------------------------------------------ fixtures


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A private manifest, library and staging folder: the real store, moved."""
    data = tmp_path / "home"
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setattr(store, "DATA_DIR", data)
    monkeypatch.setattr(store, "MANIFEST", data / "manifest.jsonl")
    monkeypatch.setattr(store, "STAGING", data / "staging")
    monkeypatch.setattr(store, "LIBRARY", data / "library")
    monkeypatch.setattr(service.clipboard, "staging_dirs", lambda: (None, staging))
    return staging


@pytest.fixture
def calls(monkeypatch):
    """`record_for` without CrossRef: records (doi, cite) and builds a Record."""
    seen: list[tuple] = []

    def fake(doi, cite, url, *, confirmed, kind, detail, adapted_from=None, note=""):
        seen.append((doi, cite))
        u, loc = now_stamps()
        return Record(
            doi=doi,
            citation=cite or (f"Cited {doi}" if doi else ""),
            confirmed=confirmed,
            source_kind=kind,
            source_detail=detail,
            captured_utc=u,
            captured_local=loc,
        )

    monkeypatch.setattr(service, "record_for", fake)
    return seen


def stage(staging: Path, name: str, inference: dict) -> Path:
    """One staged capture, as the watcher leaves it: a PNG and its pending.json."""
    png = staging / f"{name}.png"
    Image.new("RGB", (8, 8), (30 + len(name), 90, 140)).save(png)
    (staging / f"{name}.pending.json").write_text(
        json.dumps(
            {
                "png": str(png),
                "capture": {"process": "firefox", "title": name},
                "inference": inference,
            }
        ),
        encoding="utf-8",
    )
    return png


def filed(sha_char: str, *, captured_utc: str, candidates=(), dismissed: str = "") -> Record:
    """One unconfirmed clipboard capture already in the manifest."""
    rec = Record(
        sha256=sha_char * 64,
        dhash="f0" * 8,
        source_kind="clipboard",
        confirmed=False,
        dismissed=dismissed,
        captured_utc=captured_utc,
        captured_local=captured_utc,
        source_detail={
            "clipboard_capture": {"process": "firefox", "title": f"cap {sha_char}"},
            "candidates": list(candidates),
        },
    )
    store.put(rec)
    return rec


def staged_names(staging: Path) -> list[str]:
    return sorted(p.name for p in staging.iterdir())


TWO_CANDIDATES = [{"doi": "10.1/first"}, {"doi": "10.1/second"}]


# ------------------------------------------------- service.confirm selectors


@pytest.mark.xfail(
    strict=True,
    reason="confirm() files a staged capture, unconfirmed and uncited, for doi='' or cite='' "
    "and deletes its pending.json (candidates lost)",
)
@pytest.mark.parametrize("empty", [{"doi": ""}, {"cite": ""}])
def test_confirm_refuses_an_empty_selector_on_a_staged_capture(home, calls, empty):
    stage(home, "clip-1", {"candidates": TWO_CANDIDATES})
    stage(home, "clip-2", {"candidates": TWO_CANDIDATES})

    # Positive control: a real DOI on the same kind of item files it.
    res = service.confirm("staged:clip-1.png", doi="10.1/real")
    assert (res.record.doi, res.record.confirmed) == ("10.1/real", True)
    assert calls == [("10.1/real", None)]
    assert staged_names(home) == ["clip-2.pending.json", "clip-2.png"]

    # An empty selector names nothing: the same refusal as no selector at all,
    # and the capture (with its candidates) stays where it was.
    with pytest.raises(ValueError) as e:
        service.confirm("staged:clip-2.png", **empty)
    assert str(e.value) == NOTHING_TO_CONFIRM
    assert calls == [("10.1/real", None)]
    assert staged_names(home) == ["clip-2.pending.json", "clip-2.png"]


@pytest.mark.parametrize("empty", [{"doi": ""}, {"cite": ""}])
def test_confirm_refuses_an_empty_selector_on_a_filed_capture(home, calls, empty):
    """The contract the staged branch above breaks: the filed branch holds it."""
    a = filed("a", captured_utc="2026-01-01T00:00:00+00:00", candidates=TWO_CANDIDATES)
    b = filed("b", captured_utc="2026-01-02T00:00:00+00:00", candidates=TWO_CANDIDATES)

    res = service.confirm(f"filed:{a.sha256}", doi="10.1/real")
    assert (res.record.doi, res.record.confirmed, res.path) == ("10.1/real", True, None)
    assert calls == [("10.1/real", None)]

    with pytest.raises(ValueError) as e:
        service.confirm(f"filed:{b.sha256}", **empty)
    assert str(e.value) == FILED_NEEDS
    assert calls == [("10.1/real", None)]
    assert [i.ref for i in service.pending_items()] == [f"filed:{b.sha256}"]


@pytest.mark.xfail(
    strict=True,
    reason="confirm(pick=-1) indexes candidates from the end and accepts the LAST candidate",
)
@pytest.mark.parametrize("kind", ["staged", "filed"])
def test_confirm_refuses_a_negative_pick(home, calls, kind):
    if kind == "staged":
        stage(home, "clip-1", {"candidates": TWO_CANDIDATES})
        stage(home, "clip-2", {"candidates": TWO_CANDIDATES})
        good, bad = "staged:clip-1.png", "staged:clip-2.png"
    else:
        good = "filed:" + filed("a", captured_utc="2026-01-01", candidates=TWO_CANDIDATES).sha256
        bad = "filed:" + filed("b", captured_utc="2026-01-02", candidates=TWO_CANDIDATES).sha256

    # Positive control: pick=1 is the second listed candidate.
    assert service.confirm(good, pick=1).record.doi == "10.1/second"
    assert calls == [("10.1/second", None)]

    # `figcite pending` lists "cand 0" and "cand 1"; -1 is not one of them.
    with pytest.raises(KeyError) as e:
        service.confirm(bad, pick=-1)
    assert e.value.args == (f"no candidate -1 on {bad}",)
    assert calls == [("10.1/second", None)]


def test_confirm_refuses_a_pick_past_the_end(home, calls):
    """Out of range on the high side is refused today, with this exact message."""
    stage(home, "clip-1", {"candidates": TWO_CANDIDATES})
    stage(home, "clip-2", {"candidates": TWO_CANDIDATES})
    assert service.confirm("staged:clip-1.png", pick=0).record.doi == "10.1/first"
    with pytest.raises(KeyError) as e:
        service.confirm("staged:clip-2.png", pick=2)
    assert e.value.args == ("no candidate 2 on staged:clip-2.png",)
    assert calls == [("10.1/first", None)]
    assert staged_names(home) == ["clip-2.pending.json", "clip-2.png"]


# ------------------------------------------------------- CLI index arguments


def _cli(capsys, *argv):
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


@pytest.mark.xfail(
    strict=True,
    reason="`figcite confirm -1` / `m-1` resolves to the LAST pending item instead of "
    "'no pending item'",
)
@pytest.mark.parametrize("index", ["-1", "m-1"])
def test_cli_confirm_refuses_a_negative_index(home, calls, capsys, index):
    for n in (1, 2, 3):
        stage(home, f"clip-{n}", {"candidates": TWO_CANDIDATES})
    for c in ("a", "b", "c"):
        filed(c, captured_utc=f"2026-01-0{ord(c) - 96}", candidates=TWO_CANDIDATES)

    # Positive control: the first listed item of each pool resolves.
    code, out, err = _cli(capsys, "confirm", "0", "--doi", "10.1/real")
    assert (code, err) == (0, "")
    code, out, err = _cli(capsys, "confirm", "m0", "--doi", "10.1/real")
    assert (code, err) == (0, "")
    assert calls == [("10.1/real", None), ("10.1/real", None)]

    # `figcite pending` labels items 0.. and m0..; -1 names none of them.
    code, out, err = _cli(capsys, "confirm", index, "--doi", "10.1/real")
    assert (code, out, err) == (2, "", f"no pending item {index} (have 2)\n")
    assert len(calls) == 2


@pytest.mark.xfail(
    strict=True,
    reason="`figcite dismiss m-1` / `--undo d-1` acts on the LAST item instead of "
    "'no pending/dismissed item'",
)
@pytest.mark.parametrize(
    "argv,refusal",
    [
        (["dismiss", "m-1", "--reason", "blank"], "no pending item m-1 (have 1)\n"),
        (["dismiss", "d-1", "--undo"], "no dismissed item d-1 (have 1)\n"),
    ],
)
def test_cli_dismiss_refuses_a_negative_index(home, capsys, argv, refusal):
    a = filed("a", captured_utc="2026-01-01")
    b = filed("b", captured_utc="2026-01-02")

    # Positive control: m0 is dismissed, with its reason, and listed as d0.
    code, out, err = _cli(capsys, "dismiss", "m0", "--reason", "not a figure")
    assert (code, err) == (0, "")
    assert [(i.ref, i.note) for i in service.dismissed_items()] == [
        (f"filed:{a.sha256}", "not a figure")
    ]
    assert [i.ref for i in service.pending_items()] == [f"filed:{b.sha256}"]

    code, out, err = _cli(capsys, *argv)
    assert (code, out, err) == (2, "", refusal)
    # Nothing moved: one still pending, one still dismissed.
    assert [i.ref for i in service.pending_items()] == [f"filed:{b.sha256}"]
    assert [i.ref for i in service.dismissed_items()] == [f"filed:{a.sha256}"]


# ------------------------------------------------------ dismissed_items order


@pytest.mark.xfail(
    strict=True,
    reason="dismissed_items() documents 'newest capture last' but sorts by sha256",
)
def test_dismissed_items_lists_the_newest_capture_last(home):
    # The newer capture has the smaller sha, and is written first, so neither
    # sha order nor manifest order can pass for capture order.
    newer = filed("0", captured_utc="2026-06-01T00:00:00+00:00", dismissed="second")
    older = filed("f", captured_utc="2026-01-01T00:00:00+00:00", dismissed="first")

    # Positive control: both are listed, as dismissed, with their reasons.
    listed = service.dismissed_items()
    assert sorted((i.kind, i.note) for i in listed) == [
        ("dismissed", "first"),
        ("dismissed", "second"),
    ]

    assert [i.ref for i in listed] == [f"filed:{older.sha256}", f"filed:{newer.sha256}"]


# --------------------------------------------------------- HTTP: real socket


@pytest.fixture
def server():
    srv = web.make_server(0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(5)


def post(port: int, path: str, body: dict) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        r = conn.getresponse()
        return r.status, json.loads(r.read())
    finally:
        conn.close()


def test_api_confirm_pick_over_http_files_that_candidate(home, calls, server):
    """The wire contract the page uses: `{ref, pick: <int>}` accepts that candidate."""
    stage(home, "clip-1", {"candidates": TWO_CANDIDATES})
    status, body = post(server, "/api/confirm", {"ref": "staged:clip-1.png", "pick": 1})
    assert status == 200
    assert (body["ok"], body["citation"], body["retracted"]) == (True, "Cited 10.1/second", False)
    assert Path(body["path"]).parent == store.LIBRARY
    assert calls == [("10.1/second", None)]
    assert staged_names(home) == []

    # The refusal beside it: a candidate that does not exist is a 400.
    stage(home, "clip-2", {"candidates": TWO_CANDIDATES})
    status, body = post(server, "/api/confirm", {"ref": "staged:clip-2.png", "pick": 5})
    assert (status, body) == (400, {"error": "'no candidate 5 on staged:clip-2.png'"})
    assert calls == [("10.1/second", None)]


@pytest.mark.xfail(
    strict=True,
    reason="/api/confirm takes JSON booleans as `pick` and the string 'false' as "
    "own_work=True; nothing type-checks the body",
)
@pytest.mark.parametrize(
    "extra",
    [{"pick": False}, {"pick": True}, {"own_work": "false"}],
    ids=["pick-false", "pick-true", "own_work-string-false"],
)
def test_api_confirm_refuses_a_selector_of_the_wrong_type(home, calls, server, extra):
    stage(home, "clip-1", {"candidates": TWO_CANDIDATES})
    stage(home, "clip-2", {"candidates": TWO_CANDIDATES})

    # Positive control: an integer pick and a real boolean own_work go through.
    status, body = post(server, "/api/confirm", {"ref": "staged:clip-1.png", "pick": 0})
    assert (status, body["citation"]) == (200, "Cited 10.1/first")
    assert calls == [("10.1/first", None)]

    status, body = post(server, "/api/confirm", {"ref": "staged:clip-2.png", **extra})
    assert status == 400, body
    assert calls == [("10.1/first", None)]
    assert staged_names(home) == ["clip-2.pending.json", "clip-2.png"]


@pytest.fixture
def deck_apply(monkeypatch):
    """`deck.apply` replaced by a recorder: what reached it, and nothing written."""
    seen: list[tuple] = []

    def fake(path, out, *, allow_unconfirmed, **opts):
        seen.append((path, out, allow_unconfirmed, opts))
        return {"rows": []}

    monkeypatch.setattr(service.deck, "apply", fake)
    return seen


def test_api_apply_refuses_an_existing_out_unless_forced(tmp_path, server, deck_apply):
    src, out = tmp_path / "talk.pptx", tmp_path / "talk.cited.pptx"
    src.write_bytes(b"input")
    out.write_bytes(b"precious")

    status, body = post(server, "/api/apply", {"path": str(src), "out": str(out), "force": False})
    assert (status, body) == (
        400,
        {"error": f"{out} already exists; pass force=True to overwrite it"},
    )
    assert deck_apply == []

    status, body = post(server, "/api/apply", {"path": str(src), "out": str(out), "force": True})
    assert (status, body) == (200, {"rows": []})
    assert deck_apply == [(str(src), str(out), False, {})]
    assert out.read_bytes() == b"precious"  # the recorder wrote nothing


@pytest.mark.xfail(
    strict=True,
    reason="/api/apply reads force with bool(), so the string 'false' (or any non-empty "
    "string) overwrites an existing out",
)
@pytest.mark.parametrize("force", ["false", "0", "no"])
def test_api_apply_refuses_a_force_that_is_not_a_boolean(tmp_path, server, deck_apply, force):
    src, out = tmp_path / "talk.pptx", tmp_path / "talk.cited.pptx"
    src.write_bytes(b"input")
    out.write_bytes(b"precious")

    # Positive control: an explicit JSON true is the way to overwrite.
    status, body = post(server, "/api/apply", {"path": str(src), "out": str(out), "force": True})
    assert (status, body) == (200, {"rows": []})
    assert len(deck_apply) == 1

    status, body = post(server, "/api/apply", {"path": str(src), "out": str(out), "force": force})
    assert status == 400, body
    assert len(deck_apply) == 1


# ----------------------------------------------------- crossref.classify_reuse


@pytest.mark.xfail(
    strict=True,
    reason="classify_reuse returns urls[0] as the licence, not the URL its verdict was "
    "read from, so the pair contradicts itself",
)
@pytest.mark.parametrize(
    "urls,expected",
    [
        (
            [f"{CC}/by/4.0/", f"{CC}/by-nc-nd/4.0/"],
            (f"{CC}/by-nc-nd/4.0/", "restricted-no-derivatives"),
        ),
        (
            ["https://www.elsevier.com/tdm/userlicense/1.0/", f"{CC}/by/4.0/"],
            (f"{CC}/by/4.0/", "reuse-ok-attribution-required"),
        ),
    ],
    ids=["cc-by-beside-nd", "tdm-beside-cc-by"],
)
def test_classify_reuse_names_the_licence_its_verdict_came_from(urls, expected):
    # Positive control: each URL alone is reported with its own verdict.
    for url in urls:
        alone = classify_reuse([url])
        assert alone[0] == url
    assert classify_reuse([expected[0]]) == expected

    assert classify_reuse(urls) == expected


# ------------------------------------------------------------- bibtex.cite_key


@pytest.mark.xfail(
    strict=True,
    reason="cite_key's 27th same-author-year key is 'smith2020{', which ends the BibTeX "
    "entry key early",
)
def test_cite_key_stays_a_valid_bibtex_key_past_z():
    recs = [
        Record(
            sha256=f"{n:064x}", doi=f"10.1/{n}", authors=["Smith, J."], year=2020, confirmed=True
        )
        for n in range(28)
    ]
    taken: set[str] = set()
    keys = [bibtex.cite_key(r, taken) for r in recs]

    # Positive control: the documented a, b, c ... scheme for the first 27.
    assert keys[:3] == ["smith2020", "smith2020a", "smith2020b"]
    assert keys[26] == "smith2020z"
    assert len(set(keys)) == 28

    assert re.fullmatch(r"smith2020[a-z]+", keys[27]), keys[27]
    bib = bibtex.records_to_bibtex(recs)
    assert bib["included"] == 28
    heads = re.findall(r"^@article\{([^,\n]*),$", bib["bibtex"], flags=re.M)
    assert len(heads) == 28 and all(re.fullmatch(r"[a-z0-9]+", k) for k in heads), heads[-2:]
