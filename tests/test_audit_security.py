"""Security audit: shell and subprocess construction, path handling, secrets,
file modes, URL handling and untrusted-input parsing.

Test-only: no source module is changed here. A test marked
`xfail(strict=True)` reproduces a defect that is still in the code; when the
code is fixed it XPASSes, strict turns that into a failure, and the marker
comes off. Each test holds its positive control first, so an xfail cannot be
satisfied by a fixture that never worked.

Nothing here opens PowerShell, Windows or a browser, and nothing reaches the
network: HTTP is answered by a stand-in for `HTTPAdapter.send`, so URLs are
still built, normalised and prepared by the real `requests`. Two boundaries
are driven for real: `bash` runs the autostart launcher's command line, and
`find` runs the window-title PDF search.
"""

from __future__ import annotations

import io
import json
import os
import re
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
import requests
from PIL import Image
from requests.structures import CaseInsensitiveDict

from figcite import autostart, browser, clipboard, corpus, crossref, pmc, session_tabs, zotero

# ------------------------------------------------------------ fake transport

NATURE = "10.1038/nature12373"
NATURE_WORK = {
    "DOI": NATURE,
    "title": ["Nanometre-scale thermometry in a living cell"],
    "type": "journal-article",
}


def _response(request, status: int, body: bytes, ctype: str) -> requests.Response:
    r = requests.Response()
    r.status_code = status
    r._content = body
    r.headers = CaseInsensitiveDict({"Content-Type": ctype})
    r.url = request.url
    r.request = request
    r.encoding = "utf-8"
    return r


