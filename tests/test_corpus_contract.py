"""`figcite.corpus`, compared whole, function by function (issue #19).

The nightly mutation run left 50 of this module's mutants alive and 7 with no
test at all. Its tests read one or two fields of what each function returns or
writes, over inputs that never reached the branch in question: `build` ran on
flat single-colour images (so its descriptor cache was never written), one
figure per paper (so a second figure's folder already existing was never met),
no `limit`, and no DOI after an early `continue`; `_download` was replaced by
a lambda in every test; `can_compare_dhash` was never handed an empty or
non-hex hash.

Each section below drives one function through its real collaborators where
they are local (SQLite, the file system, OpenCV) and replaces the network at
`requests`' transport adapter, one layer below `requests.get`, so the request
compared is the one that would leave this machine. Nothing leaves: the adapter
answers from a queue, and conftest blocks sockets besides.
"""

from __future__ import annotations

import http
import sqlite3
from typing import Any, NamedTuple

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import corpus, pmc


@pytest.fixture()
def where(tmp_path, monkeypatch):
    """Every corpus location, each in a folder whose parents do not exist yet,
    as on a first run where `~/.local/share/figcite` has never been made. The
    image and descriptor folders are deliberately NOT under the corpus folder:
    each must be made wherever it is configured, not only as a side effect of
    making its neighbour."""
    paths = {
        "CORPUS_DIR": tmp_path / "share" / "figcite" / "corpus",
        "DB_PATH": tmp_path / "share" / "figcite" / "corpus" / "figures.sqlite",
        "IMAGE_DIR": tmp_path / "pictures" / "figcite" / "images",
        "DESCRIPTOR_DIR": tmp_path / "cache" / "figcite" / "descriptors",
    }
    for name, path in paths.items():
        monkeypatch.setattr(corpus, name, path)
    return paths


# ------------------------------------------------------------------ connect

COLUMNS = [
    # (name, type, notnull, default, primary-key position) as PRAGMA reports them
    ("pmcid", "TEXT", 1, None, 1),
    ("doi", "TEXT", 1, None, 0),
    ("label", "TEXT", 1, None, 2),
    ("caption", "TEXT", 1, "''", 0),
    ("licence", "TEXT", 1, "''", 0),
    ("source_url", "TEXT", 1, "''", 0),
    ("dhash", "TEXT", 1, "''", 0),
    ("width", "INTEGER", 1, "0", 0),
    ("height", "INTEGER", 1, "0", 0),
    ("image_path", "TEXT", 1, "''", 0),
]


def _schema(db_path) -> list[tuple]:
    other = sqlite3.connect(db_path)
    try:
        return [tuple(r[1:]) for r in other.execute("PRAGMA table_info(figures)")]
    finally:
        other.close()


def test_connect_makes_every_folder_and_the_table_on_a_first_run(where):
    """A first run has none of the corpus folders, nor their parents.

    `connect` must make the corpus folder and the image folder, each with its
    parents, and the table with its schema. An image folder made without
    `parents` survived, because every test put it inside the corpus folder,
    which had just been made.
    """
    assert not where["CORPUS_DIR"].parent.exists()
    assert not where["IMAGE_DIR"].parent.exists()

    conn = corpus.connect()
    try:
        assert isinstance(conn, sqlite3.Connection)
        assert where["CORPUS_DIR"].is_dir()
        assert where["IMAGE_DIR"].is_dir()
        assert where["DB_PATH"].is_file()
        assert _schema(where["DB_PATH"]) == COLUMNS
        assert corpus.count(conn) == 0
    finally:
        conn.close()


def test_connect_again_opens_the_same_index_without_losing_a_row(where):
    """A second run finds every folder already there; that is not an error,
    and the table it made the first time is the one it opens."""
    first = corpus.connect()
    corpus.upsert(first, _row())
    first.close()

    again = corpus.connect()
    try:
        assert corpus.all_rows(again) == [_row()]
        assert _schema(where["DB_PATH"]) == COLUMNS
    finally:
        again.close()


def _row(**over) -> corpus.FigureRow:
    """A row whose every field differs from every other, so a column read
    into the wrong field cannot compare equal."""
    base = dict(
        pmcid="PMC1",
        doi="10.5555/a",
        label="Figure 1",
        caption="A caption",
        licence="CC BY",
        source_url="https://example.org/f1.png",
        dhash="00ff00ff00ff00ff",
        width=100,
        height=80,
        image_path="PMC1/f1.png",
    )
    base.update(over)
    return corpus.FigureRow(**base)


