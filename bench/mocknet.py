"""One offline network for every tool in the benchmark.

Every tool here talks HTTP through `requests`, so the mock sits at
`requests.adapters.HTTPAdapter.send`: plain `requests.get` and every Session
(metapub's, pydfdoi's, pdf2doi's) end up there. Underneath it,
`socket.getaddrinfo` is replaced by a refusal, so anything that tries to reach
the network another way (urllib, feedparser, a raw socket) fails instead of
going out, and the host it wanted is recorded.

The mock answers only for registries, from one `Registry` shared by every tool:

  api.crossref.org /works/{doi}                    work record, or 404
  api.crossref.org /works?filter=alternative-id:X  Elsevier PII -> DOI
  doi.org / dx.doi.org /{doi}                      200 citeproc JSON, or 404
  eutils esummary (PMID) and PMC idconv (PMCID)    -> DOI

Publisher pages, search engines and anything else are refused with a
ConnectionError and logged, so a tool that needs a live page fetch is reported
as needing one rather than credited or blamed for what that page would say.
"""

from __future__ import annotations

import json
import socket
from contextlib import contextmanager
from dataclasses import dataclass, field
from urllib.parse import parse_qs, unquote, urlsplit

import requests
from requests.adapters import HTTPAdapter
from requests.structures import CaseInsensitiveDict


@dataclass
class Registry:
    """What the mocked registries know. Lower-cased DOIs."""

    dois: set[str] = field(default_factory=set)  # resolvable at doi.org (any agency)
    crossref_dois: set[str] = field(default_factory=set)  # held by CrossRef's API
    pii_to_doi: dict[str, str] = field(default_factory=dict)
    pmid_to_doi: dict[str, str] = field(default_factory=dict)
    pmcid_to_doi: dict[str, str] = field(default_factory=dict)

    def knows(self, doi: str) -> bool:
        return doi.strip().lower() in self.dois

    def in_crossref(self, doi: str) -> bool:
        return doi.strip().lower() in self.crossref_dois


@dataclass
class Call:
    tool: str
    host: str
    path: str
    answered: bool


class MockNet:
    def __init__(self, registry: Registry):
        self.registry = registry
        self.calls: list[Call] = []
        self.blocked_hosts: list[tuple[str, str]] = []
        self.tool = "?"

    # ------------------------------------------------------------- answers

    def _response(self, request, status: int, body, ctype="application/json"):
        r = requests.Response()
        r.status_code = status
        r._content = (body if isinstance(body, str) else json.dumps(body)).encode()
        r.headers = CaseInsensitiveDict({"content-type": ctype})
        r.url = request.url
        r.request = request
        r.encoding = "utf-8"
        r.reason = "OK" if status < 400 else "Not Found"
        return r

    def _work(self, doi: str) -> dict:
        return {
            "DOI": doi,
            "type": "journal-article",
            "title": [f"Work {doi}"],
            "author": [{"family": "Author", "given": "A."}],
            "container-title": ["Journal"],
            "issued": {"date-parts": [[2020]]},
            "license": [{"URL": "https://creativecommons.org/licenses/by/4.0/"}],
        }

    def answer(self, request):
        u = urlsplit(request.url)
        host, path = u.hostname or "", unquote(u.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        reg = self.registry

        if host == "api.crossref.org" and path.startswith("/works/"):
            doi = path[len("/works/") :]
            if reg.in_crossref(doi):
                return self._response(request, 200, {"status": "ok", "message": self._work(doi)})
            return self._response(request, 404, "Resource not found.", "text/plain")
        if host == "api.crossref.org" and path.rstrip("/") == "/works" and "filter" in q:
            kind, _, value = q["filter"].partition(":")
            if kind == "alternative-id":
                hit = reg.pii_to_doi.get(value.upper())
                items = [{"DOI": hit, "alternative-id": [value]}] if hit else []
                return self._response(request, 200, {"message": {"items": items}})
        if host in ("doi.org", "dx.doi.org"):
            doi = path.lstrip("/")
            if reg.knows(doi):
                return self._response(request, 200, self._work(doi), "application/citeproc+json")
            return self._response(request, 404, "DOI Not Found", "text/html")
        if host == "eutils.ncbi.nlm.nih.gov" and path.endswith("/esummary.fcgi"):
            pmid = q.get("id", "")
            doi = reg.pmid_to_doi.get(pmid)
            rec = {"uid": pmid, "articleids": [{"idtype": "doi", "value": doi}] if doi else []}
            return self._response(request, 200, {"result": {"uids": [pmid], pmid: rec}})
        if host == "www.ncbi.nlm.nih.gov" and path.startswith("/pmc/utils/idconv/"):
            pmcid = q.get("ids", "")
            doi = reg.pmcid_to_doi.get(pmcid.upper())
            rec = {"pmcid": pmcid, **({"doi": doi} if doi else {})}
            return self._response(request, 200, {"status": "ok", "records": [rec]})
        return None

    # ------------------------------------------------------------- install

    @contextmanager
    def installed(self):
        net = self
        real_send = HTTPAdapter.send
        real_getaddrinfo = socket.getaddrinfo

        def send(_adapter, request, **_kw):  # HTTPAdapter.send's shape
            u = urlsplit(request.url)
            resp = net.answer(request)
            net.calls.append(Call(net.tool, u.hostname or "", u.path, resp is not None))
            if resp is None:
                raise requests.ConnectionError(f"bench mock: no route to {u.hostname}")
            return resp

        def getaddrinfo(host, *_a, **_kw):
            net.blocked_hosts.append((net.tool, str(host)))
            raise OSError(f"bench mock: real network blocked ({host})")

        HTTPAdapter.send = send  # type: ignore[method-assign]
        socket.getaddrinfo = getaddrinfo  # type: ignore[assignment]
        try:
            yield self
        finally:
            HTTPAdapter.send = real_send  # type: ignore[method-assign]
            socket.getaddrinfo = real_getaddrinfo  # type: ignore[assignment]

    @contextmanager
    def as_tool(self, name: str):
        prev, self.tool = self.tool, name
        try:
            yield
        finally:
            self.tool = prev

    def hosts_for(self, tool: str) -> dict[str, int]:
        """Unanswered hosts a tool tried to reach (mock refusals + blocked DNS)."""
        out: dict[str, int] = {}
        for c in self.calls:
            if c.tool == tool and not c.answered:
                out[c.host] = out.get(c.host, 0) + 1
        for t, h in self.blocked_hosts:
            if t == tool:
                out[h] = out.get(h, 0) + 1
        return out

    def mark(self) -> tuple[int, int]:
        return len(self.calls), len(self.blocked_hosts)

    def refused_since(self, mark: tuple[int, int]) -> list[str]:
        """Hosts refused (no mock route, or blocked DNS) since `mark`."""
        hosts = [c.host for c in self.calls[mark[0] :] if not c.answered]
        hosts += [h for _, h in self.blocked_hosts[mark[1] :]]
        return sorted(set(hosts))

    def answered_for(self, tool: str) -> int:
        return sum(1 for c in self.calls if c.tool == tool and c.answered)