@pytest.fixture
def transport(monkeypatch, tmp_path):
    """Answer HTTP at the adapter, after `requests` has prepared the URL.

    `routes` maps (host, path) to (status, body, content type). Anything not
    routed is a 404. `asked` records every (host, path, query) that went out,
    which is what a server would actually have been asked.
    """
    routes: dict[tuple[str, str], tuple[int, bytes, str]] = {}
    asked: list[tuple[str, str, str]] = []

    def send(self, request, **kw):
        u = urlsplit(request.url)
        # Decoded, as a server reads it: %2F and / name the same path.
        path = unquote(u.path)
        asked.append((u.hostname or "", path, u.query))
        status, body, ctype = routes.get((u.hostname or "", path), (404, b"", "text/plain"))
        return _response(request, status, body, ctype)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    monkeypatch.setattr(crossref, "_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "crossref-cache")
    return routes, asked


def _crossref_work(routes, doi: str, work: dict) -> None:
    routes[("api.crossref.org", f"/works/{doi}")] = (
        200,
        json.dumps({"message": work}).encode(),
        "application/json",
    )


# ------------------------------------------------------- crossref: the URL


@pytest.mark.xfail(
    strict=True,
    reason="crossref.fetch_work puts the DOI into the URL path unencoded, so a "
    "DOI holding '#' or '/../' is answered with a different DOI's work",
)
def test_fetch_work_asks_crossref_about_the_doi_it_was_given(transport):
    """`fetch_work` is the check behind every "verified in CrossRef" in
    figcite. The DOI goes into `https://api.crossref.org/works/{doi}` as is,
    so `#...` becomes a fragment that never leaves the machine and `x/../..`
    is collapsed by urllib3 before the request is sent. CrossRef is then
    asked about another DOI, answers for it, and that answer comes back --
    and is cached -- as the work of the string that was asked about."""
    routes, asked = transport
    _crossref_work(routes, NATURE, NATURE_WORK)

    # Positive control: the real DOI is asked for by its own path and found.
    assert crossref.fetch_work(NATURE, use_cache=False) == NATURE_WORK
    assert asked == [("api.crossref.org", f"/works/{NATURE}", "")]

    # Neither string is a DOI CrossRef holds, so neither may come back as one.
    for not_registered in (f"{NATURE}#sec1", f"10.9999/fake/../../{NATURE}"):
        assert crossref.fetch_work(not_registered, use_cache=False) is None, not_registered


@pytest.mark.xfail(
    strict=True,
    reason="browser.url_to_doi reports a page's citation_doi '10.9999/x/../../<real doi>' "
    "as verified in CrossRef because fetch_work asked about <real doi>",
)
def test_a_citation_doi_that_crossref_does_not_hold_is_not_verified(transport):
    """The same defect where it reaches a record: a web page declares its own
    DOI in a meta tag, `url_to_doi` checks it against CrossRef, and a
    browser snip from that page is filed as grounded on the result. A
    declared DOI that is not registered must come back unverified."""
    routes, _ = transport
    _crossref_work(routes, NATURE, NATURE_WORK)

    def page(doi):
        html = f'<html><head><meta name="citation_doi" content="{doi}"></head></html>'
        return 200, html.encode(), "text/html"

    routes[("example.org", "/good")] = page(NATURE)
    routes[("example.org", "/bad")] = page(f"10.9999/fake/../../{NATURE}")

    # Positive control: a page declaring a registered DOI is verified.
    assert browser.url_to_doi("https://example.org/good") == (
        NATURE,
        "the page's own citation_doi meta tag (verified in CrossRef)",
    )

    doi, why = browser.url_to_doi("https://example.org/bad")
    assert doi is None
    assert why == (
        f"candidate DOIs found but none resolved in CrossRef: "
        f"10.9999/fake/../../{NATURE} from citation_doi"
    )


# ------------------------------------------------------ crossref: the cache


@pytest.mark.xfail(
    strict=True,
    reason="crossref._cache_file maps '10.5555/a/b' and '10.5555/a_b' to one file, so "
    "the second DOI is answered from the first one's cached work",
)
def test_two_dois_never_share_a_cache_file(transport):
    """`_cache_file` folds every character outside [A-Za-z0-9._-] to "_".
    That keeps a DOI from naming a path outside the cache (the control
    below), but it also maps distinct DOIs onto one file, and a cache hit
    is returned without asking CrossRef: the second paper is cited with the
    first one's authors and title."""
    routes, asked = transport
    first = {"DOI": "10.5555/a/b", "title": ["First paper"]}
    second = {"DOI": "10.5555/a_b", "title": ["Second paper"]}
    _crossref_work(routes, "10.5555/a/b", first)
    _crossref_work(routes, "10.5555/a_b", second)

    # Positive control: the first lookup asks, caches, and the cache answers.
    assert crossref.fetch_work("10.5555/a/b") == first
    assert crossref.fetch_work("10.5555/a/b") == first
    assert asked == [("api.crossref.org", "/works/10.5555/a/b", "")]

    assert crossref.fetch_work("10.5555/a_b") == second
    assert asked[-1] == ("api.crossref.org", "/works/10.5555/a_b", "")


def test_a_doi_cannot_name_a_cache_path_outside_the_cache(transport, tmp_path):
    """A DOI is read from web pages and PDFs. Whatever it holds, its cache
    file is one name directly inside CACHE. (The name scheme itself is not
    pinned: the collision above is fixed by changing it.)"""
    routes, _ = transport
    cache = crossref.CACHE.resolve()
    # Positive control: a plain DOI's work is written to its cache file, and
    # that file is the only thing written anywhere under tmp_path.
    _crossref_work(routes, NATURE, NATURE_WORK)
    assert crossref.fetch_work(NATURE) == NATURE_WORK
    assert list(crossref.CACHE.iterdir()) == [crossref._cache_file(NATURE)]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["crossref-cache"]

    for hostile in (
        "10.1234/../../../../etc/escaped",
        "10.1234/..",
        "10.1234/" + "a/" * 200 + "..",
        "10.1234/\\..\\..\\x",
        "10.1234/\x00/x",
    ):
        f = crossref._cache_file(hostile)
        assert f.resolve().parent == cache, hostile
        assert f.name.endswith(".json") and "/" not in f.name, hostile


# ----------------------------------------------------- zotero: the API key


@pytest.fixture
def zconfig(monkeypatch, tmp_path):
    path = tmp_path / "config" / "zotero.json"
    monkeypatch.setattr(zotero, "CONFIG_FILE", path)
    return path


def _mode_at_write(monkeypatch) -> list[int]:
    """The file's permission bits at the moment the key is written into it."""
    seen: list[int] = []
    real = json.dump

    def spy(obj, fh, *a, **kw):
        seen.append(os.fstat(fh.fileno()).st_mode & 0o777)
        return real(obj, fh, *a, **kw)

    monkeypatch.setattr(zotero.json, "dump", spy)
    return seen


@pytest.mark.xfail(
    strict=True,
    reason="zotero.save_credentials writes the API key into an existing 0644 config "
    "file before the chmod to 0600, so the key is world-readable while it is written",
)
def test_the_api_key_is_never_written_into_a_readable_file(monkeypatch, zconfig):
    """The function's own comment names the hazard -- "writing then
    chmod-ing leaves a window where the key is readable" -- and avoids it
    only for a new file. `os.open(..., 0o600)` does not change the mode of a
    file that already exists, so re-running `figcite zotero configure` over
    an older, looser file writes the key first and narrows the mode after."""
    seen = _mode_at_write(monkeypatch)

    # Positive control: a new file is 0600 before a byte of the key lands.
    zotero.save_credentials("KEY-ONE", "6532713", "group")
    assert seen == [0o600]
    assert zconfig.stat().st_mode & 0o777 == 0o600
    assert json.loads(zconfig.read_text()) == {
        "api_key": "KEY-ONE",
        "library_id": "6532713",
        "library_type": "group",
    }

    os.chmod(zconfig, 0o644)
    zotero.save_credentials("KEY-TWO", "6532713", "group")
    assert zconfig.stat().st_mode & 0o777 == 0o600
    assert json.loads(zconfig.read_text())["api_key"] == "KEY-TWO"
    assert seen == [0o600, 0o600]


def test_a_readable_config_is_refused_without_repeating_the_key(zconfig):
    """A config file anyone else can read is refused, and the refusal --
    which ends up in pending cards and logs via `resolve()` -- names the
    file and the fix, never the key it holds."""
    zotero.save_credentials("SECRET-abc123", "42", "user")

    # Positive control: the 0600 file is read back whole.
    assert zotero.credentials() == ("SECRET-abc123", "42", "user")

    os.chmod(zconfig, 0o640)
    with pytest.raises(zotero.NotConfigured) as e:
        zotero.credentials()
    assert str(e.value) == (
        f"{zconfig} is mode 640 and holds a live API key; "
        f"refusing to read it. Fix with: chmod 600 {zconfig}"
    )
    got = zotero.resolve("A sufficiently long paper title")
    assert got == {
        "doi": None,
        "grounded": False,
        "available": False,
        "evidence": f"Zotero not configured ({e.value})",
        "candidates": [],
    }
    assert "SECRET-abc123" not in json.dumps(got)


def test_the_api_key_travels_in_a_header_and_no_error_repeats_it(monkeypatch, transport):
    """The key goes in `Zotero-API-Key`, never the URL (URLs land in
    exception text, proxies and server logs), and a failed request's
    message carries neither the key nor the header."""
    routes, asked = transport
    sent: list[requests.PreparedRequest] = []
    real_send = requests.adapters.HTTPAdapter.send

    def spy(self, request, **kw):
        sent.append(request)
        return real_send(self, request, **kw)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", spy)
    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "SECRET-abc123")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", "42")

    routes[("api.zotero.org", "/users/42/items")] = (200, b"[]", "application/json")
    # Positive control: an answered request, keyed by header only.
    assert zotero.fetch_library() == []
    assert sent[0].headers["Zotero-API-Key"] == "SECRET-abc123"
    assert "SECRET" not in sent[0].url

    routes[("api.zotero.org", "/users/42/items")] = (403, b"Forbidden", "text/plain")
    with pytest.raises(crossref.LookupUnavailable) as e:
        zotero.fetch_library()
    assert str(e.value) == (
        "Zotero refused the API key (403). The key may lack access to this library."
    )

    def refused(self, request, **kw):
        raise requests.exceptions.ConnectionError(f"could not reach {request.url}")

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", refused)
    with pytest.raises(crossref.LookupUnavailable) as e:
        zotero.fetch_library()
    assert str(e.value).startswith(
        "Zotero request failed: could not reach https://api.zotero.org/users/42/items?"
    )
    assert "SECRET" not in str(e.value)


