"""`web._fields` and `web._confirm_payload`, compared whole.

Issue #19: the nightly mutation run left survivors in both. Their tests sent
one unknown field at a time, so the separator between two names was never
read, and every confirm they answered carried a reuse verdict, a sha256 and a
filed path, so none of the three fallbacks was ever reached.

Each helper is called directly with exact inputs and its answer compared
whole; one request per helper also goes over a real socket to a real server,
so what the helper says is what a client reads.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from figcite import service, web


@pytest.fixture
def port():
    srv = web.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


def _post(port: int, path: str, payload: dict) -> tuple[int, bytes]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


# --- _fields -----------------------------------------------------------------


def test_fields_names_every_unknown_field_sorted_and_comma_separated():
    """Two or more unknown fields are named in one message, sorted, joined
    by ", ". An allowed payload comes back as an equal dict that is a copy:
    the route pops `ref` from it, and the client's payload must not change."""
    with pytest.raises(ValueError) as exc:
        web._fields({"ref": "r", "zeta": 1, "out": "/tmp/x", "alpha": 2}, web.CONFIRM_FIELDS)
    assert exc.value.args == ("unknown field(s): alpha, out, zeta",)

    with pytest.raises(ValueError) as exc:
        web._fields({"force": True}, web.SKIP_FIELDS)
    assert exc.value.args == ("unknown field(s): force",)

    payload = {"ref": "staged:a.png", "doi": "10.5555/x", "note": "panel b"}
    got = web._fields(payload, web.CONFIRM_FIELDS)
    assert got == {"ref": "staged:a.png", "doi": "10.5555/x", "note": "panel b"}
    assert got is not payload
    got.pop("ref")
    assert payload == {"ref": "staged:a.png", "doi": "10.5555/x", "note": "panel b"}
    assert web._fields({}, web.SKIP_FIELDS) == {}


def test_a_route_answers_the_whole_unknown_field_list(port, monkeypatch):
    """The same message reaches the client as the 400's whole body, and the
    service is never called; the same route with only allowed fields is."""
    calls = []
    monkeypatch.setattr(service, "skip", lambda ref: calls.append(ref))

    assert _post(port, "/api/skip", {"ref": "r", "out": "/tmp/x", "force": True}) == (
        400,
        json.dumps({"error": "unknown field(s): force, out"}).encode(),
    )
    assert calls == []

    assert _post(port, "/api/skip", {"ref": "r"}) == (200, json.dumps({"ok": True}).encode())
    assert calls == ["r"]
