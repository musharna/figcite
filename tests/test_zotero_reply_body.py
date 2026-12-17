"""A 200 whose body is not a list of items is an outage, not a library.

`fetch_library` trusted every 200 to carry a JSON list. Two other bodies reach
it in practice -- an intercepting proxy's HTML block page (status 200), and a
JSON object -- and each went wrong differently:

- HTML: `r.json()` raised requests' JSONDecodeError, which is neither
  NotConfigured nor LookupUnavailable, so it escaped `resolve()`, whose
  contract is to say "unreachable" rather than raise.
- `{}`: falsy, so paging stopped at once and `sync` wrote an EMPTY snapshot
  over the last good one, and reported success: every later lookup read
  "Zotero library snapshot is empty" until the TTL ran out.
- A non-empty object: iterated as its keys, and `str.get` raised
  AttributeError.

The network is replaced at `requests`' transport adapter, so the real
`requests` stack decodes each body.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import zotero
from figcite.crossref import LookupUnavailable

KEY, LIB, TYP = "not-a-real-key", "6532713", "group"
PATH = f"/{TYP}s/{LIB}/items"
ITEM = {
    "key": "GOOD0001",
    "data": {
        "key": "GOOD0001",
        "itemType": "journalArticle",
        "title": "Root hair growth in badger burrows",
        "DOI": "10.5555/badger",
    },
}
HTML = b"<html><body>Blocked by your network administrator</body></html>"


class Wire:
    def __init__(self) -> None:
        self.bodies: list[tuple[str, bytes]] = []

    def send(self, request: requests.PreparedRequest, **_kw) -> requests.Response:
        ctype, body = self.bodies.pop(0)
        r = requests.Response()
        r.status_code = 200
        r.headers["Content-Type"] = ctype
        r._content = body
        r.encoding = "utf-8"
        r.url = request.url or ""
        r.request = request
        return r

    def json(self, obj) -> None:
        self.bodies.append(("application/json", json.dumps(obj).encode("utf-8")))

    def html(self) -> None:
        self.bodies.append(("text/html", HTML))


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


def test_an_html_page_is_reported_as_unreachable_not_raised(wire):
    wire.html()

    r = zotero.resolve("Root hair growth in badger burrows")

    assert r["available"] is False
    assert r["grounded"] is False
    assert r["evidence"].startswith(
        f"Zotero unreachable (Zotero answered {PATH} with a body that is not JSON: "
    )
    assert r["evidence"].endswith(") -- this is NOT a miss")

    # Positive control: the same lookup over a real page grounds.
    wire.json([ITEM])
    r = zotero.resolve("Root hair growth in badger burrows")
    assert (r["available"], r["grounded"], r["doi"]) == (True, True, "10.5555/badger")


@pytest.mark.parametrize(
    "body, kind",
    [({}, "dict"), ({"message": "maintenance"}, "dict"), ("ok", "str"), (None, "NoneType")],
)
def test_a_body_that_is_not_a_list_leaves_the_last_snapshot(wire, tmp_path, body, kind):
    wire.json([ITEM])
    assert zotero.sync()["items"] == 1
    good = snapshot(tmp_path).read_bytes()

    wire.json(body)
    with pytest.raises(LookupUnavailable) as e:
        zotero.sync()

    assert str(e.value) == (
        f"Zotero answered {PATH} with JSON {kind} where a list of items was expected"
    )
    assert snapshot(tmp_path).read_bytes() == good


def test_an_html_page_on_a_later_page_fails_the_sync_and_keeps_the_snapshot(
    wire, tmp_path, monkeypatch
):
    monkeypatch.setattr(zotero, "PAGE", 1)
    monkeypatch.setattr(zotero.time, "sleep", lambda s: None)
    wire.json([ITEM])
    wire.json([])
    assert zotero.sync()["items"] == 1
    good = snapshot(tmp_path).read_bytes()

    wire.json([ITEM])
    wire.html()
    with pytest.raises(LookupUnavailable):
        zotero.sync()
    assert snapshot(tmp_path).read_bytes() == good


def test_an_empty_list_is_still_an_empty_library(wire, tmp_path):
    """The boundary: an empty LIST is a real answer (a new library has no
    items), and is written as one."""
    wire.json([])
    assert zotero.sync()["items"] == 0
    assert json.loads(snapshot(tmp_path).read_text(encoding="utf-8"))["items"] == []
