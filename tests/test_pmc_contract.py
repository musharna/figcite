"""`figcite.pmc`, compared whole: what each function asks for, and what it returns.

Issue #19: the nightly mutation run left survivors in every function of this
module but `lookup_dois` (which `test_lookup_dois_contract.py` already
covers), and no test at all reached `licence_of`. The tests these replace
stood in for `pmc._get` with lambdas that ignored the URL and the keywords
they were handed, slept for real or with the back-off set to zero, and read
one field of what came back. So the throttle's arithmetic, the retry back-off,
a caller's own timeout, a figure with no label, a caption's spacing and an
S3 listing that is not clean UTF-8 all went unobserved.

Here the network is replaced at requests' transport adapter, one layer below
`requests.get`, so the real `requests` stack builds every request and reads
every reply; the tests compare each request as it would leave this machine.
Time is replaced too: `pmc.time` becomes a clock that records each sleep
instead of sleeping. Requests and sleeps land in ONE log, so their order is
compared as well as their values. Nothing leaves the machine: the adapter
answers from a queue, and conftest blocks sockets besides.

What the real services return is checked by the live tests in
`test_pmc_live.py`; the replies queued here carry the parts each function
reads, in the shape those services use.
"""

from __future__ import annotations

import http
import http.server
import socket
import threading
from typing import Any, NamedTuple

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import pmc

DEFAULT_UA = requests.utils.default_user_agent()


class Sent(NamedTuple):
    """One request, as it would go out."""

    method: str
    url: str
    timeout: Any
    user_agent: str | None


def get(url: str, timeout: Any = 45, user_agent: str | None = DEFAULT_UA) -> Sent:
    return Sent("GET", url, timeout, user_agent)


class Unexpected(BaseException):
    """A request no test queued an answer for.

    A BaseException, so no `except Exception` in the code under test can turn
    a request the test did not expect into a result that passes.
    """


class Clock:
    """`pmc.time`: reads `now`, and records a sleep instead of sleeping."""

    def __init__(self, log: list) -> None:
        self.now = 100.0
        self.log = log

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.log.append(("sleep", seconds))
        self.now += seconds


class Wire:
    """The network, as `requests`' transport adapter meets it.

    Each request is logged as it would go out, then answered with the next
    queued reply: `(status, body bytes)`, or an exception to raise.
    """

    def __init__(self, log: list) -> None:
        self.log = log
        self.replies: list[Any] = []

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        self.log.append(
            Sent(
                request.method or "",
                request.url or "",
                kwargs.get("timeout"),
                request.headers.get("User-Agent"),
            )
        )
        if not self.replies:
            raise Unexpected(f"no reply queued for {request.method} {request.url}")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        status, body = reply
        response = requests.Response()
        response.status_code = status
        response.reason = http.HTTPStatus(status).phrase
        response.headers["Content-Type"] = "application/xml"
        response._content = body
        response.url = request.url or ""
        response.request = request
        return response


class Net(NamedTuple):
    log: list
    wire: Wire
    clock: Clock


@pytest.fixture
def net(monkeypatch) -> Net:
    """A network that answers only what the test queued, and a clock.

    The clock reads 100.0 and the last request was at 0.0, so the first
    request of a test is never throttled unless the test says otherwise.
    """
    log: list = []
    wire = Wire(log)
    clock = Clock(log)

    def send(adapter, request, **kwargs):
        return wire.send(request, **kwargs)

    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setattr(pmc, "time", clock)
    monkeypatch.setattr(pmc, "_last_call", 0.0)
    return Net(log, wire, clock)


def http_error(code: int, url: str) -> str:
    """requests' own message for an HTTP error status."""
    phrase = http.HTTPStatus(code).phrase
    kind = "Client" if code < 500 else "Server"
    return f"{code} {kind} Error: {phrase} for url: {url}"


NAME_NOT_RESOLVED = (
    "HTTPSConnectionPool(host='www.ncbi.nlm.nih.gov', port=443): Max retries exceeded "
    'with url: /pmc/ (Caused by NameResolutionError("<urllib3.connection.HTTPSConnection '
    "object>: Failed to resolve 'www.ncbi.nlm.nih.gov' ([Errno -2] Name or service not "
    'known)"))'
)


