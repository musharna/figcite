"""Properties of `figcite/web.py`, over generated input.

Each oracle below is written from the rule, not from the code: what JSON type
each wire field takes, which Host and Origin spellings name this server, and
what a reply carries. Hypothesis then looks for an input where the module and
the rule disagree.

- `_fields` answers a payload only when every name is allowed and every value
  has its field's type; otherwise it names the first problem, in sorted order.
- `_host_ok` / `_same_origin` accept exactly this server's own spellings at
  its bound port (and the bare names on port 80), Host in any case, and
  nothing else.
- `_json_reply` round-trips whatever JSON it is handed.
- `_confirm_payload` carries every field `figcite confirm` prints.
- Over a real socket, no request body, whatever its shape, is answered 500
  while the service accepts its call; and what reaches the service has the
  types the route checked.

And `serve()`: only a busy port is dressed as a message; any other bind
failure propagates as it was raised.
"""

from __future__ import annotations

import errno
import http.client
import inspect
import json
import socket
import threading
from email.message import Message
from pathlib import Path

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from figcite import service, web
from figcite.provenance import Record

FAST = settings(
    max_examples=200,
    derandomize=True,
    database=None,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
SOCKET = settings(FAST, max_examples=60)

ROUTES = {
    "/api/confirm": web.CONFIRM_FIELDS,
    "/api/skip": web.SKIP_FIELDS,
    "/api/whereis": web.WHEREIS_FIELDS,
    "/api/audit": web.AUDIT_FIELDS,
    "/api/apply": web.APPLY_FIELDS,
}
ALL_NAMES = sorted(set().union(*ROUTES.values()))

# The rule, restated independently of `_WIRE_TYPES`: which JSON kinds each
# field takes. "integer" is a JSON number with no fraction, never a boolean.
ACCEPTS = {
    "ref": {"string"},
    "path": {"string"},
    "out": {"string", "null"},
    "doi": {"string", "null"},
    "cite": {"string", "null"},
    "adapted_from": {"string", "null"},
    "note": {"string", "null"},
    "own_work": {"boolean", "null"},
    "force": {"boolean", "null"},
    "pick": {"integer", "null"},
}
SAYS = {
    "ref": "a string",
    "path": "a string",
    "out": "a string",
    "doi": "a string",
    "cite": "a string",
    "adapted_from": "a string",
    "note": "a string",
    "own_work": "true or false",
    "force": "true or false",
    "pick": "a whole number",
}


def json_kind(v) -> str:
    if v is None:
        return "null"
    if v is True or v is False:
        return "boolean"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "fraction"
    if isinstance(v, str):
        return "string"
    return "array" if isinstance(v, list) else "object"


PRINTED_KIND = {"integer": "number", "fraction": "number"}

json_scalars = (
    st.none()
    | st.booleans()
    | st.integers(-(2**70), 2**70)
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(max_size=12)
)
json_values = st.recursive(
    json_scalars,
    lambda inner: (
        st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=5), inner, max_size=3)
    ),
    max_leaves=8,
)
field_names = st.sampled_from(ALL_NAMES) | st.text(max_size=8)
payloads = st.dictionaries(field_names, json_values, max_size=5)


def expected_problem(payload: dict, allowed: set) -> str | None:
    unknown = sorted(set(payload) - allowed)
    if unknown:
        return "unknown field(s): " + ", ".join(unknown)
    for name in sorted(payload):
        kind = json_kind(payload[name])
        if kind not in ACCEPTS[name]:
            return f"field {name!r} must be {SAYS[name]}, not {PRINTED_KIND.get(kind, kind)}"
    return None


# --- _fields -----------------------------------------------------------------


def test_every_allowlisted_name_has_a_wire_type_and_no_type_is_orphaned():
    assert set(web._WIRE_TYPES) == set(ALL_NAMES) == set(ACCEPTS)


@FAST
@example(payload={"force": "false"}, route="/api/apply")
@example(payload={"pick": True, "ref": "r"}, route="/api/confirm")
@example(payload={"pick": 2**64, "ref": "r"}, route="/api/confirm")
@given(payloads, st.sampled_from(sorted(ROUTES)))
def test_fields_answers_a_payload_exactly_when_the_rule_does(payload, route):
    allowed = ROUTES[route]
    problem = expected_problem(payload, allowed)
    if problem is None:
        got = web._fields(payload, allowed)
        assert got == payload
        assert got is not payload
    else:
        with pytest.raises(ValueError) as exc:
            web._fields(payload, allowed)
        assert exc.value.args == (problem,)


