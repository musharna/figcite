"""The capture lifecycle, transition by transition, including the ones that must be refused.

A clipboard capture has these states, and every front end moves it between them
through `figcite.service`:

    staged      a .png (+ .pending.json) in the staging folder, not yet filed
    filed       in the manifest and the library, `confirmed=False`
    confirmed   in the manifest with `confirmed=True`         (terminal)
    dismissed   in the manifest with a `dismissed` reason     (terminal, undoable)
    skipped     a process-local "later" mark on any pending ref (never persisted)

This file drives each transition through the real service, store and library
(conftest gives every test its own), and asks three things of each one: does it
land in exactly the state it should, does repeating it get refused rather than
applied twice, and does a failure part-way leave the capture where it was, so a
retry can finish it. Nothing here opens a GUI app or a network socket: CrossRef
is answered by a stand-in for `crossref.fetch_work` or `requests.get`, bound to
the real function's signature, and the web route runs on a loopback server.

Every test marked `xfail(strict=True)` reproduces a defect in the source as it
stands; its reason names the defect. Each one runs its positive control first,
so the xfail cannot be met by a broken fixture.
"""

from __future__ import annotations

import http.client
import inspect
import json
import threading
import time
import types
from pathlib import Path

import pytest
import requests
from PIL import Image

from figcite import cli, crossref, service, store, web
from figcite.provenance import Record

# ----------------------------------------------------------------- fixtures

A = "a" * 64
B = "b" * 64

# What `crossref.fetch_work` returns for a work: the parts `record_from_doi`
# and `format_citation` read. Answered locally; nothing reaches CrossRef.
WORK = {
    "title": ["Badger setts of the lowlands"],
    "author": [{"family": "Harris", "given": "Jo"}],
    "issued": {"date-parts": [[2020]]},
    "container-title": ["Mammal Review"],
    "publisher": "Wiley",
}


@pytest.fixture
def staging(tmp_path, monkeypatch):
    d = tmp_path / "staging"
    d.mkdir()
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(d))
    return d


def stage(staging: Path, name: str = "clip-1", inference: dict | None = None) -> Path:
    """One capture the watcher saw and enriched, as `clipboard.enrich` writes it."""
    png = staging / f"{name}.png"
    Image.new("RGB", (6, 4), (30, 90, 140)).save(png)
    pending = {
        "png": str(png),
        "capture": {"process": "firefox", "title": "A paper", "width": 6, "height": 4},
        "inference": inference if inference is not None else {"kind": "browser", "candidates": []},
    }
    (staging / f"{name}.pending.json").write_text(json.dumps(pending), encoding="utf-8")
    return png


def pending_json(png: Path) -> Path:
    return Path(str(png)[:-4] + ".pending.json")


def filed(sha: str, utc: str = "2026-12-01T09:00:00+00:00", title: str = "A page") -> Record:
    """An auto-filed, unconfirmed clipboard capture, as `auto_finalize` stores one."""
    rec = Record(
        sha256=sha,
        dhash="0" * 16,
        source_kind="clipboard",
        confirmed=False,
        captured_utc=utc,
        captured_local=utc,
        source_detail={"clipboard_capture": {"process": "firefox", "title": title}},
    )
    store.put(rec)
    return rec


def manifest_lines() -> list[dict]:
    """Every line in the manifest, in order: the store's whole history."""
    if not store.MANIFEST.exists():
        return []
    return [json.loads(x) for x in store.MANIFEST.read_text(encoding="utf-8").splitlines() if x]


def refs() -> list[str]:
    return [i.ref for i in service.pending_items()]


def answer_crossref(monkeypatch, works: dict[str, dict | None]):
    """`crossref.fetch_work`, answered from `works`; records each DOI asked for.

    Bound to the real signature first, so a call the real one would refuse
    fails here too. A DOI mapped to None is "not in CrossRef", which the real
    `record_from_doi` turns into a LookupError.
    """
    sig = inspect.signature(crossref.fetch_work)
    asked: list[str] = []

    def fetch_work(*args, **kwargs):
        bound = sig.bind(*args, **kwargs)
        doi = bound.arguments["doi"]
        asked.append(doi)
        return works[doi]

    monkeypatch.setattr(crossref, "fetch_work", fetch_work)
    return asked