def dns_message(host: str) -> str:
    return (
        f"{host} did not resolve; the corpus will be incomplete. "
        "This is a DNS failure, not an absence of figures."
    )


# =============================================================== _get

NCBI = "https://www.ncbi.nlm.nih.gov/pmc/"


def test_get_returns_the_body_and_asks_with_a_45_second_timeout(net):
    """The body's bytes exactly as sent, the default timeout, requests' own
    User-Agent (a caller that wants another sends it), and the time of this
    request kept for the next one's throttle."""
    net.wire.replies = [(200, b"\x00\xffbody\n")]

    assert pmc._get(NCBI) == b"\x00\xffbody\n"
    assert net.log == [get(NCBI)]
    assert pmc._last_call == 100.0


def test_get_sends_the_callers_timeout_and_headers_in_place_of_the_default(net):
    """`corpus._download` sends figcite's User-Agent; a caller's timeout
    replaces the 45 s default rather than being sent beside it."""
    net.wire.replies = [(200, b"a"), (200, b"b")]

    assert pmc._get(NCBI, timeout=5, headers={"User-Agent": pmc.USER_AGENT}) == b"a"
    assert pmc._get(NCBI, timeout=None) == b"b"
    assert net.log == [
        get(NCBI, 5, pmc.USER_AGENT),
        ("sleep", pmc.MIN_INTERVAL),
        get(NCBI, None),
    ]


@pytest.mark.parametrize(
    ("since_last", "sleeps"),
    [
        pytest.param(0.25, [pmc.MIN_INTERVAL - 0.25], id="a-quarter-second-after"),
        pytest.param(0.0, [pmc.MIN_INTERVAL], id="at-the-same-instant"),
        pytest.param(pmc.MIN_INTERVAL, [], id="exactly-one-interval-after"),
        pytest.param(5.0, [], id="long-after"),
    ],
)
def test_get_waits_out_the_rest_of_the_interval_before_it_asks(net, since_last, sleeps):
    """NCBI asks for at most 3 requests a second. A request inside the
    interval sleeps for exactly what is left of it, BEFORE it is sent; one at
    or past the interval does not sleep at all, not even for 0 s."""
    net.clock.now = since_last
    net.wire.replies = [(200, b"ok")]

    assert pmc._get(NCBI) == b"ok"
    assert net.log == [("sleep", s) for s in sleeps] + [get(NCBI)]
    assert pmc._last_call == since_last + sum(sleeps)


def test_get_raises_an_error_status_and_still_counts_the_request(net):
    """A 404 is an answer, raised with requests' own message and response;
    the request it took still counts towards the throttle.

    Positive control in the same test: the next request is answered."""
    net.wire.replies = [(404, b"gone"), (200, b"ok")]

    with pytest.raises(requests.exceptions.HTTPError) as failed:
        pmc._get(NCBI)
    assert str(failed.value) == http_error(404, NCBI)
    assert failed.value.response.status_code == 404
    assert pmc._last_call == 100.0

    net.clock.now = 200.0
    assert pmc._get(NCBI) == b"ok"
    assert net.log == [get(NCBI), get(NCBI)]
    assert pmc._last_call == 200.0


def _with_cause(error: BaseException, cause: BaseException) -> BaseException:
    error.__cause__ = cause
    return error


@pytest.mark.parametrize(
    ("error", "dns"),
    [
        pytest.param(
            requests.exceptions.ConnectionError(NAME_NOT_RESOLVED),
            True,
            id="urllib3-name-resolution-error",
        ),
        pytest.param(
            _with_cause(
                requests.exceptions.ConnectionError("Connection aborted."),
                socket.gaierror(-2, "Name or service not known"),
            ),
            True,
            id="caused-by-gaierror",
        ),
        pytest.param(
            requests.exceptions.ConnectionError("Connection aborted."),
            False,
            id="not-dns",
        ),
    ],
)
def test_get_names_a_dns_failure_and_passes_any_other_connection_error_through(net, error, dns):
    """A name that does not resolve becomes DnsUnreachable naming the host,
    chained to the original; any other connection error leaves as itself.
    Either way the attempt counts towards the throttle.

    Positive control in the same test: the next request is answered."""
    net.clock.now = 50.0
    net.wire.replies = [error, (200, b"ok")]

    if dns:
        with pytest.raises(pmc.DnsUnreachable) as failed:
            pmc._get(NCBI)
        assert str(failed.value) == dns_message("www.ncbi.nlm.nih.gov")
        assert failed.value.__cause__ is error
    else:
        with pytest.raises(requests.exceptions.ConnectionError) as failed:
            pmc._get(NCBI)
        assert failed.value is error
    assert pmc._last_call == 50.0

    assert pmc._get(NCBI) == b"ok"
    assert net.log == [get(NCBI), ("sleep", pmc.MIN_INTERVAL), get(NCBI)]


