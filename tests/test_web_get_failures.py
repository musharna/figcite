"""Every GET gets an HTTP answer, including the ones that fail.

`do_POST` has answered every failure since round-2 finding I1 ("dropped the
connection with no HTTP response at all -- strictly worse than the bare 500").
`do_GET` caught only the two exceptions `service.thumbnail` documents, so
anything else closed the socket with nothing sent:

- a staged capture the watcher was killed while writing. `list_pending` lists
  a `clip-*.png` with no pending.json on purpose ("the watcher died mid-run"),
  and Pillow raises OSError for a PNG cut off mid-stream and
  UnidentifiedImageError for a zero-byte one;
- `/api/pending` where the staging folder cannot be found (`figcite ui` run
  outside WSL), which raises RuntimeError naming the cause.

The card's image simply broke, and the page's list request failed with no
reason. Found by the Hypothesis pass in `tests/test_property_fuzz.py`.
Driven over a real socket, since "no response" is the defect.
"""

from __future__ import annotations

import io
import json
import socket
import threading
from contextlib import contextmanager

from PIL import Image

from figcite import service, web


@contextmanager
def _serving():
    srv = web.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()


def _get(port, path):
    """(status line, JSON or raw body), read off the socket: b"" if nothing came."""
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(
            f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode()
        )
        chunks = []
        try:
            while chunk := s.recv(65536):
                chunks.append(chunk)
        except ConnectionResetError:
            pass
    head, _, body = b"".join(chunks).partition(b"\r\n\r\n")
    status = head.split(b"\r\n", 1)[0].decode()
    if b"application/json" in head:
        return status, json.loads(body)
    return status, body


def _png_bytes():
    im = Image.new("RGB", (300, 200))
    for x in range(0, 300, 3):
        for y in range(0, 200, 3):
            im.putpixel((x, y), ((x * 7) % 256, (y * 13) % 256, (x + y) % 256))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _stage(tmp_path, monkeypatch):
    """Three unenriched captures: whole, cut off half-way, and empty."""
    staging = tmp_path / "staging"
    staging.mkdir()
    blob = _png_bytes()
    (staging / "clip-whole.png").write_bytes(blob)
    (staging / "clip-cut.png").write_bytes(blob[: len(blob) // 2])
    (staging / "clip-empty.png").write_bytes(b"")
    monkeypatch.setattr(service.clipboard, "staging_dirs", lambda: (None, staging))


def test_a_capture_cut_off_mid_write_is_answered_with_the_reason(tmp_path, monkeypatch):
    _stage(tmp_path, monkeypatch)
    with _serving() as port:
        status, body = _get(port, "/api/thumb?ref=staged:clip-cut.png")
    assert status == "HTTP/1.0 500 Internal Server Error"
    assert body == {"error": "OSError: image file is truncated"}


def test_an_empty_capture_is_answered_with_the_reason(tmp_path, monkeypatch):
    _stage(tmp_path, monkeypatch)
    with _serving() as port:
        status, body = _get(port, "/api/thumb?ref=staged:clip-empty.png")
    assert status == "HTTP/1.0 500 Internal Server Error"
    path = tmp_path / "staging" / "clip-empty.png"
    assert body == {"error": f"UnidentifiedImageError: cannot identify image file '{path}'"}


def test_the_whole_capture_beside_them_still_comes_back_as_an_image(tmp_path, monkeypatch):
    """Positive control, from the same staging folder."""
    _stage(tmp_path, monkeypatch)
    with _serving() as port:
        status, body = _get(port, "/api/thumb?ref=staged:clip-whole.png")
        unknown_status, unknown = _get(port, "/api/thumb?ref=staged:clip-none.png")
    assert status == "HTTP/1.0 200 OK"
    assert Image.open(io.BytesIO(body)).size == (300, 200)
    # The documented failures keep their own answers.
    assert (unknown_status, unknown) == ("HTTP/1.0 404 Not Found", {"error": "unknown ref"})


def test_a_pending_list_that_cannot_be_read_is_answered_with_the_reason(monkeypatch):
    def no_staging():
        raise RuntimeError("could not read $env:USERPROFILE via powershell.exe")

    monkeypatch.setattr(service.clipboard, "staging_dirs", no_staging)
    with _serving() as port:
        status, body = _get(port, "/api/pending")
    assert status == "HTTP/1.0 500 Internal Server Error"
    assert body == {"error": "RuntimeError: could not read $env:USERPROFILE via powershell.exe"}
