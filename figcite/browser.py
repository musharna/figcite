"""Ground a clipboard snip taken from a browser in the page it came from.

The chain is: foreground window title (already recorded at snip time)
  -> exact row in the browser's history  -> URL  -> DOI  -> CrossRef.

Why a URL may be auto-confirmed when a title guess may not: the URL is the
address of the document that was on screen, and the DOI is then either written
in that address or declared by the page itself via <meta name="citation_doi">.
A CrossRef title search, by contrast, is an inference about which paper someone
meant -- and it demonstrably returns reviews of a paper above the paper.

The nearest-visit-in-time fallback IS a guess about which tab, so anything
resolved that way stays unconfirmed.
"""

from __future__ import annotations

import html
import os
import re
from urllib.parse import parse_qsl, unquote, urlsplit
import shutil
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

import requests

from .crossref import LookupUnavailable, fetch_work, normalize_doi, throttled_get

# `(?<!\s)`: a match starts only where a run of blanks starts. Without it a run
# of blanks with no suffix after it was re-scanned from every offset inside it,
# O(n^2), as in clipboard._BROWSER_TAIL. The answer is unchanged: a match from
# inside a run also matches from the run's start, which `re.sub` takes first.
FIREFOX_SUFFIX = re.compile(r"(?<!\s)\s+[-—–]\s+Mozilla Firefox(\s+Private Browsing)?\s*$")
BROWSER_SUFFIX = re.compile(
    r"(?<!\s)\s+[-—–]\s+(Google Chrome|Microsoft\s*Edge|Brave|Opera|Vivaldi|Chromium)\s*$"
)
# Which browsers' history this module can actually open. The suffix regex above
# normalises six browsers' window titles, and clipboard.BROWSERS lists six, but
# only one of them has a reader here -- so a capture from any of the other five
# had its title looked up in FIREFOX's database, and the miss was reported as
# "no history entry titled X (private-browsing windows leave no history)",
# naming a cause that was not the real one.
#
# These two sets are reconciled against clipboard.BROWSERS by a test, so adding
# a browser there without deciding what its history costs fails loudly instead
# of silently searching the wrong database.
HISTORY_BACKENDS = {"firefox"}
BROWSERS_WITHOUT_HISTORY_BACKEND = {"msedge", "chrome", "brave", "opera", "vivaldi"}

# The DOI's slash may be percent-encoded: Springer writes its article links
# "10.1007%2Fs...", and a DOI passed as a query value is encoded the same way.
# `_clean_doi_from_url` decodes it.
DOI_IN_URL = re.compile(r"10\.\d{4,9}(?:/|%2F)[^\s?&#]+", re.I)
# One tag, never more: the classes stop at `<` as well as `>`. With `[^>]` a
# page of `<meta` openings and no `>` was scanned from every opening to the
# end, quadratic in the 400,000 characters read (minutes, with the capture
# waiting on it). Stopping at the next `<` keeps each attempt inside its tag.
CITATION_DOI_META = re.compile(
    r"""<meta[^<>]+(?:name|property)\s*=\s*["'](?:citation_doi|DC\.Identifier|dc\.identifier)["'][^<>]*>""",
    re.I,
)
CONTENT_ATTR = re.compile(r"""content\s*=\s*["']([^"']+)["']""", re.I)

# Suffixes publishers bolt onto a DOI inside a URL path. The path can end in a
# slash after them (".../full/"), and the slash must not hide the suffix: it
# was anchored at the very end, so "10.3389/x/full/" kept "/full" as part of
# a DOI CrossRef does not have.
#
# `full-text` is listed before `full` so a run of views reads the same from
# the left as the end-anchored match reads it (see `_strip_url_doi_tail`).
_URL_DOI_VIEW = (
    r"/(?:full-text|full|abstract|pdf|epdf|meta|article-info|supplementary)|"
    r"\.(?:pdf|full|long|abstract)|v\d+"
)
URL_DOI_TAIL = re.compile(rf"(?:{_URL_DOI_VIEW})+/*$", re.I)
_URL_DOI_VIEW_RUN = re.compile(rf"(?:{_URL_DOI_VIEW})++", re.I)