# ------------------------------------------------- staged -> confirmed, once


def test_confirming_a_staged_capture_files_it_once_and_a_repeat_is_refused(staging):
    stage(staging)
    assert refs() == ["staged:clip-1.png"]

    res = service.confirm("staged:clip-1.png", cite="Harris 2020, Fig. 2")

    # The transition: one confirmed record, the staged files gone, the queue empty.
    assert res.record.confirmed is True
    assert res.record.citation == "Harris 2020, Fig. 2"
    assert res.path is not None and res.path.is_file()
    assert res.path.parent == store.LIBRARY
    assert sorted(p.name for p in staging.iterdir()) == []
    assert refs() == []
    lines = manifest_lines()
    assert [(x["sha256"], x["confirmed"], x["citation"]) for x in lines] == [
        (res.record.sha256, True, "Harris 2020, Fig. 2")
    ]

    # The repeated event: refused, and nothing is filed a second time.
    with pytest.raises(KeyError) as e:
        service.confirm("staged:clip-1.png", cite="Someone else 1999")
    assert e.value.args == ("no pending item 'staged:clip-1.png'",)
    assert manifest_lines() == lines
    assert sorted(p.name for p in store.LIBRARY.iterdir()) == sorted(
        [res.path.name, res.path.name + ".figcite.json"]
    )


def test_a_confirm_that_fails_at_crossref_leaves_the_capture_staged_and_a_retry_files_it(
    staging, monkeypatch
):
    """failed -> retried -> done. The failure must not consume the capture."""
    png = stage(staging, inference={"kind": "browser", "candidates": [{"doi": "10.1/x"}]})
    before = pending_json(png).read_bytes()
    asked = answer_crossref(monkeypatch, {"10.5555/missing": None, "10.5555/badger": WORK})

    with pytest.raises(LookupError) as e:
        service.confirm("staged:clip-1.png", doi="10.5555/missing")
    assert e.value.args == ("DOI not found in CrossRef: 10.5555/missing",)
    # Still staged, byte for byte, and nothing was filed.
    assert pending_json(png).read_bytes() == before
    assert png.is_file()
    assert refs() == ["staged:clip-1.png"]
    assert manifest_lines() == []
    assert not store.LIBRARY.exists() or list(store.LIBRARY.iterdir()) == []

    # The retry, with a DOI CrossRef knows, completes the same transition.
    res = service.confirm("staged:clip-1.png", doi="10.5555/badger")
    assert asked == ["10.5555/missing", "10.5555/badger"]
    assert (res.record.doi, res.record.confirmed, res.record.short_cite) == (
        "10.5555/badger",
        True,
        "Harris 2020",
    )
    assert refs() == []
    assert not png.exists() and not pending_json(png).exists()
    assert [(x["doi"], x["confirmed"]) for x in manifest_lines()] == [("10.5555/badger", True)]


def test_a_guessed_doi_is_refused_and_leaves_the_capture_staged(staging, monkeypatch):
    """The guarded transition: zero selectors on an ungrounded guess."""
    png = stage(staging, inference={"kind": "tabs", "doi": "10.5555/badger", "grounded": False})
    asked = answer_crossref(monkeypatch, {"10.5555/badger": WORK})

    with pytest.raises(service.NotGrounded) as e:
        service.confirm("staged:clip-1.png")
    assert e.value.args == ("that DOI was only guessed; name it explicitly to accept it",)
    assert asked == []
    assert pending_json(png).is_file() and refs() == ["staged:clip-1.png"]

    # Positive control: naming the same DOI is the legitimate path.
    res = service.confirm("staged:clip-1.png", doi="10.5555/badger")
    assert (res.record.doi, res.record.confirmed) == ("10.5555/badger", True)
    assert refs() == []


