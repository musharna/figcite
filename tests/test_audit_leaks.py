"""Resource-leak audit: files, database connections, sockets, subprocesses and
temporary folders that figcite opens and does not release, on the success path
and on the error path.

How a leak is seen here, so that each check can fail on the leak and only on
it:

- `ResourceWarning`. CPython warns when it finalizes a file, a socket or (from
  3.13) a sqlite3 connection that nobody closed. Each check records those
  warnings for one call, collects garbage, and keeps only the ones naming the
  resource that call was handed, so a leak elsewhere in the suite cannot make
  a check here fail.
- Open descriptors in `/proc/self/fd` that point at a file. That is what an
  error path holds: the traceback keeps the failing frame alive, the frame
  keeps the image or document open, and the file stays open for as long as
  whoever caught the error keeps it (a web handler logging it, a watcher
  printing it and moving on).
- The temporary directory, emptied into the test's own folder, for copies
  that are made and never removed.
- A real child process and a real listening socket for the two system
  boundaries that hold one.

Each known leak is a strict xfail. Its reason names the leak, and each test
also checks first that the call itself still works. Nothing here starts
PowerShell, PowerPoint or a browser, and nothing reaches the network.
"""

from __future__ import annotations

import gc
import io
import hashlib
import os
import shlex
import signal
import sqlite3
import subprocess
import sys
import warnings
from contextlib import contextmanager
from pathlib import Path

import pytest
from PIL import Image

from figcite import browser as B
from figcite import clipboard as C
from figcite import corpus, mplhook, pdfdeck, pdfgrab, pmc, provenance, service, store, web
from figcite._actions import _written_path
from figcite.provenance import Record

try:  # PyMuPDF's own name; pdfgrab.py says why not its `fitz` alias.
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz  # noqa: TID251 -- PyMuPDF 1.23 has no other name

needs_proc = pytest.mark.skipif(
    not Path("/proc/self/fd").is_dir(), reason="counts descriptors through /proc/self/fd"
)


# ----------------------------------------------------------------- helpers


@contextmanager
def resource_warnings():
    """The `ResourceWarning` messages raised while the block runs.

    Garbage is collected before the block, so that a leak an earlier test
    left behind is finalized outside it, and after it, so that what the
    block leaked is finalized inside it.
    """
    gc.collect()
    got: list[str] = []
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        yield got
        gc.collect()
    got.extend(str(w.message) for w in caught if issubclass(w.category, ResourceWarning))


def naming(messages: list[str], path: Path) -> list[str]:
    """The unclosed-file warnings for `path` and no other file."""
    return [m for m in messages if m.startswith("unclosed file") and f"name='{path}'" in m]


def databases(messages: list[str]) -> list[str]:
    return [m for m in messages if m.startswith("unclosed database in <sqlite3.Connection")]


def fds_on(path: Path) -> int:
    """How many of this process's descriptors are open on `path`."""
    target = os.path.realpath(path)
    n = 0
    for name in os.listdir("/proc/self/fd"):
        try:
            if os.readlink(f"/proc/self/fd/{name}") == target:
                n += 1
        except OSError:
            continue  # the descriptor listdir itself used, gone by now
    return n


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def png(path: Path, colour=(200, 10, 10), size=(40, 30)) -> Path:
    Image.new("RGB", size, colour).save(path)
    return path


def gif(path: Path) -> Path:
    """An animated GIF: Pillow keeps the file of a multi-frame image open
    after loading the first frame, so it has to be closed by whoever opened it."""
    frames = [Image.new("RGB", (40, 30), c) for c in ((255, 0, 0), (0, 0, 255))]
    frames[0].save(path, save_all=True, append_images=frames[1:])
    with Image.open(path) as im:
        assert getattr(im, "n_frames", 1) == 2  # the property the tests rely on
    return path


