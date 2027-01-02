"""Windows clipboard capture + source inference.

Everything this module infers is a GUESS and is recorded as unconfirmed. The
deck writer refuses to print an unconfirmed citation onto a slide unless
explicitly overridden, because a confident-looking wrong citation is worse than
a visible gap.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import signal
import subprocess
from pathlib import Path, PureWindowsPath
from typing import Iterable, Optional

from . import session_tabs, zotero
from .browser import resolve_from_capture as browser_resolve
from .crossref import search_bibliographic
from .pdfgrab import PdfDoi, own_doi

PS1 = Path(__file__).with_name("watch_clipboard.ps1")
PS_EXE = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"

BROWSERS = {"msedge", "chrome", "firefox", "brave", "opera", "vivaldi"}

# Apps whose job is to take a picture of some OTHER app. Under Win+Shift+S the
# foreground window at the moment the clipboard changes is the snipping tool,
# never the thing being snipped -- so for these, and only these, the focus
# signal carries no information about the source and must not be consulted.
#
# Do NOT "fix" a missing tool here by adding it to BROWSERS. That routes the
# capture into browser_resolve, whose exact-title match sets grounded=True and
# auto-files without a click; a history page merely TITLED "Snipping Tool"
# would then become the cited source of the figure.
CAPTURE_TOOLS = {
    "snippingtool",
    "screenclippinghost",
    "screensketch",
    "sharex",
    "greenshot",
    "snagit32",
    "snagiteditor",
    "lightshot",
    "flameshot",
    "gyazo",
}

# Where a PDF named in a window title might actually live.
SEARCH_ROOTS = [
    Path.home() / "Downloads",
    Path.home() / "wiki",
    Path.home() / ".cache" / "pdf-parse-docling",
]


def _win_userprofile() -> Optional[str]:
    # powershell.exe writes a redirected stdout in [Console]::OutputEncoding,
    # the console's OEM code page unless told otherwise, so a user name such as
    # "José" arrived as bytes that are not UTF-8, failed to decode, and read as
    # "no Windows interop". The command asks for UTF-8 and the bytes are read
    # as that.
    try:
        r = subprocess.run(
            [
                PS_EXE,
                "-NoProfile",
                "-Command",
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; $env:USERPROFILE",
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=30,
        )
        if r.returncode == 0:
            return r.stdout.strip()
    except Exception:
        pass
    return None


def win_to_wsl(p: str) -> str:
    try:
        r = subprocess.run(["wslpath", "-u", p], capture_output=True, text=True, timeout=15)
        if r.returncode == 0:
            return r.stdout.strip()
    except Exception:
        pass
    return p


def wsl_to_win(p: str | os.PathLike) -> str:
    try:
        r = subprocess.run(["wslpath", "-w", str(p)], capture_output=True, text=True, timeout=15)
        if r.returncode == 0:
            return r.stdout.strip()
    except Exception:
        pass
    return str(p)


def staging_dirs() -> tuple[str, Path]:
    """(windows staging path, wsl view of it).

    `FIGCITE_STAGING_WIN` (a Windows-style path) overrides the default. This is
    not a test knob for its own sake: staging is a hand-off queue, and a second
    watcher on the same directory consumes the first one's captures before it
    can see them. That is exactly what happened once the autostart watcher went
    in -- the live watcher test started failing because production finalized the
    test's snip out of staging mid-test. Anything that needs its own queue says
    so instead of racing.
    """
    override = os.environ.get("FIGCITE_STAGING_WIN")
    if override:
        return override, Path(win_to_wsl(override))
    up = _win_userprofile()
    if not up:
        raise RuntimeError(
            "could not read $env:USERPROFILE via powershell.exe -- is this WSL with "
            "Windows interop enabled? (tried %s)" % PS_EXE
        )
    win = up.rstrip("\\") + r"\.figcite\staging"
    return win, Path(win_to_wsl(win))


# ------------------------------------------------------------- inference


# Characters a Windows filename cannot hold: a title splits into candidate
# names on them.
_NOT_IN_FILENAME = re.compile(r"[\\/:*?\"<>|]")
_DOT_PDF = re.compile(r"\.pdf", re.I)


def pdf_name_from_title(title: str) -> Optional[str]:
    r"""Pull a *.pdf filename out of a window title.

    The first run of filename characters that holds ".pdf" after at least one
    other character, up to the LAST ".pdf" in that run.

    This was `re.search(r"([^\\/:*?\"<>|]+\.pdf)", title, re.I)`, which means
    the same thing but costs O(n^2) when no ".pdf" follows: every start offset
    runs the greedy class to the end of the run and backs off one character at
    a time. 50,000 characters of window title took ~5 s on every snip `watch`
    processed (issue #11, item 1), and a window title is whatever a web page
    or a file name says it is. Splitting first and searching each piece once
    is linear and keeps the old answer for every input.
    """
    for run in _NOT_IN_FILENAME.split(title or ""):
        last = None
        for last in _DOT_PDF.finditer(run):
            pass
        # `+` before `\.pdf` needs one character ahead of the dot. If the
        # LAST ".pdf" sits at offset 0 it is also the only one, so no match
        # here -- and none from any later start in the same run either.
        if last is not None and last.start() >= 1:
            return run[: last.end()].strip()
    return None


# Each strip pattern opens with `(?<!\s)`: a match may start only where a run
# of blanks starts. Without it, a run of blanks with no suffix after it was
# re-scanned from every offset inside it -- O(n^2), ~4 s for 20,000 no-break
# spaces, the cost issue #11 removed from `pdf_name_from_title`. The answer is
# unchanged: a match starting inside a run also matches from the run's start,
# which is further left, so it was never the match `re.sub` took.
_BROWSER_TAIL = re.compile(
    r"(?<!\s)\s+[-—|]\s+"
    r"(Google Chrome|Microsoft\s*Edge|Mozilla Firefox(?:\s+Private Browsing)?|Brave|Opera|Vivaldi)\s*$",
    re.I,
)
_MORE_PAGES_TAIL = re.compile(r"(?<!\s)\s+and \d+ more pages?.*$", re.I)
_UNREAD_COUNT = re.compile(r"^\(\d+\)\s*")
_SITE_TAIL = re.compile(
    r"(?<!\s)\s*[-—|]\s*(ScienceDirect|PubMed|Nature|bioRxiv|PMC|Wiley Online Library|SpringerLink)\s*$",
    re.I,
)


def clean_browser_title(title: str) -> str:
    """Strip the browser chrome off a tab title so it can be searched."""
    t = title or ""
    t = _BROWSER_TAIL.sub("", t)
    t = _MORE_PAGES_TAIL.sub("", t)
    t = _UNREAD_COUNT.sub("", t)
    t = _SITE_TAIL.sub("", t)
    return t.strip()


_GLOB_SPECIAL = re.compile(r"[\\*?\[\]]")


def find_pdfs_on_disk(
    name: str,
    roots: Optional[Iterable[Path]] = None,
    extra: Optional[Iterable[Path]] = None,
) -> list[str]:
    """Every file of this name under the search roots, in the order searched.

    All of them, not the first: a name such as `main.pdf` or `printable.pdf`
    is shared by different papers, and a window title does not say which.
    """
    found: list[str] = []
    roots = list(roots or SEARCH_ROOTS)
    up = _win_userprofile()
    if up:
        wsl_home = Path(win_to_wsl(up))
        roots += [
            wsl_home / "Downloads",
            wsl_home / "Documents",
            wsl_home / "Zotero" / "storage",
            wsl_home / "Desktop",
        ]
    roots += list(extra or [])
    target = name.lower()
    # `-iname` takes a glob, so a name's own "[", "]", "*", "?" and "\" are
    # escaped to stand for themselves: "Smith [2019].pdf" unescaped matched
    # "Smith 2.pdf" and never itself.
    pattern = _GLOB_SPECIAL.sub(r"\\\g<0>", name)
    for root in roots:
        if not root.exists():
            continue
        try:
            r = subprocess.run(
                ["find", str(root), "-maxdepth", "4", "-type", "f", "-iname", pattern],
                capture_output=True,
                text=True,
                timeout=45,
            )
            # `find` ends each path with "\n" alone. `splitlines()` also broke
            # at U+2028, U+0085 and the like, which a file name can hold.
            for line in r.stdout.split("\n"):
                if line.strip() and Path(line).name.lower() == target:
                    found.append(line.strip())
        except Exception:
            continue
    return found


def _source_from_pdfs(name: str, paths: list[str]) -> dict:
    """What the PDFs named `name` say the capture came from."""
    read: dict[str, tuple[str, PdfDoi]] = {}  # content -> (path, its DOI)
    error = None
    for path in paths:
        try:
            content = hashlib.sha256(Path(path).read_bytes()).hexdigest()
            if content not in read:
                read[content] = (path, own_doi(path))
        except Exception as e:
            error = f"could not read {path}: {e}"
            read[path] = (path, PdfDoi(None, error, False))
    found = list(read.values())
    dois = {d.doi.lower() for _, d in found if d.doi}
    sure = len(dois) == 1 and all(d.own for _, d in found)
    out: dict = {"kind": "clipboard-from-pdf", "pdf": found[0][0], "error": error}
    if len(found) == 1:
        evidence = found[0][1].where
    elif sure:
        evidence = f"{found[0][1].where}; {len(found)} files named '{name}' agree"
    else:
        evidence = (
            f"{len(found)} different files are named '{name}' and the window title does not "
            "say which: " + "; ".join(f"{p} ({d.doi or 'no DOI'}, {d.where})" for p, d in found)
        )
    # Offered to pick from, never filed: which paper this is needs a person.
    offered = {} if sure else {d.doi.lower(): (p, d) for p, d in found if d.doi}
    out.update(
        doi=found[0][1].doi if len(dois) == 1 else None,
        doi_evidence=evidence,
        grounded=sure,
        candidates=[
            {
                "source": "pdf",
                "score": "",
                "doi": d.doi,
                "title": d.title,
                "container": Path(p).name,
                "year": "",
                "type": "",
            }
            for p, d in offered.values()
        ],
    )
    return out


def _infer_from_open_tabs(out: dict, proc: str) -> dict:
    """Candidates for a snip taken through a screenshot utility.

    Never grounds and never sets a DOI, however few candidates come back. One
    candidate reads as certainty and is not: a snip may be of a PDF reader, a
    slide, or the desktop, and an open-tab list cannot say which window was on
    screen. What it can say is "these are the papers you had open", which is
    exactly the shortlist a human needs to pick from -- measured on a real
    profile, 45 open tabs narrowed to 2.
    """
    out["kind"] = "clipboard-from-capture-tool"
    why = (
        f"'{proc}' held focus at the snip, so the window title names the "
        "capture tool and not the source"
    )
    try:
        cands = session_tabs.tab_candidates()
    except Exception as e:
        # Fail loud: "could not look" is a different answer from "looked and
        # found nothing", and the card renders them differently.
        out["error"] = f"could not read the browser session store: {e}"
        out["doi_evidence"] = f"{why}; {out['error']}"
        return out

    out["candidates"] = cands
    if cands:
        out["doi_evidence"] = (
            f"{why}. These are the {len(cands)} open browser tab(s) with a "
            "resolvable DOI -- which one was on screen is a guess, so pick one."
        )
    else:
        out["doi_evidence"] = f"{why}; no open browser tab has a resolvable DOI"
    return out


def infer_source(capture: dict) -> dict:
    """Best-effort provenance guess for one clipboard capture.

    Returns {'kind', 'doi', 'doi_evidence', 'candidates', 'pdf'} where any DOI
    is unconfirmed unless it came out of a PDF we actually located, as its own.
    """
    title = capture.get("title", "") or ""
    # PowerShell's ProcessName has no ".exe", which is what BROWSERS and
    # CAPTURE_TOOLS are keyed on. Strip it anyway: if a capture ever arrives
    # with the suffix, every
    # app-specific branch below silently stops matching and the only symptom is
    # worse inference -- a failure with no observable.
    proc = re.sub(r"\.exe$", "", (capture.get("process") or "").lower().strip())
    out: dict = {
        "kind": "unknown",
        "doi": None,
        "doi_evidence": "",
        "candidates": [],
        "pdf": None,
        "url": None,
        "grounded": False,
        "error": None,
    }

    # A screenshot utility before anything else: its window title is its own
    # name, so every title-driven branch below would be searching for the wrong
    # string. What the user was looking at is in the open tabs, not the title.
    if proc in CAPTURE_TOOLS:
        return _infer_from_open_tabs(out, proc)

    # Browser first. A web-hosted PDF puts "<accession>.pdf" in the window title,
    # which would otherwise be sent down the find-it-on-disk path and dead-end
    # there -- the file only ever existed in the browser's cache.
    if proc in BROWSERS:
        try:
            b = browser_resolve(capture)
        except Exception as e:
            out["error"] = f"browser grounding failed: {e}"
            b = {
                "doi": None,
                "url": None,
                "grounded": False,
                "evidence": f"browser grounding failed: {e}",
            }
        out["url"] = b.get("url")
        if b.get("doi"):
            out.update(
                kind="clipboard-from-web",
                doi=b["doi"],
                doi_evidence=b.get("evidence", ""),
                grounded=bool(b.get("grounded")),
            )
            return out
        browser_note = b.get("evidence", "")
    else:
        browser_note = ""

    pdf_name = pdf_name_from_title(title)
    # Was `if pdf_name and (proc in PDF_APPS or proc in BROWSERS or True):`
    # since 0.1.0. The trailing `or True` made both membership tests dead, so
    # the condition has always been exactly this one. Written out as what it
    # does, rather than left looking like a process check that isn't.
    #
    # The widening is right, and the reason is the same one the module already
    # gives for the publisher-suffix list in `_zotero_try`: PDF viewers are an
    # OPEN SET, and a name list cannot guard one. A title ending in ".pdf" is
    # the actual signal, and it is stronger than "is this app on my list".
    # Restoring the membership test would narrow behaviour, not fix a bug --
    # `tests/test_clipboard_grounding.py` pins the shipped contract.
    #
    # `PDF_APPS` (acrobat, sumatrapdf, foxit, okular, mupdf, ...) is therefore
    # deleted rather than kept for reference. It had no consumer left, and an
    # unused name list sitting beside this comment is an invitation to
    # "restore" the check it was never able to make correctly.
    if pdf_name:
        paths = find_pdfs_on_disk(pdf_name)
        if paths:
            out.update(_source_from_pdfs(pdf_name, paths))
            return out
        # The file is not on disk -- but the paper may still be in the library,
        # which is the whole point of keeping one. Before this, a window title
        # naming a PDF we could not locate was a dead end that produced no
        # candidates at all.
        miss = f"window title named '{pdf_name}' but no such file was found on disk"
        z = _zotero_try(zotero.title_from_pdf_name(pdf_name), out)
        out.update(
            kind="clipboard-from-pdf",
            doi_evidence=f"{miss}; {z}",
        )
        return out

    if proc in BROWSERS:
        q = clean_browser_title(title)
        out["kind"] = "clipboard-from-web"

        # Zotero BEFORE CrossRef. Your library is a few thousand works you chose;
        # CrossRef is ~150M you did not. For the same query the library has the
        # far better prior, and a hit there is a paper you demonstrably have.
        # It also happens to store webpage items under the browser's own page
        # title, which is exactly the string captured here.
        znote = _zotero_try(q, out, page_title=True)
        if out["doi"]:
            out["doi_evidence"] = znote
            return out

        if len(q) > 12 and not out["candidates"]:
            try:
                out["candidates"] = search_bibliographic(q, rows=5)
            except Exception as e:
                out["error"] = f"CrossRef search failed: {e}"
                out["doi_evidence"] = f"CrossRef search failed: {e}"
        out["doi_evidence"] = out["doi_evidence"] or (
            "title-derived candidates only -- CrossRef title search is unreliable "
            "(it ranks reviews and commentaries above the paper itself), so pick one explicitly"
        )
        out["doi_evidence"] = f"{znote}; {out['doi_evidence']}"
        if browser_note:
            out["doi_evidence"] = f"{browser_note}; fell back to {out['doi_evidence']}"
        return out

    # No rule for this app. The window title is still a string, and the library
    # is still searchable, so try it rather than giving up outright.
    note = f"no rule for process '{proc or '?'}' with title '{title[:80]}'"
    # An unknown app's window title carries an app-name tail just as a browser
    # tab does ("paper.pdf - Some Viewer"), and we know even less about which
    # apps those are, so the structural trim applies here more, not less.
    z = _zotero_try(title, out, page_title=True)
    if out["doi"]:
        out["kind"] = "clipboard-from-zotero"
    out["doi_evidence"] = f"{note}; {z}"
    return out


def _zotero_try(query: str, out: dict, page_title: bool = False) -> str:
    """Look `query` up in Zotero and fold any result into `out`. Returns evidence.

    Mutates rather than returns so each call site keeps whatever it already
    established. Never raises: an unconfigured or unreachable library must
    degrade to "no answer from Zotero", never to a wrong answer, and the
    distinction between the two is preserved in the evidence string.

    `page_title` selects the browser-tab resolver, which also tries the title
    with a trailing site name removed. That matters because the publisher-suffix
    strip list is an enumeration and publishers are an open set.
    """
    try:
        z = zotero.resolve_page_title(query) if page_title else zotero.resolve(query)
    except Exception as e:  # defensive: resolve() already swallows the known cases
        out["error"] = f"Zotero lookup errored: {e}"
        return f"Zotero lookup errored: {e}"
    if z.get("doi") and z.get("grounded"):
        out.update(doi=z["doi"], grounded=True)
    if z.get("candidates") and not out.get("candidates"):
        out["candidates"] = z["candidates"]
    return z.get("evidence", "")


# ------------------------------------------------------------- watching


def watch(
    max_hours: float = 8.0,
    resolve: bool = True,
    auto_confirm: bool = True,
    handback: bool = True,
) -> int:
    """Run the watcher until it hits its own wall-clock deadline."""
    if not Path(PS_EXE).exists():
        raise RuntimeError(f"powershell.exe not found at {PS_EXE}")
    win_dir, wsl_dir = staging_dirs()
    wsl_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        PS_EXE,
        "-sta",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        wsl_to_win(PS1),
        "-StagingDir",
        win_dir,
        "-MaxHours",
        str(max_hours),
    ]
    print(
        f"watching clipboard -> {wsl_dir}  (deadline {max_hours}h; Ctrl-C to stop)",
        flush=True,
    )
    # The script sets [Console]::OutputEncoding to UTF-8 before it writes a
    # line; left at the OEM code page, one localized error ("Accès refusé.")
    # raised UnicodeDecodeError out of this loop and ended the watcher.
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
    )
    failed = False
    interrupted = False
    captions: dict[str, str] = {}
    try:
        for line in proc.stdout:  # type: ignore[union-attr]
            line = line.strip()
            if not line:
                continue
            if line.startswith("WATCH_FAILED"):
                # The watcher could not subscribe to clipboard changes, and it
                # deliberately has no polling fallback -- a fallback would put
                # back the cost the subscription exists to remove, silently, on
                # the one machine nobody is watching. So this is fatal here too:
                # the supervising launcher retries with a backoff, and the log
                # says why rather than showing a watcher that watches nothing.
                print(f"  {line}", flush=True)
                failed = True
                continue
            if line.startswith("WATCH_ALREADY_RUNNING"):
                print(
                    f"  another watcher already owns this staging directory; "
                    f"not starting a second one ({line.split(' ', 1)[-1]})",
                    flush=True,
                )
                continue
            if line.startswith("HANDBACK_OK "):
                win_path = line.split(" ", 1)[1]
                print(
                    f"    clipboard now carries the tagged file: {PureWindowsPath(win_path).name}",
                    flush=True,
                )
                if captions.get(win_path):
                    print(f"      pasting into PowerPoint adds: {captions[win_path]}", flush=True)
                continue
            if line.startswith(("HANDBACK_SKIPPED ", "HANDBACK_FAILED ")):
                kind, _, rest = line.partition(" ")
                why = rest.split(" :: ", 1)[-1]
                verb = "left alone" if kind == "HANDBACK_SKIPPED" else "NOT updated"
                print(f"    clipboard {verb}: {why}", flush=True)
                continue
            if line.startswith("RECOPIED "):
                # The same image as the last one seen was copied again: filing
                # it twice would duplicate the library, but the fresh copy has
                # replaced the handed-back file with a bare bitmap.
                parts = line.split()
                if handback and len(parts) == 4:
                    filed = _filed_copy_of(parts[1], parts[2], parts[3])
                    if filed is not None:
                        print(f"  copied again: {filed.name}", flush=True)
                        _handback(proc, parts[1], filed, captions)
                continue
            if line.startswith("CAPTURED "):
                png_win = line.split(" ", 1)[1]
                png = win_to_wsl(png_win)
                # The announced path is not trusted.
                #
                # PowerShell writes its errors to this same stream, so an error
                # raised mid-capture spliced itself into the middle of the
                # CAPTURED line and yielded a path like
                # "clip-...pngSet-Content : Stream was not readable." -- which
                # then failed far downstream as a confusing FileNotFoundError.
                # Measured on a real capture 2026-08-16.
                if not png_win.lower().endswith(".png") or not Path(png).exists():
                    print(
                        f"    IGNORED a malformed capture announcement (the "
                        f"watcher's stdout was corrupted): {line[:120]!r}",
                        flush=True,
                    )
                    continue
                print(f"  captured {Path(png).name}", flush=True)
                if resolve:
                    try:
                        # The watcher's dedupe hash is the md5 of exactly these
                        # bytes; read before filing deletes the staged copy. A
                        # content fingerprint matched against the watcher's, not
                        # a security hash, so it must stay md5.
                        captured = hashlib.md5(
                            Path(png).read_bytes(), usedforsecurity=False
                        ).hexdigest()
                        pending = enrich(png)
                        if auto_confirm:
                            dest = auto_finalize(png, pending)
                            if handback and dest is not None:
                                _handback(proc, captured, dest, captions)
                    except Exception as e:
                        print(f"    (inference failed: {type(e).__name__}: {e})", flush=True)
            else:
                print(f"  {line}", flush=True)
    except KeyboardInterrupt:
        interrupted = True
        print("stopping watcher", flush=True)
    finally:
        try:
            _stop(proc)
        finally:
            # `_stop` closes the watcher's stdin; its stdout, the pipe read
            # above, was left to the garbage collector. Held in a traceback's
            # reference cycle (Ctrl-C), it stayed open until some later
            # collection, and surfaced there as an unclosed-file warning.
            # Read as defensively as `_stop` reads stdin: all the loop above
            # needs of stdout is that it iterates.
            close = getattr(getattr(proc, "stdout", None), "close", None)
            if close is not None:
                close()
    # A watcher killed by a signal (Stop-Process -Force, the OOM killer, `wsl
    # --shutdown`) closes its stdout without a WATCH_FAILED line, and this read
    # like a watcher that reached its deadline. Its exit status says otherwise.
    # Ctrl-C is the user stopping it, not the watcher failing.
    code = getattr(proc, "returncode", None)
    if not interrupted and isinstance(code, int) and code < 0:
        try:
            how = signal.Signals(-code).name
        except ValueError:
            how = f"signal {-code}"
        print(f"  the watcher was killed by {how}", flush=True)
        failed = True
    return 1 if failed else 0


def _stop(proc) -> None:
    """Let the watcher exit on its own before resorting to killing it.

    While a handback is on the clipboard the watcher OWNS it, serving each app
    on demand. Closing its stdin tells it the consumer is gone; it then writes
    the file variant into the clipboard for good and exits. Killed outright, it
    would leave a clipboard that pastes nothing.
    """
    stdin = getattr(proc, "stdin", None)
    if stdin is not None:
        try:
            stdin.close()
        except OSError:
            pass
    try:
        proc.wait(timeout=15)
        return
    except (AttributeError, subprocess.TimeoutExpired):
        pass
    proc.terminate()
    # Terminated is not reaped: without a wait the child stays a zombie, and
    # its exit status unread, until the collector finds the Popen. A child
    # that ignores SIGTERM too is killed, which it cannot ignore. An object
    # with no `wait` has nothing to reap, as the wait above already allows.
    try:
        proc.wait(timeout=5)
    except AttributeError:
        pass
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _filed_copy_of(md5: str, width: str, height: str) -> Optional[Path]:
    """The library file filed from a capture with these bytes, if there is one.

    Staged captures are named clip-<stamp>-<md5[0..7]>, and filing records that
    name and the image's size in the sidecar next to the library file. The
    prefix narrows the search; the size has to agree as well.
    """
    from . import store

    tag = f"-{md5[:8].upper()}."
    hits = []
    for side in store.LIBRARY.glob("*.figcite.json"):
        try:
            cap = json.loads(side.read_text(encoding="utf-8"))["source_detail"]["clipboard_capture"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        # A sidecar is a file in the user's library, and `clipboard_capture`
        # is optional wherever else it is read (`provenance`, `service`): a
        # null or a number there is one sidecar that is not a match, not an
        # AttributeError out of the RECOPIED branch and so out of `watch`.
        if not isinstance(cap, dict):
            continue
        if tag not in PureWindowsPath(str(cap.get("png", ""))).name.upper():
            continue
        if (str(cap.get("width")), str(cap.get("height"))) != (width, height):
            continue
        img = side.with_name(side.name[: -len(".figcite.json")])
        # One stat, not exists() and a later stat(): a figure deleted between
        # the two raised FileNotFoundError out of the watcher.
        try:
            hits.append((img.stat().st_mtime, img))
        except OSError:
            continue
    return max(hits, key=lambda h: h[0])[1] if hits else None


def _paste_caption(dest: Path) -> Optional[str]:
    """What PowerPoint shows under a pasted figure -- or None.

    Read from the manifest, the same source `figcite apply` captions from, so a
    capture confirmed later (`figcite confirm`) is captioned on its next copy.
    Only a CONFIRMED record is captioned: a guessed citation never reaches a
    slide, and a paste is a slide.
    """
    from . import store
    from .provenance import sha256_file

    try:
        rec = store.get(sha256_file(dest))
    except OSError:
        return None
    if rec is None or not rec.confirmed:
        return None
    text = rec.short_cite or (rec.citation or "")[:60]
    if rec.doi_url:
        text = f"{text} · {rec.doi_url}" if text else rec.doi_url
    return text or None


def _handback(proc, captured_md5: str, dest: Path, captions: Optional[dict] = None) -> None:
    """Ask the watcher to put the filed figure back on the clipboard as a file.

    The watcher does the write, not a separate process: it owns the dedupe hash,
    so it can mark its own write as seen instead of capturing it again and
    stamping it with whatever window is in front. It also re-checks that the
    clipboard still holds this capture, so a later copy is never overwritten.
    """
    stdin = getattr(proc, "stdin", None)
    if stdin is None:
        return
    caption = _paste_caption(dest)
    b64 = base64.b64encode(caption.encode("utf-8")).decode("ascii") if caption else "-"
    win_path = wsl_to_win(dest)
    if captions is not None and caption:
        captions[win_path] = caption
    try:
        stdin.write(f"HANDBACK {captured_md5} {b64} {win_path}\n")
        stdin.flush()
    except (BrokenPipeError, OSError, ValueError) as e:
        print(f"    clipboard NOT updated: the watcher stopped listening ({e})", flush=True)


def enrich(png: str | os.PathLike) -> dict:
    """Attach an inference to a staged capture, writing <base>.pending.json."""
    png = Path(png)
    # <base>.capture.json, the name the watcher writes beside <base>.png and
    # the one auto_finalize deletes. Not with_suffix("").with_suffix(...): the
    # second call replaces a dotted stem's last part, so "clip-1.5.png" read
    # "clip-1.capture.json", another capture's context.
    cap_file = Path(str(png)[:-4] + ".capture.json")
    cap = json.loads(cap_file.read_text(encoding="utf-8-sig")) if cap_file.exists() else {}
    inf = infer_source(cap)
    pending = {"png": str(png), "capture": cap, "inference": inf}
    Path(str(png)[:-4] + ".pending.json").write_text(
        json.dumps(pending, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if inf.get("doi"):
        print(f"    source: {inf['doi']}  (from {inf['doi_evidence']})", flush=True)
    elif inf.get("candidates"):
        print(
            f"    {len(inf['candidates'])} unconfirmed candidates -- run `figcite pending`",
            flush=True,
        )
    else:
        print(f"    no source inferred: {inf.get('doi_evidence', '')}", flush=True)
    return pending


def _is_pending_record(doc) -> bool:
    """The shape `enrich` writes and every consumer reads: a str `png`, and a
    `capture` and `inference` that are objects, or null (read as empty)."""
    return (
        isinstance(doc, dict)
        and isinstance(doc.get("png"), str)
        and all(isinstance(doc.get(k), (dict, type(None))) for k in ("capture", "inference"))
    )


def list_pending() -> list[dict]:
    _, wsl_dir = staging_dirs()
    if not wsl_dir.exists():
        return []
    out = []
    for p in sorted(wsl_dir.glob("*.pending.json")):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        # JSON that is not a pending record is as unreadable as JSON that is
        # not JSON. Kept, a list or a record without its `png` raised out of
        # this loop -- or out of every consumer's -- and took every other
        # capture's listing with it. Its capture, if staged, is listed below
        # as unenriched, like any capture without a readable pending file.
        if _is_pending_record(doc):
            out.append(doc)
    # Captures the watcher saw but never enriched (e.g. watcher died mid-run).
    known = {Path(d["png"]).name for d in out}
    for p in sorted(wsl_dir.glob("clip-*.png")):
        if p.name not in known:
            out.append({"png": str(p), "capture": {}, "inference": {"kind": "unenriched"}})
    return out


def auto_finalize(png: str | os.PathLike, pending: dict) -> Optional[Path]:
    """File EVERY capture. Grounded ones get a citation; the rest get a trail.

    The point of filing an ungrounded capture is that a screenshot with no DOI
    still knows which app was in front, what the window said, what URL was open
    and when. That is a real record -- it just is not a citation, and it is
    stored as unconfirmed so nothing downstream can print it as one.

    Leaving these loose in the staging folder meant that pasting one into a deck
    produced "no source recorded", discarding context that had already been
    collected.
    """
    from . import store
    from .crossref import record_from_doi

    inf = pending.get("inference", {})
    cap = pending.get("capture", {})
    png = Path(png)
    detail = {
        "clipboard_capture": cap,
        "inference_kind": inf.get("kind", ""),
        "url": inf.get("url"),
        "pdf": inf.get("pdf"),
        "doi_evidence": inf.get("doi_evidence", ""),
        # Computed once, at capture time, when the browser's open tabs still
        # reflected what was on screen. Dropping them here meant re-deriving
        # them later from a session that has since moved on -- or, in practice,
        # never showing them at all.
        "candidates": inf.get("candidates") or [],
    }

    if inf.get("grounded") and inf.get("doi"):
        try:
            rec = record_from_doi(
                inf["doi"],
                confirmed=True,
                source_kind="clipboard",
                source_detail=detail,
            )
        except Exception as e:
            why = f"{type(e).__name__}: {e}"
            print(
                f"    (citation lookup failed, filing with context only: {why})",
                flush=True,
            )
            rec = _context_record(detail, inf, note=f"citation lookup failed: {why}")
    else:
        rec = _context_record(detail, inf)

    dest = store.finalize_into_library(png, rec)
    if rec.confirmed:
        print(f"    AUTO-TAGGED -> {dest.name}", flush=True)
        print(f"      {rec.short_cite or rec.doi} | {rec.reuse}", flush=True)
    else:
        print(f"    filed unconfirmed -> {dest.name}", flush=True)
        print(f"      {rec.context_line()[:110]}", flush=True)
        print("      (resolve later with `figcite pending`)", flush=True)
    for suffix in (".pending.json", ".capture.json"):
        q = Path(str(png)[:-4] + suffix)
        if q.exists():
            q.unlink()
    if png.exists() and png != dest:
        png.unlink()
    return dest


def _context_record(detail: dict, inf: dict, note: str = ""):
    """A record that carries the capture context but claims no citation."""
    from .provenance import Record, now_stamps

    u, loc = now_stamps()
    cap = detail.get("clipboard_capture") or {}
    return Record(
        url=inf.get("url"),
        source_kind="clipboard",
        source_detail=detail,
        captured_utc=u,
        captured_local=cap.get("captured_local") or loc,
        confirmed=False,
        note=(note or inf.get("doi_evidence", ""))[:400],
    )
