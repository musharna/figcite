"""`figcite.crossref` on the inputs its other tests never sent.

Each test here was seen to fail on the code before its fix, for the reason
its docstring gives, and carries a positive control: the ordinary input
beside the edge one, through the same call, still answered as before.

The network is replaced at `requests`' transport adapter, as in
`test_fetch_work_contract.py`, so the real `requests` stack builds every URL
and the test reads it as it would leave this machine. Nothing leaves:
conftest refuses sockets besides. The works are written by hand in the shape
of a CrossRef work; 10.5555 is CrossRef's example prefix.
"""

from __future__ import annotations

import http
import json
from typing import Any

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import crossref as C


class Unexpected(BaseException):
    """A request no test queued a reply for. A BaseException, so no
    `except Exception` in the code under test can turn it into an answer."""


class Wire:
    """The network as `requests`' transport adapter meets it: each request's
    URL is recorded, then answered with the next queued reply, either
    `(status, body, headers)` or an exception to raise. A `body` that is
    `bytes` is sent as it is; anything else is sent as JSON."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.replies: list[Any] = []

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        self.sent.append(request.url or "")
        if not self.replies:
            raise Unexpected(f"no reply queued for {request.method} {request.url}")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        status, body, headers = reply
        response = requests.Response()
        response.status_code = status
        response.reason = http.HTTPStatus(status).phrase
        response.headers.update(headers)
        if isinstance(body, bytes):
            response._content = body
        else:
            response.headers["Content-Type"] = "application/json"
            response._content = json.dumps(body, ensure_ascii=False).encode("utf-8")
        response.encoding = "utf-8"
        response.url = request.url or ""
        response.request = request
        return response


@pytest.fixture
def wire(monkeypatch, tmp_path):
    """A network that answers only what the test queued, an empty cache of
    the test's own, and no spacing between requests (`throttled_get`'s
    spacing is tested below on a stand-in clock)."""
    w = Wire()

    def send(adapter, request, **kwargs):
        return w.send(request, **kwargs)

    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setattr(C, "CACHE", tmp_path / "crossref")
    monkeypatch.setattr(C, "_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(C, "_last_call", 0.0)
    return w


class Clock:
    """`crossref.time`: a monotonic clock that moves only when something
    sleeps, so every wait is an exact number. `time.sleep` itself refuses a
    NaN, and so does this one, with the same error."""

    def __init__(self, now: float) -> None:
        self.now = now
        self.naps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        if seconds != seconds:
            raise ValueError("Invalid value NaN (not a number)")
        self.naps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    c = Clock(100.0)
    monkeypatch.setattr(C, "time", c)
    monkeypatch.setattr(C, "_MIN_INTERVAL", 1.05)
    monkeypatch.setattr(C, "_last_call", 0.0)
    return c


WORKS = "https://api.crossref.org/works"


def work(doi: str, title: str = "Badgers") -> dict[str, Any]:
    return {"DOI": doi.lower(), "title": [title], "type": "journal-article"}


def envelope(message: Any) -> dict[str, Any]:
    return {"status": "ok", "message-type": "work", "message": message}


# ------------------------------------------------------------ throttled_get


@pytest.mark.parametrize("retry_after", ["nan", "NaN", "-nan"])
def test_a_retry_after_that_is_not_a_number_backs_off_the_default_two_seconds(
    wire, clock, retry_after
):
    """`float("nan")` parses, so a `Retry-After: nan` passed the ValueError
    guard meant for a header that is not a number, and `min(max(nan, 1.0),
    15.0)` is still nan: `time.sleep(nan)` raised ValueError out of
    `throttled_get`, and every lookup behind a proxy that sends it failed
    with "Invalid value NaN (not a number)".

    It is a header that is not a number, and backs off the 2 s the code
    gives any such header. Positive control in the same test: `Retry-After:
    3` still backs off 3 s.
    """
    wire.replies = [
        (429, b"{}", {"retry-after": retry_after}),
        (200, b"{}", {}),
        (429, b"{}", {"retry-after": "3"}),
        (200, b"{}", {}),
    ]

    assert C.throttled_get(f"{WORKS}/10.5555/a").status_code == 200
    assert clock.naps == [2.0]

    clock.now += 10  # past the spacing, so the only nap is the back-off
    assert C.throttled_get(f"{WORKS}/10.5555/a").status_code == 200
    assert clock.naps == [2.0, 3.0]
    assert wire.sent == [f"{WORKS}/10.5555/a"] * 4


def test_two_threads_asking_at_once_are_still_spaced_by_the_minimum_interval(monkeypatch):
    """`figcite ui` serves on a `ThreadingHTTPServer`, and its confirm route
    reaches CrossRef with no lock (web.py, round-4 I1), so two lookups can
    run at once. `throttled_get` read `_last_call`, slept, sent, and only
    then wrote `_last_call`: a check-then-act on a module global. Both
    threads read the old value, neither slept, and the two requests left
    together, the burst the spacing exists to prevent ("every 429 would read
    as 'no DOI'").

    Real threads, the real clock, and a request that takes 50 ms to answer:
    the assertion is only a lower bound on the gap between the two sends,
    which no slow host can break. Positive control in the same test: both
    requests are sent and both answered.
    """
    import threading
    import time

    interval = 0.3
    monkeypatch.setattr(C, "_MIN_INTERVAL", interval)
    monkeypatch.setattr(C, "_last_call", 0.0)
    sent_at: list[float] = []

    def send(adapter, request, **kwargs):
        sent_at.append(time.monotonic())
        time.sleep(0.05)  # the request's own round trip, not a wait for state
        response = requests.Response()
        response.status_code = 200
        response._content = b"{}"
        response.request = request
        return response

    monkeypatch.setattr(HTTPAdapter, "send", send)
    start = threading.Barrier(2)
    codes: list[int] = []

    def ask() -> None:
        start.wait()
        codes.append(C.throttled_get(f"{WORKS}/10.5555/a").status_code)

    threads = [threading.Thread(target=ask) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert codes == [200, 200]
    assert len(sent_at) == 2
    assert sent_at[1] - sent_at[0] >= interval, (
        f"two requests left {sent_at[1] - sent_at[0]:.3f}s apart"
    )


def test_a_request_that_raised_still_counts_toward_the_spacing(wire, clock):
    """`_last_call` was written only after `requests.get` returned, so a
    request that timed out (which CrossRef may well have received) left the
    clock where it was, and the next call went out at once. `url_to_doi`
    tries its candidates back to back, so a timeout on one sent the next
    with no spacing at all.

    The stand-in clock does not move during the failed request, so the next
    call must nap the whole interval. Positive control in the same test: a
    call made after the interval has passed naps nothing.
    """
    wire.replies = [requests.ConnectTimeout("timed out"), (200, b"{}", {}), (200, b"{}", {})]

    with pytest.raises(requests.ConnectTimeout):
        C.throttled_get(f"{WORKS}/10.5555/a")
    assert clock.naps == []

    assert C.throttled_get(f"{WORKS}/10.5555/b").status_code == 200
    assert clock.naps == [1.05]

    clock.now += 5
    assert C.throttled_get(f"{WORKS}/10.5555/c").status_code == 200
    assert clock.naps == [1.05]
    assert wire.sent == [f"{WORKS}/10.5555/{x}" for x in "abc"]


# ---------------------------------------------- fetch_work: the URL it builds

# A SICI DOI as Wiley registers them, ending in its check character. `#` is
# one of the characters a SICI check character can be.
SICI = "10.1002/(SICI)1097-0177(200005)218:1<235::AID-DVDY21>3.0.CO;2-#"
SICI_SENT = f"{WORKS}/10.1002/(SICI)1097-0177(200005)218:1%3C235::AID-DVDY21%3E3.0.CO;2-%23"


@pytest.mark.parametrize(
    "doi,sent",
    [
        (SICI, SICI_SENT),
        ("10.5555/what?", f"{WORKS}/10.5555/what%3F"),
        ("10.5555/what?x=1", f"{WORKS}/10.5555/what%3Fx=1"),
        ("10.5555/50%25off", f"{WORKS}/10.5555/50%2525off"),
        ("10.5555/a%2Fb", f"{WORKS}/10.5555/a%252Fb"),
    ],
    ids=["hash", "question-mark", "question-mark-and-equals", "percent-escape", "encoded-slash"],
)
def test_a_doi_is_asked_for_whole_whatever_it_holds(wire, doi, sent):
    """The DOI went into the URL as it was: a `#` began a fragment that
    `requests` never sends, a `?` began a query string, and a `%` began an
    escape the server decodes, so CrossRef was asked for a different DOI:
    the SICI DOI above as `...;2-`. The answer (a work, a 404) was then
    filed under the DOI that was given.

    Positive control in the same test: a plain DOI, and the SICI DOI's
    `<`, `>`, `(`, `;` and `:`, are sent as before.
    """
    wire.replies = [(200, envelope(work(doi)), {}), (200, envelope(work("10.5555/plain")), {})]

    assert C.fetch_work(doi) == work(doi)
    assert C.fetch_work("10.5555/Plain") == work("10.5555/plain")
    assert wire.sent == [sent, f"{WORKS}/10.5555/Plain"]


@pytest.mark.parametrize(
    "doi",
    ["10.5555/../10.1038/other", "10.5555/./x", "10.5555/x/../y", "10.5555/x/../../../members/1"],
)
def test_a_doi_with_a_dot_segment_is_not_looked_up_as_another_address(wire, doi):
    """`requests` removes `.` and `..` path segments before it sends, so
    `10.5555/../10.1038/other` fetched the work 10.1038/other, and figcite
    filed it under the DOI it was given, as grounded as a DOI read from the
    PDF itself. A DOI is text from a PDF or a web page's `citation_doi` tag;
    with enough `..` it reached any CrossRef route, and its reply was cached
    as a work.

    No DOI has a path segment that is only dots, and no URL can ask CrossRef
    for one: there is no such work to find, so the answer is None, with
    nothing sent. Positive control in the same test: dots inside a segment
    (`..x`, `a.b`) are asked for as they are.
    """
    wire.replies = [
        (200, envelope(work("10.5555/..x")), {}),
        (200, envelope(work("10.5555/a.b")), {}),
    ]

    assert C.fetch_work(doi) is None
    assert wire.sent == []
    with pytest.raises(LookupError):
        C.record_from_doi(doi, confirmed=True)
    assert wire.sent == []

    assert C.fetch_work("10.5555/..x") == work("10.5555/..x")
    assert C.fetch_work("10.5555/a.b") == work("10.5555/a.b")
    assert wire.sent == [f"{WORKS}/10.5555/..x", f"{WORKS}/10.5555/a.b"]


def test_a_records_link_is_the_doi_it_names(wire):
    """`record_from_doi` built `https://doi.org/{doi}` the same way, so the
    link on a slide for the SICI DOI above opened `...;2-`, another DOI or
    none. Positive control in the same test: a plain DOI's link is
    unchanged, and the record's `doi` field is the DOI as given.
    """
    wire.replies = [(200, envelope(work(SICI)), {}), (200, envelope(work("10.5555/plain")), {})]

    sici = C.record_from_doi(SICI, confirmed=True)
    assert sici.doi == SICI
    assert sici.url == (
        "https://doi.org/10.1002/(SICI)1097-0177(200005)218:1<235::AID-DVDY21>3.0.CO;2-%23"
    )
    plain = C.record_from_doi("10.5555/Plain", confirmed=True)
    assert (plain.doi, plain.url) == ("10.5555/Plain", "https://doi.org/10.5555/Plain")


# ------------------------------------------------ fetch_work: what the cache serves


@pytest.mark.parametrize(
    "first,second",
    [
        ("10.5555/a:b", "10.5555/a;b"),
        ("10.5555/(x)y", "10.5555/<x>y"),
        ("10.5555/" + "y" * 200 + "1", "10.5555/" + "y" * 200 + "2"),
    ],
    ids=["colon-vs-semicolon", "brackets", "same-first-180-characters"],
)
def test_a_cached_work_answers_only_for_its_own_doi(wire, first, second):
    """`_cache_file` makes every character but letters, digits and `._-`
    an underscore and cuts at 180, so two DOIs can share one file, and
    `fetch_work` answered the second from the first's: a citation, a byline
    and a licence verdict for another paper, with nothing sent.

    Positive control in the same test: a DOI looked up again, in another
    case, is answered from its own cache with nothing sent.
    """
    assert C._cache_file(first) == C._cache_file(second)  # the premise
    wire.replies = [
        (200, envelope(work(first, "First")), {}),
        (200, envelope(work(second, "Second")), {}),
    ]

    assert C.fetch_work(first) == work(first, "First")
    assert C.fetch_work(first.upper()) == work(first, "First")
    assert len(wire.sent) == 1, "a warm cache was not used"

    assert C.fetch_work(second) == work(second, "Second")
    assert len(wire.sent) == 2, "another DOI's cached work was served"


@pytest.mark.parametrize("cached", ["null", "[]", '"10.5555/badger"', "{}"])
def test_a_cache_file_that_holds_no_work_is_asked_again(wire, cached):
    """A cache file of `null` (what an earlier figcite wrote for a reply
    whose `message` was null) was read back as None, CrossRef's "no such
    work", for ever; a list or a string came back as the work itself.

    A cache file that is not this DOI's work is no answer: the DOI is asked
    for again. Positive control in the same test: the answer is the work,
    and it is then served from the cache with nothing sent.
    """
    doi = "10.5555/badger"
    cf = C._cache_file(doi)
    cf.parent.mkdir(parents=True)
    cf.write_text(cached, encoding="utf-8")
    wire.replies = [(200, envelope(work(doi)), {})]

    assert C.fetch_work(doi) == work(doi)
    assert C.fetch_work(doi) == work(doi)
    assert wire.sent == [f"{WORKS}/{doi}"]


# ------------------------------------------ fetch_work: a 200 that is not a work


@pytest.mark.parametrize(
    "body,says",
    [
        (b"<html>Service Unavailable</html>", "Expecting value: line 1 column 1 (char 0)"),
        ({"status": "ok"}, "'message'"),
        (envelope(None), "its message is NoneType, not a work"),
        (envelope([work("10.5555/badger")]), "its message is list, not a work"),
        (envelope("10.5555/badger"), "its message is str, not a work"),
    ],
    ids=["html", "no-message", "null-message", "list-message", "string-message"],
)
def test_a_200_that_holds_no_work_is_a_failed_lookup_and_is_not_cached(wire, body, says):
    """`fetch_work` read `r.json()["message"]` outside any handler and cached
    whatever it found. A page of HTML (a proxy's error page) left as a bare
    JSONDecodeError and a reply with no `message` as a bare KeyError, which
    `figcite tag` printed as "error: 'message'", the failure
    `search_bibliographic` was fixed for. Worse, `"message": null` returned
    None, CrossRef's "no such work", and cached `null`, so that DOI read as
    unregistered for good; a list or a string was cached and returned as the
    work, for `format_citation` to fail on.

    Each is now a RuntimeError naming the DOI and the cause, as a request
    that could not be sent already was, and nothing is cached. Positive
    control in the same test: the next reply, a work, is the answer and is
    cached.
    """
    doi = "10.5555/badger"
    wire.replies = [(200, body, {}), (200, envelope(work(doi)), {})]

    with pytest.raises(RuntimeError) as failed:
        C.fetch_work(doi)
    assert str(failed.value) == f"CrossRef's reply for {doi} is not a work: {says}"
    assert failed.value.__cause__ is not None
    assert not C._cache_file(doi).exists()

    assert C.fetch_work(doi) == work(doi)
    assert json.loads(C._cache_file(doi).read_text(encoding="utf-8")) == work(doi)
    assert wire.sent == [f"{WORKS}/{doi}"] * 2


# ------------------------------------------------- _authors / format_citation


def test_an_author_recorded_with_only_a_given_name_is_still_credited():
    """CrossRef holds some authors with a `given` name and no `family` (a
    mononym, or a name the publisher deposited whole in the one field).
    `_authors` read `family`, then `name`, and dropped such an author
    without a word: three authors were cited as "A & C", two people credited
    with a third person's paper, and a paper by that author alone was
    credited to its publisher.

    Positive control in the same test: family-only, family-and-given and
    name-only authors read as before.
    """
    trio = {
        "author": [
            {"family": "Brock", "given": "Meles"},
            {"given": "Plato"},
            {"family": "Taxus"},
            {"name": "The Sett Consortium"},
        ],
        "issued": {"date-parts": [[2021]]},
        "publisher": "Badger Press",
    }
    assert C._authors(trio) == ["Brock, Meles", "Plato", "Taxus", "The Sett Consortium"]
    assert C.format_citation(trio) == ("Brock, Meles et al. (2021).", "Brock et al. 2021")

    pair = dict(trio, author=[{"family": "Brock", "given": "Meles"}, {"given": "Plato"}])
    assert C.format_citation(pair) == ("Brock, Meles & Plato (2021).", "Brock & Plato 2021")

    alone = dict(trio, author=[{"given": "Plato"}])
    assert C.format_citation(alone) == ("Plato (2021).", "Plato 2021")


# ----------------------------------------------------------- classify_reuse

CC = "https://creativecommons.org/licenses"
CC0 = "https://creativecommons.org/publicdomain/zero/1.0/"


@pytest.mark.parametrize(
    "restrictive,verdict",
    [
        (f"{CC}/by-nc-nd/4.0/", "restricted-no-derivatives"),
        (f"{CC}/by-nd/4.0/", "restricted-no-derivatives"),
        (f"{CC}/by-nc/4.0/", "noncommercial-only"),
        (f"{CC}/by-sa/4.0/", "reuse-ok-share-alike-attribution-required"),
        (f"{CC}/by/4.0/", "reuse-ok-attribution-required"),
    ],
)
def test_a_public_domain_url_beside_a_licence_does_not_waive_the_licence(restrictive, verdict):
    """`classify_reuse` is "deliberately conservative", and
    `test_crossref_reuse.py` holds it to "the most restrictive URL wins when
    a work lists several". The public-domain test came first in its chain,
    over every URL at once, so a work listing CC0 beside CC BY-NC-ND (one
    licence per version, say) was "public-domain": the user was told they
    may crop and sell a figure they may not adapt at all.

    Positive control in the same test: CC0 alone, or beside a publisher's
    own terms, is still public domain, and the licence alone keeps its
    verdict.
    """
    assert classify(CC0, restrictive) == verdict
    assert classify(restrictive, CC0) == verdict
    assert classify(restrictive) == verdict
    assert classify(CC0) == "public-domain"
    assert classify(CC0, "http://www.elsevier.com/tdm/userlicense/1.0/") == "public-domain"


def classify(*urls: str) -> str:
    return C.classify_reuse(list(urls))[1]


# ------------------------------------------------- paths no other test reached


@pytest.mark.parametrize("damage", [b"{not json", b"\xff\xfe\x00", b""])
def test_a_cache_file_that_cannot_be_read_is_asked_again_and_replaced(wire, damage):
    """A cache file cut short by a crash, or not UTF-8, is no answer: the
    DOI is asked for again and the file replaced with the work, which then
    answers with nothing sent."""
    doi = "10.5555/badger"
    cf = C._cache_file(doi)
    cf.parent.mkdir(parents=True)
    cf.write_bytes(damage)
    wire.replies = [(200, envelope(work(doi)), {})]

    assert C.fetch_work(doi) == work(doi)
    assert json.loads(cf.read_text(encoding="utf-8")) == work(doi)
    assert C.fetch_work(doi) == work(doi)
    assert wire.sent == [f"{WORKS}/{doi}"]


@pytest.mark.parametrize("given", ["", "   ", None, "doi:", "https://doi.org/", " . "])
def test_a_doi_that_is_empty_once_normalised_is_no_work_and_nothing_is_asked(wire, given):
    """Positive control in the same test: a real DOI is asked for."""
    assert C.fetch_work(given) is None
    assert wire.sent == []
    wire.replies = [(200, envelope(work("10.5555/badger")), {})]
    assert C.fetch_work("doi:10.5555/badger") == work("10.5555/badger")
    assert wire.sent == [f"{WORKS}/10.5555/badger"]


def test_a_retraction_is_found_after_other_updates_and_only_a_retraction_counts():
    corrected = {"DOI": "10.5555/x", "type": "correction"}
    retracted = {"DOI": "10.5555/x", "type": "retraction"}
    assert C.is_retracted({"update-to": [corrected, retracted]}) is True
    assert C.is_retracted({"update-to": [corrected, corrected]}) is False
    assert C.is_retracted({"update-to": None, "type": "Retraction"}) is True
    assert C.is_retracted({"type": "journal-article"}) is False


# ------------------------------------- find_dois: a SICI DOI's `#` check character


def test_a_sici_doi_ending_in_hash_is_read_out_of_a_pdf_whole_and_asked_for_whole(wire, tmp_path):
    """The `#`/`?`/`%` fix to `fetch_work` helped only a DOI that reached it
    whole, and `find_dois`, which `pdfgrab.discover_doi` runs over a PDF's
    metadata, XMP and page text, stopped every match before `#`: a SICI DOI
    whose check character is `#` (ANSI/NISO Z39.56 gives it the value 36)
    came out of the PDF as `...;2-`, a different DOI, before any escaping
    could run (review of PR #127).

    A real PDF, through the real `discover_doi`, then `fetch_work`. Positive
    control in the same test: a `#` after any other DOI is still a URL
    fragment or prose, not part of the DOI, and a SICI DOI with a letter
    check character is found as before.
    """
    import pymupdf

    from figcite import pdfgrab

    pdf = tmp_path / "sici.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((36, 90), f"doi:{SICI}.", fontsize=8)
    doc.save(pdf)
    doc.close()

    found, where = pdfgrab.discover_doi(pdf)
    assert (found, where) == (SICI, "text of page 1")
    wire.replies = [(200, envelope(work(SICI)), {})]
    assert C.fetch_work(found) == work(SICI)
    assert wire.sent == [SICI_SENT]

    assert C.find_dois("see https://doi.org/10.5555/abc#methods and #2") == ["10.5555/abc"]
    assert C.find_dois(f"{SICI[:-1]}X, then {SICI[:-1]}") == [f"{SICI[:-1]}X", SICI[:-1]]