# ---------------------------------------------------------------- _download


class Sent(NamedTuple):
    """One request, as it would leave this machine."""

    method: str
    url: str
    headers: dict[str, str]
    timeout: Any


class Unexpected(BaseException):
    """A request no test queued a reply for. A BaseException, so `build`'s
    `except Exception` cannot turn it into one paper's failure."""


class Wire:
    """The network, as `requests`' transport adapter meets it: each request is
    recorded as it would go out, then answered with the next queued reply,
    `(status, body bytes)`."""

    def __init__(self) -> None:
        self.sent: list[Sent] = []
        self.replies: list[tuple[int, bytes]] = []

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        self.sent.append(
            Sent(
                request.method or "",
                request.url or "",
                # Field names lower-cased: HTTP reads them case-insensitively
                # (RFC 9110, 5.1), so "user-agent" is the same request.
                {k.lower(): v for k, v in request.headers.items()},
                kwargs.get("timeout"),
            )
        )
        if not self.replies:
            raise Unexpected(f"no reply queued for {request.method} {request.url}")
        status, body = self.replies.pop(0)
        response = requests.Response()
        response.status_code = status
        response.reason = http.HTTPStatus(status).phrase
        response._content = body
        response.url = request.url or ""
        response.request = request
        return response


@pytest.fixture()
def wire(monkeypatch):
    """A network that answers only what the test queued. `pmc._get`'s
    politeness spacing has tests of its own; here it never waits."""
    w = Wire()

    def send(adapter, request, **kwargs):
        return w.send(request, **kwargs)

    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setattr(pmc, "MIN_INTERVAL", 0.0)
    monkeypatch.setattr(pmc, "_last_call", 0.0)
    return w


# What requests itself adds to every GET; the User-Agent is figcite's, not
# requests' own `python-requests/x.y`.
def _headers(user_agent: str) -> dict[str, str]:
    return {
        "user-agent": user_agent,
        "accept-encoding": requests.utils.DEFAULT_ACCEPT_ENCODING,
        "accept": "*/*",
        "connection": "keep-alive",
    }


FIG_URL = "https://pmc-oa-opendata.s3.amazonaws.com/PMC1.1/f1.png"


def test_download_is_one_get_sent_as_figcite_and_answers_the_bytes(wire):
    """One GET of the URL it was handed, identified as figcite (the User-Agent
    NCBI asks scripted clients to send), with pmc's timeout, and the reply's
    bytes exactly. No test drove `_download` at all: a request for no URL,
    with no headers, or with the header's name misspelt survived as "no
    tests"."""
    body = b"\x89PNG\r\n\x1a\n not decoded here, only carried"
    wire.replies.append((200, body))

    assert corpus._download(FIG_URL) == body
    assert wire.sent == [Sent("GET", FIG_URL, _headers(pmc.USER_AGENT), 45)]


def test_download_of_a_missing_figure_raises_rather_than_answering_the_error_page(wire):
    """A 404's body is an error page, not a figure; carried as bytes it would be
    stored and hashed as one. Positive control in the same test: the next
    download, answered, returns its bytes."""
    wire.replies.append((404, b"<Error><Code>NoSuchKey</Code></Error>"))
    with pytest.raises(requests.exceptions.HTTPError) as caught:
        corpus._download(FIG_URL)
    assert caught.value.response.status_code == 404

    wire.replies.append((200, b"figure"))
    assert corpus._download(FIG_URL) == b"figure"
    assert [s.url for s in wire.sent] == [FIG_URL, FIG_URL]


# -------------------------------------------------------- can_compare_dhash


@pytest.mark.parametrize(
    ("dh", "comparable"),
    [
        # The refusals: nothing to read, not hex, or no gradient at all.
        ("", False),
        ("not-a-hash", False),
        ("zzzzzzzzzzzzzzzz", False),
        ("0000000000000000", False),  # a flat fill: no bit set
        ("ffffffffffffffff", False),  # the same degeneracy from the other end
        # And beside them, in the same test, the hashes that carry signal,
        # one bit inside each end of the range.
        ("0000000000000001", True),
        ("7fffffffffffffff", True),
        ("00ff00ff00ff00ff", True),
    ],
)
def test_can_compare_dhash_refuses_a_hash_with_no_signal_and_accepts_one_with_any(dh, comparable):
    """An empty hash and a non-hex one survived as "comparable" because no
    test handed either in; a stored row can carry both (an image that failed
    to hash, a hand-edited audit row)."""
    assert corpus.can_compare_dhash(dh) is comparable
