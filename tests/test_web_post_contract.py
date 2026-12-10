"""`web._Handler.do_POST`, compared whole: what reaches the service, what goes back.

Issue #19: the nightly mutation run left 48 of `do_POST`'s 174 mutants alive.
Its tests asserted a status code, or that a word appeared somewhere in the
error, so a refusal could read "None", lose its `error` key or the `kind` that
marks a guessed DOI, and the suite stayed green. No test checked two of its
answers at all: 409, for a DOI that was only guessed, and 500, for anything
unexpected. None sent a POST without a Content-Length, or looked at what an
empty body is read as.

So every exchange here goes over a real socket to a real server, written as
raw bytes so that Host, Origin and Content-Length say exactly what the test
means, and read back with the standard library's own HTTP parser. Each reply
is compared whole: status, reason, the headers this module sets (only the
standard library's `Server` and `Date` are left out), and the body, byte for
byte.

Where a route hands off to the service, the five service calls `do_POST`
makes are replaced by stand-ins that record their arguments. Each binds them
against the real function's signature first, so a call the real function
would refuse fails here too. The refusal of a guessed DOI goes through the
real `service.confirm`, with CrossRef answered by a stub; nothing leaves the
machine, and conftest blocks every socket that is not loopback besides.

Every test that expects a refusal also sends, in the same test and to the same
server, a request that succeeds.
"""

from __future__ import annotations

import hashlib
import http
import http.client
import inspect
import json
import socket
import threading
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from PIL import Image

from figcite import crossref, service, store, web
from figcite.provenance import Record


class Reply(NamedTuple):
    """One HTTP response, as the client read it."""

    status: int
    reason: str
    headers: list[tuple[str, str]]  # in order, without the stdlib's Server and Date
    body: bytes


def answer(status: int, obj: Any) -> Reply:
    """The reply `_Handler._json(obj, status)` writes, which every POST gets."""
    body = json.dumps(obj).encode()
    return Reply(
        status,
        http.HTTPStatus(status).phrase,
        [("Content-Type", "application/json"), ("Content-Length", str(len(body)))],
        body,
    )


OK = answer(200, {"ok": True})
NOT_FOUND = answer(404, {"error": "not found"})
NO_REF = answer(400, {"error": "'ref'"})  # str(KeyError("ref")): the field it lacks

_DEFAULT = object()