class _Server(http.server.BaseHTTPRequestHandler):
    seen: list[dict[str, str]] = []

    def do_GET(self):  # noqa: N802 -- the name http.server dispatches on
        type(self).seen.append({"path": self.path, "ua": self.headers["User-Agent"]})
        body = b"\x89PNG served over a real socket"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_get_over_the_real_stack_reads_a_real_server_and_names_a_real_resolver_failure(
    monkeypatch,
):
    """No stand-in for requests or urllib3: a real HTTP server on loopback,
    and a name the resolver refuses, raised by `socket.getaddrinfo` itself so
    urllib3 and requests wrap it exactly as they do on a machine whose DNS
    has failed. Proxies are cleared so neither request is routed elsewhere,
    and conftest blocks every non-loopback socket besides. Only time is
    replaced, so a broken throttle fails here instead of sleeping for hours."""
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    log: list = []
    monkeypatch.setattr(pmc, "time", Clock(log))
    monkeypatch.setattr(pmc, "_last_call", 0.0)
    real_getaddrinfo = socket.getaddrinfo
    asked: list[str] = []

    def getaddrinfo(host, *args, **kwargs):
        asked.append(host)
        if host == "figcite-test.invalid":
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)

    with pytest.raises(pmc.DnsUnreachable) as failed:
        pmc._get("http://figcite-test.invalid/x", timeout=5)
    assert str(failed.value) == dns_message("figcite-test.invalid")
    assert isinstance(failed.value.__cause__, requests.exceptions.ConnectionError)
    assert asked == ["figcite-test.invalid"]

    _Server.seen = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/fig.png"
        assert pmc._get(url, timeout=5, headers={"User-Agent": pmc.USER_AGENT}) == (
            b"\x89PNG served over a real socket"
        )
    finally:
        server.shutdown()
        server.server_close()
    assert _Server.seen == [{"path": "/fig.png", "ua": pmc.USER_AGENT}]
    assert log == [("sleep", pmc.MIN_INTERVAL)], "the second request was not throttled"


# =============================================================== _get_with_retry


def test_retry_asks_again_after_2_then_4_seconds_and_sends_every_attempt_alike(net):
    """A transient status is asked again, after a back-off that starts at
    2 s and doubles, and every attempt carries the caller's timeout and
    headers. The third answer is the one returned."""
    net.wire.replies = [(503, b"busy"), (429, b"slow down"), (200, b"answer")]

    got = pmc._get_with_retry(NCBI, timeout=7, headers={"User-Agent": pmc.USER_AGENT})

    assert got == b"answer"
    attempt = get(NCBI, 7, pmc.USER_AGENT)
    assert net.log == [attempt, ("sleep", 2.0), attempt, ("sleep", 4.0), attempt]


def test_retry_gives_up_after_three_attempts_with_the_last_error(net):
    """Bounded: three attempts, two back-offs, and the third error raised as
    requests raised it. Positive control in the same test: the next call is
    answered at its first attempt."""
    net.wire.replies = [(504, b""), (502, b""), (500, b"")]

    with pytest.raises(requests.exceptions.HTTPError) as failed:
        pmc._get_with_retry(NCBI)
    assert str(failed.value) == http_error(500, NCBI)
    assert net.log == [get(NCBI), ("sleep", 2.0), get(NCBI), ("sleep", 4.0), get(NCBI)]

    net.log.clear()
    net.clock.now += 10.0
    net.wire.replies = [(200, b"ok")]
    assert pmc._get_with_retry(NCBI) == b"ok"
    assert net.log == [get(NCBI)]