def test_a_second_confirm_racing_the_first_on_a_staged_capture_is_refused(staging, monkeypatch):
    """Two confirms of one staged ref, the second finishing while the first
    waits on CrossRef (the web server is threaded). The staged path re-reads
    its pending file under the lock, so the slower one is refused and the
    capture is filed once. This is the control for the filed-ref race below."""
    stage(staging)
    real = service.record_for
    sig = inspect.signature(real)
    calls: list[tuple] = []

    def record_for(*args, **kwargs):
        sig.bind(*args, **kwargs)
        calls.append(args[:2])
        if len(calls) == 1:
            # While the first confirm is "at CrossRef", a second one finishes.
            service.confirm("staged:clip-1.png", cite="Second 2021")
        return real(*args, **kwargs)

    monkeypatch.setattr(service, "record_for", record_for)

    with pytest.raises(KeyError) as e:
        service.confirm("staged:clip-1.png", cite="First 2020")
    assert e.value.args == ("no staged capture 'staged:clip-1.png'",)
    assert calls == [(None, "First 2020"), (None, "Second 2021")]
    assert [(x["citation"], x["confirmed"]) for x in manifest_lines()] == [("Second 2021", True)]
    assert len(list(store.LIBRARY.glob("*.figcite.json"))) == 1


# ------------------------------------------------- filed -> confirmed, once


def test_confirming_a_filed_capture_is_terminal_and_a_repeat_is_refused(staging):
    filed(A)
    assert refs() == [f"filed:{A}"]

    res = service.confirm(f"filed:{A}", own_work=True)
    assert (res.record.sha256, res.record.citation, res.record.confirmed, res.path) == (
        A,
        "This work",
        True,
        None,
    )
    assert refs() == []
    assert store.get(A).confirmed is True

    with pytest.raises(KeyError) as e:
        service.confirm(f"filed:{A}", cite="Overwrite 1999")
    assert e.value.args == (f"no pending item 'filed:{A}'",)
    assert [(x["confirmed"], x["citation"]) for x in manifest_lines()] == [
        (False, ""),
        (True, "This work"),
    ]


@pytest.mark.xfail(
    strict=True,
    reason="service._confirm_filed never re-checks the record under the lock, so a "
    "slower concurrent confirm of the same filed: ref silently overwrites a confirm "
    "that already finished (the staged path refuses it)",
)
def test_a_second_confirm_racing_the_first_on_a_filed_capture_is_refused(staging, monkeypatch):
    # Positive control: a filed capture confirms on its own.
    filed(B)
    assert service.confirm(f"filed:{B}", cite="Control 2019").record.confirmed is True

    filed(A)
    real = service.record_for
    sig = inspect.signature(real)
    calls: list[tuple] = []

    def record_for(*args, **kwargs):
        sig.bind(*args, **kwargs)
        calls.append(args[:2])
        if len(calls) == 1:
            # While the first confirm is "at CrossRef", a second one finishes.
            service.confirm(f"filed:{A}", cite="Second 2021")
        return real(*args, **kwargs)

    monkeypatch.setattr(service, "record_for", record_for)

    # The first confirm started on a capture that has since been confirmed by
    # someone else. Like the staged path, it should be refused, not applied.
    with pytest.raises(KeyError):
        service.confirm(f"filed:{A}", cite="First 2020")
    assert store.get(A).citation == "Second 2021"


# --------------------------------------------- the empty selector is refused


@pytest.mark.xfail(
    strict=True,
    reason="service.confirm on a staged ref treats doi='' / cite='' as a selector, "
    "files an uncited unconfirmed record and deletes the pending.json with its "
    "candidates (the Ruling-4 guard checks `is None` only)",
)
@pytest.mark.parametrize("empty", [{"doi": ""}, {"cite": ""}], ids=["doi", "cite"])
def test_an_empty_doi_or_citation_does_not_consume_a_staged_capture(staging, empty):
    candidates = [{"doi": "10.5555/badger", "title": "Badger setts", "score": 61.0}]

    # Positive control: the same capture shape, with a real selector, is filed.
    stage(staging, "clip-0", {"kind": "browser", "candidates": candidates})
    ok = service.confirm("staged:clip-0.png", own_work=True)
    assert (ok.record.citation, ok.record.confirmed) == ("This work", True)

    png = stage(staging, "clip-1", {"kind": "browser", "candidates": candidates})
    before = pending_json(png).read_bytes()
    with pytest.raises(ValueError) as e:
        service.confirm("staged:clip-1.png", **empty)
    assert e.value.args == ("nothing to confirm with: pass doi=, pick=, cite=, or own_work=True",)
    # Still staged with its candidates; nothing new in the manifest.
    assert pending_json(png).read_bytes() == before
    assert refs() == ["staged:clip-1.png"]
    assert [x["citation"] for x in manifest_lines()] == ["This work"]