# ------------------------------------------- autostart: the launcher command


def _run_launcher(monkeypatch, root: Path) -> tuple[subprocess.CompletedProcess, Path]:
    """Write the launcher for a data dir at `root`, then run the command line
    it hands wsl.exe through a real bash, with a stub figcite."""
    root.mkdir()
    log = root / "watch.log"
    stub = root / "figcite"
    stub.write_text('#!/bin/sh\necho "stub ran: $*"\n')
    stub.chmod(0o755)
    monkeypatch.setattr(autostart, "_log_path", lambda: log)
    monkeypatch.setattr(autostart, "_launcher", lambda: str(stub))
    monkeypatch.setattr(autostart, "wsl_to_win", lambda p: str(p))
    monkeypatch.setattr(autostart, "_distro", lambda: "Ubuntu")

    run = [ln for ln in autostart.vbs_source(2).splitlines() if ln.lstrip().startswith("sh.Run ")]
    assert len(run) == 1
    m = re.fullmatch(r'\s*sh\.Run "(.*)", 0, True', run[0])
    assert m, run[0]
    cmdline = m.group(1).replace('""', '"')  # VBScript's only escape
    m = re.fullmatch(r'"[^"]+" -d Ubuntu -e /bin/bash -lc "(.*)"', cmdline)
    assert m, cmdline
    # `bash -c`, not `-lc`: a login shell would read this machine's profile.
    return subprocess.run(
        ["bash", "-c", m.group(1)], capture_output=True, text=True, timeout=30, cwd=root
    ), log