# --- Host and Origin -----------------------------------------------------------


@pytest.fixture(scope="module")
def bound_server():
    srv = web.make_server(0)
    yield srv
    srv.server_close()


def handler_for(srv, headers: dict[str, str]) -> web._Handler:
    """A handler as `BaseHTTPRequestHandler` leaves it once headers are read."""
    h = web._Handler.__new__(web._Handler)
    h.server = srv
    msg = Message()
    for k, v in headers.items():
        msg[k] = v
    h.headers = msg
    return h


def own_spellings(port: int) -> set[str]:
    names = {"127.0.0.1", "localhost"}
    with_port = {f"{n}:{port}" for n in names}
    return with_port | names if port == 80 else with_port


def case_mixed(s: str, flips: list[bool]) -> str:
    return "".join(c.upper() if f else c for c, f in zip(s, flips + [False] * len(s)))


hosts = (
    st.sampled_from(["127.0.0.1", "localhost", "LOCALHOST", "evil.example", "127.0.0.2", ""])
    | st.text(max_size=20)
).flatmap(
    lambda name: st.one_of(
        st.just(name),
        st.integers(0, 65535).map(lambda p: f"{name}:{p}"),
    )
)


@FAST
@example(port=80, host="127.0.0.1")
@example(port=80, host="localhost:80")
@example(port=8765, host="localhost")
@given(st.sampled_from([80, 8080, 8765]) | st.integers(1, 65535), hosts)
def test_host_ok_accepts_exactly_this_servers_spellings(bound_server, monkeypatch, port, host):
    monkeypatch.setattr(bound_server, "server_port", port)
    accepted = host.lower() in own_spellings(port)
    assert handler_for(bound_server, {"Host": host})._host_ok() is accepted


@FAST
@given(st.sampled_from([80, 8765]) | st.integers(1, 65535), st.lists(st.booleans(), max_size=15))
def test_host_is_matched_in_any_case(bound_server, monkeypatch, port, flips):
    monkeypatch.setattr(bound_server, "server_port", port)
    for spelling in own_spellings(port):
        h = handler_for(bound_server, {"Host": case_mixed(spelling, flips)})
        assert h._host_ok()


origins = st.one_of(
    st.none(),
    st.sampled_from(["null", "", "http://evil.example", "https://127.0.0.1", "http://127.0.0.1"]),
    st.builds(
        lambda scheme, name, port: f"{scheme}://{name}{port}",
        st.sampled_from(["http", "https", "HTTP"]),
        st.sampled_from(["127.0.0.1", "localhost", "LOCALHOST", "evil.example"]),
        st.sampled_from(["", ":80", ":8765"]) | st.integers(0, 65535).map(lambda p: f":{p}"),
    ),
)


@FAST
@given(st.sampled_from([80, 8765]) | st.integers(1, 65535), origins)
def test_same_origin_accepts_no_origin_or_exactly_this_servers_own(
    bound_server, monkeypatch, port, origin
):
    monkeypatch.setattr(bound_server, "server_port", port)
    headers = {} if origin is None else {"Origin": origin}
    accepted = origin is None or origin in {f"http://{h}" for h in own_spellings(port)}
    assert handler_for(bound_server, headers)._same_origin() is accepted


# --- replies -----------------------------------------------------------------


@FAST
@given(json_values, st.sampled_from([200, 400, 403, 404, 409, 410, 500]))
def test_json_reply_round_trips_what_it_is_handed(obj, status):
    got_status, content_type, body, extra = web._json_reply(obj, status)
    assert (got_status, content_type, extra) == (status, "application/json", ())
    assert json.loads(body) == obj
    body.decode("ascii")  # json.dumps escapes non-ASCII: the body is 7-bit clean


@FAST
@given(
    # The types `Record` itself enforces; each empty value is a fallback.
    retracted=st.booleans(),
    license_url=st.none() | st.text(max_size=10),
    reuse=st.text(max_size=10),
    sha256=st.text(max_size=10),
    path=st.none() | st.text(min_size=1, max_size=10).map(Path),
)
def test_confirm_payload_carries_every_field_the_cli_prints(
    retracted, license_url, reuse, sha256, path
):
    rec = Record(
        sha256=sha256,
        doi="10.5555/x",
        citation="A. (2026). T.",
        license_url=license_url,
        reuse=reuse,
        retracted=retracted,
    )
    assert web._confirm_payload(service.ConfirmResult(record=rec, path=path)) == {
        "ok": True,
        "citation": rec.display(),
        "retracted": bool(retracted),
        "license_url": license_url or "",
        "reuse": reuse or "unknown",
        "path": str(path) if path else "",
        "sha256": sha256 or "",
    }