def request(
    port: int,
    path: str,
    body: bytes = b"",
    *,
    host: str | None = None,
    origin: str | None = None,
    length: Any = _DEFAULT,
) -> bytes:
    """A POST, byte for byte. `length=None` sends no Content-Length at all."""
    lines = [
        f"POST {path} HTTP/1.1",
        f"Host: {f'127.0.0.1:{port}' if host is None else host}",
        "Content-Type: application/json",
        "Connection: close",
    ]
    if origin is not None:
        lines.append(f"Origin: {origin}")
    if length is _DEFAULT:
        length = len(body)
    if length is not None:
        lines.append(f"Content-Length: {length}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


def exchange(port: int, raw: bytes, *, half_close: bool = False) -> Reply:
    """Send `raw` as it is; read the reply with http.client's parser.

    `half_close` then shuts this side's sending half, as a client that stops
    sending mid-request does: the server reads end-of-file where more was
    promised, and can still write its reply.
    """
    with socket.create_connection(("127.0.0.1", port), timeout=15) as sock:
        sock.sendall(raw)
        if half_close:
            sock.shutdown(socket.SHUT_WR)
        resp = http.client.HTTPResponse(sock, method="POST")
        resp.begin()
        body = resp.read()
        headers = [(k, v) for k, v in resp.getheaders() if k not in ("Server", "Date")]
        return Reply(resp.status, resp.reason, headers, body)


def post(port: int, path: str, payload: Any, **kw: Any) -> Reply:
    """POST `payload` as JSON, with this server's own Host unless told otherwise."""
    return exchange(port, request(port, path, json.dumps(payload).encode(), **kw))


@pytest.fixture
def port():
    srv = web.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


class Service:
    """Stand-ins for the five service calls `do_POST` makes.

    Each records `(name, args, kwargs)` and returns, or raises, what the test
    queued for it in `answers`. It binds its arguments against the real
    function's signature first, so a call the real function would refuse
    raises TypeError here as it would there, and the route answers 500.
    """

    ROUTED = ("confirm", "skip", "whereis", "audit", "apply")

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []
        self.answers: dict[str, Any] = {}
        for name in self.ROUTED:
            signature = inspect.signature(getattr(service, name))
            monkeypatch.setattr(service, name, self._stand_in(name, signature))

    def _stand_in(self, name: str, signature: inspect.Signature):
        def call(*args, **kwargs):
            signature.bind(*args, **kwargs)
            self.calls.append((name, args, kwargs))
            queued = self.answers.get(name)
            if isinstance(queued, BaseException):
                raise queued
            return queued

        return call


@pytest.fixture
def svc(monkeypatch):
    return Service(monkeypatch)


# --- refused before the body is looked at ---------------------------------


def test_a_forged_host_is_refused_whole_before_anything_else(port, svc):
    """A page that DNS-rebinds to 127.0.0.1 reaches this server under its own
    name. It is refused first, ahead of the Origin check, and the refusal
    says why; no service call is made."""
    assert post(port, "/api/skip", {"ref": "r"}, host="evil.example") == answer(
        403, {"error": "unrecognized Host"}
    )
    assert post(
        port, "/api/skip", {"ref": "r"}, host="evil.example", origin="http://evil.example"
    ) == answer(403, {"error": "unrecognized Host"})
    assert svc.calls == []

    # The same request, under this server's own name, goes through.
    assert post(port, "/api/skip", {"ref": "r"}) == OK
    assert svc.calls == [("skip", ("r",), {})]


def test_a_foreign_origin_is_refused_whole_before_any_service_call(port, svc):
    """CSRF: a page the user merely visits can POST here from JavaScript.
    Another site, an opaque origin, another local port and another scheme are
    all foreign. This server's own origin, under either loopback name, is not."""
    for origin in (
        "http://evil.example",
        "null",
        f"http://127.0.0.1:{port + 1}",
        f"https://127.0.0.1:{port}",
    ):
        assert post(port, "/api/skip", {"ref": "r"}, origin=origin) == answer(
            403, {"error": "cross-origin request refused"}
        ), origin
    assert svc.calls == []

    assert post(port, "/api/skip", {"ref": "a"}, origin=f"http://127.0.0.1:{port}") == OK
    assert post(port, "/api/skip", {"ref": "b"}, origin=f"http://localhost:{port}") == OK
    assert svc.calls == [("skip", ("a",), {}), ("skip", ("b",), {})]


# --- reading the body ------------------------------------------------------


def test_an_empty_body_reads_as_an_empty_object(port, svc):
    """`Content-Length: 0` is a legal body of nothing. It reads as `{}`, so
    the request is routed like any other: an unknown path is still the
    router's 404, and a route that needs a field says which one is missing.

    A promised body that never arrives (the client stops sending after the
    headers) reads as nothing too: what is parsed is what arrived, and `{}`
    names nothing that any route can act on."""
    assert exchange(port, request(port, "/api/zzz", length=0)) == NOT_FOUND
    assert exchange(port, request(port, "/api/skip", length=0)) == NO_REF
    assert exchange(port, request(port, "/api/zzz", length=12), half_close=True) == NOT_FOUND
    assert exchange(port, request(port, "/api/skip", length=12), half_close=True) == NO_REF
    assert svc.calls == []

    assert post(port, "/api/skip", {"ref": "r"}) == OK
    assert svc.calls == [("skip", ("r",), {})]


def test_a_body_sent_without_a_content_length_is_not_read(port, svc):
    """RFC 9112 section 6.3: a request with neither Content-Length nor
    Transfer-Encoding has no body. Bytes after its headers are not its body,
    so they are left unread and it is answered as a request with an empty
    one. The same bytes, framed by a Content-Length, are read."""
    ask = json.dumps({"ref": "r"}).encode()

    assert exchange(port, request(port, "/api/zzz", ask, length=None)) == NOT_FOUND
    assert exchange(port, request(port, "/api/skip", ask, length=None)) == NO_REF
    assert svc.calls == []

    assert exchange(port, request(port, "/api/skip", ask)) == OK
    assert svc.calls == [("skip", ("r",), {})]


def test_content_length_is_refused_outside_zero_to_max_body_inclusive(port, svc):
    """A negative length, or one byte past MAX_BODY, is refused before a byte
    of the body is read: the refusal comes back though no body is ever sent.
    MAX_BODY itself is allowed, and a body that long is read whole."""
    for length in (-1, web.MAX_BODY + 1):
        assert exchange(port, request(port, "/api/skip", length=length)) == answer(
            400, {"error": f"invalid Content-Length: {length}"}
        ), length
    assert svc.calls == []

    ask = json.dumps({"ref": "r"}).encode()
    exactly_max = ask + b" " * (web.MAX_BODY - len(ask))  # JSON allows trailing space
    assert len(exactly_max) == web.MAX_BODY
    assert exchange(port, request(port, "/api/skip", exactly_max)) == OK
    assert svc.calls == [("skip", ("r",), {})]


def test_a_body_that_is_not_a_json_object_is_refused_by_name(port, svc):
    """Valid JSON is not enough: the routes read named fields out of it."""
    for body in (b"[1, 2]", b'"ref"', b"null", b"7"):
        assert exchange(port, request(port, "/api/skip", body)) == answer(
            400, {"error": "request body must be a JSON object"}
        ), body
    assert svc.calls == []

    assert post(port, "/api/skip", {"ref": "r"}) == OK
    assert svc.calls == [("skip", ("r",), {})]


# --- what each route hands the service, and what it answers ---------------

CONFIRMED = service.ConfirmResult(
    record=Record(
        sha256="ab" * 32,
        doi="10.5555/stub",
        citation="Stub, A. (2026). A stubbed paper. Journal of Stubs.",
        license_url="https://creativecommons.org/licenses/by/4.0/",
        reuse="reuse-ok-attribution-required",
        retracted=True,
        confirmed=True,
    ),
    path=Path("/library/2026/stub.png"),
)
# What the route answers for CONFIRMED: everything `figcite confirm` prints.
CONFIRMED_REPLY = answer(
    200,
    {
        "ok": True,
        "citation": (
            "RETRACTED — Stub, A. (2026). A stubbed paper. Journal of Stubs. "
            "https://doi.org/10.5555/stub"
        ),
        "retracted": True,
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "reuse": "reuse-ok-attribution-required",
        "path": "/library/2026/stub.png",
        "sha256": "ab" * 32,
    },
)


def test_confirm_hands_over_every_allowed_field_and_answers_what_the_cli_prints(port, svc):
    """`ref` goes positionally, everything else by keyword, each exactly as
    sent. The answer is `_confirm_payload` of what the service returned:
    retraction, licence, reuse, the filed path and its sha256."""
    svc.answers["confirm"] = CONFIRMED
    every_field = {
        "ref": "staged:clip.png",
        "doi": "10.5555/stub",
        "pick": 2,
        "cite": "Stub 2026",
        "own_work": True,
        "adapted_from": "10.5555/upstream",
        "note": "panel b",
    }

    assert post(port, "/api/confirm", every_field) == CONFIRMED_REPLY
    assert post(port, "/api/confirm", {"ref": "filed:" + "cd" * 32}) == CONFIRMED_REPLY
    assert svc.calls == [
        (
            "confirm",
            ("staged:clip.png",),
            {
                "doi": "10.5555/stub",
                "pick": 2,
                "cite": "Stub 2026",
                "own_work": True,
                "adapted_from": "10.5555/upstream",
                "note": "panel b",
            },
        ),
        ("confirm", ("filed:" + "cd" * 32,), {}),
    ]


def test_whereis_and_audit_hand_over_their_one_field_and_answer_the_report_verbatim(port, svc):
    """Each route takes one field and hands it over as the one argument; the
    service's report goes back as it is."""
    svc.answers["whereis"] = {
        "verdict": "could-not-decide",
        "matches": [],
        "reason": "the corpus is empty",
    }
    svc.answers["audit"] = {
        "path": "/decks/talk.pptx",
        "kind": "pptx",
        "pictures": 0,
        "tagged": 0,
        "unconfirmed": 0,
        "untagged_substantive": 0,
        "rows": [],
    }

    assert post(port, "/api/whereis", {"ref": "filed:" + "ef" * 32}) == answer(
        200, svc.answers["whereis"]
    )
    assert post(port, "/api/audit", {"path": "/decks/talk.pptx"}) == answer(
        200, svc.answers["audit"]
    )
    assert svc.calls == [
        ("whereis", ("filed:" + "ef" * 32,), {}),
        ("audit", ("/decks/talk.pptx",), {}),
    ]


def test_apply_hands_over_path_out_and_force_and_answers_the_result_verbatim(port, svc):
    """`out` is passed through as sent, or None when absent; `force` is True
    only when sent true. The deck screen always sends all three fields."""
    svc.answers["apply"] = {"out": "/decks/talk.cited.pptx", "cited": 1, "rows": []}

    for payload in (
        {"path": "/decks/talk.pptx", "out": "/decks/mine.pptx", "force": True},
        {"path": "/decks/talk.pptx"},
        {"path": "/decks/talk.pptx", "out": "", "force": False},
    ):
        assert post(port, "/api/apply", payload) == answer(200, svc.answers["apply"])
    assert svc.calls == [
        ("apply", ("/decks/talk.pptx", "/decks/mine.pptx"), {"force": True}),
        ("apply", ("/decks/talk.pptx", None), {"force": False}),
        ("apply", ("/decks/talk.pptx", ""), {"force": False}),
    ]


class UnplannedFailure(Exception):
    """Stands in for anything the service did not plan to raise."""


def test_a_service_failure_is_answered_by_its_kind(port, svc):
    """The status says whose problem it is: 400 for a request the service
    refused, 409 for a DOI that was only guessed (marked with a `kind` a
    client can test without parsing prose), 500 for anything else, named by
    its type. The message is the service's own, and a KeyError's is its
    repr, quotes included."""
    ask = {"ref": "staged:clip.png", "doi": "10.5555/stub"}
    for raised, expected in (
        (
            KeyError("no pending item 'staged:clip.png'"),
            answer(400, {"error": "\"no pending item 'staged:clip.png'\""}),
        ),
        (
            ValueError("confirm takes at most one of doi=, pick=, cite=, own_work=True (got 2)"),
            answer(
                400,
                {"error": "confirm takes at most one of doi=, pick=, cite=, own_work=True (got 2)"},
            ),
        ),
        (
            service.NotGrounded("that DOI was only guessed; name it explicitly to accept it"),
            answer(
                409,
                {
                    "error": "that DOI was only guessed; name it explicitly to accept it",
                    "kind": "not-grounded",
                },
            ),
        ),
        (
            UnplannedFailure("CrossRef request failed for 10.5555/stub: timed out"),
            answer(
                500,
                {"error": "UnplannedFailure: CrossRef request failed for 10.5555/stub: timed out"},
            ),
        ),
    ):
        svc.answers["confirm"] = raised
        assert post(port, "/api/confirm", ask) == expected, raised

    svc.answers["confirm"] = CONFIRMED
    assert post(port, "/api/confirm", ask) == CONFIRMED_REPLY
    assert svc.calls == [("confirm", ("staged:clip.png",), {"doi": "10.5555/stub"})] * 5


# --- the 409, through the real service -------------------------------------

GUESSED = "10.1234/guessed"


class _CrossRefWork:
    """What `crossref.fetch_work` reads from a `requests` response, no more."""

    status_code = 200

    def raise_for_status(self):
        return None

    def json(self):
        return {
            "message": {
                "DOI": GUESSED,
                "title": ["A paper the history only suggested"],
                "author": [{"family": "Guess", "given": "G."}],
                "issued": {"date-parts": [[2025]]},
                "container-title": ["Journal of Leads"],
            }
        }


def _stage_a_guess(tmp_path, monkeypatch):
    """A capture whose inferred DOI is a lead, not evidence (`grounded` false)."""
    staging = tmp_path / "staging"
    staging.mkdir()
    png = staging / "clip-guess.png"
    Image.new("RGB", (8, 6), (30, 90, 140)).save(png)
    pending = staging / "clip-guess.pending.json"
    pending.write_text(
        json.dumps(
            {
                "png": str(png),
                "capture": {"process": "firefox", "title": "A paper - Mozilla Firefox"},
                "inference": {
                    "kind": "firefox-history",
                    "doi": GUESSED,
                    "grounded": False,
                    "doi_evidence": "nearest Firefox visit; confirm before citing",
                },
            }
        )
    )
    monkeypatch.setattr(service.clipboard, "staging_dirs", lambda: (None, staging))
    return png, pending


def test_a_guessed_doi_is_a_409_until_it_is_named(tmp_path, monkeypatch, port):
    """`{"ref": ...}` alone means "confirm the DOI figcite inferred", which is
    allowed only when that DOI is evidence. For a guess the real
    `service.confirm` raises NotGrounded: the route answers 409 with the
    reason and `kind`, and files nothing. Naming the DOI is the acceptance
    the reason asks for, and it files the capture."""
    png, pending = _stage_a_guess(tmp_path, monkeypatch)
    asked = []

    def crossref_get(url, **kw):
        asked.append(url)
        return _CrossRefWork()

    monkeypatch.setattr(crossref, "throttled_get", crossref_get)
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "crossref-cache")
    staged = (png.read_bytes(), pending.read_text())

    assert post(port, "/api/confirm", {"ref": "staged:clip-guess.png"}) == answer(
        409,
        {
            "error": "that DOI was only guessed; name it explicitly to accept it",
            "kind": "not-grounded",
        },
    )
    assert (png.read_bytes(), pending.read_text()) == staged
    assert store.all_records() == {}
    assert asked == []

    reply = post(port, "/api/confirm", {"ref": "staged:clip-guess.png", "doi": GUESSED})

    # The library holds the filed image and its sidecar, nothing else.
    library = sorted(p for p in store.LIBRARY.rglob("*") if p.is_file())
    [library_file] = [p for p in library if p.suffix == ".png"]
    assert library == [library_file, library_file.with_name(library_file.name + ".figcite.json")]
    assert reply == answer(
        200,
        {
            "ok": True,
            "citation": (
                "Guess, G. (2025). A paper the history only suggested. "
                "Journal of Leads. https://doi.org/10.1234/guessed"
            ),
            "retracted": False,
            "license_url": "",
            "reuse": "unknown-ask-publisher",
            "path": str(library_file),
            "sha256": hashlib.sha256(library_file.read_bytes()).hexdigest(),
        },
    )
    assert asked == [f"https://api.crossref.org/works/{GUESSED}"]
    assert [(r.doi, r.confirmed) for r in store.all_records().values()] == [(GUESSED, True)]
    assert not png.exists() and not pending.exists()
