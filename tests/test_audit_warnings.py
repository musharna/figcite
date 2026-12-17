"""Warnings hygiene: the public paths, run with every warning recorded.

Each test drives one public path inside `warnings.catch_warnings(record=True)`
with `simplefilter("always")` and a `gc.collect()` before the block closes, so
a handle the code drops without closing reaches its finaliser while the
recorder is still listening. What the code leaks is then a list of strings the
test can compare exactly, instead of an "Exception ignored in" line that pytest
reports against whichever test happens to be running when the collector runs.

The ResourceWarnings below are silent by default; they surface under
`python -X dev`, `-W error`, and in any embedding application that turns them
on. A dropped sqlite connection or file handle is also only closed when the
interpreter collects it, which CPython does at once by reference counting but
other interpreters, and any reference cycle, do not.

Every test also asserts the value the path returns, so a fix that stops the
warning by skipping the work cannot pass. A bug the audit found is kept as a
strict xfail with `raises=AssertionError`: it must fail on the warning
assertion and nothing else, and it turns red the moment the bug is fixed so
the marker can come off.

Network: none. `pmc.lookup_dois` is replaced where `corpus.build` would call
it, and conftest's `_block_network` refuses any other non-loopback connect.
Subprocesses: only `sys.executable -c ...`; no PowerShell, no GUI app.
"""

from __future__ import annotations

import gc
import hashlib
import io
import signal
import sqlite3
import subprocess
import sys
import warnings
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from figcite import browser, clipboard, corpus, mplhook, pdfdeck, pdfgrab, provenance, service
from figcite import pmc, store
from figcite.provenance import Record


@contextmanager
def _recorded():
    """Every warning raised inside the block, collected garbage included."""
    with warnings.catch_warnings(record=True) as got:
        warnings.simplefilter("always")
        # Garbage an EARLIER test left behind is collected here and its
        # warnings dropped, so only what the block itself leaks is reported.
        gc.collect()
        del got[:]
        yield got
        gc.collect()


def _text(got) -> list[str]:
    return [f"{w.category.__name__}: {w.message}" for w in got]


def _png(path: Path, colour=(200, 30, 30), size=(48, 32)) -> Path:
    im = Image.new("RGB", size, colour)
    # A gradient, so dhash has something to hash and the corpus guard
    # `can_compare_dhash` does not refuse it as a flat fill.
    for x in range(size[0]):
        for y in range(size[1]):
            im.putpixel((x, y), ((x * 5) % 256, (y * 7) % 256, (x * y) % 256))
    im.save(path, "PNG")
    return path


def _row(dhash: str, doi: str = "10.1/other") -> corpus.FigureRow:
    return corpus.FigureRow(
        pmcid="PMC1",
        doi=doi,
        label="Figure 1",
        caption="A caption",
        licence="CC BY",
        source_url="https://example.org/f1.jpg",
        dhash=dhash,
        width=48,
        height=32,
        image_path="PMC1/f1.jpg",
    )


# ------------------------------------------------------------ the recorder


def test_the_recorder_sees_a_dropped_file_and_not_a_closed_one(tmp_path):
    """Control for every test below: a leak is visible here, a clean path is not.

    Without this, an empty list from `_recorded` could mean the recorder never
    saw the finaliser run (a filter installed too late, a collect too early),
    and every "no warnings" assertion in this file would pass on leaky code.
    """
    p = tmp_path / "x.bin"
    p.write_bytes(b"abc")

    with _recorded() as leaked:
        assert open(p, "rb").read() == b"abc"  # the dropped handle IS the test
    assert _text(leaked) == [f"ResourceWarning: unclosed file <_io.BufferedReader name='{p}'>"]

    with _recorded() as clean:
        with open(p, "rb") as fh:
            assert fh.read() == b"abc"
    assert _text(clean) == []


