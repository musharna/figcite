"""The snapshot is written whole or not at all, whatever one item's title holds.

Two defects, one write:

1. A title holding a lone surrogate. JSON may carry one (`"\\ud800"`; a
   JavaScript string can hold one, and Zotero serves JSON from JavaScript), and
   `json.loads` hands it back as a lone surrogate. `sync` wrote the snapshot
   with `ensure_ascii=False` into UTF-8, which has no encoding for it, so ONE
   such item made every sync fail with UnicodeEncodeError -- and, because
   `write_text` truncates the file before it encodes anything, left the
   previous good snapshot empty.

2. Any write that fails partway (a full disk, a file-size limit) left a
   truncated snapshot where the last good one had been. A stale snapshot is
   still a real answer (the module docstring says so); a truncated one is
   none, and the next lookup has to reach the network to recover.

The network is replaced at `requests`' transport adapter, so the real
`requests` stack parses each reply's bytes. The partial-write test runs a
second Python under a real `RLIMIT_FSIZE`, so the kernel refuses the write,
not a stand-in.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import zotero

KEY, LIB, TYP = "not-a-real-key", "6532713", "group"
GOOD = {
    "key": "GOOD0001",
    "data": {
        "key": "GOOD0001",
        "itemType": "journalArticle",
        "title": "Größe der Dachse im Wurzelraum",
        "DOI": "10.5555/badger",
        "date": "2021",
        "creators": [{"lastName": "Brock"}],
    },
}


def body_with_lone_surrogate() -> bytes:
    """A page of two items, the second titled with a lone high surrogate, as
    the bytes a server sends: the surrogate as a JSON escape, the rest UTF-8."""
    bad = {
        "key": "BAD00001",
        "data": {
            "key": "BAD00001",
            "itemType": "webpage",
            "title": "Truncated title SURROGATE",
            "url": "https://doi.org/10.5555/cut",
        },
    }
    text = json.dumps([GOOD, bad], ensure_ascii=False).replace("SURROGATE", "\\ud83d")
    return text.encode("utf-8")


class Wire:
    def __init__(self) -> None:
        self.bodies: list[bytes] = []

    def send(self, request: requests.PreparedRequest, **_kw) -> requests.Response:
        r = requests.Response()
        r.status_code = 200
        r.headers["Content-Type"] = "application/json"
        r._content = self.bodies.pop(0)
        r.encoding = "utf-8"
        r.url = request.url or ""
        r.request = request
        return r


@pytest.fixture
def wire(monkeypatch, tmp_path):
    for var in ("ZOTERO_API_KEY", "ZOTERO_LIBRARY_ID", "ZOTERO_LIBRARY_TYPE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", KEY)
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", LIB)
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_TYPE", TYP)
    monkeypatch.setattr(zotero, "CACHE_DIR", tmp_path / "zotero")
    w = Wire()
    monkeypatch.setattr(HTTPAdapter, "send", lambda adapter, request, **kw: w.send(request, **kw))
    return w


def snapshot(tmp_path: Path) -> Path:
    return tmp_path / "zotero" / f"{TYP}-{LIB}.json"


def test_a_lone_surrogate_in_one_title_does_not_fail_the_sync(wire, tmp_path):
    wire.bodies = [json.dumps([GOOD]).encode("utf-8"), body_with_lone_surrogate()]
    # Positive control: the ordinary page syncs and reads back.
    assert zotero.sync()["items"] == 1
    good_bytes = snapshot(tmp_path).read_bytes()
    assert json.loads(good_bytes)["items"][0]["title"] == "Größe der Dachse im Wurzelraum"

    rep = zotero.sync()

    assert rep == {"items": 2, "with_doi": 2, "cache": str(snapshot(tmp_path))}
    raw = snapshot(tmp_path).read_bytes()
    text = raw.decode("utf-8")  # strict: the file is UTF-8 throughout
    # Non-ASCII text is still written as it is; only the surrogate is escaped.
    assert "Größe der Dachse im Wurzelraum" in text
    assert "Truncated title \\ud83d" in text
    items = json.loads(text)["items"]
    assert [i["title"] for i in items] == [
        "Größe der Dachse im Wurzelraum",
        "Truncated title \ud83d",
    ]
    assert [i["doi"] for i in items] == ["10.5555/badger", "10.5555/cut"]


def test_the_library_with_a_lone_surrogate_still_resolves_its_other_titles(wire, tmp_path):
    wire.bodies = [body_with_lone_surrogate()]

    r = zotero.resolve("Größe der Dachse im Wurzelraum")

    assert r["available"] is True
    assert r["grounded"] is True
    assert r["doi"] == "10.5555/badger"
    # And the item with the surrogate is itself a match.
    r = zotero.resolve("Truncated title \ud83d")
    assert (r["grounded"], r["doi"]) == (True, "10.5555/cut")


CHILD = textwrap.dedent(
    """
    import json, os, resource, signal, sys
    from pathlib import Path
    from figcite import zotero

    cache = Path(sys.argv[1])
    zotero.CACHE_DIR = cache
    item = {"key": "K", "title": "T" * 200, "doi": "10.1/x", "doi_source": "doi-field",
            "url": "", "date": "", "itemType": "journalArticle", "creators": []}
    zotero.fetch_library = lambda progress=False: [item]
    zotero.sync()                                       # the last good snapshot
    good = (cache / "group-6532713.json").read_bytes()

    zotero.fetch_library = lambda progress=False: [item] * 2000   # ~600 KB
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)      # EFBIG, not a kill
    resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024, resource.RLIM_INFINITY))
    try:
        zotero.sync()
    except OSError as e:
        print("raised", e.errno)
    else:
        print("no error")
    resource.setrlimit(resource.RLIMIT_FSIZE, (resource.RLIM_INFINITY,) * 2)
    print("intact" if (cache / "group-6532713.json").read_bytes() == good else "damaged")
    print(sorted(p.name for p in cache.iterdir()))
    """
)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="RLIMIT_FSIZE semantics")
def test_a_write_that_fails_partway_leaves_the_last_good_snapshot(tmp_path):
    env = dict(
        os.environ,
        FIGCITE_ZOTERO_API_KEY=KEY,
        FIGCITE_ZOTERO_LIBRARY_ID=LIB,
        FIGCITE_ZOTERO_LIBRARY_TYPE=TYP,
    )
    out = subprocess.run(
        [sys.executable, "-c", CHILD, str(tmp_path / "zotero")],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    import errno

    assert out.stdout.splitlines() == [
        f"raised {errno.EFBIG}",
        "intact",
        "['group-6532713.json']",  # and no half-written temporary left beside it
    ]
