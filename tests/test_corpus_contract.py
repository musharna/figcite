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
import inspect
import io
import random
import sqlite3
from pathlib import Path
from typing import Any, NamedTuple

import pytest
import requests
from PIL import Image, ImageDraw
from requests.adapters import HTTPAdapter

from figcite import corpus, match, pmc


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


# -------------------------------------------------------- write_descriptors

needs_cv2 = pytest.mark.skipif(not match.opencv_available(), reason="opencv not installed")


def _textured(seed: int, size: tuple[int, int] = (480, 480), shapes: int = 300) -> Image.Image:
    """Enough edges that ORB finds more keypoints than its default cap of 500
    keeps, so a detector built without figcite's own cap is visibly another."""
    rnd = random.Random(seed)
    im = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(im)
    for _ in range(shapes):
        x, y = rnd.randrange(size[0] - 30), rnd.randrange(size[1] - 30)
        w, h = rnd.randrange(6, 30), rnd.randrange(6, 30)
        col = (rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
        (d.rectangle if rnd.random() < 0.5 else d.ellipse)([x, y, x + w, y + h], fill=col)
    return im


def _png(img: Image.Image) -> bytes:
    b = io.BytesIO()
    img.save(b, "PNG")
    return b.getvalue()


def _orb(blob: bytes):
    """What a query computes for the same bytes, the reference the cache must equal."""
    import cv2

    return cv2.ORB.create(nfeatures=match.ORB_FEATURES).detectAndCompute(match._decode(blob), None)


@needs_cv2
def test_write_descriptors_caches_exactly_what_a_query_would_compute(where):
    """The file holds two arrays, `desc` and `pts`, equal to what `match`
    computes from the same bytes with the same keypoint cap, and the points
    as float32 pairs. A detector built with OpenCV's default cap (500) and
    points stored as float64 both survived: no test looked inside the file."""
    import numpy as np

    blob = _png(_textured(1))
    kp, desc = _orb(blob)
    assert len(kp) > 500, "premise: more keypoints than ORB's default cap keeps"

    assert corpus.write_descriptors("PMC1/f1.png", blob) is True

    path = where["DESCRIPTOR_DIR"] / "PMC1" / "f1.png.npz"
    assert corpus.descriptor_path("PMC1/f1.png") == path
    assert sorted(p.relative_to(where["DESCRIPTOR_DIR"]) for p in _files(where)) == [
        Path("PMC1/f1.png.npz")
    ]
    with np.load(path) as z:
        assert sorted(z.files) == ["desc", "pts"]
        assert z["desc"].dtype == np.uint8
        assert np.array_equal(z["desc"], desc)
        assert z["pts"].dtype == np.float32
        assert z["pts"].shape == (len(kp), 2)
        assert np.array_equal(z["pts"], np.asarray([k.pt for k in kp], dtype=np.float32))


@needs_cv2
def test_a_second_figure_of_the_same_paper_is_cached_beside_the_first(where):
    """The paper's folder already exists the second time; that is not an error."""
    assert corpus.write_descriptors("PMC1/f1.png", _png(_textured(1))) is True
    assert corpus.write_descriptors("PMC1/f2.png", _png(_textured(2))) is True
    assert sorted(p.name for p in _files(where)) == ["f1.png.npz", "f2.png.npz"]


@needs_cv2
def test_bytes_that_are_not_an_image_cache_nothing_and_say_so(where):
    """Undecodable bytes are "could not look", reported False with no file,
    not True with no file. Positive control in the same test: an image
    written next to it is cached and reported True."""
    assert corpus.write_descriptors("PMC1/broken.png", b"<html>Not Found</html>") is False
    assert _files(where) == []

    assert corpus.write_descriptors("PMC1/f1.png", _png(_textured(1))) is True
    assert [p.name for p in _files(where)] == ["f1.png.npz"]


def _files(where) -> list[Path]:
    root = where["DESCRIPTOR_DIR"]
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


# -------------------------------------------------------------------- build


# Taken at import, before any test patches them, so a second set of
# stand-ins in one test still binds to the real signatures.
_REAL_PMC = {n: getattr(pmc, n) for n in ("lookup_dois", "figures_of", "image_urls", "licence_of")}


class Pmc:
    """Stand-ins for the four `pmc` calls `build` makes, each bound to the
    real function's signature (so a call the real one would refuse fails
    here too) and logged with every argument it was handed."""

    def __init__(self, monkeypatch, lookup, figures, urls, licences):
        self.calls: list[tuple[str, dict[str, Any]]] = []
        answers = {
            "lookup_dois": lambda dois, batch: lookup(dois),
            "figures_of": lambda pmcid: figures[pmcid](),
            "image_urls": lambda pmcid: urls[pmcid],
            "licence_of": lambda pmcid: licences[pmcid],
        }
        for name, answer in answers.items():
            monkeypatch.setattr(pmc, name, self._stand_in(_REAL_PMC[name], answer))

    def _stand_in(self, real, answer):
        sig = inspect.signature(real)

        def stand_in(*args, **kwargs):
            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()
            self.calls.append((real.__name__, dict(bound.arguments)))
            return answer(**bound.arguments)

        return stand_in


def _raise(exc: BaseException):
    def go(*_args):
        raise exc

    return go


def _url(key: str) -> str:
    return f"https://pmc-oa-opendata.s3.amazonaws.com/{key}"


# Three figures, each a different size and texture, so a width read as a
# height, or one figure's bytes stored under another's name, cannot compare
# equal; textured, so each has descriptors to cache.
BLOB_F1 = _png(_textured(11, (320, 240), 120))
BLOB_F3 = _png(_textured(13, (200, 280), 120))
BLOB_G1 = _png(_textured(17, (256, 256), 120))


def _rec(doi, pmcid, oa):
    # As `lookup_dois` builds them: the DOI lower-cased.
    return pmc.PmcRecord(
        doi=doi, pmcid=pmcid, title=f"Title of {doi}", year="2024", is_open_access=oa
    )


def _stored(where) -> dict[str, bytes]:
    root = where["IMAGE_DIR"]
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _rows_in_a_fresh_connection(where) -> list[corpus.FigureRow]:
    """Read back through a connection of its own, so a row `build` wrote but
    never committed is not there to be read."""
    other = sqlite3.connect(where["DB_PATH"])
    try:
        cur = other.execute(f"SELECT {','.join(corpus._COLS)} FROM figures ORDER BY pmcid, label")  # nosec B608 - _COLS is the module's constant column list
        return [corpus.FigureRow(*r) for r in cur.fetchall()]
    finally:
        other.close()


ALL_ROUTES = [
    "10.1/Unreach",  # the lookup could not ask about it
    "10.1/Ghost",  # asked; Europe PMC has never heard of it
    "10.1/NoCopy",  # known, but no PMC copy
    "10.1/Closed",  # a PMC copy, not open access
    "10.1/OA",  # indexed: three figures, the middle one has no image URL
    "10.1/Broken",  # open access, but its full text will not parse
    "10.1/Second",  # indexed after a failure
]


@pytest.fixture()
def every_route(where, wire, monkeypatch):
    stub = Pmc(
        monkeypatch,
        lookup=lambda dois: pmc.Lookup(
            records=[
                _rec("10.1/nocopy", "", False),
                _rec("10.1/closed", "PMC2", False),
                _rec("10.1/oa", "PMC1", True),
                _rec("10.1/broken", "PMC3", True),
                _rec("10.1/second", "PMC4", True),
            ],
            unreachable={"10.1/unreach": "lookup did not complete: 504 Server Error"},
        ),
        figures={
            "PMC1": lambda: [
                pmc.FigureRef("Figure 1", "f1.png", "Figure 1. Badgers at dusk."),
                pmc.FigureRef("Figure 2", "f2.png", "Figure 2. Not in the bucket."),
                pmc.FigureRef("Figure 3", "f3.png", "Figure 3. Setts by season."),
            ],
            "PMC3": _raise(RuntimeError("malformed xml")),
            "PMC4": lambda: [pmc.FigureRef("Fig. 1", "g1.png", "Fig. 1. A second paper.")],
        },
        urls={
            "PMC1": {"f1.png": _url("PMC1.2/f1.png"), "f3.png": _url("PMC1.2/f3.png")},
            "PMC4": {"g1.png": _url("PMC4.1/g1.png")},
        },
        licences={"PMC1": "CC BY", "PMC4": "CC BY-NC-ND"},
    )
    return stub


def _queue_figures(wire):
    wire.replies += [(200, BLOB_F1), (200, BLOB_F3), (200, BLOB_G1)]


EXPECTED_OUTCOMES = [
    corpus.BuildOutcome("10.1/Unreach", "", "failed", "lookup did not complete: 504 Server Error"),
    corpus.BuildOutcome("10.1/Ghost", "", "not-in-europe-pmc", ""),
    corpus.BuildOutcome("10.1/NoCopy", "", "no-pmc-copy", ""),
    corpus.BuildOutcome("10.1/Closed", "PMC2", "not-open-access", ""),
    corpus.BuildOutcome("10.1/OA", "PMC1", "indexed", ""),
    corpus.BuildOutcome("10.1/Broken", "PMC3", "failed", "malformed xml"),
    corpus.BuildOutcome("10.1/Second", "PMC4", "indexed", ""),
]

EXPECTED_CALLS = [
    ("lookup_dois", {"dois": ALL_ROUTES, "batch": 8}),
    ("figures_of", {"pmcid": "PMC1"}),
    ("image_urls", {"pmcid": "PMC1"}),
    ("licence_of", {"pmcid": "PMC1"}),
    ("figures_of", {"pmcid": "PMC3"}),
    ("figures_of", {"pmcid": "PMC4"}),
    ("image_urls", {"pmcid": "PMC4"}),
    ("licence_of", {"pmcid": "PMC4"}),
]


def _expected_rows() -> list[corpus.FigureRow]:
    from figcite.provenance import dhash_bytes

    return [
        corpus.FigureRow(
            "PMC1", "10.1/oa", "Figure 1", "Figure 1. Badgers at dusk.", "CC BY",
            _url("PMC1.2/f1.png"), dhash_bytes(BLOB_F1), 320, 240, "PMC1/f1.png",
        ),
        corpus.FigureRow(
            "PMC1", "10.1/oa", "Figure 3", "Figure 3. Setts by season.", "CC BY",
            _url("PMC1.2/f3.png"), dhash_bytes(BLOB_F3), 200, 280, "PMC1/f3.png",
        ),
        corpus.FigureRow(
            "PMC4", "10.1/second", "Fig. 1", "Fig. 1. A second paper.", "CC BY-NC-ND",
            _url("PMC4.1/g1.png"), dhash_bytes(BLOB_G1), 256, 256, "PMC4/g1.png",
        ),
    ]  # fmt: skip


def test_build_reports_every_route_and_stores_every_reachable_figure_whole(
    where, wire, every_route
):
    """One DOI down each route, compared whole: the outcome of each (its
    pmcid, status and detail), what each `pmc` call was asked, each download
    as it left, each row as a second connection reads it, each stored image
    and each descriptor file.

    Survived before: a pmcid of None or "XXXX" in five outcomes; `break` for
    any of the four early `continue`s, because no DOI followed one; a figure
    with no image URL ending the paper rather than being skipped, because no
    paper had one; `image_urls`, `licence_of` and `_download` asked about
    None; a row's caption, source URL, width, height or image path as None;
    a second figure of one paper failing because its folder existed, and
    `write_descriptors` handed no name, both because every paper had one
    flat-colour figure, which caches nothing.
    """
    _queue_figures(wire)

    assert corpus.build(list(ALL_ROUTES)) == EXPECTED_OUTCOMES

    assert every_route.calls == EXPECTED_CALLS
    assert wire.sent == [
        Sent("GET", _url(key), _headers(pmc.USER_AGENT), 45)
        for key in ("PMC1.2/f1.png", "PMC1.2/f3.png", "PMC4.1/g1.png")
    ]
    assert _rows_in_a_fresh_connection(where) == _expected_rows()
    assert _stored(where) == {
        "PMC1/f1.png": BLOB_F1,
        "PMC1/f3.png": BLOB_F3,
        "PMC4/g1.png": BLOB_G1,
    }
    if match.opencv_available():
        assert [p.relative_to(where["DESCRIPTOR_DIR"]).as_posix() for p in _files(where)] == [
            "PMC1/f1.png.npz",
            "PMC1/f3.png.npz",
            "PMC4/g1.png.npz",
        ]


def test_a_second_build_finds_the_same_figures_and_duplicates_nothing(where, wire, every_route):
    """A re-run meets every folder it made the first time; that is not a
    failure, and the rows it writes replace the first run's."""
    _queue_figures(wire)
    corpus.build(list(ALL_ROUTES))
    _queue_figures(wire)

    assert corpus.build(list(ALL_ROUTES)) == EXPECTED_OUTCOMES
    assert _rows_in_a_fresh_connection(where) == _expected_rows()
    assert len(wire.sent) == 6


def test_a_lookup_that_fails_outright_reports_every_doi_failed_and_asks_nothing_else(
    where, wire, monkeypatch
):
    """A total lookup failure is one outcome per DOI, each with no pmcid and
    the reason, and no paper is fetched. Positive control in the same test:
    the same DOIs, once the lookup answers, are reported by what it said."""
    dois = ["10.1/A", "10.1/B"]
    stub = Pmc(
        monkeypatch,
        lookup=_raise(RuntimeError("404 Client Error: Not Found for url: .../rest/search")),
        figures={},
        urls={},
        licences={},
    )
    assert corpus.build(list(dois)) == [
        corpus.BuildOutcome(
            d,
            "",
            "failed",
            "DOI lookup failed: 404 Client Error: Not Found for url: .../rest/search",
        )
        for d in dois
    ]
    assert stub.calls == [("lookup_dois", {"dois": dois, "batch": 8})]
    assert wire.sent == []

    Pmc(
        monkeypatch,
        lookup=lambda ds: pmc.Lookup(records=[_rec("10.1/a", "PMC9", False)], unreachable={}),
        figures={},
        urls={},
        licences={},
    )
    assert corpus.build(list(dois)) == [
        corpus.BuildOutcome("10.1/A", "PMC9", "not-open-access", ""),
        corpus.BuildOutcome("10.1/B", "", "not-in-europe-pmc", ""),
    ]


LIMITED = ["10.1/Closed", "10.1/Bad", "10.1/One", "10.1/Two", "10.1/Three", "10.1/Late"]


@pytest.mark.parametrize(
    ("limit", "outcomes", "fetched"),
    [
        (
            0,
            [
                ("10.1/Closed", "PMC2", "not-open-access", ""),
                ("10.1/Bad", "PMC3", "past-limit", "--limit 0 reached"),
                ("10.1/One", "PMC11", "past-limit", "--limit 0 reached"),
                ("10.1/Two", "PMC12", "past-limit", "--limit 0 reached"),
                ("10.1/Three", "PMC13", "past-limit", "--limit 0 reached"),
                ("10.1/Late", "PMC14", "not-open-access", ""),
            ],
            [],
        ),
        (
            1,
            [
                ("10.1/Closed", "PMC2", "not-open-access", ""),
                ("10.1/Bad", "PMC3", "failed", "malformed xml"),
                ("10.1/One", "PMC11", "indexed", ""),
                ("10.1/Two", "PMC12", "past-limit", "--limit 1 reached"),
                ("10.1/Three", "PMC13", "past-limit", "--limit 1 reached"),
                ("10.1/Late", "PMC14", "not-open-access", ""),
            ],
            ["PMC3", "PMC11"],
        ),
        (
            2,
            [
                ("10.1/Closed", "PMC2", "not-open-access", ""),
                ("10.1/Bad", "PMC3", "failed", "malformed xml"),
                ("10.1/One", "PMC11", "indexed", ""),
                ("10.1/Two", "PMC12", "indexed", ""),
                ("10.1/Three", "PMC13", "past-limit", "--limit 2 reached"),
                ("10.1/Late", "PMC14", "not-open-access", ""),
            ],
            ["PMC3", "PMC11", "PMC12"],
        ),
        (
            None,
            [
                ("10.1/Closed", "PMC2", "not-open-access", ""),
                ("10.1/Bad", "PMC3", "failed", "malformed xml"),
                ("10.1/One", "PMC11", "indexed", ""),
                ("10.1/Two", "PMC12", "indexed", ""),
                ("10.1/Three", "PMC13", "indexed", ""),
                ("10.1/Late", "PMC14", "not-open-access", ""),
            ],
            ["PMC3", "PMC11", "PMC12", "PMC13"],
        ),
    ],
)
def test_a_limit_counts_indexed_papers_and_stops_the_sweep_there(
    where, wire, monkeypatch, limit, outcomes, fetched
):
    """`limit` counts papers INDEXED, not papers tried: a failed paper does not
    use up the allowance. On reaching it no further paper is fetched, but
    every DOI still gets an outcome: an open-access one past the limit is
    `past-limit`, and one that was never going to be fetched keeps its own
    reason ("10.1/Late" stays not-open-access). `None` is no limit.

    Survived before, because no test passed a limit: the count reset to 1
    instead of incremented, incremented by 2, and the sweep returning None
    instead of the outcomes gathered so far.
    """
    one_figure = lambda: [pmc.FigureRef("Figure 1", "f1.png", "cap")]  # noqa: E731
    stub = Pmc(
        monkeypatch,
        lookup=lambda dois: pmc.Lookup(
            records=[
                _rec("10.1/closed", "PMC2", False),
                _rec("10.1/bad", "PMC3", True),
                _rec("10.1/one", "PMC11", True),
                _rec("10.1/two", "PMC12", True),
                _rec("10.1/three", "PMC13", True),
                _rec("10.1/late", "PMC14", False),
            ],
            unreachable={},
        ),
        figures={
            "PMC3": _raise(RuntimeError("malformed xml")),
            "PMC11": one_figure,
            "PMC12": one_figure,
            "PMC13": one_figure,
        },
        urls={p: {"f1.png": _url(f"{p}.1/f1.png")} for p in ("PMC11", "PMC12", "PMC13")},
        licences={p: "CC0" for p in ("PMC11", "PMC12", "PMC13")},
    )
    wire.replies += [(200, BLOB_G1)] * 3

    assert corpus.build(list(LIMITED), limit=limit) == [corpus.BuildOutcome(*o) for o in outcomes]
    assert [c[1]["pmcid"] for c in stub.calls if c[0] == "figures_of"] == fetched
    assert sorted(_stored(where)) == [f"{p}/f1.png" for p in fetched if p != "PMC3"]
