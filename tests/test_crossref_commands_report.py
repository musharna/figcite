"""`figcite resolve` and `figcite search`, asserted whole, with CrossRef
answered at requests' transport adapter.

Issue #19 (the nightly mutation run) found no test that reached either
command: every one of `cmd_resolve`'s 16 mutants and `cmd_search`'s 43 was
"no tests", and mutmut 3.8.1 run on `figcite.cli`, before this file, agreed.

Nothing between the command line and the HTTP request is replaced: the DOI is
normalised, the work fetched and cached, the citation formatted and the
licence classified by the real `crossref` module, so each expected output
below is what a user would see for that CrossRef reply.
"""

from __future__ import annotations

import http
import json
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from requests.adapters import HTTPAdapter

from figcite import cli, crossref

OPEN = "10.5555/figcite.resolve.open"
RETRACTED = "10.5555/figcite.resolve.retracted"
WORKS = {
    OPEN: {
        "DOI": OPEN,
        "type": "journal-article",
        "title": ["Figures that keep their sources"],
        "author": [{"given": "Ada", "family": "Okafor"}, {"given": "Lin", "family": "Moreau"}],
        "issued": {"date-parts": [[2024, 5, 2]]},
        "container-title": ["Journal of Provenance"],
        "volume": "12",
        "page": "34-56",
        "license": [{"URL": "http://creativecommons.org/licenses/by/4.0/"}],
    },
    RETRACTED: {
        "DOI": RETRACTED,
        "type": "journal-article",
        "title": ["Badgers in orbit"],
        "author": [{"given": "Ada", "family": "Okafor"}],
        "issued": {"date-parts": [[2019]]},
        "container-title": ["Annals of Improbable Reviews"],
        "update-to": [{"type": "retraction", "DOI": "10.5555/notice"}],
    },
}


class Unexpected(BaseException):
    """A request no test planned for; `fetch_work`'s `except Exception`
    cannot swallow it."""


class CrossRef:
    def __init__(self) -> None:
        self.asked: list[str] = []
        self.searches: list[dict[str, list[str]]] = []
        self.items: list[dict[str, Any]] = []

    def send(self, request: requests.PreparedRequest, **_kw: Any) -> requests.Response:
        url = request.url or ""
        self.asked.append(url)
        parts = urlsplit(url)
        if parts.netloc != "api.crossref.org":
            raise Unexpected(url)
        if parts.path == "/works":
            self.searches.append(parse_qs(parts.query))
            return self._answer(request, 200, {"status": "ok", "message": {"items": self.items}})
        doi = parts.path.removeprefix("/works/")
        if doi in WORKS:
            return self._answer(request, 200, {"status": "ok", "message": WORKS[doi]})
        return self._answer(request, 404, {})

    @staticmethod
    def _answer(request, status: int, body: Any) -> requests.Response:
        response = requests.Response()
        response.status_code = status
        response.reason = http.HTTPStatus(status).phrase
        response._content = json.dumps(body).encode()
        response.encoding = "utf-8"
        response.url = request.url or ""
        response.request = request
        return response


@pytest.fixture
def crossref_api(tmp_path, monkeypatch):
    server = CrossRef()
    monkeypatch.setattr(HTTPAdapter, "send", lambda adapter, request, **kw: server.send(request))
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "crossref-cache")
    monkeypatch.setattr(crossref, "_MIN_INTERVAL", 0.0)
    return server


def _run(capsys, *argv):
    rc = cli.main(list(argv))
    got = capsys.readouterr()
    return rc, got.out, got.err


# ---------------------------------------------------------------- resolve


def test_resolve_shows_the_citation_and_its_licence(crossref_api, capsys):
    assert _run(capsys, "resolve", f"https://doi.org/{OPEN}") == (
        0,
        "Okafor, Ada & Moreau, Lin (2024). Figures that keep their sources. "
        "Journal of Provenance 12: 34-56.\n"
        "  short: Okafor & Moreau 2024\n"
        "  license: http://creativecommons.org/licenses/by/4.0/  -> reuse-ok-attribution-required\n",
        "",
    )
    assert crossref_api.asked == [f"https://api.crossref.org/works/{OPEN}"]


def test_resolve_flags_a_retraction_and_a_missing_licence(crossref_api, capsys):
    assert _run(capsys, "resolve", RETRACTED) == (
        0,
        "Okafor, Ada (2019). Badgers in orbit. Annals of Improbable Reviews.\n"
        "  short: Okafor 2019\n"
        "  license: (none stated)  -> unknown-ask-publisher\n"
        "  ** FLAGGED AS RETRACTED IN CROSSREF **\n",
        "",
    )


def test_resolve_names_a_doi_crossref_does_not_know(crossref_api, capsys):
    assert _run(capsys, "resolve", "10.5555/figcite.resolve.nowhere") == (
        1,
        "",
        "error: DOI not found in CrossRef: 10.5555/figcite.resolve.nowhere\n"
        "  (FIGCITE_TRACEBACK=1 for the full traceback)\n",
    )
    # Positive control: a DOI it knows, on the same server.
    rc, out, err = _run(capsys, "resolve", OPEN)
    assert (rc, err) == (0, ""), err
    assert out.startswith("Okafor, Ada & Moreau, Lin (2024).")