def test_the_recorder_sees_a_dropped_sqlite_connection(tmp_path):
    """The same control for sqlite, which warns on 3.13+ only."""
    if sys.version_info < (3, 13):
        pytest.skip("sqlite3.Connection warns when dropped open from Python 3.13")
    db = tmp_path / "x.sqlite"

    def leak():
        sqlite3.connect(db).execute("SELECT 1").fetchone()

    with _recorded() as leaked:
        leak()
    assert [w.category for w in leaked] == [ResourceWarning]
    assert str(leaked[0].message).startswith("unclosed database in <sqlite3.Connection")

    with _recorded() as clean:
        con = sqlite3.connect(db)
        assert con.execute("SELECT 1").fetchone() == (1,)
        con.close()
    assert _text(clean) == []


# ------------------------------------------------------------ the corpus
#
# On Python 3.13+ a sqlite3.Connection dropped open raises "ResourceWarning:
# unclosed database" (the control above shows it). Older interpreters drop it
# silently, and CI may run one, so the corpus tests assert the state that
# causes the warning -- the connection is still open after the call returns --
# which holds on every version, rather than the warning itself.


@pytest.fixture
def opened(monkeypatch):
    """Every sqlite3 connection opened during the test, real and unchanged.

    Closed at teardown, so a connection the code under test leaked does not
    outlive the test and surface as another test's warning.
    """
    seen: list = []
    real = sqlite3.connect

    def connect(*a, **kw):
        con = real(*a, **kw)
        seen.append(con)
        return con

    monkeypatch.setattr(sqlite3, "connect", connect)
    yield seen
    for con in seen:
        con.close()


def _still_open(con) -> bool:
    try:
        con.execute("SELECT 1")
    except sqlite3.ProgrammingError:  # "Cannot operate on a closed database."
        return False
    return True


# Was a strict xfail until the fix landed: corpus.status opens the corpus sqlite connection
# and never closes it
def test_corpus_status_closes_its_connection(opened):
    """`figcite corpus status` -> corpus.status (figcite/corpus.py:188)."""
    st = corpus.status()
    assert st == {"figures": 0, "papers": 0}
    assert [_still_open(c) for c in opened] == [False]


# Was a strict xfail until the fix landed: corpus.duplicates_of_dhash opens a sqlite
# connection per call and never closes it
def test_duplicates_of_dhash_closes_its_connection(tmp_path, opened):
    """corpus.duplicates_of_dhash (figcite/corpus.py:280).

    `figcite audit` reaches this once PER PICTURE via service._duplicate_dois,
    so a 100-picture deck drops 100 open connections; `figcite whereis
    --duplicates` (service.duplicates -> corpus.duplicates_of) drops one.
    """
    dh = provenance.dhash_bytes(_png(tmp_path / "f.png").read_bytes())
    assert corpus.can_compare_dhash(dh)
    con = corpus.connect()
    corpus.upsert(con, _row(dh))
    con.close()
    del opened[:]  # the test's own setup connection, closed above

    found = corpus.duplicates_of_dhash(dh, credited_doi="10.1/mine")
    assert [(r.doi, r.dhash) for r in found] == [("10.1/other", dh)]
    assert corpus.duplicates_of_dhash(dh, credited_doi="10.1/other") == []
    assert [_still_open(c) for c in opened] == [False, False]


# Was a strict xfail until the fix landed: corpus.build opens the corpus sqlite connection
# and never closes it
def test_corpus_build_closes_its_connection(monkeypatch, opened):
    """`figcite corpus build` -> corpus.build (figcite/corpus.py:112).

    The lookup is replaced (no network); every DOI comes back unknown to
    Europe PMC, so build does no per-paper work and the only handle it holds
    is its own connection.
    """
    seen: list[list[str]] = []

    def lookup(dois, batch=8):
        seen.append(list(dois))
        return SimpleNamespace(records=[], unreachable={})

    monkeypatch.setattr(pmc, "lookup_dois", lookup)
    out = corpus.build(["10.1/a", "10.1/b"])
    assert seen == [["10.1/a", "10.1/b"]]
    assert [(o.doi, o.pmcid, o.status, o.detail) for o in out] == [
        ("10.1/a", "", "not-in-europe-pmc", ""),
        ("10.1/b", "", "not-in-europe-pmc", ""),
    ]
    assert [_still_open(c) for c in opened] == [False]