def test_an_empty_doi_on_a_filed_capture_is_refused(staging):
    """The filed path's guard is truthiness, so it already refuses the empty
    selector the staged path above accepts."""
    filed(A)
    for empty in ({"doi": ""}, {"cite": ""}):
        with pytest.raises(ValueError) as e:
            service.confirm(f"filed:{A}", **empty)
        assert e.value.args == ("a filed capture needs doi=, pick=, cite=, or own_work=True",)
    assert refs() == [f"filed:{A}"]
    assert len(manifest_lines()) == 1

    # Positive control.
    assert service.confirm(f"filed:{A}", cite="Harris 2020").record.confirmed is True
    assert refs() == []


@pytest.mark.xfail(
    strict=True,
    reason="`figcite confirm 0 --doi ''` exits 0 and prints 'tagged -> ... [UNCONFIRMED]', "
    "having deleted the capture's pending.json and candidates",
)
def test_the_cli_refuses_an_empty_doi_and_keeps_the_capture(staging, capsys):
    candidates = [{"doi": "10.5555/badger", "title": "Badger setts", "score": 61.0}]

    # Positive control: the CLI files a staged capture with a real selector.
    stage(staging, "clip-0", {"kind": "browser", "candidates": candidates})
    assert cli.main(["confirm", "0", "--own-work"]) == 0
    capsys.readouterr()

    png = stage(staging, "clip-1", {"kind": "browser", "candidates": candidates})
    rc = cli.main(["confirm", "0", "--doi", ""])
    out, err = capsys.readouterr()
    assert (rc, out) == (2, "")
    assert err == "nothing to confirm with: pass --doi, --pick N, --cite, or --own-work\n"
    assert pending_json(png).is_file()
    assert refs() == ["staged:clip-1.png"]


def test_the_cli_refuses_a_repeated_confirm_of_a_filed_capture(staging, capsys):
    filed(A)
    assert cli.main(["confirm", "m0", "--cite", "Harris 2020"]) == 0
    out, err = capsys.readouterr()
    assert out.splitlines()[0].startswith("resolved m0: ")
    assert err == ""

    assert cli.main(["confirm", "m0", "--cite", "Harris 2020"]) == 2
    assert capsys.readouterr() == ("", "no pending item m0 (have 0)\n")
    assert [(x["confirmed"], x["citation"]) for x in manifest_lines()] == [
        (False, ""),
        (True, "Harris 2020"),
    ]


# ----------------------------------------------- dismissed <-> pending


def test_dismiss_and_undismiss_move_a_capture_out_of_and_back_into_the_queue(staging):
    filed(A)
    filed(B, utc="2026-12-02T09:00:00+00:00", title="Another page")
    assert [(i.ref, i.cli_ref) for i in service.pending_items()] == [
        (f"filed:{A}", "m0"),
        (f"filed:{B}", "m1"),
    ]

    rec = service.dismiss(f"filed:{A}", reason="  a stray Ctrl+C  ")
    assert (rec.sha256, rec.dismissed, rec.confirmed, rec.citation) == (
        A,
        "a stray Ctrl+C",
        False,
        "",
    )
    assert [(i.ref, i.cli_ref) for i in service.pending_items()] == [(f"filed:{B}", "m0")]
    assert [(i.ref, i.kind, i.note) for i in service.dismissed_items()] == [
        (f"filed:{A}", "dismissed", "a stray Ctrl+C")
    ]

    # A dismissed capture is not pending, so it cannot be confirmed...
    with pytest.raises(KeyError) as e:
        service.confirm(f"filed:{A}", cite="Harris 2020")
    assert e.value.args == (f"no pending item 'filed:{A}'",)

    # ...until it is put back, which restores it exactly where it was.
    back = service.undismiss(f"filed:{A}")
    assert (back.dismissed, back.confirmed) == ("", False)
    assert [(i.ref, i.cli_ref) for i in service.pending_items()] == [
        (f"filed:{A}", "m0"),
        (f"filed:{B}", "m1"),
    ]
    assert service.dismissed_items() == []
    assert service.confirm(f"filed:{A}", cite="Harris 2020").record.confirmed is True
    assert [x["dismissed"] for x in manifest_lines()] == ["", "", "a stray Ctrl+C", "", ""]