@pytest.mark.parametrize("code", sorted(pmc.RETRY_CODES))
def test_retry_asks_again_on_each_transient_status(net, code):
    net.wire.replies = [(code, b""), (200, b"ok")]

    assert pmc._get_with_retry(NCBI) == b"ok"
    assert net.log == [get(NCBI), ("sleep", 2.0), get(NCBI)]


@pytest.mark.parametrize("code", [400, 401, 403, 404, 410, 501])
def test_retry_raises_a_definite_status_at_once(net, code):
    """A 404 is an answer; asking again only spends the rate limit. Positive
    control in the same test: the next call is answered."""
    net.wire.replies = [(code, b""), (200, b"ok")]

    with pytest.raises(requests.exceptions.HTTPError) as failed:
        pmc._get_with_retry(NCBI)
    assert str(failed.value) == http_error(code, NCBI)
    assert net.log == [get(NCBI)]

    net.clock.now = 200.0
    assert pmc._get_with_retry(NCBI) == b"ok"
    assert net.log == [get(NCBI), get(NCBI)]


@pytest.mark.parametrize(
    ("error", "raised"),
    [
        pytest.param(
            requests.exceptions.ConnectionError(NAME_NOT_RESOLVED),
            pmc.DnsUnreachable,
            id="dns",
        ),
        pytest.param(
            requests.exceptions.ConnectionError("Connection aborted."),
            requests.exceptions.ConnectionError,
            id="connection-aborted",
        ),
        pytest.param(
            requests.exceptions.ReadTimeout("Read timed out. (read timeout=45)"),
            requests.exceptions.ReadTimeout,
            id="read-timeout",
        ),
    ],
)
def test_retry_does_not_ask_again_after_a_failure_that_is_not_a_status(net, error, raised):
    """Only a transient STATUS is retried. A name that does not resolve does
    not start resolving by being asked three times. Positive control in the
    same test: the next call is answered."""
    net.wire.replies = [error, (200, b"ok")]

    with pytest.raises(raised):
        pmc._get_with_retry(NCBI)
    assert net.log == [get(NCBI)]

    net.clock.now = 200.0
    assert pmc._get_with_retry(NCBI) == b"ok"
    assert net.log == [get(NCBI), get(NCBI)]


# =============================================================== figures_of

FULLTEXT_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC5383700/fullTextXML"

# The parts of a JATS fullTextXML that `figures_of` reads, in Europe PMC's
# shape. Figure 1's caption links out with an `ext-link` that carries an
# xlink:href of its own, and its thumbnail comes BEFORE the image, as some
# publishers order them.
FULLTEXT = b"""<?xml version="1.0" encoding="UTF-8"?>
<article xmlns:xlink="http://www.w3.org/1999/xlink" article-type="research-article">
<body><sec><title>Results</title>
<fig id="F1" position="float">
  <label>Figure 1</label>
  <caption>
    <title>Evolution of the thing.</title>
    <p>Data are at <ext-link ext-link-type="uri" xlink:href="https://example.org/data">example.org</ext-link> and in <italic>Table 1</italic></p>
  </caption>
  <graphic content-type="thumb" xlink:href="fpls-08-00491-g0001.gif"/>
  <graphic xlink:href="fpls-08-00491-g0001.jpg"/>
  <graphic xlink:href="fpls-08-00491-g0001-hires.jpg"/>
</fig>
<fig id="F2" position="float">
  <caption><p>Unlabelled.</p></caption>
  <graphic/>
  <graphic xlink:href="fpls-08-00491-g0002.jpg"/>
</fig>
<fig id="F3"><label>Figure 3</label><graphic content-type="thumb" xlink:href="g3.gif"/></fig>
<fig id="F4"><label>Figure 4</label><caption><p>Described, not drawn.</p></caption></fig>
</sec></body>
</article>"""


