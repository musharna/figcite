"""A wire field's JSON type is checked where it enters, not left to truthiness.

`_fields` allowlisted the NAMES a route accepts and passed every value through
as JSON decoded it. Two of those fields are flags, and the code behind them
asks only whether they are truthy:

- `/api/apply` handed the service `force=bool(fields.get("force"))`, and
  `bool("false")` is True. `{"force": "false"}` overwrote an existing output
  file the client had just said not to overwrite.
- `service.confirm` counts `bool(own_work)` and files `cite="This work"` when
  it holds. `{"own_work": "false"}` filed somebody else's figure as the
  user's own work, without a lookup, and deleted the capture's pending record.

And one index: `pick` is a candidate's position, and `True` is the int 1 to
Python, so `{"pick": true}` filed the second candidate's DOI.

Everything here runs the real service: a real .pptx written by python-pptx
for apply, a real staged capture for confirm. CrossRef is the only stand-in,
and conftest blocks every socket that is not loopback besides. Every refusal
is paired, in the same test and to the same server, with the request that
legitimately succeeds.
"""

from __future__ import annotations

import http.client
import json
import socket
import threading
from typing import Any

import pytest
from PIL import Image
from pptx import Presentation

from figcite import crossref, service, store, web


@pytest.fixture
def port():
    srv = web.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


def post_raw(port: int, path: str, body: bytes) -> tuple[int, Any]:
    """POST `body` as it is, framed by its own length; the status and JSON back."""
    head = (
        f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        f"Content-Type: application/json\r\nConnection: close\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    ).encode()
    with socket.create_connection(("127.0.0.1", port), timeout=30) as sock:
        sock.sendall(head + body)
        resp = http.client.HTTPResponse(sock, method="POST")
        resp.begin()
        return resp.status, json.loads(resp.read())


def post(port: int, path: str, payload: Any) -> tuple[int, Any]:
    return post_raw(port, path, json.dumps(payload).encode())


# --- /api/apply: force ------------------------------------------------------


def test_apply_refuses_a_force_that_is_not_a_boolean_and_overwrites_nothing(tmp_path, port):
    """`"false"`, `"0"`, `0` and `1` are refused by name, and the existing
    output is left byte for byte. A JSON `true` still overwrites it, and an
    absent `force` still refuses to."""
    deck = tmp_path / "talk.pptx"
    Presentation().save(deck)
    out = tmp_path / "talk.cited.pptx"
    out.write_bytes(b"the user's own earlier output")

    for force, json_type in (("false", "string"), ("0", "string"), (0, "number"), (1, "number")):
        status, body = post(
            port, "/api/apply", {"path": str(deck), "out": str(out), "force": force}
        )
        assert (status, body) == (
            400,
            {"error": f"field 'force' must be true or false, not {json_type}"},
        ), force
        assert out.read_bytes() == b"the user's own earlier output", force

    status, body = post(port, "/api/apply", {"path": str(deck), "out": str(out)})
    assert (status, body) == (
        400,
        {"error": f"{out} already exists; pass force=True to overwrite it"},
    )
    assert out.read_bytes() == b"the user's own earlier output"

    status, body = post(port, "/api/apply", {"path": str(deck), "out": str(out), "force": True})
    assert status == 200, body
    assert body["out"] == str(out)
    assert out.read_bytes()[:2] == b"PK"  # now a real .pptx (a zip), written by apply


# --- /api/confirm: own_work and pick ---------------------------------------

GUESSED = "10.1234/guessed"
CANDIDATES = ("10.5555/first", "10.5555/second", "10.5555/third")


class _Work:
    """The parts of a `requests` response `crossref.fetch_work` reads."""

    status_code = 200

    def __init__(self, doi: str) -> None:
        self.doi = doi

    def raise_for_status(self):
        return None

    def json(self):
        return {
            "message": {
                "DOI": self.doi,
                "title": [f"Paper {self.doi}"],
                "author": [{"family": "Stub", "given": "A."}],
                "issued": {"date-parts": [[2025]]},
                "container-title": ["Journal of Stubs"],
            }
        }


@pytest.fixture
def crossref_asked(tmp_path, monkeypatch):
    asked: list[str] = []

    def get(url, **kw):
        asked.append(url)
        return _Work(url.rsplit("/works/", 1)[1])

    monkeypatch.setattr(crossref, "throttled_get", get)
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "crossref-cache")
    return asked


@pytest.fixture
def staged(tmp_path, monkeypatch):
    """One capture with a guessed DOI and three candidates; its two files."""
    monkeypatch.setattr(store, "MANIFEST", tmp_path / "manifest.jsonl")
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)
    monkeypatch.setattr(store, "LIBRARY", tmp_path / "library")
    staging = tmp_path / "staging"
    staging.mkdir()
    png = staging / "clip-wire.png"
    Image.new("RGB", (8, 6), (30, 90, 140)).save(png)
    pending = staging / "clip-wire.pending.json"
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
                    "candidates": [{"doi": d, "title": d} for d in CANDIDATES],
                },
            }
        )
    )
    monkeypatch.setattr(service.clipboard, "staging_dirs", lambda: (None, staging))
    return png, pending


REF = "staged:clip-wire.png"


def _untouched(staged) -> tuple[bytes, str]:
    png, pending = staged
    return png.read_bytes(), pending.read_text()