FETCH_TIMEOUT = 20
UA = "figcite/0.1 (+local provenance tool)"


# --------------------------------------------------------------- history


class HistoryUnreadable(RuntimeError):
    """A copy of Firefox's history that sqlite could not query.

    A failure to look, not a miss: answering None here was reported as "no
    history entry titled X (private-browsing windows leave no history)".
    """


def _query_history(db: Path, sql: str, params: tuple) -> list[tuple]:
    """Rows of `sql` over the history snapshot at `db`, read-only.

    Only sqlite's own refusal is translated, to name the file it refused;
    anything else is a bug here and propagates as itself.
    """
    try:
        # The path is quoted into the URI: written raw, a `#` or `?` in it
        # (a TMPDIR can hold either) ended the path there, cut `mode=ro` off,
        # and SQLite created and opened that shorter path read-write.
        con = sqlite3.connect(f"{Path(db).absolute().as_uri()}?mode=ro", uri=True)
        try:
            return con.execute(sql, params).fetchall()
        finally:
            con.close()
    except sqlite3.Error as e:
        raise HistoryUnreadable(
            f"could not read the Firefox history copied to {db}: {type(e).__name__}: {e}"
        ) from e


def _win_userprofile() -> Optional[str]:
    from .clipboard import _win_userprofile as w

    return w()


def firefox_profiles() -> list[Path]:
    """Firefox profile dirs holding a places.sqlite, newest history first."""
    up = _win_userprofile()
    if not up:
        return []
    from .clipboard import win_to_wsl

    root = Path(win_to_wsl(up)) / "AppData" / "Roaming" / "Mozilla" / "Firefox" / "Profiles"
    if not root.exists():
        return []
    # One look at each history, not a check and then a second stat to sort:
    # a profile removed between the two (Firefox's Refresh, about:profiles)
    # raised FileNotFoundError out of the whole listing.
    dated: list[tuple[float, Path]] = []
    for p in root.iterdir():
        try:
            dated.append(((p / "places.sqlite").stat().st_mtime, p))
        except OSError:
            continue  # no places.sqlite here, or it went before it could be read
    return [p for _, p in sorted(dated, key=lambda mp: mp[0], reverse=True)]


SNAPSHOT_PREFIX = "figcite-hist-"


def snapshot_history(profile: Path) -> Optional[Path]:
    """Copy places.sqlite *and its WAL* so very recent visits are visible.

    Firefox holds the DB open; without the -wal the newest visits -- exactly the
    ones a just-taken snip needs -- are missing.

    The copy is the user's whole browsing history, in a folder of its own
    named `figcite-hist-...`; `_discard_snapshot` removes it once it is read.
    A copy that fails part way is removed here, before None is answered.
    """
    src = profile / "places.sqlite"
    if not src.exists():
        return None
    tmp = Path(tempfile.mkdtemp(prefix=SNAPSHOT_PREFIX))
    dst = tmp / "places.sqlite"
    try:
        shutil.copy2(src, dst)
        for ext in ("-wal", "-shm"):
            s = profile / f"places.sqlite{ext}"
            if s.exists():
                shutil.copy2(s, tmp / f"places.sqlite{ext}")
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        return None
    return dst


def _discard_snapshot(db: Path) -> None:
    """Remove the folder `snapshot_history` made for `db`, and nothing else.

    Only a folder named as `snapshot_history` names its folders is removed:
    a history path from anywhere else is not this module's to delete.
    """
    folder = db.parent
    if db.name == "places.sqlite" and folder.name.startswith(SNAPSHOT_PREFIX):
        shutil.rmtree(folder, ignore_errors=True)