def test_figures_of_lists_each_figure_once_with_its_label_caption_and_image(net):
    """One FigureRef per figure that has an image: the first graphic that is
    not a thumbnail and carries a file name, never a link in the caption.
    A figure with no label has an empty one; the caption is every piece of
    the figure's text, label included, joined by single spaces. A figure
    with only a thumbnail, or no graphic at all, is not listed."""
    net.wire.replies = [(200, FULLTEXT)]

    assert pmc.figures_of("PMC5383700") == [
        pmc.FigureRef(
            label="Figure 1",
            filename="fpls-08-00491-g0001.jpg",
            caption=("Figure 1 Evolution of the thing. Data are at example.org and in Table 1"),
        ),
        pmc.FigureRef(label="", filename="fpls-08-00491-g0002.jpg", caption="Unlabelled."),
    ]
    assert net.log == [get(FULLTEXT_URL)]


def test_figures_of_raises_when_the_full_text_cannot_be_fetched(net):
    """No full text is a failure for `corpus.build` to report, not an article
    without figures. Positive control in the same test: the next article's
    figures are read."""
    net.wire.replies = [(404, b""), (200, FULLTEXT)]

    with pytest.raises(requests.exceptions.HTTPError) as failed:
        pmc.figures_of("PMC5383700")
    assert str(failed.value) == http_error(404, FULLTEXT_URL)

    net.clock.now += 10.0
    assert [f.filename for f in pmc.figures_of("PMC5383700")] == [
        "fpls-08-00491-g0001.jpg",
        "fpls-08-00491-g0002.jpg",
    ]
    assert net.log == [get(FULLTEXT_URL), get(FULLTEXT_URL)]


# =============================================================== s3_prefix

S3 = "https://pmc-oa-opendata.s3.amazonaws.com"
PREFIXES_URL = f"{S3}/?list-type=2&delimiter=/&prefix=PMC5383700."


def listing(*prefixes: bytes, name: bytes = b"pmc-oa-opendata") -> bytes:
    """An S3 ListObjectsV2 reply for `prefix=PMC5383700.` with delimiter `/`:
    the request's own prefix echoed, then one CommonPrefixes per folder."""
    common = b"".join(b"<CommonPrefixes><Prefix>%s</Prefix></CommonPrefixes>" % p for p in prefixes)
    return (
        b'<?xml version="1.0" encoding="UTF-8"?>\n'
        b'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
        b"<Name>%s</Name><Prefix>PMC5383700.</Prefix><KeyCount>%d</KeyCount>"
        b"<MaxKeys>1000</MaxKeys><Delimiter>/</Delimiter><IsTruncated>false</IsTruncated>"
        b"%s</ListBucketResult>" % (name, len(prefixes), common)
    )


def test_s3_prefix_is_the_highest_version_by_number_not_by_spelling(net):
    """Version 10 is newer than version 9, though "9" sorts after "10"."""
    net.wire.replies = [
        (200, listing(b"PMC5383700.1/", b"PMC5383700.10/", b"PMC5383700.2/", b"PMC5383700.9/"))
    ]

    assert pmc.s3_prefix("PMC5383700") == "PMC5383700.10/"
    assert net.log == [get(PREFIXES_URL)]


def test_s3_prefix_skips_every_folder_whose_name_does_not_end_in_a_version(net):
    """Only `<anything>.<digits>/` is a version. The request's own echo
    (`PMC5383700.`), a version with letters in it and a folder with no dot
    at all are skipped, not read as a version and not crashed on. A reply
    that is not clean UTF-8 is still read: the bad byte is replaced, not
    raised."""
    net.wire.replies = [
        (
            200,
            listing(
                b"PMC5383700.2/",
                b"PMC5383700.30X/",
                b"PMC5383700.4a/",
                b"PMC5383700./",
                b"unversioned/",
                name=b"pmc-oa-opendata \xff\xfe latin-1 \xe9",
            ),
        )
    ]

    assert pmc.s3_prefix("PMC5383700") == "PMC5383700.2/"
    assert net.log == [get(PREFIXES_URL)]


def test_s3_prefix_is_none_for_an_article_with_no_version_in_the_bucket(net):
    """Absence is an answer: an article outside the open-access bucket has
    no prefix. The PMCID is quoted into the query, so it cannot add
    parameters of its own. Positive control in the same test: an article
    that is in the bucket has its prefix."""
    net.wire.replies = [(200, listing()), (200, listing(b"PMC5383700.1/"))]

    assert pmc.s3_prefix("PMC1&delimiter=x") is None
    net.clock.now += 10.0
    assert pmc.s3_prefix("PMC5383700") == "PMC5383700.1/"
    assert net.log == [
        get(f"{S3}/?list-type=2&delimiter=/&prefix=PMC1%26delimiter%3Dx."),
        get(PREFIXES_URL),
    ]


