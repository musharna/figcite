"""`figcite corpus build`, asserted whole, through the real `corpus.build`.

Issue #19 (the nightly mutation run) counted 11 of `cmd_corpus_build`'s
mutants alive, and mutmut 3.8.1 run on `figcite.cli`, before this file, left
the same 11. tests/test_cli_corpus.py stood in for `corpus.build` with a
lambda that ignored `--limit`, called the command with a hand-made object, and
read the output by substring. So `--limit` was never seen to arrive, a long
failure reason was never seen cut at 90 characters, and the two lines that
explain `not-in-europe-pmc` went unread.

Here Europe PMC is replaced at requests' transport adapter, and nothing else
between the command line and the HTTP request is: `corpus.build` asks the
real `pmc.lookup_dois`, which builds the real query, and the one open-access
paper's full text is fetched by the real `pmc.figures_of`. Only
`_corpus_dois` (the library's DOI list, tested in tests/test_cli_corpus.py
through a real Zotero snapshot) is given here.
"""

from __future__ import annotations

import argparse
import http
import inspect
import json
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import cli, corpus, pmc

SEARCH = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
FULLTEXT = "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC9900001/fullTextXML"

# One DOI per outcome the search alone decides, and one open-access paper
# whose full text is not there.
UNKNOWN = "10.5555/figcite.corpus.unknown"
NO_COPY = "10.5555/figcite.corpus.no-copy"
CLOSED = "10.5555/figcite.corpus.closed"
OPEN = "10.5555/figcite.corpus.open"


class Unexpected(BaseException):
    """A request the test did not plan for. A BaseException, so no
    `except Exception` on the way up can turn it into an outcome."""


class EuropePmc:
    def __init__(self) -> None:
        self.asked: list[str] = []
        self.queries: list[str] = []

    def send(self, request: requests.PreparedRequest, **_kw: Any) -> requests.Response:
        parts = urlsplit(request.url or "")
        endpoint = f"{parts.scheme}://{parts.netloc}{parts.path}"
        self.asked.append(endpoint)
        if endpoint == SEARCH:
            self.queries.append(parse_qs(parts.query)["query"][0])
            result = [
                {"doi": NO_COPY, "title": "Known, no PMC copy"},
                {"doi": CLOSED, "pmcid": "PMC9900002", "isOpenAccess": "N"},
                {"doi": OPEN, "pmcid": "PMC9900001", "isOpenAccess": "Y"},
            ]
            return self._answer(request, 200, json.dumps({"resultList": {"result": result}}))
        if endpoint == FULLTEXT:
            return self._answer(request, 404, "")
        raise Unexpected(f"{request.method} {request.url}")

    @staticmethod
    def _answer(request, status: int, body: str) -> requests.Response:
        response = requests.Response()
        response.status_code = status
        response.reason = http.HTTPStatus(status).phrase
        response._content = body.encode()
        response.encoding = "utf-8"
        response.url = request.url or ""
        response.request = request
        return response


@pytest.fixture
def europe_pmc(monkeypatch):
    server = EuropePmc()
    monkeypatch.setattr(HTTPAdapter, "send", lambda adapter, request, **kw: server.send(request))
    monkeypatch.setattr(pmc, "MIN_INTERVAL", 0.0)
    return server


def test_build_reports_each_outcome_and_cuts_a_long_reason_at_90(europe_pmc, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_corpus_dois", lambda: [UNKNOWN, NO_COPY, CLOSED, OPEN])
    reason = f"404 Client Error: Not Found for url: {FULLTEXT}"
    # Premise: the reason is long enough that where it is cut shows.
    assert len(reason) > 91

    assert cli.main(["corpus", "build"]) == 0
    assert capsys.readouterr() == (
        "4 DOI(s) in your library; indexing the open-access ones...\n"
        f"  FAILED   {OPEN}  {reason[:90]}\n"
        "\n"
        "  failed               1\n"
        "  no-pmc-copy          1\n"
        "  not-in-europe-pmc    1\n"
        "  not-open-access      1\n"
        "\n"
        "  'not-in-europe-pmc' can also mean a DOI is wrong -- unlike\n"
        "  'no-pmc-copy', which means the paper is known but paywalled.\n",
        "",
    )
    assert europe_pmc.asked == [SEARCH, FULLTEXT]
    assert europe_pmc.queries == [
        " OR ".join(f'DOI:"{d}"' for d in (UNKNOWN, NO_COPY, CLOSED, OPEN))
    ]


def test_build_hands_the_limit_to_the_build(monkeypatch, capsys):
    """`--limit` reaches `corpus.build`, and a caller whose arguments carry no
    `limit` at all (the attribute the command reads with a default) builds
    without one. The stand-in is bound to `corpus.build`'s real signature."""
    seen = []
    sig = inspect.signature(corpus.build)

    def build(*args, **kwargs):
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        seen.append((bound.arguments["dois"], bound.arguments["limit"]))
        return []

    monkeypatch.setattr(corpus, "build", build)
    monkeypatch.setattr(cli, "_corpus_dois", lambda: [OPEN, CLOSED])

    assert cli.main(["corpus", "build", "--limit", "2"]) == 0
    assert cli.main(["corpus", "build"]) == 0
    assert cli.cmd_corpus_build(argparse.Namespace()) == 0
    assert seen == [([OPEN, CLOSED], 2), ([OPEN, CLOSED], None), ([OPEN, CLOSED], None)]
    assert capsys.readouterr().out == (
        "2 DOI(s) in your library; indexing the open-access ones...\n\n" * 3
    )