def test_a_confirmed_capture_cannot_be_dismissed(staging):
    filed(A)
    filed(B)
    service.confirm(f"filed:{A}", cite="Harris 2020")
    n = len(manifest_lines())

    with pytest.raises(ValueError) as e:
        service.dismiss(f"filed:{A}", reason="changed my mind")
    assert e.value.args == (
        f"filed:{A} is already confirmed as 'Harris 2020'; "
        "dismissing it would discard a citation someone accepted",
    )
    assert len(manifest_lines()) == n
    assert (store.get(A).confirmed, store.get(A).dismissed) == (True, "")

    # Positive control: an unconfirmed capture is dismissed.
    assert service.dismiss(f"filed:{B}", reason="blank region").dismissed == "blank region"


def test_a_dismissal_needs_a_reason_and_a_ref_that_names_a_record(staging):
    filed(A)
    for reason in ("", "   "):
        with pytest.raises(ValueError) as e:
            service.dismiss(f"filed:{A}", reason=reason)
        assert e.value.args == ("a dismissal needs a reason: say why this is not attributable",)
    with pytest.raises(KeyError) as e:
        service.dismiss(f"filed:{B}", reason="blank")
    assert e.value.args == (f"no filed record 'filed:{B}'",)
    assert len(manifest_lines()) == 1

    # Positive control.
    assert service.dismiss(f"filed:{A}", reason="blank").dismissed == "blank"
    assert refs() == []


@pytest.mark.xfail(
    strict=True,
    reason="service.dismissed_items sorts by ref (the sha256), not 'newest capture "
    "last' as its docstring says, so `dismiss --undo dN` numbers follow hash order",
)
def test_dismissed_captures_are_listed_newest_capture_last(staging):
    # The older capture has the larger sha, so sha order and capture order disagree.
    filed(A, utc="2026-12-02T09:00:00+00:00", title="Newer")
    filed(B, utc="2026-12-01T09:00:00+00:00", title="Older")
    service.dismiss(f"filed:{A}", reason="blank one")
    service.dismiss(f"filed:{B}", reason="blank two")

    # Positive control: both are listed, each with its own reason.
    assert sorted((i.ref, i.note) for i in service.dismissed_items()) == [
        (f"filed:{A}", "blank one"),
        (f"filed:{B}", "blank two"),
    ]
    assert [i.ref for i in service.dismissed_items()] == [f"filed:{B}", f"filed:{A}"]


# ---------------------------------------------------------------- skipped


def test_skip_defers_without_resolving_and_a_repeat_is_not_recorded_twice(staging):
    png = stage(staging, "clip-1")
    stage(staging, "clip-2")
    filed(A)
    assert [(i.ref, i.cli_ref) for i in service.pending_items()] == [
        (f"filed:{A}", "m0"),
        ("staged:clip-1.png", "0"),
        ("staged:clip-2.png", "1"),
    ]

    service.skip("staged:clip-1.png")
    service.skip("staged:clip-1.png")
    assert service._skipped == ["staged:clip-1.png"]
    assert [(i.ref, i.cli_ref) for i in service.pending_items()] == [
        (f"filed:{A}", "m0"),
        ("staged:clip-2.png", "0"),
        ("staged:clip-1.png", "1"),
    ]
    # "Later", not "resolved": nothing on disk or in the manifest moved.
    assert pending_json(png).is_file()
    assert len(manifest_lines()) == 1

    # A skipped capture still confirms, and leaves the queue when it does.
    service.confirm("staged:clip-1.png", cite="Harris 2020")
    assert refs() == [f"filed:{A}", "staged:clip-2.png"]


@pytest.mark.xfail(
    strict=True,
    reason="service.pending_items sorts on `ref in _skipped` (a bool), so skipping an "
    "item after another was skipped leaves it in front: a repeat Skip does nothing",
)
def test_skipping_moves_the_item_behind_everything_skipped_before_it(staging):
    stage(staging, "clip-1")
    stage(staging, "clip-2")
    stage(staging, "clip-3")

    # Positive control: one skip moves an item to the back.
    service.skip("staged:clip-2.png")
    assert refs() == ["staged:clip-1.png", "staged:clip-3.png", "staged:clip-2.png"]

    # "skipping moves an item to the back of the queue" (service.pending_items).
    service.skip("staged:clip-1.png")
    assert refs() == ["staged:clip-3.png", "staged:clip-2.png", "staged:clip-1.png"]