def _assert_logged(log: Path) -> None:
    assert log.exists(), f"no log at {log}"
    lines = log.read_text().splitlines()
    assert len(lines) == 2, lines
    assert re.fullmatch(r"=== figcite watch session \d{4}-\d\d-\d\dT[0-9:+\-]+ ===", lines[0])
    assert lines[1] == "stub ran: watch --hours 2"


@pytest.mark.xfail(
    strict=True,
    reason="autostart.vbs_source writes the log path and launcher path into a "
    "bash -lc command unquoted, so a data dir with a space never starts the watcher",
)
def test_the_launcher_command_survives_a_path_with_a_space(monkeypatch, tmp_path):
    """`FIGCITE_HOME=/mnt/c/Users/Jane Doe/figcite` is the ordinary way to
    keep the library beside a Windows profile, and Windows user names hold
    spaces. The launcher's `>> {log}` and `exec {launcher}` are unquoted, so
    bash splits them: the banner goes to a file named after the first word,
    `exec` runs a path that does not exist, and the supervisor restarts that
    failure forever. A `$` or `;` in the path would be run as shell."""
    # Positive control: the same command, from a path without a space,
    # writes the banner and runs the watcher with its deadline.
    plain, log = _run_launcher(monkeypatch, tmp_path / "plain")
    assert (plain.returncode, plain.stderr) == (0, "")
    _assert_logged(log)

    spaced, log = _run_launcher(monkeypatch, tmp_path / "Jane Doe")
    assert (spaced.returncode, spaced.stderr) == (0, "")
    _assert_logged(log)


def _start_literal(script: str) -> str | None:
    """The decoded argument of the Start-Process line, or None when the line
    is not one PowerShell single-quoted literal (where `''` is a quote)."""
    m = re.fullmatch(
        r"Start-Process wscript\.exe -ArgumentList '((?:[^']|'')*)' "
        r"-WindowStyle Hidden; Write-Output STARTED",
        script,
    )
    return m.group(1).replace("''", "'") if m else None