# =============================================================== image_urls

KEYS_URL = f"{S3}/?list-type=2&prefix=PMC5383700.2/"


def keys(*names: bytes, name: bytes = b"pmc-oa-opendata") -> bytes:
    """An S3 ListObjectsV2 reply for `prefix=PMC5383700.2/`: one Contents
    per object, its key in UTF-8 as S3 sends it."""
    contents = b"".join(
        b"<Contents><Key>%s</Key><Size>1024</Size><StorageClass>STANDARD</StorageClass>"
        b"</Contents>" % n
        for n in names
    )
    return (
        b'<?xml version="1.0" encoding="UTF-8"?>\n'
        b'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
        b"<Name>%s</Name><Prefix>PMC5383700.2/</Prefix><KeyCount>%d</KeyCount>"
        b"<MaxKeys>1000</MaxKeys><IsTruncated>false</IsTruncated>"
        b"%s</ListBucketResult>" % (name, len(names), contents)
    )


def test_image_urls_maps_each_image_file_name_to_its_url_in_the_newest_version(net):
    """Keyed by the bare file name, the last part of the key, because that is
    what fullTextXML's xlink:href gives, even for an image in a subfolder;
    a key with no folder at all is its own name. Every image suffix in any
    case; nothing else (the article's XML, PDF, data sheets). The URL is the
    whole key, quoted. A reply that is not clean UTF-8 is still read."""
    net.wire.replies = [
        (200, listing(b"PMC5383700.1/", b"PMC5383700.2/")),
        (
            200,
            keys(
                b"PMC5383700.2/PMC5383700.2.xml",
                b"PMC5383700.2/PMC5383700.2.pdf",
                b"PMC5383700.2/DataSheet1.XLS",
                b"PMC5383700.2/fpls-08-00491-g0001.jpg",
                b"PMC5383700.2/Figure 2.JPG",
                b"PMC5383700.2/g3.png",
                b"PMC5383700.2/g4.gif",
                b"PMC5383700.2/g5.tif",
                b"PMC5383700.2/g6.TIFF",
                b"PMC5383700.2/g7.Jpeg",
                b"PMC5383700.2/supplementary/g8.jpg",
                "PMC5383700.2/Abb_ü.png".encode(),
                b"loose-g9.jpg",
                name=b"pmc-oa-opendata \xff\xfe latin-1 \xe9",
            ),
        ),
    ]

    assert pmc.image_urls("PMC5383700") == {
        "fpls-08-00491-g0001.jpg": f"{S3}/PMC5383700.2/fpls-08-00491-g0001.jpg",
        "Figure 2.JPG": f"{S3}/PMC5383700.2/Figure%202.JPG",
        "g3.png": f"{S3}/PMC5383700.2/g3.png",
        "g4.gif": f"{S3}/PMC5383700.2/g4.gif",
        "g5.tif": f"{S3}/PMC5383700.2/g5.tif",
        "g6.TIFF": f"{S3}/PMC5383700.2/g6.TIFF",
        "g7.Jpeg": f"{S3}/PMC5383700.2/g7.Jpeg",
        "g8.jpg": f"{S3}/PMC5383700.2/supplementary/g8.jpg",
        "Abb_ü.png": f"{S3}/PMC5383700.2/Abb_%C3%BC.png",
        "loose-g9.jpg": f"{S3}/loose-g9.jpg",
    }
    assert net.log == [get(PREFIXES_URL), ("sleep", pmc.MIN_INTERVAL), get(KEYS_URL)]


def test_image_urls_is_empty_for_an_article_not_in_the_bucket_and_asks_nothing_more(net):
    """No version, no listing of its files. Positive control in the same
    test: an article in the bucket has its images."""
    net.wire.replies = [
        (200, listing()),
        (200, listing(b"PMC5383700.2/")),
        (200, keys(b"PMC5383700.2/g1.jpg")),
    ]

    assert pmc.image_urls("PMC5383700") == {}
    assert net.log == [get(PREFIXES_URL)]

    net.clock.now += 10.0
    assert pmc.image_urls("PMC5383700") == {"g1.jpg": f"{S3}/PMC5383700.2/g1.jpg"}


