"""Resolve a capture against the Zotero library you actually curated.

Why this sits AHEAD of CrossRef in the resolution chain: CrossRef title search
is a search over ~150M works and is known here to rank a review above the paper
it reviews (there is a live test pinning that). Your Zotero library is a few
thousand works you personally collected, and a figure you snipped is far more
likely to come from one of them than from an arbitrary CrossRef hit. Same query,
enormously better prior.

**Which library.** Measured 2026-08-16: the local desktop DB at
`<Zotero>/zotero.sqlite` holds 5 items, while the group library `claude-refs`
(6532713) holds 4,824. Resolving against the local DB would have produced an
almost total null and looked like "Zotero cannot help here". The web API is the
real library, so that is what this queries.

**What counts as grounded.** Deliberately the same predicate the browser route
already uses (`browser.resolve`: exact title match, not ambiguous). An exact,
unique, normalized title match against a library you curated is evidence about
WHICH paper was on screen. Anything fuzzier is a candidate, returned unconfirmed
for `figcite confirm` to settle. A near-match that is not unique is specifically
NOT grounded -- two papers sharing a title is exactly the case where guessing is
worst.

**Credentials** come from the environment only. There is no key in this file and
none is ever written to the cache; see `credentials()`.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional, TextIO

import requests

from .crossref import CACHE as _CROSSREF_CACHE
from .crossref import DOI_RE, LookupUnavailable, fetch_work, find_dois, normalize_doi

# doi.org links in the URL field are the dominant DOI carrier in a
# webpage-heavy library; see _doi_of().
DOI_URL_RE = re.compile(r"(?:dx\.)?doi\.org/(" + DOI_RE.pattern.lstrip(r"\b") + ")", re.I)
# A field that already IS one DOI: "10.<registrant>/<suffix>", no whitespace.
# Wider than DOI_RE on purpose -- any registrant, sub-prefixes ("10.1000.10/")
# and any suffix character ("#", "+") -- so a real DOI is kept whole rather
# than cut; only text that is not DOI-shaped at all is looked inside.
_ONE_DOI = re.compile(r"10\.\d+(?:\.\d+)*/\S+")

API = "https://api.zotero.org"
API_VERSION = "3"
TIMEOUT = 30
PAGE = 100


def _env_hours(name: str, default: float) -> float:
    """The number of hours in environment variable `name`, or `default` when
    it is unset or empty.

    Read at import, by `clipboard`'s watcher as well as by `cli`'s commands,
    and `float()`'s own message does not say which variable it was given, so a
    value that is not a number is reported on stderr by the variable's name and
    the default is used instead.
    """
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        print(f"figcite: {name}={raw!r} is not a number of hours; using {default}", file=sys.stderr)
        return default


# A local library snapshot. Kept beside the CrossRef cache so `FIGCITE_CACHE`
# relocates both together. A variable set but empty is unset, as everywhere
# else in figcite: read with `get(name, default)` it was `Path("")`, the
# current directory.
CACHE_DIR = Path(os.environ.get("FIGCITE_ZOTERO_CACHE") or _CROSSREF_CACHE.parent / "zotero")
# Refresh the snapshot when it is older than this. A reference library changes
# slowly; a stale hit is still a real hit, and `figcite zotero sync` forces it.
DEFAULT_TTL_HOURS = _env_hours("FIGCITE_ZOTERO_TTL_HOURS", 168.0)


class NotConfigured(RuntimeError):
    """No Zotero credentials available.

    Distinct from LookupUnavailable (configured but unreachable) and from a
    genuine miss (configured, reachable, no such title). Collapsing these is how
    "you never set an API key" turns into "that paper isn't in your library".
    """


class NoCredentials(NotConfigured):
    """Nothing configured at all: no key or library id from the environment or
    the file. Every other NotConfigured is something set that was refused (a
    file of the wrong mode, unreadable, or of the wrong shape), and the person
    who set it needs that reason, not the setup advice."""


# Credentials on disk, mode 0600.
#
# Environment variables alone are not enough, and the reason is specific and was
# measured: the clipboard watcher is started by a Windows launcher that runs
# `wsl.exe ... bash -lc`, and that shell inherits none of an interactive shell's
# exports. Verified 2026-08-16 -- every ZOTERO_* variable came back UNSET there.
# Library-first resolution would therefore have passed every test and then
# silently never fired in the one path it was built for.
#
# The alternative fix, exporting the key from a shell rc, adds another
# world-readable copy of a live credential. This file is written 0600 instead,
# and `credentials()` complains if the mode is ever loosened.
CONFIG_FILE = Path(
    os.environ.get("FIGCITE_ZOTERO_CONFIG") or Path.home() / ".config" / "figcite" / "zotero.json"
)


def save_credentials(api_key: str, library_id: str, library_type: str = "user") -> Path:
    """Write credentials 0600 so background processes can read them."""
    if library_type not in ("user", "group"):
        raise ValueError(f"library type must be 'user' or 'group', got {library_type!r}")
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    # Written to a NEW file created 0600 and renamed over the config, so the
    # key is never in a file of any other mode (writing then chmod-ing leaves
    # a window where it is readable, and `os.open`'s mode applies only to a
    # file it creates), and a write that fails partway leaves the working
    # config as it was rather than cut short. A config linked into place (from
    # a dotfiles folder) is replaced where the link points; the link stays.
    target = Path(os.path.realpath(CONFIG_FILE))
    with _replacing(target, 0o600) as fh:
        json.dump(
            {
                "api_key": api_key,
                "library_id": str(library_id),
                "library_type": library_type,
            },
            fh,
        )
    return CONFIG_FILE


def _from_file() -> tuple[Optional[str], Optional[str], Optional[str]]:
    if not CONFIG_FILE.exists():
        return None, None, None
    mode = CONFIG_FILE.stat().st_mode & 0o777
    if mode & 0o077:
        raise NotConfigured(
            f"{CONFIG_FILE} is mode {mode:o} and holds a live API key; "
            f"refusing to read it. Fix with: chmod 600 {CONFIG_FILE}"
        )
    try:
        d = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        raise NotConfigured(f"could not read {CONFIG_FILE}: {e}") from e
    # Parsing is not the only way a hand-edited file goes wrong: a list, or a
    # number where a string belongs, must be "not configured" too, not an
    # AttributeError out of `configured()` and `resolve()`.
    if not isinstance(d, dict):
        raise NotConfigured(
            f"{CONFIG_FILE} holds a JSON {type(d).__name__} where an object with "
            "api_key and library_id was expected"
        )
    out: list[Optional[str]] = []
    for field in ("api_key", "library_id", "library_type"):
        v = d.get(field)
        # A library ID is a number, and written by hand it is written as one.
        if field == "library_id" and type(v) is int:
            v = str(v)
        if v is not None and not isinstance(v, str):
            if field == "library_type":
                # The same refusal `credentials()` gives a type it has no
                # library for: a number is one more value that is not either.
                raise NotConfigured(f"library type must be 'user' or 'group', got {v!r}")
            raise NotConfigured(
                f"{CONFIG_FILE}: {field} must be a string, not a JSON {type(v).__name__}"
            )
        out.append(v)
    return out[0], out[1], out[2]


def credentials() -> tuple[str, str, str]:
    """(api_key, library_id, library_type).

    Environment first so a shell can override for one run, then the 0600 config
    file so background processes -- the clipboard watcher above all -- can
    resolve without inheriting anyone's exports.
    """
    e_key = os.environ.get("FIGCITE_ZOTERO_API_KEY") or os.environ.get("ZOTERO_API_KEY")
    e_lib = os.environ.get("FIGCITE_ZOTERO_LIBRARY_ID") or os.environ.get("ZOTERO_LIBRARY_ID")
    e_typ = os.environ.get("FIGCITE_ZOTERO_LIBRARY_TYPE") or os.environ.get("ZOTERO_LIBRARY_TYPE")
    # The file is read only for what the environment leaves out: when the
    # environment names all three, a torn or unreadable file is not consulted,
    # so it cannot block the one-run override it is the reason for.
    f_key, f_lib, f_typ = (None, None, None) if e_key and e_lib and e_typ else _from_file()
    key = e_key or f_key
    lib = e_lib or f_lib
    typ = (e_typ or f_typ or "user").lower()
    if not key or not lib:
        raise NoCredentials(
            "no Zotero credentials. Run `figcite zotero configure --api-key ... "
            "--library-id ... --type group`, or set FIGCITE_ZOTERO_API_KEY and "
            "FIGCITE_ZOTERO_LIBRARY_ID"
        )
    if typ not in ("user", "group"):
        raise NotConfigured(f"library type must be 'user' or 'group', got {typ!r}")
    return key, lib, typ


def configured() -> bool:
    try:
        credentials()
        return True
    except NotConfigured:
        return False


# ------------------------------------------------------------------ matching

_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
# A four-digit year, 1000-2099. Not 19xx/20xx only: a library holds works
# printed before 1900, and their year is as much a year as any other.
_YEAR = r"(?:1\d|20)\d{2}"
_WS = re.compile(r"\s+")
# Zotero's own attachment naming: "Harris et al. - 2020 - Array programming.pdf"
_ZOTERO_FILENAME = re.compile(
    r"^(?P<who>.{2,80}?)\s+-\s+(?P<year>" + _YEAR + r")\s+-\s+(?P<title>.+)\Z"
)


def normalize_title(s: str) -> str:
    """Fold a title to a comparison key.

    Unicode-normalized because a title copied out of a PDF carries typographic
    dashes and ligatures that a title from the API does not; comparing those raw
    makes an exact match look like a miss.

    Case is FOLDED, not lowered: "ß".lower() is "ß" but "SS".lower() is "ss",
    so a title printed in capitals never matched. The fold is Unicode's
    compatibility caseless match (D146), NFKD(casefold(NFKD(casefold(NFD(s))))),
    plus the dotless i, whose capital is "I": a fold that is right for Turkish
    is wrong for English, and a key may be blind to the dot where a fold may not.
    """
    nf = unicodedata.normalize
    s = nf("NFKD", nf("NFKD", nf("NFD", s or "").casefold()).casefold())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.replace("ı", "i").replace("–", "-").replace("—", "-").replace("’", "'")
    s = _PUNCT.sub(" ", s)
    return _WS.sub(" ", s).strip()


# A browser tab title is conventionally "<page title> <sep> <site name>".
# Matching the site name by NAME cannot work: publishers are an open set, and an
# enumeration of them silently fails for every one not listed. Measured on the
# existing publisher list -- of ten real suffixes, " | PNAS", " | Frontiers",
# " | Science" and " | Cell" all defeated exact matching, because those names
# were simply not in the list. So the tail is identified STRUCTURALLY (a short
# trailing run after a separator) and offered as a candidate, rather than
# recognised.
# A colon is deliberately NOT a separator here: journal titles use ":" for
# subtitles far more often than browsers use it for site names, so splitting on
# it would trim real title text. Browsers use the pipe and dash family.
# The head is GREEDY so the cut is at the LAST separator: a title may hold a
# spaced dash itself ("Deep learning – a primer - Nature Methods"), and a lazy
# head cut at the first one, dropping the subtitle with the site name and
# offering "Deep learning" -- a different paper's exact title.
# `(?<!\s)`: the blanks before the separator are taken from where their run
# starts. Without it, a run of blanks with no separator after it was re-scanned
# from every head end inside it -- O(n^2) in the run. The cut is unchanged: the
# head is stripped, and a head ending inside the run ends at the same separator.
_TAB_TAIL = re.compile(r"^(?P<head>.+)(?<!\s)\s+[|–—\-·]\s+(?P<tail>[^|]{1,60})\Z")
# Long enough for the real journal names -- "Proceedings of the National Academy
# of Sciences" is seven words, and a five-word cap silently dropped it. The
# exact-and-unique requirement is what keeps the bar high, not this number: a
# trimmed candidate that matches nothing simply loses.
_MAX_TAIL_WORDS = 8


def title_variants(title: str) -> list[str]:
    """Candidate queries for a browser tab title, most literal first.

    Returns the title itself, then progressively trimmed forms with a trailing
    site name removed. Grounding still requires an exact, unique match against
    the library, and that what was trimmed is where the paper appeared (see
    `_not_the_papers_page`).
    """
    out: list[str] = []
    cur = (title or "").strip()
    seen: set[str] = set()
    for _ in range(3):  # "Title | Journal | Publisher" bottoms out quickly
        if cur and cur.lower() not in seen:
            seen.add(cur.lower())
            out.append(cur)
        m = _TAB_TAIL.match(cur)
        if not m:
            break
        tail = m.group("tail").strip()
        if len(tail.split()) > _MAX_TAIL_WORDS:
            break
        cur = m.group("head").strip()
    return out


# Sites and PDF readers that show the paper itself under "<title> - <name>", as
# `normalize_title` writes them. Journals are not here: CrossRef names the
# paper's own. A name missing here costs a click: the paper is offered, not
# filed. One that also shows other things under a paper's title (a search
# engine, a video site, a slide editor) must never be added.
_SHOWS_THE_PAPER = frozenset(
    name.strip()
    for line in """
    sciencedirect|pubmed|pubmed central|pmc|europe pmc|biorxiv|medrxiv|arxiv
    wiley online library|springerlink|springer nature link|oxford academic|cambridge core
    taylor francis online|sage journals|jstor|ieee xplore|acm digital library|acs publications
    rsc publishing|iopscience
    zotero|sumatrapdf|okular|foxit pdf reader|foxit reader
    adobe acrobat reader|adobe acrobat reader 64 bit|adobe acrobat pro|adobe acrobat pro 64 bit
    """.strip().splitlines()
    for name in line.split("|")
)
_MINOR_WORDS = frozenset({"a", "an", "and", "de", "et", "for", "in", "of", "on", "the"})
_TAIL_SEPARATOR = re.compile(r"(?<!\s)\s+[|–—\-·]\s+")


def _is_short_for(tail: str, name: str) -> bool:
    """Whether `tail` is `name`, its first words ("Frontiers"), or its initials ("PNAS")."""
    words = normalize_title(name).split()
    said = normalize_title(tail).split()
    if words[:1] == ["the"]:
        words = words[1:]
    if said[:1] == ["the"]:
        said = said[1:]
    if not said:
        return False
    if words[: len(said)] == said:
        return True
    initials = "".join(w[0] for w in words if w not in _MINOR_WORDS)
    return len(said) == 1 and len(said[0]) >= 3 and initials.startswith(said[0])


def _not_the_papers_page(title: str, paper: str, doi: str) -> str:
    """Why a window titled `title` may not show the paper titled `paper`, or "".

    "<title> - Google Search" and "<title> - Nature Methods" have one shape, so
    what follows the title has to be the paper's own journal or publisher, as
    CrossRef names them, or a site or reader known to show papers.
    """
    tails = [t for t in _TAIL_SEPARATOR.split(title.strip()[len(paper) :]) if t.strip()]
    unknown = [t for t in tails if normalize_title(t) not in _SHOWS_THE_PAPER]
    if not unknown:
        return ""
    try:
        work = fetch_work(doi) or {}
    except (RuntimeError, OSError) as e:  # a requests error is an OSError
        return f"could not check whether {unknown[-1]!r} is where it was published: {e}"
    names = [*(work.get("container-title") or []), *(work.get("short-container-title") or [])]
    names += [work.get("publisher") or ""]
    names += [i.get("name") or "" for i in work.get("institution") or [] if isinstance(i, dict)]
    for t in unknown:
        if not any(_is_short_for(t, str(n)) for n in names):
            return f"the window is titled {t!r} too, which is not where that paper was published"
    return ""


def resolve_page_title(title: str, max_age_hours: Optional[float] = None) -> dict:
    """resolve() over the candidate forms of a browser tab title.

    Stops at the first candidate that matches a paper, and at the first that
    finds the library unreachable. A match whose trimmed tail is not the paper's
    own (a search, a video) is returned as a candidate, not grounded. If none
    match, the result of the most literal
    candidate is returned, so the evidence describes what was actually asked
    rather than some trimmed variant of it -- unless that result has no
    candidates and a later variant's does, when the FIRST such later result is
    returned instead (`tests/test_citation_formatting.py` pins both halves).
    """
    first: Optional[dict] = None
    for cand in title_variants(title):
        r = resolve(cand, max_age_hours=max_age_hours)
        if first is None:
            first = r
        if r.get("grounded"):
            r["evidence"] = r["evidence"] + (f" (matched on {cand!r})" if cand != title else "")
            why_not = _not_the_papers_page(title, cand, r["doi"])
            if why_not:
                r.update(doi=None, grounded=False, evidence=f"{r['evidence']}; {why_not}")
            return r
        # An unreachable library will not become reachable on the next variant.
        if r.get("available") is False:
            return r
        if r.get("candidates") and not (first.get("candidates")):
            first = r
    return first or resolve(title, max_age_hours=max_age_hours)


def title_from_pdf_name(name: str) -> str:
    """Recover the paper title from a Zotero-style attachment filename.

    Zotero names attachments "<creators> - <year> - <title>.pdf". Searching the
    whole filename matches nothing, because no title contains its own author
    list; the title alone is what the library can be searched by.
    """
    # Stripped again after the extension goes: whitespace before ".pdf" (a
    # newline included) is not part of the title, and `\Z` does not skip it.
    stem = re.sub(r"\.pdf$", "", (name or "").strip(), flags=re.I).strip()
    m = _ZOTERO_FILENAME.match(stem)
    return (m.group("title") if m else stem).strip()


# ------------------------------------------------------------------- fetching


def _cache_file(lib: str, typ: str) -> Path:
    return CACHE_DIR / f"{typ}-{lib}.json"


def _get(path: str, key: str, **params) -> requests.Response:
    try:
        r = requests.get(
            f"{API}{path}",
            params=params,
            headers={"Zotero-API-Key": key, "Zotero-API-Version": API_VERSION},
            timeout=TIMEOUT,
        )
    except requests.exceptions.InvalidHeader:
        # requests refuses a header value before sending it and quotes the
        # value it refused. The one header value here that can be refused is
        # the API key, so its message is not passed on, nor chained: it would
        # put a live key in stderr, watch.log and pending.json.
        raise LookupUnavailable(
            "Zotero request failed: the API key cannot be sent as an HTTP header "
            "(it holds leading whitespace, a line break or a control character)"
        ) from None
    except Exception as e:
        raise LookupUnavailable(f"Zotero request failed: {e}") from e
    if r.status_code == 403:
        raise LookupUnavailable(
            "Zotero refused the API key (403). The key may lack access to this library."
        )
    if r.status_code == 429 or r.status_code >= 500:
        raise LookupUnavailable(f"Zotero returned {r.status_code}; try again later")
    if r.status_code != 200:
        raise LookupUnavailable(f"Zotero returned {r.status_code} for {path}")
    return r


def _doi_of(d: dict) -> tuple[str, str]:
    """The DOI of a raw Zotero item, and where it was found.

    The DOI field alone is not enough, and the gap is not small. Measured on
    this library: 147 items populate the DOI field, but 540 carry a doi.org
    URL -- because 4,677 of 4,824 items are `webpage`, an item type that HAS no
    DOI field, so a clipped paper landing page keeps its DOI only in the URL.
    Reading the DOI field alone would have discarded most of the coverage that
    exists. (`extra` was checked too and holds none: 0 of 400 sampled.)

    The DOI field is free text, so it is not taken on trust: a field that is
    not itself one DOI ("n/a", "doi.org/10...", "DOI 10...") yields the one DOI
    inside it, or nothing -- never itself, which an exact title match would
    then ground on.
    """
    field = d.get("DOI") or ""
    doi = normalize_doi(field)
    if doi and not _ONE_DOI.fullmatch(doi):
        found = find_dois(field)
        doi = found[0] if len(found) == 1 else ""
    if doi:
        return doi, "doi-field"
    url = d.get("url") or ""
    m = DOI_URL_RE.search(url)
    if m:
        return normalize_doi(m.group(1)), "url"
    return "", ""


def fetch_library(progress: bool = False) -> list[dict[str, Any]]:
    """Every bibliographic item in the library, paged.

    Attachments and notes are excluded server-side: they carry their parent's
    title but no DOI, so they would double every entry with a hollow twin.
    """
    key, lib, typ = credentials()
    base = f"/{typ}s/{lib}/items"
    out: list[dict[str, Any]] = []
    start = 0
    while True:
        r = _get(
            base,
            key,
            format="json",
            include="data",
            itemType="-attachment || note",
            limit=PAGE,
            start=start,
        )
        # A 200 is not proof of a page of items: an intercepting proxy answers
        # 200 with its own HTML, and a falsy non-list (`{}`) would otherwise end
        # paging here and be written over the last snapshot as an empty library.
        try:
            batch = r.json()
        except ValueError as e:
            raise LookupUnavailable(
                f"Zotero answered {base} with a body that is not JSON: {e}"
            ) from e
        if not isinstance(batch, list):
            raise LookupUnavailable(
                f"Zotero answered {base} with JSON {type(batch).__name__} "
                "where a list of items was expected"
            )
        if not batch:
            break
        for it in batch:
            d = it.get("data") or {}
            title = d.get("title") or ""
            if not title:
                continue
            doi, doi_from = _doi_of(d)
            out.append(
                {
                    "key": d.get("key", ""),
                    "title": title,
                    "doi": doi,
                    "doi_source": doi_from,
                    "url": d.get("url") or "",
                    "date": d.get("date") or "",
                    "itemType": d.get("itemType") or "",
                    "creators": [
                        c.get("lastName") or c.get("name") or "" for c in (d.get("creators") or [])
                    ],
                }
            )
        if progress:
            print(f"    fetched {len(out)} items...", flush=True)
        if len(batch) < PAGE:
            break
        start += PAGE
        # The API allows well under this; be a polite client of someone else's server.
        time.sleep(0.2)
    return out


# A lone surrogate is legal in JSON ("\ud83d") and in a Python str, but UTF-8
# has no encoding for one; `json.dumps(ensure_ascii=False)` leaves it raw.
_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def _snapshot_text(payload: dict) -> str:
    """The snapshot as JSON text that UTF-8 can always encode.

    Text is written as it is, not as `\\u` escapes, except a lone surrogate,
    which is written as its escape and so reads back as the same string. A
    surrogate can only occur inside a JSON string, where the escape is valid.
    """
    text = json.dumps(payload, ensure_ascii=False)
    return _LONE_SURROGATE.sub(lambda m: f"\\u{ord(m.group()):04x}", text)


@contextmanager
def _replacing(path: Path, mode: int = 0o666) -> Iterator[TextIO]:
    """A text file to write that replaces `path` whole on success, or not at all.

    Written beside it and renamed over it, so neither a reader nor a write
    that fails partway (a full disk) ever meets a truncated file. The
    temporary is created with `mode` (less the umask) from its first byte.
    """
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp")
    # Created OUTSIDE the try: if the exclusive create fails, the name belongs
    # to someone else, and the cleanup below must not delete it.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            yield fh
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _write_whole(path: Path, text: str) -> None:
    """Replace `path` with `text`, or leave it as it was; see `_replacing`."""
    with _replacing(path) as fh:
        fh.write(text)


def sync(progress: bool = False) -> dict:
    """Refresh the local snapshot. Returns a summary."""
    _, lib, typ = credentials()
    items = fetch_library(progress=progress)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "fetched_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "library": f"{typ}s/{lib}",
        "items": items,
    }
    _write_whole(_cache_file(lib, typ), _snapshot_text(payload))
    return {
        "items": len(items),
        "with_doi": sum(1 for i in items if i["doi"]),
        "cache": str(_cache_file(lib, typ)),
    }


def library(max_age_hours: Optional[float] = None) -> list[dict[str, Any]]:
    """The cached library, syncing if absent or stale."""
    _, lib, typ = credentials()
    cf = _cache_file(lib, typ)
    ttl = DEFAULT_TTL_HOURS if max_age_hours is None else max_age_hours
    if cf.exists():
        age_h = (time.time() - cf.stat().st_mtime) / 3600.0
        if age_h <= ttl:
            try:
                return json.loads(cf.read_text(encoding="utf-8"))["items"]
            except Exception:
                pass  # corrupt snapshot: fall through and refetch
    sync()
    return json.loads(cf.read_text(encoding="utf-8"))["items"]


# ------------------------------------------------------------------ resolving


def _year(item: dict) -> Optional[int]:
    # `(?<!\d)`: a year starts a run of digits ("20200115", "11/20/1998").
    m = re.search(r"(?<!\d)" + _YEAR, item.get("date") or "")
    return int(m.group(0)) if m else None


def _short_cite(item: dict) -> str:
    who = [c for c in item.get("creators") or [] if c]
    yr = _year(item)
    if not who:
        stem = ""
    elif len(who) == 1:
        stem = who[0]
    elif len(who) == 2:
        stem = f"{who[0]} & {who[1]}"
    else:
        stem = f"{who[0]} et al."
    return f"{stem} {yr}".strip() if yr else stem


def _candidate(item: dict, how: str) -> dict:
    return {
        "doi": item.get("doi") or "",
        "title": item.get("title") or "",
        "year": _year(item),
        "container": item.get("itemType") or "",
        "type": item.get("itemType") or "",
        "score": {"exact-title": 100.0, "contains-title": 60.0}.get(how, 40.0),
        "zotero_key": item.get("key") or "",
        "short_cite": _short_cite(item),
        "source": "zotero",
    }


def resolve_title(title: str, max_age_hours: Optional[float] = None) -> dict:
    """Look one title up in the library.

    Returns {doi, grounded, evidence, candidates}. `grounded` is True only for an
    exact, unique normalized-title match that carries a DOI -- the same bar the
    Firefox-history route uses. Two library items sharing a title makes the match
    ambiguous, which is precisely when a guess is least defensible, so that case
    returns candidates and grounds nothing.
    """
    out: dict[str, Any] = {
        "doi": None,
        "grounded": False,
        "evidence": "",
        "candidates": [],
    }
    q = normalize_title(title)
    if len(q) < 8:
        out["evidence"] = f"title {title!r} too short to search the library with"
        return out

    items = library(max_age_hours=max_age_hours)
    if not items:
        out["evidence"] = "Zotero library snapshot is empty"
        return out

    exact = [i for i in items if normalize_title(i["title"]) == q]
    # Duplicate RECORDS are not ambiguity about the ANSWER.
    #
    # This used to require exactly one item, and the instinct was right: two
    # works under one title makes the match a guess. But the question asked is
    # "what DOI does this title resolve to", and the answer is a DOI, not an
    # item. A reference manager permits duplicates -- Zotero ships a merge
    # screen because of it -- so one paper saved twice is the ordinary case.
    # When every record bearing the title names the SAME canonical DOI there is
    # no competing answer to be ambiguous between. Measured on the library this
    # was written against: 17 titles were refused for that reason alone.
    #
    # Two things deliberately still refuse. Records naming DIFFERENT DOIs are
    # the case the original rule existed for. And a DOI-LESS twin blocks too:
    # it names no competing answer, but neither does it confirm it is the same
    # work, and grounding is this project's highest bar -- that call belongs to
    # whoever owns the library, not to this function.
    with_doi = [i for i in exact if i["doi"]]
    canonical = {normalize_doi(i["doi"]).lower() for i in with_doi}
    if exact and len(with_doi) == len(exact) and len(canonical) == 1:
        it = with_doi[0]
        n = len(exact)
        where = (
            f"exact unique title match in Zotero ({it['key']})"
            if n == 1
            else (
                f"{n} Zotero records share this title and all name the same "
                f"DOI ({it['key']} and {n - 1} duplicate(s))"
            )
        )
        out.update(
            doi=it["doi"],
            grounded=True,
            evidence=f"{where}: {_short_cite(it)}",
            candidates=[_candidate(i, "exact-title") for i in exact[:5]],
        )
        return out
    if len(exact) == 1 and not exact[0]["doi"]:
        out.update(
            evidence=(
                f"exact title match in Zotero ({exact[0]['key']}) but that item has no DOI recorded"
            ),
            candidates=[_candidate(exact[0], "exact-title")],
        )
        return out
    if len(exact) > 1:
        out.update(
            evidence=(
                f"{len(exact)} Zotero items share this title -- ambiguous, so "
                f"which one the figure came from is a guess"
            ),
            candidates=[_candidate(i, "exact-title") for i in exact[:5]],
        )
        return out

    # Substring both ways: a window title is often truncated ("...") and a
    # library title is sometimes the subtitle-bearing full version.
    near = [
        i
        for i in items
        if i["doi"]
        and len(normalize_title(i["title"])) >= 8
        and (q in normalize_title(i["title"]) or normalize_title(i["title"]) in q)
    ]
    if near:
        out.update(
            evidence=(
                f"{len(near)} partial title match(es) in Zotero -- not exact, so "
                f"unconfirmed; pick one with `figcite confirm`"
            ),
            candidates=[_candidate(i, "contains-title") for i in near[:5]],
        )
        return out

    out["evidence"] = f"no Zotero item titled like {title[:60]!r} ({len(items)} searched)"
    return out


def resolve(title: str, max_age_hours: Optional[float] = None) -> dict:
    """resolve_title, but tolerant of an unconfigured or unreachable library.

    A missing API key must not look like "the paper is not in your library", so
    the reason is carried through in `evidence` and `available` says which of the
    two happened.
    """
    try:
        r = resolve_title(title, max_age_hours=max_age_hours)
        r["available"] = True
        return r
    except NotConfigured as e:
        return {
            "doi": None,
            "grounded": False,
            "available": False,
            "evidence": f"Zotero not configured ({e})",
            "candidates": [],
        }
    except LookupUnavailable as e:
        return {
            "doi": None,
            "grounded": False,
            "available": False,
            "evidence": f"Zotero unreachable ({e}) -- this is NOT a miss",
            "candidates": [],
        }