def test_connect_closes_its_connection_when_the_schema_fails(monkeypatch, opened):
    """corpus.connect hands back an open connection, and when the schema
    script fails it closes the one it opened before raising, so the caller,
    which never got it, is not left to drop it open."""
    con = corpus.connect()
    assert [_still_open(c) for c in opened] == [True]
    con.close()
    del opened[:]

    monkeypatch.setattr(corpus, "SCHEMA", "THIS IS NOT SQL;")
    with pytest.raises(sqlite3.OperationalError, match="syntax error"):
        corpus.connect()
    assert [_still_open(c) for c in opened] == [False]


# Was a strict xfail until the fix landed: service.whereis opens the corpus sqlite connection
# and never closes it
def test_whereis_closes_its_corpus_connection(tmp_path, opened):
    """`figcite whereis <image>` and the UI's whereis route -> service.whereis
    (figcite/service.py:705)."""
    img = _png(tmp_path / "q.png")
    out = service.whereis(str(img))
    assert out["verdict"] == "could-not-decide"
    assert out["matches"] == []
    assert [_still_open(c) for c in opened] == [False]


def test_history_query_closes_its_connection(tmp_path, request):
    """Positive control on the same boundary: browser._query_history closes.

    Proves a sqlite read in this package CAN come back with no warning and
    closed, so the corpus failures above are about the corpus, not about the
    recorder or the `opened` spy.
    """
    db = tmp_path / "places.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (v INTEGER)")
    con.executemany("INSERT INTO t VALUES (?)", [(1,), (2,)])
    con.commit()
    assert _still_open(con) is True
    con.close()
    assert _still_open(con) is False

    with _recorded() as got:
        rows = browser._query_history(db, "SELECT v FROM t ORDER BY v", ())
    assert rows == [(1,), (2,)]
    assert _text(got) == []

    # Installed only now: the spy keeps every connection alive, which would
    # hide the warning the block above checks for.
    opened = request.getfixturevalue("opened")
    assert browser._query_history(db, "SELECT v FROM t WHERE v > ?", (1,)) == [(2,)]
    assert [_still_open(c) for c in opened] == [False]

    with pytest.raises(browser.HistoryUnreadable, match="could not read the Firefox history"):
        browser._query_history(db, "SELECT v FROM no_such_table", ())


# ------------------------------------------------------------ embedding a record


def _rec() -> Record:
    return Record(doi="10.1/x", citation="Müller, A. (2020). A title.", short_cite="Müller 2020")


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="provenance.embed reads the file it wrote with open(dst).read() and never closes it",
)
def test_embed_closes_the_file_it_wrote(tmp_path):
    """`figcite tag` and every capture filing -> _actions.finalize ->
    provenance.embed (figcite/provenance.py:327)."""
    src = _png(tmp_path / "in.png")
    dst = tmp_path / "out.png"
    with _recorded() as got:
        rec = provenance.embed(src, dst, _rec())
    assert rec.sha256 == hashlib.sha256(dst.read_bytes()).hexdigest()
    assert provenance.read_embedded(dst.read_bytes()).doi == "10.1/x"
    assert _text(got) == []


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="provenance.embed leaves a multi-frame source (GIF) open: Image.open(src) is never closed",
)
def test_embed_closes_a_multi_frame_source(tmp_path):
    """provenance.embed (figcite/provenance.py:299) on an animated GIF.

    Pillow closes a single-frame file once it has decoded it, but keeps a
    multi-frame one open for `seek()`, so the source stays open until the
    collector reaches `im`. Only warnings naming the SOURCE are asserted, so
    this stays independent of the output-file leak above.
    """
    src = tmp_path / "anim.gif"
    frames = [Image.new("P", (24, 24), i) for i in (1, 2, 3)]
    frames[0].save(src, save_all=True, append_images=frames[1:])
    dst = tmp_path / "out.gif"

    with _recorded() as got:
        rec = provenance.embed(src, dst, _rec())
    written = tmp_path / "out.png"  # a GIF is filed as a PNG beside the name asked for
    assert not dst.exists()
    assert rec.sha256 == hashlib.sha256(written.read_bytes()).hexdigest()
    assert [t for t in _text(got) if str(src) in t] == []