def test_image_urls_raises_when_the_file_listing_fails(net):
    """A listing that failed is not an article without images: it raises,
    so `corpus.build` reports the article failed. Positive control in the
    same test: the next listing is read."""
    net.wire.replies = [
        (200, listing(b"PMC5383700.2/")),
        (503, b""),
        (200, listing(b"PMC5383700.2/")),
        (200, keys(b"PMC5383700.2/g1.jpg")),
    ]

    with pytest.raises(requests.exceptions.HTTPError) as failed:
        pmc.image_urls("PMC5383700")
    assert str(failed.value) == http_error(503, KEYS_URL)

    net.clock.now += 10.0
    assert pmc.image_urls("PMC5383700") == {"g1.jpg": f"{S3}/PMC5383700.2/g1.jpg"}


# =============================================================== licence_of

OA_URL = "https://www.ncbi.nlm.nih.gov/pmc/utils/oa/oa.fcgi?id=PMC5383700"

# The PMC OA web service's two answers: a record, and the error it gives for
# an article outside the open-access subset. The citation carries a byte
# that is not UTF-8 (a Latin-1 u-umlaut), which must not cost the licence.
OA_RECORD = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n'
    b"<OA><responseDate>2026-12-12 10:00:00</responseDate>"
    b'<request id="PMC5383700">' + OA_URL.encode() + b"</request>"
    b'<records returned-count="1" total-count="1">'
    b'<record id="PMC5383700" citation="M\xfcller et al. Front Plant Sci. 2017 Apr 7; 8:491" '
    b'license="CC BY" retracted="no">'
    b'<link format="tgz" updated="2017-04-11 10:15:37" '
    b'href="ftp://ftp.ncbi.nlm.nih.gov/pub/pmc/oa_package/7a/0e/PMC5383700.tar.gz"/>'
    b"</record></records></OA>"
)
OA_NOT_OPEN = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n'
    b"<OA><responseDate>2026-12-12 10:00:00</responseDate>"
    b'<request id="PMC5383700">' + OA_URL.encode() + b"</request>"
    b"<error code=\"idIsNotOpenAccess\">identifier 'PMC5383700' is not Open Access</error></OA>"
)


def test_licence_of_is_the_licence_the_oa_service_records(net):
    """One request to the OA service, and the record's licence exactly."""
    net.wire.replies = [(200, OA_RECORD)]

    assert pmc.licence_of("PMC5383700") == "CC BY"
    assert net.log == [get(OA_URL)]


def test_licence_of_is_empty_for_an_article_the_service_gives_no_licence(net):
    """The service's "not Open Access" answer has no licence attribute; that
    reads as "" and does not raise. Positive control in the same test: a
    record's licence is read."""
    net.wire.replies = [(200, OA_NOT_OPEN), (200, OA_RECORD)]

    assert pmc.licence_of("PMC5383700") == ""
    net.clock.now += 10.0
    assert pmc.licence_of("PMC5383700") == "CC BY"
    assert net.log == [get(OA_URL), get(OA_URL)]


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param((503, b""), id="http-503"),
        pytest.param((404, b""), id="http-404"),
        pytest.param(requests.exceptions.ConnectionError("Connection aborted."), id="connection"),
        pytest.param(requests.exceptions.ConnectionError(NAME_NOT_RESOLVED), id="dns"),
    ],
)
def test_licence_of_is_empty_when_the_service_cannot_be_asked(net, failure):
    """The licence is extra information stored beside a figure, so a failed
    request gives "" (asked once, not retried) and the figure is indexed
    without it. Positive control in the same test: the next request's
    licence is read."""
    net.wire.replies = [failure, (200, OA_RECORD)]

    assert pmc.licence_of("PMC5383700") == ""
    net.clock.now += 10.0
    assert pmc.licence_of("PMC5383700") == "CC BY"
    assert net.log == [get(OA_URL), get(OA_URL)]