def test_confirm_refuses_an_own_work_that_is_not_a_boolean_and_files_nothing(
    staged, crossref_asked, port
):
    """`{"own_work": "false"}` used to file the capture as "This work". It is
    refused by name; the capture stays staged and the manifest empty. The
    button's own `{"own_work": true}` files it as the user's work."""
    before = _untouched(staged)

    for own_work, json_type in (("false", "string"), (0, "number"), ([], "array")):
        status, body = post(port, "/api/confirm", {"ref": REF, "own_work": own_work})
        assert (status, body) == (
            400,
            {"error": f"field 'own_work' must be true or false, not {json_type}"},
        ), own_work
        assert _untouched(staged) == before
        assert store.all_records() == {}

    status, body = post(port, "/api/confirm", {"ref": REF, "own_work": True})
    assert status == 200, body
    [rec] = store.all_records().values()
    assert rec.citation == "This work"
    assert rec.doi is None
    assert crossref_asked == []


def test_confirm_refuses_a_boolean_pick_and_files_the_candidate_an_integer_names(
    staged, crossref_asked, port
):
    """`true` is not a candidate's position, though Python reads it as 1. It
    is refused, as are a string and a fraction; nothing is filed and CrossRef
    is never asked. `{"pick": 1}`, what the page sends for the second radio
    button, files the second candidate."""
    before = _untouched(staged)

    for pick, json_type in (
        (True, "boolean"),
        (False, "boolean"),
        ("1", "string"),
        (1.0, "number"),
    ):
        status, body = post(port, "/api/confirm", {"ref": REF, "pick": pick})
        assert (status, body) == (
            400,
            {"error": f"field 'pick' must be a whole number, not {json_type}"},
        ), pick
        assert _untouched(staged) == before
    assert store.all_records() == {}
    assert crossref_asked == []

    status, body = post(port, "/api/confirm", {"ref": REF, "pick": 1})
    assert status == 200, body
    [rec] = store.all_records().values()
    assert rec.doi == CANDIDATES[1]


# --- text fields -----------------------------------------------------------


class _Recorder:
    """Stand-ins for the service calls `do_POST` makes; records what reached them."""

    def __init__(self, monkeypatch):
        self.calls: list[tuple[str, tuple, dict]] = []
        for name in ("confirm", "skip", "whereis", "audit", "apply"):
            monkeypatch.setattr(service, name, self._stand_in(name))

    def _stand_in(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            if name == "confirm":
                raise KeyError("stand-in: no pending item")
            return {"ok": True}

        return call


@pytest.mark.parametrize(
    ("route", "payload", "field", "expected"),
    [
        ("/api/skip", {"ref": 7}, "ref", "a string"),
        ("/api/skip", {"ref": None}, "ref", "a string"),
        ("/api/whereis", {"ref": ["staged:a.png"]}, "ref", "a string"),
        ("/api/audit", {"path": None}, "path", "a string"),
        ("/api/audit", {"path": {"p": 1}}, "path", "a string"),
        ("/api/apply", {"path": 3}, "path", "a string"),
        ("/api/apply", {"path": "/d/t.pptx", "out": 5}, "out", "a string"),
        ("/api/confirm", {"ref": 7}, "ref", "a string"),
        ("/api/confirm", {"ref": "r", "doi": 10.1}, "doi", "a string"),
        ("/api/confirm", {"ref": "r", "cite": ["x"]}, "cite", "a string"),
        ("/api/confirm", {"ref": "r", "adapted_from": True}, "adapted_from", "a string"),
        ("/api/confirm", {"ref": "r", "note": {}}, "note", "a string"),
    ],
)
def test_a_text_field_of_another_type_is_refused_before_the_service_is_called(
    port, monkeypatch, route, payload, field, expected
):
    """These used to reach the service as they came: `Path(3)` and `Path(None)`
    raised TypeError, which the route answered as a 500, the server's fault,
    and `skip(7)` queued a ref no item can ever have. Each is a 400 naming the
    field, and the service is not called. The same route with a string is."""
    svc = _Recorder(monkeypatch)
    json_type = {int: "number", float: "number", bool: "boolean", type(None): "null",
                 list: "array", dict: "object"}[type(payload[field])]  # fmt: skip

    status, body = post(port, route, payload)
    assert (status, body) == (
        400,
        {"error": f"field {field!r} must be {expected}, not {json_type}"},
    )
    assert svc.calls == []

    good = {**payload, field: "text"}
    status, body = post(port, route, good)
    assert status in (200, 400), body  # confirm's stand-in refuses the ref itself
    assert len(svc.calls) == 1
    assert svc.calls[0][0] == route.rsplit("/", 1)[1]


def test_optional_fields_sent_as_null_mean_absent(port, monkeypatch):
    """The service's own defaults for these are None, and a client that
    serialises an unset field as null means "not given". That still works:
    each null reaches the service as None, as it did before."""
    svc = _Recorder(monkeypatch)
    nulls = {"doi": None, "pick": None, "cite": None, "adapted_from": None, "note": None}
    status, _ = post(port, "/api/confirm", {"ref": "r", **nulls, "own_work": False})
    assert status == 400  # the stand-in's KeyError: it was reached
    status, _ = post(port, "/api/apply", {"path": "/d/t.pptx", "out": None, "force": False})
    assert status == 200
    assert svc.calls == [
        ("confirm", ("r",), {**nulls, "own_work": False}),
        ("apply", ("/d/t.pptx", None), {"force": False}),
    ]