# Was a strict xfail until the fix landed: mplhook.savefig reads the saved figure with
# open(path).read() and never closes it
def test_mplhook_savefig_closes_the_figure_it_read(tmp_path, monkeypatch):
    """figcite.mplhook.savefig (figcite/mplhook.py:81).

    The figure is a stand-in whose `savefig` writes a real PNG with Pillow
    (matplotlib is not a dependency); `git rev-parse` runs for real in
    tmp_path, which is not a repository, so the commit is None.
    """
    monkeypatch.chdir(tmp_path)
    calls = []

    class Fig:
        def savefig(self, path, metadata=None, **kw):
            calls.append((Path(path).name, metadata["Software"], kw["dpi"]))
            _png(Path(path))

    out = tmp_path / "fig.png"
    with _recorded() as got:
        rec = mplhook.savefig(Fig(), str(out), cite="This work", register=False)
    assert calls == [("fig.png", "figcite", 300)]
    assert rec.sha256 == hashlib.sha256(out.read_bytes()).hexdigest()
    assert rec.source_detail["git_commit"] is None
    assert [t for t in _text(got) if str(out) in t] == []


# ------------------------------------------------------------ the clipboard watcher


def _python_for_powershell(monkeypatch, script: str) -> list:
    """Make `watch` start `python -c script` where it would start PowerShell.

    Only the watcher's own command is swapped; every other subprocess (the
    `wslpath` calls in staging_dirs) still runs as written.
    """
    started: list = []
    real = subprocess.Popen

    def popen(cmd, *a, **kw):
        if cmd and cmd[0] == clipboard.PS_EXE:
            proc = real([sys.executable, "-c", script], *a, **kw)
            started.append(proc)
            return proc
        return real(cmd, *a, **kw)

    monkeypatch.setattr(clipboard, "PS_EXE", sys.executable)
    monkeypatch.setattr(clipboard.subprocess, "Popen", popen)
    return started


# Was a strict xfail until the fix landed: clipboard.watch never closes the watcher's stdout pipe
# after the child exits
def test_watch_closes_the_watcher_pipe(monkeypatch, capsys):
    """`figcite watch` -> clipboard.watch (figcite/clipboard.py:443, _stop at 544).

    A real child process stands in for the PowerShell watcher: it prints one
    status line and exits. `_stop` closes stdin and reaps the child, but the
    stdout pipe `watch` iterated is left for the collector.
    """
    started = _python_for_powershell(monkeypatch, "print('WATCH_READY')")
    with _recorded() as got:
        rc = clipboard.watch(resolve=False, auto_confirm=False, handback=False)
        assert len(started) == 1
        assert started[0].returncode == 0
        assert started[0].stdin.closed
        stdout_closed = started[0].stdout.closed
        started.clear()  # drop the test's reference so the pipe's finaliser runs
    assert rc == 0
    assert "  WATCH_READY\n" in capsys.readouterr().out
    assert stdout_closed is True
    assert _text(got) == []


class _ShortWait(subprocess.Popen):
    """A real Popen whose `wait` gives up after 2 s instead of 15.

    `_stop` waits 15 s for a polite exit before terminating; shortening only
    the wait keeps the test fast without changing which branch runs.
    """

    def wait(self, timeout=None):
        return super().wait(timeout=None if timeout is None else min(timeout, 2.0))


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="clipboard._stop terminates a watcher that ignores stdin EOF but never reaps it",
)
def test_stop_reaps_a_watcher_it_had_to_terminate():
    """clipboard._stop (figcite/clipboard.py:544-563).

    A child left un-reaped is what makes `Popen.__del__` raise
    "ResourceWarning: subprocess N is still running" and leaves a zombie until
    the collector finds the Popen. Asserted on `returncode` rather than on the
    warning, because whether the finaliser warns depends on whether SIGTERM
    has landed by the time it runs; `returncode` after `_stop` does not.
    """
    polite = _ShortWait(
        [sys.executable, "-c", "import sys; sys.stdin.read()"],
        stdin=subprocess.PIPE,
    )
    clipboard._stop(polite)
    assert polite.returncode == 0  # positive control: closing stdin was enough

    stubborn = _ShortWait(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdin=subprocess.PIPE,
    )
    try:
        clipboard._stop(stubborn)
        reaped = stubborn.returncode
    finally:
        if stubborn.returncode is None:
            stubborn.kill()
        subprocess.Popen.wait(stubborn, timeout=10)
    assert reaped == -signal.SIGTERM


