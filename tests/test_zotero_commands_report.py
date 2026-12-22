"""The four `figcite zotero` commands, asserted whole: what each prints, where,
and with what exit code, through the real `zotero` module.

Issue #19 (the nightly mutation run) counted 35 of `cmd_zotero_status`'s
mutants alive, and mutmut 3.8.1 run on `figcite.cli`, before this file, left
the same 35 of its 60. `configure`, `sync` and `resolve` had no test that
reached them at all: every one of their mutants was "no tests". The one test
of `status`'s counts stood in for `zotero.library` with items that all came
from the DOI field, and read one line of the output by substring. So the
"not configured" advice, the two per-source counts (and the 0 printed for a
source with no items), and what was counted as each source went unread.

What is replaced here is only what would leave this machine: requests'
transport adapter, which answers as the Zotero API does from a list of items
held by the test (the same seam as tests/test_fetch_library_contract.py), and
the credential file and snapshot folder, which are pointed into the test's
own directory. Everything between the command line and the HTTP request --
reading credentials, paging the library, writing and reading the snapshot,
folding titles -- is the real code, so each expected output below is what a
user would see from that library.
"""

from __future__ import annotations

import http
import json
import os
from typing import Any
from urllib.parse import urlsplit

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import cli, zotero

KEY = "not-a-real-zotero-key"
LIB = "1234567"
ITEMS_URL = f"https://api.zotero.org/groups/{LIB}/items"


class Unexpected(BaseException):
    """A request the test did not plan for. A BaseException, so `_get`'s
    `except Exception` cannot dress it up as an outage."""


class Zotero:
    """The Zotero API, as far as these commands reach it.

    Serves `items` (raw Zotero items) one page at a time, or answers every
    request with `status` when one is set, and records the path of each
    request so a test can say how many times the library was fetched.
    """

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.status = 200
        self.asked: list[str] = []

    def send(self, request: requests.PreparedRequest, **_kw: Any) -> requests.Response:
        parts = urlsplit(request.url or "")
        endpoint = f"{parts.scheme}://{parts.netloc}{parts.path}"
        self.asked.append(endpoint)
        if endpoint != ITEMS_URL or request.headers.get("Zotero-API-Key") != KEY:
            raise Unexpected(f"{request.method} {request.url} {dict(request.headers)}")
        if len(self.asked) > 5:
            raise Unexpected(f"still paging after {self.asked}")
        query = dict(p.split("=", 1) for p in parts.query.split("&"))
        start = int(query.get("start", "0"))
        body: Any = self.items[start : start + int(query["limit"])]
        response = requests.Response()
        response.status_code = self.status
        response.reason = http.HTTPStatus(self.status).phrase
        response._content = json.dumps(body if self.status == 200 else {}).encode()
        response.encoding = "utf-8"
        response.url = request.url or ""
        response.request = request
        return response