def strip_browser_suffix(title: str) -> str:
    t = FIREFOX_SUFFIX.sub("", title or "")
    return BROWSER_SUFFIX.sub("", t).strip()


def _visit_dt(us: Optional[int]) -> str:
    """A visit time in Firefox's microseconds as local ISO time; "" for none.

    moz_places.last_visit_date is NULL for a place with no visit on record
    (a bookmark, an expired visit): that is no time, not the Unix epoch.
    """
    if us is None:
        return ""
    try:
        return datetime.fromtimestamp(us / 1e6).isoformat(timespec="seconds")
    except Exception:
        return ""


def lookup_by_title(db: Path, page_title: str) -> Optional[dict[str, Any]]:
    """Exact title match -> most recently visited URL with that title."""
    if not page_title:
        return None
    rows = _query_history(
        db,
        "select url, title, last_visit_date from moz_places "
        "where title = ? and url like 'http%' "
        "order by last_visit_date desc limit 5",
        (page_title,),
    )
    if not rows:
        return None
    url, title, ts = rows[0]
    return {
        "url": url,
        "title": title,
        "visited": _visit_dt(ts),
        "match": "exact-title",
        "ambiguous": len(rows) > 1,
    }


def lookup_by_time(db: Path, when_epoch: float, window_s: int = 180) -> Optional[dict[str, Any]]:
    """Nearest visit to the capture time. A GUESS about which tab was showing."""
    lo = int((when_epoch - window_s) * 1e6)
    hi = int((when_epoch + window_s) * 1e6)
    rows = _query_history(
        db,
        "select p.url, p.title, v.visit_date from moz_historyvisits v "
        "join moz_places p on p.id = v.place_id "
        "where v.visit_date between ? and ? and p.url like 'http%' "
        "order by abs(v.visit_date - ?) limit 1",
        (lo, hi, int(when_epoch * 1e6)),
    )
    if not rows:
        return None
    url, title, ts = rows[0]
    return {
        "url": url,
        "title": title,
        "visited": _visit_dt(ts),
        "match": "nearest-visit",
        "ambiguous": True,
    }


# --------------------------------------------------------------- url -> doi


def _strip_url_doi_tail(d: str) -> str:
    """`URL_DOI_TAIL.sub("", d)`, scanning each run of views once.

    `URL_DOI_TAIL.sub` was tried from every offset inside a run of views that
    stopped short of the end ("v1v1...v1x"), re-reading the rest of the run
    from each: O(n^2). No view starts inside another, and each one ends where
    the next must begin, so a run reads one way from its first view; the
    leftmost tail match can only start where the LAST run starts.
    """
    run = None
    for run in _URL_DOI_VIEW_RUN.finditer(d):
        pass
    m = URL_DOI_TAIL.match(d, run.start()) if run else None
    return d[: m.start()] + d[m.end() :] if m else d


# Query parameters that say which article a page IS (PLOS: `?id=10.1371/...`).
_PAGE_ID_PARAMS = frozenset({"id", "doi"})