# ------------------------------------------------------------ the local web UI


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="web.serve never closes its listening socket when Ctrl-C ends serve_forever",
)
def test_ui_closes_its_socket_on_ctrl_c(monkeypatch, capsys):
    """`figcite ui` -> web.serve (figcite/web.py:406-438).

    Ctrl-C is the only way the UI stops, and it reaches `serve` as a
    KeyboardInterrupt out of `serve_forever`; nothing closes the server, so
    `python -X dev -m figcite ui` ends with "ResourceWarning: unclosed
    <socket.socket ... laddr=('127.0.0.1', ...)>" after the traceback.

    The server is real and serves one real request over loopback first (the
    positive control); `_thread.interrupt_main` then delivers the same
    KeyboardInterrupt a Ctrl-C does, and only after that request has been
    answered, so it always lands inside `serve`.
    """
    import _thread
    import threading
    import urllib.request

    from figcite import web

    made: list = []
    ready = threading.Event()
    real_make = web.make_server

    def make_server(port):
        srv = real_make(port)
        made.append(srv)
        ready.set()
        return srv

    monkeypatch.setattr(web, "make_server", make_server)
    statuses: list[int] = []

    def visit_then_interrupt():
        try:
            assert ready.wait(10)
            port = made[0].server_address[1]
            # No proxy: an HTTP_PROXY in the environment must not carry a
            # loopback request off the machine.
            direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with direct.open(f"http://127.0.0.1:{port}/", timeout=10) as r:
                statuses.append(r.status)
        finally:
            _thread.interrupt_main()

    t = threading.Thread(target=visit_then_interrupt)
    t.start()
    try:
        with pytest.raises(KeyboardInterrupt):
            web.serve(port=0)
    finally:
        t.join(10)
    srv = made[0]
    port = srv.server_address[1]
    closed = srv.socket.fileno() == -1
    srv.server_close()

    assert statuses == [200]
    assert capsys.readouterr().out == f"figcite ui: http://127.0.0.1:{port}\n"
    assert closed is True


# ------------------------------------------------------------ paths that are clean


def test_store_round_trip_is_warning_free(tmp_path):
    """store.put / store.all_records: the manifest is opened with `with`."""
    rec = Record(sha256="ab" * 32, dhash="0f" * 8, doi="10.1/s", citation="C.", short_cite="C")
    with _recorded() as got:
        store.put(rec)
        back = store.all_records()
    assert list(back) == ["ab" * 32]
    assert back["ab" * 32].doi == "10.1/s"
    assert _text(got) == []


def _pdf_with_image(path: Path, doi: str) -> Path:
    import pymupdf

    buf = io.BytesIO()
    _png(Path(path.parent / "img.png"))
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_image(pymupdf.Rect(72, 72, 360, 264), filename=str(path.parent / "img.png"))
    page.insert_text((72, 300), f"doi:{doi}")
    doc.set_metadata({"subject": f"https://doi.org/{doi}"})
    doc.save(buf)
    doc.close()
    path.write_bytes(buf.getvalue())
    return path


def test_pdf_paths_are_warning_free(tmp_path):
    """pdfgrab.discover_doi, pdfgrab.list_images and pdfdeck.audit on a real PDF.

    These close their PyMuPDF document in `finally`; this pins that, and pins
    that importing PyMuPDF under its own name (pdfgrab.py:22) raises no
    deprecation warning on the calls themselves.
    """
    pdf = _pdf_with_image(tmp_path / "paper.pdf", "10.1234/abc.5")
    with _recorded() as got:
        doi, where = pdfgrab.discover_doi(pdf)
        imgs = pdfgrab.list_images(pdf, 1)
        report = pdfdeck.audit(pdf)
    assert (doi, where) == ("10.1234/abc.5", "pdf metadata field 'subject'")
    assert len(imgs) == 1
    assert (report["pictures"], report["tagged"], report["untagged_substantive"]) == (1, 0, 1)
    assert _text(got) == []

    with pytest.raises(ValueError, match=r"page 2 out of range \(pdf has 1\)"):
        pdfgrab.list_images(pdf, 2)