# ------------------------------------------------- the web route, for real


def _post(port: int, path: str, payload: dict) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request(
            "POST",
            path,
            body=json.dumps(payload),
            headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"},
        )
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())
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


def test_the_web_route_confirms_a_staged_capture_once_and_refuses_the_repeat(staging, port):
    stage(staging)

    status, body = _post(port, "/api/confirm", {"ref": "staged:clip-1.png", "own_work": True})
    assert status == 200
    assert (body["ok"], body["citation"].startswith("This work"), body["retracted"]) == (
        True,
        True,
        False,
    )
    assert Path(body["path"]).is_file()

    assert _post(port, "/api/confirm", {"ref": "staged:clip-1.png", "own_work": True}) == (
        400,
        {"error": "\"no pending item 'staged:clip-1.png'\""},
    )
    assert [x["citation"] for x in manifest_lines()] == ["This work"]
    assert refs() == []


# ------------------------------------------- CrossRef's 429 -> retry cycle


def _response(status: int, headers: dict[str, str] | None = None) -> requests.Response:
    r = requests.Response()
    r.status_code = status
    r.headers.update(headers or {})
    r._content = b"{}"
    return r


def _drive_429(monkeypatch, retry_after: str):
    """One `throttled_get` that meets a 429 carrying `retry_after`, then a 200.

    `requests.get` is a stand-in bound to its real signature. `time.sleep` is
    the REAL one, handed `min(seconds, 0)`: no wall-clock wait, but a value the
    real sleep refuses (NaN, a negative) is still refused, exactly as it would
    be. The spacing to the previous call is set so no throttle wait occurs.
    """
    replies = [_response(429, {"retry-after": retry_after}), _response(200)]
    sent: list[str] = []
    sig = inspect.signature(requests.get)

    def get(*args, **kwargs):
        sig.bind(*args, **kwargs)
        sent.append(args[0])
        return replies.pop(0)

    slept: list[float] = []
    real_sleep = time.sleep

    def sleep(seconds):
        slept.append(seconds)
        real_sleep(min(seconds, 0.0))

    monkeypatch.setattr(crossref.requests, "get", get)
    monkeypatch.setattr(
        crossref, "time", types.SimpleNamespace(monotonic=time.monotonic, sleep=sleep)
    )
    monkeypatch.setattr(crossref, "_last_call", float("-inf"))
    r = crossref.throttled_get("https://api.crossref.org/works/10.5555/badger")
    return r, sent, slept


def test_a_429_is_retried_once_after_the_wait_crossref_asks_for(monkeypatch):
    r, sent, slept = _drive_429(monkeypatch, "3")
    assert r.status_code == 200
    assert sent == ["https://api.crossref.org/works/10.5555/badger"] * 2
    assert slept == [3.0]


def test_a_429_with_an_unreadable_wait_falls_back_to_two_seconds(monkeypatch):
    r, sent, slept = _drive_429(monkeypatch, "Wed, 21 Oct 2026 07:28:00 GMT")
    assert (r.status_code, len(sent), slept) == (200, 2, [2.0])


@pytest.mark.xfail(
    strict=True,
    reason="crossref.throttled_get: a 429 with `Retry-After: NaN` parses as float nan, "
    "survives the 1..15 s clamp, and time.sleep(nan) raises ValueError instead of retrying",
)
def test_a_429_whose_wait_is_not_a_number_is_still_retried(monkeypatch):
    # Positive control: an ordinary wait is retried (the test above, inline).
    r, sent, slept = _drive_429(monkeypatch, "1")
    assert (r.status_code, len(sent), slept) == (200, 2, [1.0])

    r, sent, slept = _drive_429(monkeypatch, "NaN")
    assert (r.status_code, len(sent)) == (200, 2)
    assert len(slept) == 1 and 1.0 <= slept[0] <= 15.0
