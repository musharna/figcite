"""Logging audit: what figcite prints on success and failure, and what it must not.

figcite has no `logging` module. Its logs are what it prints:

- CLI stdout/stderr, including `cli.main`'s top-level "error: ..." line;
- the clipboard watcher's stdout, which `figcite autostart` sends to
  `watch.log` (`figcite watch --hours N >> watch.log 2>&1`). Nobody reads it
  live, and `figcite autostart status` prints its tail;
- evidence strings written into `<capture>.pending.json` and into the filed
  record's `note`, which together are the trail of why a capture was filed as
  it was.

Three properties are checked here, each against the real code path:

1. A Zotero API key never reaches any of those outputs. The key is sent in a
   request header. `requests` validates header values before connecting, and
   when it refuses one its exception message QUOTES THE VALUE. A key read from
   a Windows text file keeps its trailing carriage return (`$(cat key.txt)`
   strips only the newline), so this is the ordinary failure in this tool's
   home environment (WSL), not a contrived one. The header check here is the
   real `requests` code; only `HTTPAdapter.send`, the step that would open a
   socket, is replaced.
2. A failure is reported with enough to act on: the reason a config file was
   refused, and the exception's type when its message is empty.
3. Success output names what was done and nothing secret.

Strict xfails are bugs found by this audit. Each one fails today for the
reason given, and turns into an XPASS (a failure under strict) once fixed.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest
import requests
import requests.adapters
from PIL import Image

from figcite import cli, corpus, store
from figcite import clipboard as C
from figcite import zotero
from figcite.provenance import sha256_file

# A made-up key in Zotero's shape. Never a real credential.
KEY = "Zk3yAbCdEf0123456789xy"
CRLF_KEY = KEY + "\r"
LIB = "4242"
TRACEBACK_HINT = "  (FIGCITE_TRACEBACK=1 for the full traceback)"

_ZOTERO_ENV = (
    "FIGCITE_ZOTERO_API_KEY",
    "ZOTERO_API_KEY",
    "FIGCITE_ZOTERO_LIBRARY_ID",
    "ZOTERO_LIBRARY_ID",
    "FIGCITE_ZOTERO_LIBRARY_TYPE",
    "ZOTERO_LIBRARY_TYPE",
)

ONE_ITEM = [
    {
        "data": {
            "key": "ABCD1234",
            "title": "Array programming with NumPy",
            "DOI": "10.1038/s41586-020-2649-2",
            "itemType": "journalArticle",
            "creators": [{"lastName": "Harris"}],
            "date": "2020",
        }
    }
]


class Transport:
    """Stands in for `HTTPAdapter.send`, the one step that would open a socket.

    Everything before it -- building the request and validating its headers --
    is the real `requests`. Each request that gets this far is recorded as
    (url, Zotero-API-Key header), so a test can tell a key that was sent from
    one that was refused before sending.
    """

    def __init__(self):
        self.status = 200
        self.body: object = []
        self.sent: list[tuple[str, str]] = []

    def __call__(self, request, **_kwargs):
        self.sent.append((request.url, request.headers.get("Zotero-API-Key")))
        r = requests.Response()
        r.status_code = self.status
        r._content = json.dumps(self.body).encode("utf-8")
        r.headers["Content-Type"] = "application/json"
        r.url = request.url
        r.request = request
        r.encoding = "utf-8"
        return r


@pytest.fixture
def zot(tmp_path, monkeypatch):
    """A private Zotero config, cache and transport for one test."""
    for var in _ZOTERO_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(zotero, "CONFIG_FILE", tmp_path / "zotero.json")
    monkeypatch.setattr(zotero, "CACHE_DIR", tmp_path / "zotero-cache")
    t = Transport()
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", t)
    return t


def _use_key(monkeypatch, key: str) -> None:
    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", key)
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", LIB)


def _drop_snapshot() -> None:
    """Forget the cached library, so the next lookup goes to the API again."""
    shutil.rmtree(zotero.CACHE_DIR, ignore_errors=True)


# ------------------------------------------------- 1. the API key stays secret


@pytest.mark.xfail(
    strict=True,
    reason="zotero._get wraps requests' InvalidHeader text, which quotes the API key verbatim",
)
def test_a_key_requests_refuses_is_not_quoted_in_the_lookup_error(zot, monkeypatch):
    path = f"/users/{LIB}/items"

    # Positive control: a clean key is sent, once, in the header, and the
    # request succeeds.
    _use_key(monkeypatch, KEY)
    r = zotero._get(path, KEY)
    assert r.status_code == 200
    assert zot.sent == [(f"https://api.zotero.org{path}", KEY)]

    # The same key with the carriage return a Windows text file leaves on it.
    with pytest.raises(zotero.LookupUnavailable) as ei:
        zotero._get(path, CRLF_KEY)
    message = str(ei.value)
    assert zot.sent == [(f"https://api.zotero.org{path}", KEY)], "refused before sending"
    assert message.startswith("Zotero request failed: "), message
    assert KEY not in message, f"the API key is in the error text: {message!r}"


@pytest.mark.xfail(
    strict=True,
    reason="`figcite zotero configure` prints the API key to stderr when requests refuses it",
)
def test_zotero_configure_never_prints_the_key(zot, monkeypatch, capsys):
    cfg = zotero.CONFIG_FILE

    # Positive control: a clean key is stored, verified, and not printed.
    rc = cli.main(["zotero", "configure", "--api-key", KEY, "--library-id", LIB])
    out, err = capsys.readouterr()
    assert rc == 0, err
    assert err == ""
    assert out.splitlines()[0] == f"wrote {cfg} (mode 0600)"
    assert out.splitlines()[-1] == "  verified: 0 item(s) readable"
    assert len(zot.sent) == 1 and zot.sent[0][1] == KEY
    assert KEY not in out

    # The key as `--api-key "$(cat key.txt)"` delivers it from a CRLF file.
    _drop_snapshot()
    rc = cli.main(["zotero", "configure", "--api-key", CRLF_KEY, "--library-id", LIB])
    out, err = capsys.readouterr()
    assert rc == 1
    assert err.startswith("  but the library could not be read: Zotero request failed: "), err
    assert len(zot.sent) == 1, "the refused key never left the process"
    assert KEY not in out + err, f"the API key reached the terminal: {err!r}"


def _stage_capture(tmp_path, title: str):
    png = tmp_path / "clip-20261215-101112-AB12CD34.png"
    Image.new("RGB", (40, 30), (200, 10, 10)).save(png)
    cap = {"process": "notepad", "title": title}
    (tmp_path / "clip-20261215-101112-AB12CD34.capture.json").write_text(
        json.dumps(cap), encoding="utf-8"
    )
    return png


@pytest.mark.xfail(
    strict=True,
    reason="the watcher's evidence line (watch.log) and pending.json carry the API key verbatim",
)
def test_the_watch_log_never_carries_the_key(zot, monkeypatch, tmp_path, capsys):
    """`enrich` is what prints the per-capture line that lands in watch.log."""
    title = "Array programming with NumPy and friends"
    png = _stage_capture(tmp_path, title)
    pending_file = tmp_path / "clip-20261215-101112-AB12CD34.pending.json"
    note = f"no rule for process 'notepad' with title '{title}'"

    # Positive control: a clean key reaches the (empty) library and the line
    # says so in full.
    _use_key(monkeypatch, KEY)
    C.enrich(png)
    out = capsys.readouterr().out
    assert out == f"    no source inferred: {note}; Zotero library snapshot is empty\n"
    assert zot.sent[0][1] == KEY
    assert KEY not in pending_file.read_text(encoding="utf-8")

    # The CRLF key: the line still says the library was unreachable...
    _drop_snapshot()
    _use_key(monkeypatch, CRLF_KEY)
    C.enrich(png)
    out = capsys.readouterr().out
    assert out.startswith(
        f"    no source inferred: {note}; Zotero unreachable (Zotero request failed: "
    ), out
    assert out.endswith(") -- this is NOT a miss\n"), out
    assert len(zot.sent) == 1, "the refused key never left the process"
    # ...but must not say what the key is, in the log or in the pending file.
    pending = pending_file.read_text(encoding="utf-8")
    assert KEY not in out, f"the API key is in watch.log: {out!r}"
    assert KEY not in pending, "the API key is in pending.json"


def test_zotero_status_names_the_library_and_never_the_key(zot, monkeypatch, capsys):
    """Success and a refused key both report what happened without the key."""
    _use_key(monkeypatch, KEY)
    zot.body = ONE_ITEM

    rc = cli.main(["zotero", "status"])
    out, err = capsys.readouterr()
    assert rc == 0, err
    assert out.splitlines() == [
        f"Zotero: configured  -> users/{LIB}",
        "  1 item(s) cached, 1 resolvable to a DOI",
        "    from the DOI field: 1",
        "    from a doi.org URL: 0",
        "  1 unambiguous title(s)",
    ]
    assert err == ""
    assert zot.sent[0][1] == KEY

    # Zotero refuses the key: the status says so, and says which status.
    _drop_snapshot()
    zot.status = 403
    rc = cli.main(["zotero", "status"])
    out, err = capsys.readouterr()
    assert rc == 1
    assert out.splitlines() == [
        f"Zotero: configured  -> users/{LIB}",
        "  library unavailable: Zotero refused the API key (403). "
        "The key may lack access to this library.",
    ]
    assert KEY not in out + err


def test_zotero_sync_reports_counts_and_where_it_wrote_without_the_key(zot, monkeypatch, capsys):
    _use_key(monkeypatch, KEY)
    zot.body = ONE_ITEM
    rc = cli.main(["zotero", "sync"])
    out, err = capsys.readouterr()
    cache = zotero.CACHE_DIR / f"user-{LIB}.json"
    assert rc == 0, err
    assert out.splitlines() == [
        "fetching library from the Zotero API...",
        "    fetched 1 items...",
        "1 item(s), 1 resolvable to a DOI",
        f"cached: {cache}",
    ]
    assert KEY not in out + err
    # The snapshot on disk is not a credential store either.
    snapshot = cache.read_text(encoding="utf-8")
    assert json.loads(snapshot)["library"] == f"users/{LIB}"
    assert KEY not in snapshot

    # Negative: a 500 is reported through cli.main with the status code.
    _drop_snapshot()
    zot.status = 500
    rc = cli.main(["zotero", "sync"])
    out, err = capsys.readouterr()
    assert rc == 1
    first, hint = err.splitlines()
    assert first.startswith("error: ")
    assert first.endswith("Zotero returned 500; try again later"), first
    assert hint == TRACEBACK_HINT
    assert KEY not in out + err


# --------------------------------------------- 2. failures carry their reason


def test_a_world_readable_config_is_refused_with_the_fix_and_without_the_key(zot):
    cfg = zotero.save_credentials(KEY, LIB)
    assert zotero.credentials() == (KEY, LIB, "user")  # positive control at 0600

    os.chmod(cfg, 0o644)
    with pytest.raises(zotero.NotConfigured) as ei:
        zotero.credentials()
    assert str(ei.value) == (
        f"{cfg} is mode 644 and holds a live API key; refusing to read it. "
        f"Fix with: chmod 600 {cfg}"
    )
    assert KEY not in str(ei.value)


@pytest.mark.xfail(
    strict=True,
    reason="`figcite zotero status` says NOT CONFIGURED for a refused config file and drops why",
)
def test_zotero_status_says_why_a_config_file_was_refused(zot, capsys):
    cfg = zotero.save_credentials(KEY, LIB)
    zot.body = []

    # Positive control: a 0600 file is read and the library reported.
    rc = cli.main(["zotero", "status"])
    out, _ = capsys.readouterr()
    assert rc == 0
    assert out.splitlines()[0] == f"Zotero: configured  -> users/{LIB}"

    # The file's mode is loosened (a restore, a `cp`, a sync tool). credentials()
    # knows exactly why it refuses; the status must pass that on rather than
    # tell the user to export variables they already configured.
    os.chmod(cfg, 0o644)
    rc = cli.main(["zotero", "status"])
    out, err = capsys.readouterr()
    assert rc == 1
    assert out.splitlines()[0] == "Zotero: NOT CONFIGURED"
    assert f"chmod 600 {cfg}" in out + err, f"the reason was dropped: {out!r}"
    assert KEY not in out + err


def _raises(exc):
    def boom(*_a, **_kw):
        raise exc

    return boom


@pytest.mark.xfail(
    strict=True,
    reason="cli.main prints only str(e); an exception with no message prints a bare 'error: '",
)
def test_the_top_level_error_line_names_the_exception_type(monkeypatch, capsys):
    # Positive control: the message is printed, then the traceback hint. Only
    # the message is pinned, not the format around it: naming the type
    # ("error: OSError: Truncated File Read") is the fix, and must pass this.
    monkeypatch.setattr(corpus, "status", _raises(OSError("Truncated File Read")))
    rc = cli.main(["corpus", "status"])
    err = capsys.readouterr().err
    assert rc == 1
    first, hint = err.splitlines()
    assert first.startswith("error: ") and first.endswith("Truncated File Read"), first
    assert hint == TRACEBACK_HINT

    # MemoryError() from decoding a huge image carries no message at all.
    monkeypatch.setattr(corpus, "status", _raises(MemoryError()))
    rc = cli.main(["corpus", "status"])
    err = capsys.readouterr().err
    assert rc == 1
    first = err.splitlines()[0]
    assert first.startswith("error: ")
    assert "MemoryError" in first, f"nothing says what failed: {first!r}"


class _Watcher:
    """Stands in for `subprocess.Popen` and the PowerShell watcher it starts."""

    def __init__(self, lines):
        self._lines = lines
        self.stdin = None  # no handback in these tests
        self.stdout = None

    def __call__(self, *_a, **_kw):
        self.stdout = iter(f"{line}\n" for line in self._lines)
        return self

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        pass


def _watch_once(tmp_path, monkeypatch, enrich_error) -> None:
    """Run the real `watch` over one CAPTURED line whose inference raises.

    What it prints is read back through `capsys` by the caller.
    """
    win_staging = r"C:\Users\Jane Doe\.figcite\staging"
    staging = tmp_path / "staging"
    staging.mkdir(exist_ok=True)
    name = "clip-20261215-101112-AB12CD34.png"
    Image.new("RGB", (40, 30), (200, 10, 10)).save(staging / name)
    ps = tmp_path / "powershell.exe"
    ps.write_bytes(b"")
    monkeypatch.setattr(C, "PS_EXE", str(ps))
    monkeypatch.setattr(C, "staging_dirs", lambda: (win_staging, staging))
    monkeypatch.setattr(C, "win_to_wsl", lambda p: str(staging / p.rsplit("\\", 1)[-1]))
    monkeypatch.setattr(C, "wsl_to_win", lambda p: str(p))
    monkeypatch.setattr(C, "enrich", _raises(enrich_error))
    monkeypatch.setattr(C, "auto_finalize", _raises(AssertionError("not reached")))
    monkeypatch.setattr(subprocess, "Popen", _Watcher([f"CAPTURED {win_staging}\\{name}"]))
    assert C.watch(max_hours=1.0) == 0


@pytest.mark.xfail(
    strict=True,
    reason="watch.log's '(inference failed: ...)' line prints only str(e); a messageless error is blank",
)
def test_the_watch_log_names_the_type_of_a_failed_inference(tmp_path, monkeypatch, capsys):
    name = "clip-20261215-101112-AB12CD34.png"

    # Positive control: an error with a message is logged with it. The format
    # around the message is left free, so a fix that names the type passes.
    _watch_once(tmp_path, monkeypatch, RuntimeError("Zotero lookup errored: 503"))
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3, lines
    assert lines[1] == f"  captured {name}"
    assert lines[2].startswith("    (inference failed: ")
    assert lines[2].endswith("Zotero lookup errored: 503)"), lines[2]

    # The same failure with no message: watch.log is read later, by someone
    # with no terminal and no FIGCITE_TRACEBACK, so this line is all there is.
    _watch_once(tmp_path, monkeypatch, MemoryError())
    lines = capsys.readouterr().out.splitlines()
    assert lines[1] == f"  captured {name}"
    assert lines[2].startswith("    (inference failed: ")
    assert "MemoryError" in lines[2], f"nothing says what failed: {lines[2]!r}"


@pytest.mark.xfail(
    strict=True,
    reason="auto_finalize logs and records only str(e) when the citation lookup fails",
)
def test_a_failed_citation_lookup_names_its_type_in_the_log_and_the_record(
    tmp_path, monkeypatch, capsys
):
    from figcite import crossref

    monkeypatch.setattr(store, "LIBRARY", tmp_path / "library")
    pending = {
        "capture": {"process": "firefox", "title": "A paper"},
        "inference": {
            "kind": "clipboard-from-web",
            "doi": "10.1038/s41586-020-2649-2",
            "grounded": True,
            "doi_evidence": "exact title in Firefox history",
        },
    }

    def filed(exc, stem):
        png = tmp_path / f"{stem}.png"
        Image.new("RGB", (40, 30), (10, 10, 200 if stem.endswith("1") else 100)).save(png)
        monkeypatch.setattr(crossref, "record_from_doi", _raises(exc))
        dest = C.auto_finalize(png, pending)
        return capsys.readouterr().out.splitlines(), store.get(sha256_file(dest))

    # Positive control: a message is logged and kept as the record's note. The
    # format around it is left free, so a fix that names the type passes.
    lines, rec = filed(LookupError("DOI not found in CrossRef: x"), "clip-1")
    assert lines[0].startswith("    (citation lookup failed, filing with context only: ")
    assert lines[0].endswith("DOI not found in CrossRef: x)"), lines[0]
    assert rec.note.startswith("citation lookup failed: ")
    assert rec.note.endswith("DOI not found in CrossRef: x"), rec.note
    assert rec.confirmed is False

    # No message: the log line and the note must still say what failed.
    lines, rec = filed(MemoryError(), "clip-2")
    assert lines[0].startswith("    (citation lookup failed, filing with context only: ")
    assert rec.confirmed is False
    assert "MemoryError" in lines[0], f"nothing says what failed: {lines[0]!r}"
    assert "MemoryError" in rec.note, f"the record keeps no reason: {rec.note!r}"