# --- over a real socket --------------------------------------------------------

CONFIRMED = service.ConfirmResult(
    record=Record(sha256="ab" * 32, doi="10.5555/x", citation="A. (2026). T.", confirmed=True),
    path=None,
)


@pytest.fixture(scope="module")
def stubbed_server():
    """A real server whose five service calls are stand-ins that bind their
    arguments against the real signatures and record them."""
    calls: list[tuple[str, tuple, dict]] = []
    answers = {"confirm": CONFIRMED}
    with pytest.MonkeyPatch.context() as mp:
        for name in ("confirm", "skip", "whereis", "audit", "apply"):
            sig = inspect.signature(getattr(service, name))

            def stand_in(*a, _name=name, _sig=sig, **kw):
                _sig.bind(*a, **kw)
                calls.append((_name, a, kw))
                return answers.get(_name, {"ok": True})

            mp.setattr(service, name, stand_in)
        srv = web.make_server(0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            yield srv.server_address[1], calls
        finally:
            srv.shutdown()
            srv.server_close()


def post_raw(port: int, path: str, body: bytes) -> tuple[int, bytes]:
    head = (
        f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    ).encode()
    with socket.create_connection(("127.0.0.1", port), timeout=30) as sock:
        sock.sendall(head + body)
        resp = http.client.HTTPResponse(sock, method="POST")
        resp.begin()
        return resp.status, resp.read()


REQUIRED = {"/api/confirm": "ref", "/api/skip": "ref", "/api/whereis": "ref", "/api/audit": "path", "/api/apply": "path"}  # fmt: skip


@SOCKET
@example(route="/api/apply", payload={"path": "d.pptx", "force": "false"})
@example(route="/api/confirm", payload={"ref": "r", "own_work": "false"})
@given(st.sampled_from(sorted(ROUTES)), payloads)
def test_a_json_object_is_answered_by_the_rule_and_never_500(stubbed_server, route, payload):
    """With a service that accepts every call, a JSON object body is a 200
    exactly when the rule allows it and names the route's target; otherwise
    a 400 naming the problem. A 200 hands the service only checked values."""
    port, calls = stubbed_server
    calls.clear()
    status, body = post_raw(port, route, json.dumps(payload).encode())
    problem = expected_problem(payload, ROUTES[route])
    if problem is None and REQUIRED[route] in payload:
        assert status == 200, body
        [(_, args, kwargs)] = calls
        for name, value in [(REQUIRED[route], args[0]), *kwargs.items()]:
            if name in ACCEPTS:
                assert json_kind(value) in ACCEPTS[name], (name, value)
    elif problem is None:
        assert (status, json.loads(body)) == (400, {"error": repr(REQUIRED[route])})
        assert calls == []
    else:
        assert (status, json.loads(body)) == (400, {"error": problem})
        assert calls == []


@SOCKET
@example(body=b"[" * 50_000)
@example(body=b"\xff\xfe")
@given(st.binary(max_size=64) | st.text(max_size=64).map(str.encode))
def test_any_body_bytes_are_answered_without_a_500(stubbed_server, body):
    port, _ = stubbed_server
    for route in ("/api/skip", "/api/nowhere"):
        status, reply = post_raw(port, route, body)
        assert status in (200, 400, 404), (route, body, reply)
        assert "error" in json.loads(reply) or status == 200


# --- serve -------------------------------------------------------------------


@pytest.mark.parametrize("code", [errno.EACCES, errno.EADDRNOTAVAIL, None])
def test_serve_raises_any_bind_failure_but_a_busy_port_as_it_was_raised(monkeypatch, capsys, code):
    """Only EADDRINUSE becomes the "already in use" message and exit 2; a
    permission error is not a busy port and propagates unchanged, saying
    nothing on the way. The busy port, in the same test, still gets its
    message."""
    failure = OSError(code, "refused") if code is not None else OSError("no errno at all")

    def refuse(port):
        raise failure

    monkeypatch.setattr(web, "make_server", refuse)
    with pytest.raises(OSError) as exc:
        web.serve(port=80)
    assert exc.value is failure
    assert capsys.readouterr() == ("", "")

    busy = OSError(errno.EADDRINUSE, "Address already in use")
    monkeypatch.setattr(web, "make_server", lambda port: (_ for _ in ()).throw(busy))
    assert web.serve(port=80) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith("figcite ui: port 80 is already in use.\n")