@pytest.mark.xfail(
    strict=True,
    reason="autostart.install (and start) put the Startup path into a PowerShell "
    "single-quoted string without doubling its quotes, so O'Brien's watcher never starts",
)
def test_the_start_command_quotes_the_startup_path_for_powershell(monkeypatch, tmp_path):
    """`[Environment]::GetFolderPath('Startup')` lives under the user's
    profile, and an apostrophe is legal in a Windows user name. The path is
    pasted between single quotes with no escaping, so the quote ends the
    literal early: PowerShell rejects the line, STARTED never prints and
    `install` reports started=False -- or, with a crafted name, runs the
    rest of the path as PowerShell. (Checked against PowerShell's quoting
    rule, not a real PowerShell: none runs here.)"""
    monkeypatch.setattr(autostart, "_log_path", lambda: tmp_path / "watch.log")
    monkeypatch.setattr(autostart, "_launcher", lambda: "/home/jane/.local/bin/figcite")
    monkeypatch.setattr(autostart, "wsl_to_win", lambda p: str(p))
    monkeypatch.setattr(
        autostart, "win_to_wsl", lambda p: str(tmp_path / "Startup" / autostart.VBS_NAME)
    )
    monkeypatch.setattr(autostart, "supervisor_processes", lambda: [])
    scripts: list[str] = []

    def ps(script, timeout=120):
        scripts.append(script)
        return subprocess.CompletedProcess([], 0, stdout="STARTED\r\n", stderr="")

    monkeypatch.setattr(autostart, "_ps", ps)

    for user in ("REX", "O'Brien"):
        startup = rf"C:\Users\{user}\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup"
        monkeypatch.setattr(autostart, "_startup_dir_win", lambda s=startup: s)
        scripts.clear()
        assert autostart.install(hours=2)["started"] is True
        assert len(scripts) == 1
        vbs_win = startup + "\\" + autostart.VBS_NAME
        assert _start_literal(scripts[0]) == autostart.vbs_quote(vbs_win), (user, scripts[0])


# ------------------------------------------------- browser: Firefox history


def _places(path: Path, rows) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("create table moz_places (id integer primary key, url, title, last_visit_date)")
    con.executemany("insert into moz_places (url, title, last_visit_date) values (?, ?, ?)", rows)
    con.commit()
    con.close()
    return path


@pytest.mark.xfail(
    strict=True,
    reason="browser._query_history builds 'file:{db}?mode=ro' without quoting the path, so "
    "a '#' or '?' in it opens (and creates) another file read-write",
)
def test_history_is_read_from_the_named_file_and_only_read(tmp_path):
    """The history copy lives under the temp dir, and a temp dir is whatever
    TMPDIR says. In a SQLite URI `#` starts a fragment and `?` the query, so
    `.../hist#1/places.sqlite` opens `.../hist` instead -- with `mode=ro`
    cut off, so SQLite creates that file -- and the lookup reports the
    user's real history as unreadable."""
    row = ("https://example.org/paper", "A paper", 1_700_000_000_000_000)
    want = {
        "url": "https://example.org/paper",
        "title": "A paper",
        "visited": browser._visit_dt(1_700_000_000_000_000),
        "match": "exact-title",
        "ambiguous": False,
    }

    # Positive control: a plain path finds the row and leaves no other file.
    assert (
        browser.lookup_by_title(_places(tmp_path / "hist1" / "places.sqlite", [row]), "A paper")
        == want
    )

    for odd in ("hist#1", "hist?1"):
        db = _places(tmp_path / odd / "places.sqlite", [row])
        assert browser.lookup_by_title(db, "A paper") == want, odd
    assert sorted(p.name for p in tmp_path.iterdir()) == ["hist#1", "hist1", "hist?1"]