def blank_pdf(path: Path) -> Path:
    doc = fitz.open()
    doc.new_page()
    doc.save(str(path))
    doc.close()
    return path


@pytest.fixture()
def temp(tmp_path, monkeypatch):
    """`tempfile`'s directory for this test: its own, so what a call leaves
    there can be listed whole."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(folder))
    return folder


@pytest.fixture()
def corpus_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(corpus, "CORPUS_DIR", tmp_path / "corpus")
    monkeypatch.setattr(corpus, "DB_PATH", tmp_path / "corpus" / "figures.sqlite")
    monkeypatch.setattr(corpus, "IMAGE_DIR", tmp_path / "corpus" / "images")
    monkeypatch.setattr(corpus, "DESCRIPTOR_DIR", tmp_path / "corpus" / "descriptors")
    return tmp_path / "corpus"


def put_row(row: corpus.FigureRow) -> None:
    """Index one figure through a connection this test closes itself."""
    conn = corpus.connect()
    try:
        corpus.upsert(conn, row)
    finally:
        conn.close()


ROW = corpus.FigureRow(
    pmcid="PMC1",
    doi="10.5555/indexed",
    label="Figure 1",
    caption="",
    licence="CC BY",
    source_url="https://example.org/f1.jpg",
    dhash="0f0f0f0f0f0f0f0f",
    width=40,
    height=30,
    image_path="PMC1/f1.jpg",
)


# ------------------------------------------------- image files left open


@pytest.mark.xfail(
    strict=True,
    reason="provenance.embed hashes its output with a bare open(dst).read() and never closes it",
)
def test_embed_closes_the_image_it_hashes_after_writing(tmp_path):
    src = png(tmp_path / "src.png")
    dst = tmp_path / "out.png"

    with resource_warnings() as leaked:
        rec = provenance.embed(src, dst, Record(citation="Doe 2020"))

    # The call works: the record carries the hash of what was written, and
    # the citation can be read back out of it.
    assert rec.sha256 == sha256(dst)
    assert provenance.read_embedded(dst.read_bytes()).citation == "Doe 2020"
    assert naming(leaked, src) == []
    # The leak: one handle on the written file, closed only by the collector.
    assert naming(leaked, dst) == []


@pytest.mark.xfail(
    strict=True,
    reason="provenance.embed never closes the Image it opens on src; an animated GIF stays open",
)
def test_embed_of_an_animated_gif_closes_the_gif(tmp_path):
    src = gif(tmp_path / "anim.gif")

    with resource_warnings() as leaked:
        rec = provenance.embed(src, tmp_path / "out.gif", Record(citation="Doe 2020"))

    written = tmp_path / "out.png"  # a GIF cannot carry the record, so a PNG is written
    assert rec.sha256 == sha256(written)
    assert provenance.read_embedded(written.read_bytes()).citation == "Doe 2020"
    assert naming(leaked, src) == []


@pytest.mark.xfail(
    strict=True,
    reason="mplhook.savefig hashes the saved figure with a bare open(path).read() and never closes it",
)
def test_mplhook_savefig_closes_the_figure_it_hashes(tmp_path, monkeypatch):
    class Figure:
        """What `savefig` asks of a matplotlib Figure: write the image."""

        def savefig(self, path, metadata=None, **kw):
            png(Path(path))

    monkeypatch.chdir(tmp_path)  # not a git checkout: no commit is recorded
    out = tmp_path / "fig.png"

    with resource_warnings() as leaked:
        rec = mplhook.savefig(Figure(), str(out), cite="This work", register=False)

    assert rec.sha256 == sha256(out)
    assert rec.source_kind == "generated"
    assert rec.citation == "This work"
    assert naming(leaked, out) == []


@pytest.mark.xfail(
    strict=True,
    reason="service.thumbnail never closes the Image it opens; an animated GIF stays open",
)
def test_thumbnail_closes_the_image_on_success(tmp_path, monkeypatch):
    still = png(tmp_path / "still.png")
    anim = gif(tmp_path / "anim.gif")
    paths = {"staged:still.png": still, "staged:anim.gif": anim}
    monkeypatch.setattr(service, "_resolve_ref_to_path", paths.__getitem__)

    # Positive control: a single-frame PNG is read whole and released.
    with resource_warnings() as leaked:
        body, mime = service.thumbnail("staged:still.png")
    assert mime == "image/png"
    with Image.open(io.BytesIO(body)) as im:
        assert (im.format, im.size) == ("PNG", (40, 30))
    assert naming(leaked, still) == []

    with resource_warnings() as leaked:
        body, mime = service.thumbnail("staged:anim.gif")
    assert mime == "image/png"
    with Image.open(io.BytesIO(body)) as im:
        assert (im.format, im.size) == ("PNG", (40, 30))
    assert naming(leaked, anim) == []


@needs_proc
@pytest.mark.xfail(
    strict=True,
    reason="service.thumbnail leaves a truncated image's file open while its OSError is held",
)
def test_thumbnail_of_a_truncated_image_does_not_hold_the_file(tmp_path, monkeypatch):
    good = png(tmp_path / "good.png")
    whole = good.read_bytes()
    bad = tmp_path / "bad.png"
    bad.write_bytes(whole[: len(whole) - 30])
    paths = {"staged:good.png": good, "staged:bad.png": bad}
    monkeypatch.setattr(service, "_resolve_ref_to_path", paths.__getitem__)

    assert service.thumbnail("staged:good.png")[1] == "image/png"
    assert fds_on(good) == 0

    with pytest.raises(OSError, match="image file is truncated") as info:
        service.thumbnail("staged:bad.png")
    # `info` holds the error the way a request handler logging it would.
    assert info.type is OSError
    assert fds_on(bad) == 0


def test_written_path_closes_the_image_it_inspects(tmp_path):
    """`_actions._written_path` opens the source in a `with`: a guard, so that
    the GIF route above stays the only one that leaks."""
    src = gif(tmp_path / "anim.gif")
    with resource_warnings() as leaked:
        got = _written_path(src, tmp_path / "out.gif")
    assert got == tmp_path / "out.png"
    assert naming(leaked, src) == []
    still = png(tmp_path / "still.png")
    assert _written_path(still, tmp_path / "keep.png") == tmp_path / "keep.png"


# ------------------------------------------- database connections left open


@pytest.mark.xfail(strict=True, reason="corpus.status opens the corpus index and never closes it")
def test_corpus_status_closes_the_index(corpus_dir):
    put_row(ROW)

    with resource_warnings() as leaked:
        got = corpus.status()

    assert got == {"figures": 1, "papers": 1}
    assert databases(leaked) == []


@pytest.mark.xfail(
    strict=True, reason="corpus.duplicates_of_dhash opens the corpus index and never closes it"
)
def test_corpus_duplicate_lookup_closes_the_index(corpus_dir):
    put_row(ROW)

    with resource_warnings() as leaked:
        got = corpus.duplicates_of_dhash("0f0f0f0f0f0f0f0f", credited_doi="10.5555/other")

    assert got == [ROW]
    assert databases(leaked) == []


@pytest.mark.xfail(
    strict=True,
    reason="corpus.build opens the corpus index and never closes it, also when the lookup fails",
)
def test_corpus_build_closes_the_index_when_the_lookup_fails(corpus_dir, monkeypatch):
    def outage(dois, batch=8):
        raise RuntimeError("Europe PMC is unreachable")

    monkeypatch.setattr(pmc, "lookup_dois", outage)

    with resource_warnings() as leaked:
        got = corpus.build(["10.5555/a"])

    assert got == [
        corpus.BuildOutcome(
            "10.5555/a", "", "failed", "DOI lookup failed: Europe PMC is unreachable"
        )
    ]
    assert databases(leaked) == []


@pytest.mark.xfail(strict=True, reason="service.whereis opens the corpus index and never closes it")
def test_whereis_closes_the_index(corpus_dir, tmp_path):
    query = png(tmp_path / "query.png")

    with resource_warnings() as leaked:
        got = service.whereis(query)

    assert got == {
        "verdict": "could-not-decide",
        "matches": [],
        "reason": "the corpus is empty -- run `figcite corpus build`",
    }
    assert databases(leaked) == []


@needs_proc
def test_history_queries_close_the_database_on_success_and_on_refusal(tmp_path):
    """`_query_history` closes in a `finally`: a guard for the shape the
    corpus functions above should have."""
    db = tmp_path / "places.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table moz_places (url text, title text, last_visit_date integer)")
    con.execute("insert into moz_places values ('https://example.org/a', 'A page', 1)")
    con.commit()
    con.close()

    with resource_warnings() as leaked:
        rows = B._query_history(db, "select url, title from moz_places", ())
    assert rows == [("https://example.org/a", "A page")]
    assert databases(leaked) == []
    assert fds_on(db) == 0

    junk = tmp_path / "junk.sqlite"
    junk.write_bytes(b"this is not a database" * 100)
    with pytest.raises(B.HistoryUnreadable, match="file is not a database") as info:
        B._query_history(junk, "select url from moz_places", ())
    assert info.type is B.HistoryUnreadable
    assert fds_on(junk) == 0


# ------------------------------------------ browsing history left in /tmp


def firefox_profile(root: Path, name: str) -> Path:
    profile = root / name
    profile.mkdir()
    con = sqlite3.connect(profile / "places.sqlite")
    con.execute(
        "create table moz_places (id integer primary key, url text, title text, "
        "last_visit_date integer)"
    )
    con.execute(
        "insert into moz_places (url, title, last_visit_date) values (?, ?, ?)",
        ("https://example.org/paper", "A visited paper", 1_700_000_000_000_000),
    )
    con.commit()
    con.close()
    return profile


@pytest.mark.xfail(
    strict=True,
    reason="resolve_from_capture leaves its copy of the Firefox history in the temp dir on every call",
)
def test_resolving_a_capture_removes_its_copy_of_the_history(tmp_path, temp, monkeypatch):
    profile = firefox_profile(tmp_path, "abcd.default-release")
    monkeypatch.setattr(B, "firefox_profiles", lambda: [profile])
    snapshots: list[Path] = []
    real_snapshot = B.snapshot_history

    def snapshot(p):
        got = real_snapshot(p)
        snapshots.append(got)
        return got

    monkeypatch.setattr(B, "snapshot_history", snapshot)
    monkeypatch.setattr(B, "url_to_doi", lambda url, allow_fetch=True: ("10.5555/paper", "the URL"))

    miss = B.resolve_from_capture({"title": "A page never visited", "process": "firefox.exe"})
    hit = B.resolve_from_capture({"title": "A visited paper", "process": "firefox.exe"})

    # Positive control: both calls read a real copy of the history.
    assert miss == {
        "url": None,
        "doi": None,
        "grounded": False,
        "evidence": "no history entry titled 'A page never visited' "
        "(private-browsing windows leave no history)",
        "history_match": None,
    }
    assert (hit["url"], hit["doi"], hit["grounded"]) == (
        "https://example.org/paper",
        "10.5555/paper",
        True,
    )
    assert [s.parent.parent for s in snapshots] == [temp, temp]
    # The leak: each call leaves a whole copy of the user's browsing history.
    assert sorted(p.name for p in temp.iterdir()) == []


@pytest.mark.xfail(
    strict=True,
    reason="snapshot_history returns None after a failed copy but leaves the partial copy behind",
)
def test_a_failed_history_snapshot_leaves_no_folder(tmp_path, temp):
    # Positive control: a profile without a history makes nothing.
    empty = tmp_path / "empty.default"
    empty.mkdir()
    assert B.snapshot_history(empty) is None
    assert list(temp.iterdir()) == []

    # The database copies, then its journal cannot be read: the copy fails.
    broken = firefox_profile(tmp_path, "broken.default")
    (broken / "places.sqlite-wal").mkdir()
    assert B.snapshot_history(broken) is None
    assert sorted(p.name for p in temp.rglob("*")) == []


# ------------------------------------------------- PDF documents left open


@needs_proc
@pytest.mark.xfail(
    strict=True,
    reason="pdfdeck.audit opens the PDF before reading the manifest, outside its try/finally",
)
def test_pdf_audit_closes_the_pdf_when_the_manifest_cannot_be_read(tmp_path, monkeypatch):
    pdf = blank_pdf(tmp_path / "deck.pdf")
    monkeypatch.setattr(store, "MANIFEST", tmp_path / "no-manifest.jsonl")

    assert pdfdeck.audit(pdf) == {
        "file": str(pdf),
        "pictures": 0,
        "tagged": 0,
        "unconfirmed": 0,
        "untagged_substantive": 0,
        "rows": [],
    }
    assert fds_on(pdf) == 0

    unreadable = tmp_path / "manifest.jsonl"
    unreadable.mkdir()
    monkeypatch.setattr(store, "MANIFEST", unreadable)
    with pytest.raises(IsADirectoryError) as info:
        pdfdeck.audit(pdf)
    assert info.value.filename == str(unreadable)
    assert fds_on(pdf) == 0


@needs_proc
@pytest.mark.xfail(
    strict=True,
    reason="pdfdeck.apply opens the PDF before reading the manifest, outside its try/finally",
)
def test_pdf_apply_closes_the_pdf_when_the_manifest_cannot_be_read(tmp_path, monkeypatch):
    pdf = blank_pdf(tmp_path / "deck.pdf")
    out = tmp_path / "out" / "deck.pdf"
    monkeypatch.setattr(store, "MANIFEST", tmp_path / "no-manifest.jsonl")

    got = pdfdeck.apply(pdf, out, credits=False)
    assert (got["out"], got["pictures"]) == (str(out), 0)
    assert out.is_file()
    assert fds_on(pdf) == 0

    out.unlink()
    unreadable = tmp_path / "manifest.jsonl"
    unreadable.mkdir()
    monkeypatch.setattr(store, "MANIFEST", unreadable)
    with pytest.raises(IsADirectoryError) as info:
        pdfdeck.apply(pdf, out, credits=False)
    assert info.value.filename == str(unreadable)
    assert not out.exists()
    assert fds_on(pdf) == 0


@needs_proc
def test_pdfgrab_closes_the_pdf_on_success_and_on_a_refused_page(tmp_path):
    """A guard: every pdfgrab entry point opens the document inside its
    try/finally, so the refusals below hold nothing open."""
    pdf = blank_pdf(tmp_path / "paper.pdf")

    assert pdfgrab.discover_doi(pdf) == (
        None,
        "no DOI in metadata, XMP, or the first 2 pages of text",
    )
    assert pdfgrab.list_images(pdf, 1) == []
    got = pdfgrab.crop(pdf, 1, tmp_path / "crop.png", rect=(0, 0, 72, 72), dpi=72)
    assert got["pixels"] == [72, 72]
    assert fds_on(pdf) == 0

    with pytest.raises(ValueError, match=r"page 2 out of range \(pdf has 1\)") as listed:
        pdfgrab.list_images(pdf, 2)
    with pytest.raises(ValueError, match=r"page 3 out of range \(pdf has 1\)") as cropped:
        pdfgrab.crop(pdf, 3, tmp_path / "never.png", rect=(0, 0, 72, 72))
    assert (listed.type, cropped.type) == (ValueError, ValueError)
    assert fds_on(pdf) == 0
    assert not (tmp_path / "never.png").exists()


# ------------------------------------------------ the watcher's process


class _QuickWait(subprocess.Popen):
    """A real Popen whose bounded waits give up after half a second, so that
    the 15-second grace period `_stop` allows a hung watcher runs out here
    without the test waiting for it. An unbounded wait is left alone."""

    def wait(self, timeout=None):
        if timeout is not None:
            timeout = min(timeout, 0.5)
        return super().wait(timeout=timeout)


def _child(code: str) -> _QuickWait:
    return _QuickWait(
        [sys.executable, "-I", "-c", code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


@pytest.mark.xfail(
    strict=True,
    reason="clipboard._stop terminates a hung watcher but never waits for it: an unreaped zombie",
)
def test_stopping_a_hung_watcher_reaps_it():
    # Positive control: a watcher that exits when its stdin closes is waited
    # for and its status read.
    polite = _child("import sys; sys.stdin.read()")
    try:
        C._stop(polite)
        assert polite.returncode == 0
    finally:
        polite.stdout.close()

    hung = _child("import time; time.sleep(60)")
    try:
        C._stop(hung)
        # Terminated, and its exit status collected, so no zombie is left.
        assert hung.returncode == -signal.SIGTERM
    finally:
        hung.kill()
        hung.wait()
        hung.stdout.close()


@pytest.mark.xfail(
    strict=True, reason="clipboard.watch never closes the pipe it reads the watcher's output from"
)
def test_watch_closes_the_watchers_output_pipe(tmp_path, monkeypatch, capsys):
    script = tmp_path / "watcher.py"
    script.write_text('print("WATCH_START C:\\\\stage", flush=True)\n', encoding="utf-8")
    exe = tmp_path / "powershell.exe"
    exe.write_text(
        f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -I {shlex.quote(str(script))}\n",
        encoding="utf-8",
    )
    exe.chmod(0o755)
    staging = tmp_path / "staging"
    monkeypatch.setattr(C, "PS_EXE", str(exe))
    monkeypatch.setattr(C, "staging_dirs", lambda: (r"C:\stage", staging))
    monkeypatch.setattr(C, "wsl_to_win", str)
    started: list[subprocess.Popen] = []

    class Recorded(subprocess.Popen):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            started.append(self)

    monkeypatch.setattr(subprocess, "Popen", Recorded)

    try:
        rc = C.watch(max_hours=0.5, resolve=False, auto_confirm=False, handback=False)

        assert rc == 0
        assert capsys.readouterr().out.splitlines() == [
            f"watching clipboard -> {staging}  (deadline 0.5h; Ctrl-C to stop)",
            r"  WATCH_START C:\stage",
        ]
        [proc] = started
        assert proc.returncode == 0
        assert proc.stdin.closed is True
        assert proc.stdout.closed is True
    finally:
        for proc in started:
            if proc.stdout is not None:
                proc.stdout.close()


# ------------------------------------------------- the UI's listening socket


@pytest.mark.xfail(
    strict=True,
    reason="web.serve never calls server_close, so Ctrl-C leaves its listening socket open",
)
def test_serve_closes_its_socket_when_interrupted(monkeypatch, capsys):
    # Positive control: closing a server made the same way releases it.
    probe = web.make_server(0)
    probe.server_close()
    assert probe.socket.fileno() == -1

    servers: list[web._Server] = []

    def interrupted(self, poll_interval=0.5):
        servers.append(self)
        raise KeyboardInterrupt

    monkeypatch.setattr(web._Server, "serve_forever", interrupted)
    try:
        with pytest.raises(KeyboardInterrupt):
            web.serve(port=0)
        [srv] = servers
        port = srv.server_address[1]
        assert capsys.readouterr().out == f"figcite ui: http://127.0.0.1:{port}\n"
        assert srv.socket.fileno() == -1
    finally:
        for srv in servers:
            srv.server_close()