@pytest.fixture
def api(tmp_path, monkeypatch):
    """No credentials anywhere, a private config file and snapshot folder,
    and the network replaced at the transport adapter."""
    for var in (
        "FIGCITE_ZOTERO_API_KEY",
        "ZOTERO_API_KEY",
        "FIGCITE_ZOTERO_LIBRARY_ID",
        "ZOTERO_LIBRARY_ID",
        "FIGCITE_ZOTERO_LIBRARY_TYPE",
        "ZOTERO_LIBRARY_TYPE",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(zotero, "CONFIG_FILE", tmp_path / "config" / "zotero.json")
    monkeypatch.setattr(zotero, "CACHE_DIR", tmp_path / "zotero-cache")
    server = Zotero()
    monkeypatch.setattr(HTTPAdapter, "send", lambda adapter, request, **kw: server.send(request))
    return server


def _configured(monkeypatch) -> None:
    """Credentials the way a shell exports them."""
    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", KEY)
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", LIB)
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_TYPE", "group")


def item(key: str, item_type: str, title: str, **data: Any) -> dict[str, Any]:
    """One item as Zotero sends it for format=json&include=data."""
    return {
        "key": key,
        "version": 7,
        "data": {"key": key, "version": 7, "itemType": item_type, "title": title, **data},
    }


# Two items share a title once folded (case and punctuation differ), one with
# its DOI in the DOI field and one with it only in a doi.org URL; one more
# DOI-field item stands alone; a webpage has no DOI; an untitled item is
# dropped by the fetch. So: 4 cached, 3 with a DOI (2 field, 1 URL), and of
# the 2 distinct titles among those 3, 1 is unambiguous.
MIXED = [
    item("A1", "journalArticle", "Root hairs sense water", DOI="10.1038/a1"),
    item("A2", "webpage", "ROOT HAIRS SENSE WATER.", url="https://doi.org/10.1038/b2"),
    item("A3", "journalArticle", "Auxin moves", DOI="10.1038/c3"),
    item("A4", "webpage", "A lab blog", url="https://example.org/post"),
    item("A5", "attachment", ""),
]
# Every DOI from a doi.org URL, and none from the field: the field's count is 0.
URLS_ONLY = [
    item("U1", "webpage", "First page", url="https://doi.org/10.5555/u1"),
    item("U2", "webpage", "Second page", url="https://dx.doi.org/10.5555/u2"),
]
# The reverse.
FIELD_ONLY = [
    item("F1", "journalArticle", "First paper", DOI="10.5555/f1"),
    item("F2", "journalArticle", "Second paper", DOI="10.5555/f2"),
    item("F3", "journalArticle", "Third paper", DOI="10.5555/f3"),
]


def _run(capsys, *argv: str) -> tuple[int, str, str]:
    rc = cli.main(["zotero", *argv])
    got = capsys.readouterr()
    return rc, got.out, got.err


# ------------------------------------------------------------ zotero status


NOT_CONFIGURED = (
    "Zotero: NOT CONFIGURED\n"
    "  run `figcite zotero configure --api-key ... --library-id ... --type user|group`\n"
    "  to enable library-first resolution (FIGCITE_ZOTERO_* variables exported in a\n"
    "  shell do not reach the clipboard watcher)\n"
)


def test_status_without_credentials_says_how_to_set_them(api, capsys, monkeypatch):
    assert _run(capsys, "status") == (1, NOT_CONFIGURED, "")
    assert api.asked == []

    # Positive control: the same command once credentials exist is not this.
    _configured(monkeypatch)
    api.items = FIELD_ONLY
    rc, out, err = _run(capsys, "status")
    assert (rc, err) == (0, ""), err
    assert out.startswith(f"Zotero: configured  -> groups/{LIB}\n"), out


def test_status_counts_a_mixed_library_by_source(api, capsys, monkeypatch):
    _configured(monkeypatch)
    api.items = MIXED

    assert _run(capsys, "status") == (
        0,
        f"Zotero: configured  -> groups/{LIB}\n"
        "  4 item(s) cached, 3 resolvable to a DOI\n"
        "    from the DOI field: 2\n"
        "    from a doi.org URL: 1\n"
        "  1 unambiguous title(s)\n",
        "",
    )
    # No snapshot existed, so `status` fetched one, and only one page.
    assert api.asked == [ITEMS_URL]

    # Read again, it is answered from the snapshot it just wrote.
    assert _run(capsys, "status")[1].splitlines()[1] == "  4 item(s) cached, 3 resolvable to a DOI"
    assert api.asked == [ITEMS_URL]


@pytest.mark.parametrize(
    ("items", "field", "url"),
    [(URLS_ONLY, 0, 2), (FIELD_ONLY, 3, 0)],
    ids=["urls-only", "field-only"],
)
def test_status_prints_zero_for_a_source_with_no_items(api, capsys, monkeypatch, items, field, url):
    _configured(monkeypatch)
    api.items = items

    assert _run(capsys, "status") == (
        0,
        f"Zotero: configured  -> groups/{LIB}\n"
        f"  {len(items)} item(s) cached, {len(items)} resolvable to a DOI\n"
        f"    from the DOI field: {field}\n"
        f"    from a doi.org URL: {url}\n"
        f"  {len(items)} unambiguous title(s)\n",
        "",
    )


def test_status_reports_a_library_it_cannot_read(api, capsys, monkeypatch):
    _configured(monkeypatch)
    api.status = 503

    assert _run(capsys, "status") == (
        1,
        f"Zotero: configured  -> groups/{LIB}\n"
        "  library unavailable: Zotero returned 503; try again later\n",
        "",
    )

    # Positive control: the same library, answering, is counted.
    api.status = 200
    api.items = FIELD_ONLY
    rc, out, err = _run(capsys, "status")
    assert (rc, err) == (0, ""), err
    assert "  3 item(s) cached, 3 resolvable to a DOI\n" in out, out


# -------------------------------------------------------------- zotero sync


def test_sync_reports_progress_counts_and_where_it_cached(api, capsys, monkeypatch, tmp_path):
    _configured(monkeypatch)
    api.items = MIXED
    snapshot = tmp_path / "zotero-cache" / f"group-{LIB}.json"

    assert _run(capsys, "sync") == (
        0,
        "fetching library from the Zotero API...\n"
        # `progress=True`: the per-page line the fetch prints only when asked.
        "    fetched 4 items...\n"
        "4 item(s), 3 resolvable to a DOI\n"
        f"cached: {snapshot}\n",
        "",
    )
    assert api.asked == [ITEMS_URL]
    saved = json.loads(snapshot.read_text(encoding="utf-8"))
    assert [i["key"] for i in saved["items"]] == ["A1", "A2", "A3", "A4"]
    assert saved["library"] == f"groups/{LIB}"


def test_sync_without_credentials_fails_and_writes_nothing(api, capsys, tmp_path, monkeypatch):
    rc, out, err = _run(capsys, "sync")

    assert (rc, out) == (1, "fetching library from the Zotero API...\n"), out
    assert err == (
        "error: no Zotero credentials. Run `figcite zotero configure --api-key ... "
        "--library-id ... --type group`, or set FIGCITE_ZOTERO_API_KEY and "
        "FIGCITE_ZOTERO_LIBRARY_ID\n"
        "  (FIGCITE_TRACEBACK=1 for the full traceback)\n"
    ), err
    assert api.asked == []
    assert not (tmp_path / "zotero-cache").exists()

    # Positive control: configured, the same command syncs.
    _configured(monkeypatch)
    api.items = FIELD_ONLY
    rc, out, err = _run(capsys, "sync")
    assert (rc, err) == (0, ""), err
    assert out.splitlines()[2] == "3 item(s), 3 resolvable to a DOI", out


# --------------------------------------------------------- zotero configure

CONFIGURE = ["configure", "--api-key", KEY, "--library-id", LIB, "--type", "group"]


def _wrote(config) -> str:
    return (
        f"wrote {config} (mode 0600)\n"
        "  background processes read this file directly. The clipboard watcher "
        "is started by a Windows launcher whose shell inherits no exports, so a "
        "shell-only export would leave the watcher unable to resolve anything.\n"
    )


def test_configure_writes_the_file_then_proves_it_with_a_fresh_fetch(api, capsys, tmp_path):
    """A snapshot from a minute ago holds one item; Zotero holds three. Only a
    fetch made in spite of the snapshot (`max_age_hours=0`) can report 3."""
    config = tmp_path / "config" / "zotero.json"
    snapshot = tmp_path / "zotero-cache" / f"group-{LIB}.json"
    snapshot.parent.mkdir()
    snapshot.write_text(json.dumps({"items": [{"key": "OLD", "title": "t", "doi": ""}]}))
    a_minute_ago = snapshot.stat().st_mtime - 60
    os.utime(snapshot, (a_minute_ago, a_minute_ago))
    api.items = FIELD_ONLY

    assert _run(capsys, *CONFIGURE) == (0, _wrote(config) + "  verified: 3 item(s) readable\n", "")
    assert json.loads(config.read_text(encoding="utf-8")) == {
        "api_key": KEY,
        "library_id": LIB,
        "library_type": "group",
    }
    assert config.stat().st_mode & 0o777 == 0o600
    assert api.asked == [ITEMS_URL]
    # The credentials just written are what `status` now reads.
    assert _run(capsys, "status")[1].startswith(f"Zotero: configured  -> groups/{LIB}\n")


def test_configure_keeps_the_file_but_says_the_key_was_refused(api, capsys, tmp_path):
    config = tmp_path / "config" / "zotero.json"
    api.status = 403

    assert _run(capsys, *CONFIGURE) == (
        1,
        _wrote(config),
        "  but the library could not be read: Zotero refused the API key (403). "
        "The key may lack access to this library.\n",
    )
    assert json.loads(config.read_text(encoding="utf-8"))["api_key"] == KEY

    # Positive control: once Zotero accepts the key, the same command verifies.
    api.status = 200
    api.items = MIXED
    assert _run(capsys, *CONFIGURE) == (0, _wrote(config) + "  verified: 4 item(s) readable\n", "")


# ----------------------------------------------------------- zotero resolve

# 84 characters: a candidate line shows the first 70, so the 71st ("Z") is the tell.
LONG = "Root hairs sense soil water potential through mechanosensitive channel" + "Z" * 14
assert len(LONG) == 84 and LONG[69] == "l" and LONG[70] == "Z"
LIBRARY = [
    item(
        "R1",
        "journalArticle",
        LONG,
        DOI="10.1038/r1",
        date="2024-05-02",
        creators=[
            {"creatorType": "author", "firstName": "Ada", "lastName": "Okafor"},
            {"creatorType": "author", "firstName": "Lin", "lastName": "Moreau"},
        ],
    ),
    item("R2", "journalArticle", "Auxin transport in the root apex"),
]


def test_resolve_a_grounded_title(api, capsys, monkeypatch):
    _configured(monkeypatch)
    api.items = LIBRARY

    assert _run(capsys, "resolve", LONG) == (
        0,
        f"query: {LONG}\n"
        "  DOI: 10.1038/r1   grounded=True\n"
        "  why: exact unique title match in Zotero (R1): Okafor & Moreau 2024\n"
        f"  cand 0: 10.1038/r1  {LONG[:70]}\n",
        "",
    )


def test_resolve_a_title_whose_item_has_no_doi(api, capsys, monkeypatch):
    _configured(monkeypatch)
    api.items = LIBRARY

    assert _run(capsys, "resolve", "Auxin transport in the root apex") == (
        0,
        "query: Auxin transport in the root apex\n"
        "  DOI: (none)   grounded=False\n"
        "  why: exact title match in Zotero (R2) but that item has no DOI recorded\n"
        "  cand 0: (no doi)  Auxin transport in the root apex\n",
        "",
    )


def test_resolve_without_a_library_says_why_and_lists_nothing(api, capsys, monkeypatch):
    assert _run(capsys, "resolve", "Auxin transport in the root apex") == (
        0,
        "query: Auxin transport in the root apex\n"
        "  DOI: (none)   grounded=False\n"
        "  why: Zotero not configured (no Zotero credentials. Run `figcite zotero "
        "configure --api-key ... --library-id ... --type group`, or set "
        "FIGCITE_ZOTERO_API_KEY and FIGCITE_ZOTERO_LIBRARY_ID)\n",
        "",
    )
    assert api.asked == []