@pytest.mark.xfail(
    strict=True,
    reason="browser.snapshot_history copies the whole Firefox history into a new temp "
    "dir per capture and nothing removes it",
)
def test_a_browser_snip_leaves_no_copy_of_the_browsing_history(monkeypatch, tmp_path):
    """Every browser snip copies `places.sqlite` (and its WAL) to
    `$TMPDIR/figcite-hist-*`. `resolve_from_capture` reads it and returns,
    and the copy -- the user's complete browsing history -- stays behind, one
    more per snip, for anyone who can read the temp dir later."""
    temp = tmp_path / "tmp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    profile = tmp_path / "abc.default"
    _places(profile / "places.sqlite", [("https://example.org/p", "A paper", 1)])
    monkeypatch.setattr(browser, "firefox_profiles", lambda: [profile])
    asked: list[str] = []

    def url_to_doi(url, *, allow_fetch=True):
        asked.append(url)
        return "10.1234/abc", "the URL itself (verified in CrossRef)"

    monkeypatch.setattr(browser, "url_to_doi", url_to_doi)

    got = browser.resolve_from_capture({"title": "A paper - Mozilla Firefox", "process": "firefox"})

    # Positive control: the snapshot was made, read, and grounded the snip.
    assert asked == ["https://example.org/p"]
    assert (got["doi"], got["grounded"], got["url"]) == (
        "10.1234/abc",
        True,
        "https://example.org/p",
    )
    assert sorted(p.name for p in temp.iterdir()) == []