def _doi_names_the_page(url: str) -> bool:
    """Whether the DOI in `url` is the page's own, not something searched for.

    A search page carries its query in the address: Google Scholar's results
    for a DOI hold that DOI and are not the paper.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if DOI_IN_URL.search(parts.path):
        return True
    if parts.path.rstrip("/").endswith("scholar_lookup"):
        return False
    return any(
        k.lower() in _PAGE_ID_PARAMS and DOI_IN_URL.search(v) for k, v in parse_qsl(parts.query)
    )


def _clean_doi_from_url(raw: str) -> str:
    d = unquote(raw)
    d = _strip_url_doi_tail(d)
    return normalize_doi(d.rstrip("/.,;"))


def doi_from_url_text(url: str) -> Optional[str]:
    m = DOI_IN_URL.search(url or "")
    return _clean_doi_from_url(m.group(0)) if m else None


PUBLISHER_PATTERNS: list[tuple[re.Pattern, str]] = [
    # nature.com/articles/s41598-019-42976-3 -> 10.1038/s41598-019-42976-3
    # The id ends the PATH; a query (Nature's own ?error=cookies_not_supported
    # redirect) or a figure's #Fig1 anchor may follow it.
    (
        re.compile(r"nature\.com/articles/([a-z0-9][\w.\-]+?)(?:\.pdf)?/?(?:[?#].*)?$", re.I),
        "10.1038/{0}",
    ),
]


def doi_from_publisher_pattern(url: str) -> Optional[str]:
    for pat, tmpl in PUBLISHER_PATTERNS:
        m = pat.search(url or "")
        if m:
            return normalize_doi(tmpl.format(*m.groups()))
    return None


PII_IN_URL = re.compile(r"/(?:pii|fulltext)/(S[0-9A-Z()\-]{10,30})", re.I)
# Elsevier's own assets -- the high-resolution figure behind "Download
# high-res image", the PDF -- are named after the PII: 1-s2.0-<PII>-gr1_lrg.jpg.
# An unpunctuated PII is exactly 17 characters, S plus digits with an optional
# X check character; fixing the length keeps "-gr1" out of the identifier.
PII_IN_ASSET = re.compile(r"/1-s2\.0-(S[0-9X]{16})(?![0-9A-Z])", re.I)
NCBI_PMID = re.compile(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d{4,10})")
NCBI_PMC = re.compile(r"(?:pmc\.ncbi\.nlm\.nih\.gov/articles|/pmc/articles)/(PMC\d+)", re.I)


def _normalize_pii(raw: str) -> str:
    """Cell Press punctuates the PII; Elsevier and CrossRef do not."""
    return re.sub(r"[^0-9A-Za-z]", "", raw).upper()


def _a_list(value: Any) -> list:
    """`value`, which a reply promised is a JSON list.

    Raises TypeError when it is not, inside the caller's `try`, so a reply of
    the wrong shape is reported as a lookup that did not answer.
    """
    if not isinstance(value, list):
        raise TypeError(f"expected a list, got {type(value).__name__}: {value!r:.80}")
    return value


def _an_object(value: Any) -> dict:
    """`value`, which a reply promised is a JSON object; TypeError if not."""
    if not isinstance(value, dict):
        raise TypeError(f"expected an object, got {type(value).__name__}: {value!r:.80}")
    return value


def _first_doi(entries: Any, field: Callable[[dict], Any]) -> Optional[str]:
    """The first DOI in `entries`, a reply's list of records, read in order.

    `field` picks a record's DOI field. Records are read one at a time and
    reading stops at the first DOI: a malformed record AFTER it is never read,
    so it cannot turn a DOI the reply did give into a failed lookup. A
    malformed record before it raises TypeError, as a reply that did not
    answer (inside the caller's `try`).
    """
    for entry in _a_list(entries):
        doi = _doi_text(field(_an_object(entry)))
        if doi:
            return doi
    return None


def _doi_text(value: Any) -> Optional[str]:
    """A DOI field of a reply: its text, or None when it holds nothing.

    A field that holds something other than text (a number, a list) did not
    answer with a DOI; TypeError, inside the caller's `try`, says so, where
    `normalize_doi` would raise AttributeError past `url_to_doi`.
    """
    if not value:
        return None
    if not isinstance(value, str):
        raise TypeError(f"the DOI field holds a {type(value).__name__}, not text: {value!r:.80}")
    return value


def doi_from_ncbi_id(url: str, timeout: int = FETCH_TIMEOUT) -> Optional[str]:
    """PubMed/PMC pages carry a PMID or PMCID; NCBI maps those to a DOI."""
    pmc = NCBI_PMC.search(url or "")
    pmid = NCBI_PMID.search(url or "")
    if pmc is None and pmid is None:
        return None
    if pmc:
        ident = pmc.group(1)
        try:
            r = requests.get(
                "https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/",
                params={
                    "ids": ident,
                    "format": "json",
                    "tool": "figcite",
                    "email": os.environ.get("FIGCITE_MAILTO", ""),
                },
                headers={"User-Agent": UA},
                timeout=timeout,
            )
            r.raise_for_status()
            # Only the container is read strictly, as esummary's
            # ["result"][pmid] is below: a reply without `records` did not
            # answer, which is not the same as "no DOI". Each record's fields
            # are read with .get, so a record without a DOI is still None.
            # The records are read inside the `try` too: `records` that is not
            # a list of objects did not answer either, and read outside it
            # raised TypeError past `url_to_doi`, ending every later route.
            found = _first_doi(r.json()["records"], lambda rec: rec.get("doi"))
        except Exception as e:
            raise LookupUnavailable(f"NCBI id converter failed for {ident}: {e}") from e
        return normalize_doi(found) if found else None

    # A PMID need not be in PMC at all, so idconv is the wrong endpoint for it;
    # esummary carries the DOI in articleids.
    assert pmid is not None  # the early return above covers the other case
    ident = pmid.group(1)
    try:
        r = requests.get(
            "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi",
            params={
                "db": "pubmed",
                "id": ident,
                "retmode": "json",
                "tool": "figcite",
                "email": os.environ.get("FIGCITE_MAILTO", ""),
            },
            headers={"User-Agent": UA},
            timeout=timeout,
        )
        r.raise_for_status()
        rec = _an_object(r.json()["result"][ident])
        found = _first_doi(
            rec.get("articleids", []),
            lambda a: a.get("value") if a.get("idtype") == "doi" else None,
        )
    except Exception as e:
        raise LookupUnavailable(f"NCBI esummary failed for PMID {ident}: {e}") from e
    return normalize_doi(found) if found else None


def doi_from_alternative_id(url: str, timeout: int = FETCH_TIMEOUT) -> Optional[str]:
    """Resolve a publisher article ID in the URL via CrossRef's alternative-id.

    Elsevier/ScienceDirect URLs carry a PII rather than a DOI, and those
    publishers bot-wall the citation_doi fetch. But CrossRef indexes the PII as
    an alternative-id, so the lookup is exact: one hit means the identifier in
    the address IS this work. Anything other than exactly one hit is refused --
    an ambiguous identifier is not evidence.
    """
    piis: list[str] = []
    for pat in (PII_IN_URL, PII_IN_ASSET):
        for m in pat.finditer(url or ""):
            pii = _normalize_pii(m.group(1))
            if pii not in piis:
                piis.append(pii)
    # Every identifier is tried, in order: an asset path can name the ISSUE
    # ahead of the article, and the issue has no work of its own to resolve to.
    for pii in piis:
        try:
            r = throttled_get(
                "https://api.crossref.org/works",
                params={
                    "filter": f"alternative-id:{pii}",
                    "rows": 3,
                    "select": "DOI,alternative-id",
                },
                headers={"User-Agent": UA},
                timeout=timeout,
            )
            r.raise_for_status()
            # More than one hit is an ambiguous identifier, whatever the hits
            # hold; only a single hit is read.
            items = _a_list(r.json()["message"]["items"])
            found = _first_doi(items, lambda i: i.get("DOI")) if len(items) == 1 else None
        except Exception as e:
            # A throttled or failed lookup is NOT the same as "this URL has no DOI".
            raise LookupUnavailable(f"CrossRef alternative-id lookup failed for {pii}: {e}") from e
        if len(items) == 1:
            return normalize_doi(found or "")
    return None


def doi_from_page_meta(url: str, timeout: int = FETCH_TIMEOUT) -> Optional[str]:
    """Read <meta name="citation_doi"> -- the page declaring its own DOI."""
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=timeout)
        r.raise_for_status()
    except Exception:
        return None
    head = r.text[:400_000]
    for tag in CITATION_DOI_META.findall(head):
        cm = CONTENT_ATTR.search(tag)
        if cm:
            # An attribute value is entity-encoded: a DOI holding `<`, `>` or
            # `&` (Wiley's SICI DOIs) is declared as `&lt;`, `&gt;`, `&amp;`.
            d = normalize_doi(html.unescape(cm.group(1)))
            if d.startswith("10."):
                return d
    return None


def url_to_doi(url: str, *, allow_fetch: bool = True) -> tuple[Optional[str], str]:
    """(doi, evidence). Every candidate is checked against CrossRef before use.

    CrossRef answering "no such work" (`fetch_work` -> None) rejects a
    candidate. CrossRef failing to answer (`fetch_work` raises) is a lookup
    that did not happen, on every route: it is reported as LOOKUP FAILED, to
    retry, and never as "none resolved", which reads as a settled miss.
    """
    tried: list[str] = []
    unavailable: list[str] = []
    for label, cand in (
        ("the URL itself", doi_from_url_text(url)),
        ("a known publisher URL pattern", doi_from_publisher_pattern(url)),
    ):
        if cand:
            tried.append(f"{cand} from {label}")
            try:
                if fetch_work(cand) is not None:
                    return cand, f"{label} (verified in CrossRef)"
            except Exception as e:
                unavailable.append(f"CrossRef verification failed for {cand}: {e}")
    # CrossRef-only lookup (no publisher fetch), so it works even where the
    # publisher blocks bots -- which is exactly where it is needed.
    for fn, label in (
        (doi_from_alternative_id, "a publisher article ID (PII)"),
        (doi_from_ncbi_id, "a PubMed/PMC identifier"),
    ):
        try:
            cand = fn(url)
        except LookupUnavailable as e:
            unavailable.append(str(e))
            continue
        if cand:
            tried.append(f"{cand} from {label}")
            try:
                if fetch_work(cand) is not None:
                    return (
                        cand,
                        f"{label} in the URL, resolved and verified in CrossRef",
                    )
            except Exception as e:
                unavailable.append(f"CrossRef verification failed for {cand}: {e}")

    if allow_fetch:
        cand = doi_from_page_meta(url)
        if cand:
            tried.append(f"{cand} from citation_doi")
            try:
                if fetch_work(cand) is not None:
                    return (
                        cand,
                        "the page's own citation_doi meta tag (verified in CrossRef)",
                    )
            except Exception as e:
                unavailable.append(f"CrossRef verification failed for {cand}: {e}")
    if unavailable:
        return None, (
            "LOOKUP FAILED (not an absence of provenance -- retry): " + "; ".join(unavailable)
        )
    if tried:
        return None, "candidate DOIs found but none resolved in CrossRef: " + "; ".join(tried)
    return None, (
        "no DOI in the URL, no publisher pattern matched, no PubMed/PMC id, "
        "no citation_doi meta tag"
    )


# --------------------------------------------------------------- top level


def _capture_epoch(captured_local: Any) -> Optional[float]:
    """The capture time in epoch seconds, or None when it cannot be read.

    Deliberately not an error: a time that is not ISO 8601 cannot anchor the
    clock, so a title's miss stands as if no time had been recorded. The
    nearest-visit lookup it feeds is a guess that never grounds, so losing
    it loses no evidence (tests/test_resolve_from_capture_contract.py,
    `test_a_capture_time_that_cannot_be_read_is_a_miss_not_a_crash`). Only
    the parse is guarded, so a history that cannot be read still says so.
    """
    try:
        return datetime.fromisoformat(captured_local).timestamp()
    except (TypeError, ValueError):
        return None


def resolve_from_capture(capture: dict, *, allow_fetch: bool = True) -> dict[str, Any]:
    """Ground a clipboard capture taken from a browser.

    grounded=True means the DOI came from the address of the page that was on
    screen (matched by exact title), which is evidence -- not an inference about
    which paper was meant.
    """
    out: dict[str, Any] = {
        "url": None,
        "doi": None,
        "grounded": False,
        "evidence": "",
        "history_match": None,
    }
    title = capture.get("title") or ""
    page_title = strip_browser_suffix(title)
    if not page_title:
        out["evidence"] = "no window title recorded at capture time"
        return out

    # Say which browser this came from when we cannot read its history, rather
    # than searching Firefox's database for another browser's page and blaming
    # the miss on private browsing. This does not make the other five readable;
    # it stops the diagnosis being wrong about why. So every route below that
    # ends without a match starts with it, and only a capture that may have
    # come from Firefox is offered private browsing as the reason.
    proc = re.sub(r"\.exe$", "", (capture.get("process") or "").lower().strip())
    foreign = (
        f"the capture came from '{proc}', whose history figcite cannot read "
        f"(only {', '.join(sorted(HISTORY_BACKENDS))} is supported); "
        if proc in BROWSERS_WITHOUT_HISTORY_BACKEND
        else ""
    )

    profiles = firefox_profiles()
    if not profiles:
        out["evidence"] = foreign + "no Firefox profile with a places.sqlite was found"
        return out
    db = snapshot_history(profiles[0])
    if db is None:
        out["evidence"] = foreign + f"could not snapshot history from {profiles[0].name}"
        return out
    # The copy is the user's browsing history: it lives as long as this
    # lookup, whichever way the lookup ends.
    try:
        return _resolve_from_snapshot(
            out, db, profiles[0], page_title, foreign, capture, allow_fetch
        )
    finally:
        _discard_snapshot(db)


def _resolve_from_snapshot(
    out: dict[str, Any],
    db: Path,
    profile: Path,
    page_title: str,
    foreign: str,
    capture: dict,
    allow_fetch: bool,
) -> dict[str, Any]:
    """The rest of `resolve_from_capture`, over a snapshot of `profile`."""
    # A history that cannot be read is said to be unreadable, like one that
    # cannot be copied above; it is not "no entry", and not private browsing.
    try:
        hit = lookup_by_title(db, page_title)
        if hit is None and capture.get("captured_local"):
            ts = _capture_epoch(capture["captured_local"])
            if ts is not None:
                hit = lookup_by_time(db, ts)
    except HistoryUnreadable as e:
        out["evidence"] = foreign + f"{e} (from profile {profile.name})"
        return out
    if hit is None:
        # The commonest shape of this failure: a Firefox profile exists, so the
        # lookup runs, but the page was open in a browser whose history we
        # never opened. Blaming private browsing there is a wrong diagnosis of
        # a real miss.
        out["evidence"] = foreign + f"no history entry titled {page_title[:60]!r}"
        if not foreign:
            out["evidence"] += " (private-browsing windows leave no history)"
        return out

    out["history_match"] = hit
    out["url"] = hit["url"]
    doi, why = url_to_doi(hit["url"], allow_fetch=allow_fetch)
    out["doi"] = doi
    if doi is None:
        out["evidence"] = f"matched {hit['match']} -> {hit['url'][:80]} but {why}"
        return out

    # Only an exact, unambiguous title match is evidence of WHICH page was shown.
    sure_of_page = hit["match"] == "exact-title" and not hit["ambiguous"]
    searched = why.startswith("the URL itself") and not _doi_names_the_page(hit["url"])
    out["grounded"] = sure_of_page and not searched
    out["evidence"] = f"{hit['match']} in Firefox history -> {hit['url'][:80]} -> DOI from {why}"
    if not sure_of_page:
        out["evidence"] += "  [which tab was showing is a guess -- confirm before citing]"
    elif searched:
        out["evidence"] += "  [the address only searches for this DOI -- confirm before citing]"
    return out
