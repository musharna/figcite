"""CrossRef lookups.

Design rule enforced here: a DOI *given* by a human, or read out of the PDF the
figure was cropped from, is grounded. A DOI *guessed* from a window title or a
figure caption is not, and is returned unconfirmed. This is not paranoia --
querying CrossRef for the exact title "Array programming with NumPy" returns a
*review of* that paper as the top hit, not the paper.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

import requests

from .provenance import Record, now_stamps

# A variable set but empty is unset, as everywhere else in figcite: read with
# `get(name, default)` it was `Path("")`, the current directory.
CACHE = Path(os.environ.get("FIGCITE_CACHE") or Path.home() / ".cache" / "figcite" / "crossref")
# CrossRef asks for a contact address in exchange for its faster pool. It is the
# user's to give, so there is no default: unset, requests name only figcite.
MAILTO = os.environ.get("FIGCITE_MAILTO") or ""
UA = (
    "figcite/0.1 (https://github.com/musharna/figcite"
    + (f"; mailto:{MAILTO}" if MAILTO else "")
    + ")"
)
TIMEOUT = 25


class LookupUnavailable(RuntimeError):
    """The lookup could not be performed. NOT the same as 'no such record'.

    Collapsing these two into None is how a rate-limited request silently
    becomes an image with no recorded source.
    """


def _env_seconds(name: str, default: float) -> float:
    """The number of seconds in environment variable `name`, or `default`
    when it is unset or empty.

    Read at import, and `cli` imports this module before `main` can present
    an error, so a value that is not a number cannot raise: it is reported on
    stderr by the variable's name and the default is used instead.
    """
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        print(
            f"figcite: {name}={raw!r} is not a number of seconds; using {default}",
            file=sys.stderr,
        )
        return default


# CrossRef advertises x-rate-limit-limit=1 per 1s. A tight loop over a reading
# list blows straight through it and every 429 would read as "no DOI".
_MIN_INTERVAL = _env_seconds("FIGCITE_CROSSREF_MIN_INTERVAL", 1.05)
_last_call = 0.0
# `figcite ui` runs lookups on a ThreadingHTTPServer's threads, with no lock
# of its own around them (web.py, round-4 I1). Reading `_last_call`, waiting
# and sending is a check-then-act on a module global: without this lock two
# threads both read the old time and send together. Held across the 429
# back-off too, since nothing else may be sent while CrossRef asks for quiet.
_throttle_lock = threading.Lock()


def _get_recorded(url: str, timeout: Any, **kw):
    """`requests.get`, with the time it ended recorded as the last call even
    when it raised: CrossRef may have received a request that timed out."""
    global _last_call
    try:
        return requests.get(url, timeout=timeout, **kw)
    finally:
        _last_call = time.monotonic()


def throttled_get(url: str, **kw):
    timeout = kw.pop("timeout", TIMEOUT)  # a hung CrossRef socket must not hang the watcher
    with _throttle_lock:
        wait = _MIN_INTERVAL - (time.monotonic() - _last_call)
        if wait > 0:
            time.sleep(wait)
        r = _get_recorded(url, timeout=timeout, **kw)
        if r.status_code == 429:
            delay = 2.0
            try:
                delay = float(r.headers.get("retry-after", 2))
            except ValueError:
                pass
            # `float` parses "nan" too, and no clamp below can bound a NaN:
            # `time.sleep(nan)` raises. It is a header that is not a number.
            if math.isnan(delay):
                delay = 2.0
            time.sleep(min(max(delay, 1.0), 15.0))
            r = _get_recorded(url, timeout=timeout, **kw)
        return r


# `[0-9]`, not `\d`: in a `str` pattern `\d` is every Unicode decimal digit,
# and a registrant code is ASCII digits only.
DOI_RE = re.compile(r"\b10\.[0-9]{4,9}/[-._;()/:A-Za-z0-9<>\[\]]+", re.I)


# A DOI as journals print it and readers copy it: behind a run of labels and
# resolver links ("DOI: https://doi.org/10...", Springer's "DOI https://...").
# `doi(?=\s)` leaves its whitespace to the next `\s*`, so no two quantifiers
# can split one run of spaces between them.
_DOI_PREFIXES = re.compile(
    r"^(?:\s*(?:doi\s*:|doi(?=\s)|https?://(?:dx\.|www\.)?doi\.org/))+", re.I
)
_PROSE_AFTER = frozenset(".,;)]}>")


def normalize_doi(s: str) -> str:
    """The bare DOI in `s`: every leading label and doi.org link removed,
    and the prose punctuation and whitespace after it. Idempotent."""
    s = _DOI_PREFIXES.sub("", (s or "").strip())
    # Not `rstrip(" .,;)]}>")`: that knows only the ASCII space, so a
    # no-break space between two full stops left one on the DOI.
    end = len(s)
    while end and (s[end - 1].isspace() or s[end - 1] in _PROSE_AFTER):
        end -= 1
    return s[:end].strip()


def find_dois(text: str) -> list[str]:
    """All DOIs in a blob of text, de-duped, order preserved."""
    out, seen = [], set()
    text = text or ""
    for m in DOI_RE.finditer(text):
        raw = m.group(0)
        # A SICI DOI ends `;2-` and a check character, which can be `#`
        # (ANSI/NISO Z39.56: value 36). `#` stays out of DOI_RE itself, where
        # zotero's doi.org URL pattern reads it as a fragment; here, only
        # straight after `;2-`, it is the DOI's last character.
        if raw.endswith(";2-") and text[m.end() : m.end() + 1] == "#":
            raw += "#"
        d = normalize_doi(raw)
        # A trailing ')' is far more often prose punctuation than part of the DOI.
        while d and d[-1] in ".,;:":
            d = d[:-1]
        # The punctuation trimmed above can be the whole suffix: "10.1234/."
        # is a prefix and a full stop, not the DOI `10.1234/`.
        if not d.partition("/")[2]:
            continue
        if d.lower() not in seen:
            seen.add(d.lower())
            out.append(d)
    return out


def _cache_file(doi: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", doi.lower())[:180]
    return CACHE / f"{safe}.json"


# A DOI may hold any printable character, and three of them would change
# what a URL asks for if written into it as they are: `#` begins a fragment
# (never sent), `?` a query string, `%` an escape the server decodes. The rest
# `requests` already escapes where a URL path cannot hold them.
_URL_ESCAPES = {"%": "%25", "#": "%23", "?": "%3F"}


def _doi_in_url(doi: str) -> str:
    """The DOI as it goes after `https://doi.org/` or CrossRef's `/works/`,
    asking for that DOI and no other."""
    return "".join(_URL_ESCAPES.get(ch, ch) for ch in doi)


def _has_dot_segment(doi: str) -> bool:
    """A `.` or `..` between slashes: `requests` resolves it before sending,
    so the URL would name another address (`10.1/../10.2/x` is `10.2/x`).
    No URL can ask CrossRef for such a DOI, and none is registered."""
    return any(seg in (".", "..") for seg in doi.split("/"))


def _is_work_for(cached: Any, doi: str) -> bool:
    """`cached` is a CrossRef work, and the one for `doi`.

    `_cache_file` names are lossy (every character outside `[a-z0-9._-]`
    becomes `_`, and the name is cut at 180), so two DOIs can share a file;
    the work's own `DOI` says which one it holds. DOIs are case-insensitive.
    """
    return isinstance(cached, dict) and str(cached.get("DOI", "")).lower() == doi.lower()


# A lone surrogate: `json.loads` returns one for an unpaired `\ud835` escape,
# and UTF-8 has no encoding for it.
_SURROGATE = re.compile("[\ud800-\udfff]")


def _json_utf8(work: dict[str, Any]) -> str:
    """`work` as JSON text UTF-8 can hold: its text as it is, but each lone
    surrogate written back as the `\\uXXXX` escape it was read from. Outside
    strings `json.dumps` writes ASCII only, so every one is inside a string,
    where the escape is the same character. Written raw, it raised
    UnicodeEncodeError and left an empty cache file."""
    text = json.dumps(work, ensure_ascii=False)
    return _SURROGATE.sub(lambda m: f"\\u{ord(m.group()):04x}", text)


def fetch_work(doi: str, *, use_cache: bool = True) -> Optional[dict[str, Any]]:
    """The CrossRef work for `doi`, or None when CrossRef has none.

    Raises when the lookup could not be made or answered (see
    `LookupUnavailable`'s docstring for why the two must not collapse).
    """
    doi = normalize_doi(doi)
    if not doi or _has_dot_segment(doi):
        return None
    cf = _cache_file(doi)
    if use_cache and cf.exists():
        try:
            cached = json.loads(cf.read_text(encoding="utf-8"))
        except Exception:
            cached = None
        if _is_work_for(cached, doi):
            return cached
    try:
        r = throttled_get(
            f"https://api.crossref.org/works/{_doi_in_url(doi)}",
            headers={"User-Agent": UA},
            timeout=TIMEOUT,
        )
    except Exception as e:
        raise RuntimeError(f"CrossRef request failed for {doi}: {e}") from e
    if r.status_code == 404:
        return None
    r.raise_for_status()
    # A 200 that holds no work (a proxy's HTML page, JSON with no `message`,
    # a `message` that is null or not an object) is a lookup that failed. Read
    # bare, it left as a KeyError ("error: 'message'"), or returned and cached
    # a null that then read as "no such work" for good.
    try:
        msg = r.json()["message"]
        if not isinstance(msg, dict):
            raise TypeError(f"its message is {type(msg).__name__}, not a work")
    except Exception as e:
        raise RuntimeError(f"CrossRef's reply for {doi} is not a work: {e}") from e
    CACHE.mkdir(parents=True, exist_ok=True)
    cf.write_text(_json_utf8(msg), encoding="utf-8")
    return msg


def search_bibliographic(query: str, rows: int = 5) -> list[dict[str, Any]]:
    """Title/citation search. Results are CANDIDATES, never answers."""
    # One `try` for asking and for reading. A 200 that is not a list of works
    # (a page of HTML, JSON with no `message.items`, a work that is not an
    # object) is a search that failed, and has to say so like any other. Read
    # after the `try`, such a reply left as a bare KeyError and `figcite
    # search` printed "error: 'message'".
    try:
        r = throttled_get(
            "https://api.crossref.org/works",
            params={"query.bibliographic": query, "rows": rows},
            headers={"User-Agent": UA},
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        out = []
        for it in r.json()["message"]["items"]:
            out.append(
                {
                    "doi": it.get("DOI", ""),
                    "score": round(float(it.get("score", 0)), 1),
                    "title": (it.get("title") or [""])[0],
                    "year": _year(it),
                    "container": (it.get("container-title") or [""])[0],
                    "type": it.get("type", ""),
                    "source": "crossref",
                }
            )
    except Exception as e:
        raise RuntimeError(f"CrossRef search failed: {e}") from e
    return out


def _year(msg: dict) -> Optional[int]:
    for k in ("issued", "published-print", "published-online", "created"):
        try:
            return int(msg[k]["date-parts"][0][0])
        except Exception:
            continue
    return None


# An element tag: CrossRef serves titles as JATS/HTML markup, with face
# elements inline (`<i>`, `<sub>`, `<scp>`, `<jats:italic>`, `<mml:math>`).
# A `<` that does not open a name (`p < 0.05`) is text and is left alone.
_MARKUP_TAG = re.compile(r"</?[A-Za-z][A-Za-z0-9:._-]*(?:\s[^<>]*)?/?>")


def _title(msg: dict) -> str:
    """The work's title as text, with CrossRef's inline markup read out of it:
    copied as served, a slide credit said `Role of <i>E. coli</i>`."""
    return _MARKUP_TAG.sub("", (msg.get("title") or [""])[0])


def _authors(msg: dict) -> list[str]:
    out = []
    for a in msg.get("author", []) or []:
        fam, giv = a.get("family"), a.get("given")
        if fam and giv:
            out.append(f"{fam}, {giv}")
        elif fam:
            out.append(fam)
        elif a.get("name"):
            out.append(a["name"])
        elif giv:
            # A mononym, or a whole name deposited in the one field. Dropped,
            # three authors cited as two, or a sole author as the publisher.
            out.append(giv)
    return out


# Named so `classify_reuse` cannot drift from `REUSE_VERDICTS` by typo --
# every branch below returns one of these names, never a bare string
# literal, and the assertion at the bottom of `classify_reuse` makes that a
# runtime-enforced contract rather than a convention someone can forget.
# Task-8 review (C2): the web UI's badge map (figcite/webui.py's `REUSE`)
# and this test suite's coverage check both read `REUSE_VERDICTS` directly
# now -- one source of truth, no regex parsing of this function's source
# (which a review found could be fooled by a verdict returned via a
# variable or a differently-named constant instead of a bare string).
_PUBLIC_DOMAIN = "public-domain"
_ATTRIBUTION_REQUIRED = "reuse-ok-attribution-required"
_SHARE_ALIKE_ATTRIBUTION_REQUIRED = "reuse-ok-share-alike-attribution-required"
_NONCOMMERCIAL_ONLY = "noncommercial-only"
_RESTRICTED_NO_DERIVATIVES = "restricted-no-derivatives"
_PUBLISHER_TERMS_CHECK_REQUIRED = "publisher-terms-check-required"
_UNKNOWN_ASK_PUBLISHER = "unknown-ask-publisher"

REUSE_VERDICTS: frozenset[str] = frozenset(
    {
        _PUBLIC_DOMAIN,
        _ATTRIBUTION_REQUIRED,
        _SHARE_ALIKE_ATTRIBUTION_REQUIRED,
        _NONCOMMERCIAL_ONLY,
        _RESTRICTED_NO_DERIVATIVES,
        _PUBLISHER_TERMS_CHECK_REQUIRED,
        _UNKNOWN_ASK_PUBLISHER,
    }
)


def classify_reuse(license_urls: list[str]) -> tuple[Optional[str], str]:
    """(chosen license url, reuse verdict). Deliberately conservative.

    The verdict half of the return is always a `REUSE_VERDICTS` member --
    the assertion below enforces that at the one place a new verdict could
    ever be introduced, so a future branch added with a raw string that was
    never added to `REUSE_VERDICTS` (and therefore never given a badge in
    `webui.py`) fails loudly here instead of silently reaching the UI as an
    unmapped verdict.
    """
    urls = [u for u in license_urls if u]
    # Most restrictive first, over every URL at once: a work that lists
    # several licences gets the verdict of the strictest, and the URL that
    # verdict was read from. Public domain is the least restrictive, so it is
    # tested after every CC licence; first, CC0 beside CC BY-NC-ND read as
    # "public-domain".
    lic, verdict = (
        (urls[0], _PUBLISHER_TERMS_CHECK_REQUIRED) if urls else (None, _UNKNOWN_ASK_PUBLISHER)
    )
    for marks, named in (
        (("/by-nc-nd", "/by-nd"), _RESTRICTED_NO_DERIVATIVES),
        (("/by-nc",), _NONCOMMERCIAL_ONLY),
        (("/by-sa",), _SHARE_ALIKE_ATTRIBUTION_REQUIRED),
        (("/licenses/by",), _ATTRIBUTION_REQUIRED),
        (("creativecommons.org/publicdomain", "/cc0"), _PUBLIC_DOMAIN),
    ):
        source = next((u for u in urls if any(m in u.lower() for m in marks)), None)
        if source is not None:
            lic, verdict = source, named
            break
    assert verdict in REUSE_VERDICTS, f"{verdict!r} is not a REUSE_VERDICTS member"
    return lic, verdict


def _sentence(part: str) -> str:
    """`part` closed with a full stop, unless it already ends a sentence.

    CrossRef's own text often does: a credit of initials ("Smith, J. R."), a
    title that is a question, an abbreviated journal ("Mammal Rev."), and
    figcite's own "Anon.". A second stop after those is a typo on a slide.
    """
    return part if part.endswith((".", "?", "!")) else f"{part}."


def format_citation(msg: dict) -> tuple[str, str]:
    """(full citation, short cite)."""
    auth = _authors(msg)
    yr = _year(msg)
    if not auth:
        who = msg.get("publisher") or "Anon."
        short_who = who
    elif len(auth) == 1:
        who = auth[0]
        short_who = auth[0].split(",")[0]
    elif len(auth) == 2:
        who = f"{auth[0]} & {auth[1]}"
        short_who = f"{auth[0].split(',')[0]} & {auth[1].split(',')[0]}"
    else:
        who = f"{auth[0]} et al."
        short_who = f"{auth[0].split(',')[0]} et al."
    title = _title(msg)
    cont = (msg.get("container-title") or [""])[0]
    vol = msg.get("volume")
    pages = msg.get("page")
    bits = [f"{who} ({yr})." if yr else _sentence(who)]
    if title:
        bits.append(_sentence(title))
    tail = cont or ""
    if vol:
        tail += f" {vol}"
    if pages:
        tail += f": {pages}"
    if tail.strip():
        bits.append(_sentence(tail.strip()))
    full = " ".join(bits)
    short = f"{short_who} {yr}" if yr else short_who
    return full, short


def is_retracted(msg: dict) -> bool:
    """Whether CrossRef says this work was retracted, or is itself a retraction.

    `updated-by` is on the retracted paper and `update-to` on the notice that
    retracts it. Reading only `update-to` called most retracted papers sound.
    """
    for field in ("updated-by", "update-to"):
        for u in msg.get(field, []) or []:
            if "retract" in str(u.get("type", "")).lower():
                return True
    return str(msg.get("type", "")).lower() == "retraction"


def record_from_doi(
    doi: str,
    *,
    confirmed: bool,
    source_kind: str = "manual",
    source_detail: Optional[dict] = None,
) -> Record:
    """Build a Record from a DOI, with the citation coming from CrossRef itself.

    Because the byline is read from CrossRef rather than recalled, the
    wrong-author-for-right-DOI failure cannot occur here. The residual risk is
    the wrong DOI for the figure -- which is what `confirmed` tracks.
    """
    doi = normalize_doi(doi)
    msg = fetch_work(doi)
    if msg is None:
        raise LookupError(f"DOI not found in CrossRef: {doi}")
    full, short = format_citation(msg)
    lic_urls = [entry.get("URL", "") for entry in msg.get("license", []) or []]
    lic, reuse = classify_reuse(lic_urls)
    u, loc = now_stamps()
    return Record(
        doi=doi,
        url=f"https://doi.org/{_doi_in_url(doi)}",
        citation=full,
        short_cite=short,
        authors=_authors(msg),
        year=_year(msg),
        title=_title(msg),
        container=(msg.get("container-title") or [""])[0],
        license_url=lic,
        reuse=reuse,
        retracted=is_retracted(msg),
        source_kind=source_kind,
        source_detail=source_detail or {},
        captured_utc=u,
        captured_local=loc,
        confirmed=confirmed,
    )