def test_only_web_addresses_come_out_of_history_or_open_tabs(tmp_path):
    """A history row or an open tab is fetched (`doi_from_page_meta`) or
    offered as a source. `file:`, `javascript:` and the figcite UI on
    loopback never are, however they are titled."""
    db = _places(
        tmp_path / "h" / "places.sqlite",
        [
            ("file:///home/jane/.ssh/id_rsa", "A paper", 30),
            ("javascript:alert(1)", "A paper", 20),
            ("https://example.org/10.1234/abc", "A paper", 10),
        ],
    )
    hit = browser.lookup_by_title(db, "A paper")
    assert (hit["url"], hit["ambiguous"]) == ("https://example.org/10.1234/abc", False)

    tabs = [
        ("file:///tmp/10.1111/local.pdf", "local"),
        ("http://127.0.0.1:8765/?doi=10.2222/ui", "figcite"),
        ("http://[::1]:8765/10.3333/ui", "figcite v6"),
        ("http://localhost:8765/10.4444/ui", "figcite name"),
        ("https://doi.org/10.5555/real", "Real paper"),
    ]
    session = {
        "windows": [{"tabs": [{"entries": [{"url": u, "title": t}], "index": 1} for u, t in tabs]}]
    }
    store = tmp_path / "recovery.jsonlz4"
    raw = json.dumps(session).encode()
    # One LZ4 sequence holding every byte as literals.
    n = len(raw)
    block = bytes([0xF0]) + bytes([255] * ((n - 15) // 255)) + bytes([(n - 15) % 255]) + raw
    store.write_bytes(session_tabs.MAGIC + n.to_bytes(4, "little") + block)

    assert session_tabs.tab_candidates(store) == [
        {
            "source": "open-tab",
            "score": "",
            "doi": "10.5555/real",
            "title": "Real paper",
            "container": "doi.org",
            "year": "",
            "type": "",
            "url": "https://doi.org/10.5555/real",
        }
    ]


# -------------------------------------- clipboard: PDF name from a window title


@pytest.mark.xfail(
    strict=True,
    reason="clipboard.find_pdf_on_disk hands a window-title file name to find -iname as a "
    "glob, so 'paper [v2].pdf' never finds the file of that name",
)
def test_a_pdf_named_in_a_window_title_is_found_by_its_literal_name(monkeypatch, tmp_path):
    """The name comes out of a window title -- text a web page or a file
    name controls -- and is passed to `find -iname` unescaped. No shell is
    involved, and the exact-name check after `find` stops a pattern from
    returning a DIFFERENT file (the control below); but `[`, which a file
    name may hold, is a bracket expression to `find`, so the real file is
    never matched."""
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: None)
    root = tmp_path / "Downloads"
    root.mkdir()
    for name in ("plain.pdf", "paper v.pdf", "paper [v2].pdf", "-newer.pdf"):
        (root / name).write_bytes(b"%PDF-1.4\n")

    # Positive controls: plain names, a name that reads as a find option,
    # and a pattern that matches another file all resolve to themselves only.
    assert clipboard.find_pdf_on_disk("plain.pdf", roots=[root]) == str(root / "plain.pdf")
    assert clipboard.find_pdf_on_disk("-newer.pdf", roots=[root]) == str(root / "-newer.pdf")
    assert clipboard.find_pdf_on_disk("paper [v].pdf", roots=[root]) is None

    name = clipboard.pdf_name_from_title("paper [v2].pdf - SumatraPDF")
    assert name == "paper [v2].pdf"
    assert clipboard.find_pdf_on_disk(name, roots=[root]) == str(root / "paper [v2].pdf")


# ------------------------------------------- corpus: remote XML stays defused


def test_an_entity_bomb_in_pmc_xml_fails_that_article_and_not_the_build(monkeypatch, tmp_path):
    """fullTextXML is remote input. An entity declaration is refused by
    defusedxml before expansion, the refusal is that one article's failure
    with its reason, and the next article is still indexed."""
    monkeypatch.setattr(corpus, "CORPUS_DIR", tmp_path / "corpus")
    monkeypatch.setattr(corpus, "DB_PATH", tmp_path / "corpus" / "figures.sqlite")
    monkeypatch.setattr(corpus, "IMAGE_DIR", tmp_path / "corpus" / "images")
    monkeypatch.setattr(corpus, "DESCRIPTOR_DIR", tmp_path / "corpus" / "descriptors")
    monkeypatch.setattr(
        pmc,
        "lookup_dois",
        lambda dois, batch=8: pmc.Lookup(
            records=[
                pmc.PmcRecord("10.1/bomb", "PMC1", "t", "2020", True),
                pmc.PmcRecord("10.1/good", "PMC2", "t", "2020", True),
            ],
            unreachable={},
        ),
    )
    bomb = (
        b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x "xxxxxxxxxx">'
        b'<!ENTITY y "&x;&x;&x;&x;&x;&x;&x;&x;&x;&x;">]><article>&y;</article>'
    )
    good = (
        b'<article xmlns:xlink="http://www.w3.org/1999/xlink"><fig><label>Figure 1</label>'
        b'<caption>Cap</caption><graphic xlink:href="f1.jpg"/></fig></article>'
    )
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), "red").save(buf, "PNG")
    s3 = pmc.S3_BUCKET
    answers = {
        pmc.FULLTEXT.format(pmcid="PMC1"): bomb,
        pmc.FULLTEXT.format(pmcid="PMC2"): good,
        f"{s3}/?list-type=2&delimiter=/&prefix=PMC2.": b"<Prefix>PMC2.1/</Prefix>",
        f"{s3}/?list-type=2&prefix=PMC2.1/": b"<Key>PMC2.1/f1.jpg</Key>",
        pmc.OA_SERVICE.format(pmcid="PMC2"): b'<record license="CC BY"/>',
        f"{s3}/PMC2.1/f1.jpg": buf.getvalue(),
    }
    monkeypatch.setattr(pmc, "_get", lambda url, **kw: answers[url])

    got = corpus.build(["10.1/bomb", "10.1/good"])

    assert [(o.doi, o.pmcid, o.status) for o in got] == [
        ("10.1/bomb", "PMC1", "failed"),
        ("10.1/good", "PMC2", "indexed"),
    ]
    assert got[0].detail.startswith("EntitiesForbidden(name='x'")
    rows = corpus.all_rows(corpus.connect())
    assert [(r.pmcid, r.label, r.image_path, r.licence) for r in rows] == [
        ("PMC2", "Figure 1", "PMC2/f1.jpg", "CC BY")
    ]
    assert (tmp_path / "corpus" / "images" / "PMC2" / "f1.jpg").read_bytes() == buf.getvalue()
