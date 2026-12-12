"""Run every task, check the harness can fail, write bench/results/.

    bash bench/run.sh          # the one command; sets up bench/.venv first

Writes bench/results/results.json (every answer from every tool) and
bench/results/summary.md (the tables in docs/BENCHMARK.md). Exit status is
non-zero if any harness self-check fails: a benchmark whose scorer or network
guard is broken would print a table that means nothing.
"""

from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

# Before any tool is imported: every cache and config file goes to a scratch
# HOME, and figcite's 1.05 s CrossRef spacing is turned off (the mock answers
# instantly; the spacing is reported in the doc, not timed).
_SCRATCH = Path(tempfile.mkdtemp(prefix="figcite-bench-"))
# metapub caches DOI lookups in ~/.cache, and in the system temp dir when that
# does not exist -- which carried answers from one run into the next.
(_SCRATCH / ".cache").mkdir()
atexit.register(shutil.rmtree, _SCRATCH, ignore_errors=True)
os.environ["HOME"] = str(_SCRATCH)
os.environ["FIGCITE_CACHE"] = str(_SCRATCH / "crossref-cache")
os.environ["FIGCITE_CROSSREF_MIN_INTERVAL"] = "0"
os.environ["FIGCITE_MAILTO"] = "bench@example.invalid"
os.environ.pop("NCBI_API_KEY", None)

import json  # noqa: E402
import logging  # noqa: E402
import platform  # noqa: E402
import warnings  # noqa: E402
from importlib.metadata import version  # noqa: E402

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from cases import PDF_CASES, URL_CASES, registry  # noqa: E402
from doi_tasks import URL_VERIFIES, Answer, build_pdfs, run_pdf, run_url, score  # noqa: E402
from mocknet import MockNet  # noqa: E402

OUT = HERE / "results"
TOOLS = [
    "figcite",
    "pdf2doi",
    "pydfdoi",
    "metapub",
    "citation-url",
    "imagehash",
    "c2pa-python",
    "PyMuPDF",
    "opencv-python-headless",
    "scikit-image",
]


# ----------------------------------------------------------------- controls


def selfcheck(net: MockNet) -> list[str]:
    """Each check must be able to fail; a failure here voids the run."""
    import requests

    bad = []
    # the scorer separates every outcome
    want = [  # (key DOI, key non-DOI id, answer, outcome)
        ("10.1/a", None, Answer(doi="10.1/A"), "ok"),
        ("10.1/a", None, Answer(doi="10.1/b"), "WRONG"),
        ("10.1/a", None, Answer(), "miss"),
        ("10.1/a", "pmid:1", Answer(other="PMID:1"), "partial"),
        ("10.1/a", "pmid:1", Answer(other="pmid:2"), "WRONG"),
        ("10.1/a", "pmid:1", Answer(other="pmcid:PMC1"), "WRONG"),
        ("10.1/a", None, Answer(other="vip:2017/08/09"), "WRONG"),
        (None, None, Answer(), "ok"),
        (None, None, Answer(doi="10.1/a"), "WRONG"),
        (None, None, Answer(other="pmid:1"), "WRONG"),
        (None, "arxiv:2101.00001", Answer(other="arxiv:2101.00001"), "ok"),
        (None, "arxiv:2101.00001", Answer(other="arxiv:2101.00002"), "WRONG"),
        (None, "arxiv:2101.00001", Answer(), "ok"),
        ("10.1/a", None, Answer(error="boom"), "error"),
    ]
    for exp, other, ans, out in want:
        if score(exp, ans, other) != out:
            got = score(exp, ans, other)
            bad.append(f"scorer: {exp!r} {other!r} {ans} -> {got}, expected {out}")
    # the key gives every non-DOI id as "type:value", the form the adapters report
    for c in [*URL_CASES, *PDF_CASES]:
        if c.other_id is not None and ":" not in c.other_id:
            bad.append(f"key: {c.id} other_id {c.other_id!r} has no type prefix")
    from image_tasks import outcome

    for (exp, got), out in {
        (None, None): "ok",
        (None, "a"): "WRONG",
        ("a", "a"): "ok",
        ("a", "b"): "WRONG",
        ("a", None): "miss",
    }.items():
        if outcome(exp, got) != out:
            bad.append(f"image scorer: {exp!r} {got!r} -> {outcome(exp, got)}, expected {out}")
    # the mock answers what it knows, refuses what it does not, and nothing leaks
    with net.as_tool("selfcheck"):
        if (
            requests.get("https://api.crossref.org/works/10.1111/nph.71477", timeout=5).status_code
            != 200
        ):
            bad.append("mock: a registered DOI was not found in CrossRef")
        if (
            requests.get("https://api.crossref.org/works/10.9999/not-there", timeout=5).status_code
            != 404
        ):
            bad.append("mock: an unregistered DOI was found in CrossRef")
        if (
            requests.get(
                "https://api.crossref.org/works/10.5281/zenodo.7654321", timeout=5
            ).status_code
            != 404
        ):
            bad.append("mock: CrossRef answered for a DataCite DOI")
        try:
            requests.get("https://example.org/", timeout=5)
            bad.append("mock: an unmocked host was answered")
        except requests.ConnectionError:
            pass
        import socket

        try:
            socket.create_connection(("example.org", 443), timeout=3).close()
            bad.append("guard: a raw socket reached the network")
        except OSError:
            pass
    return bad


# ------------------------------------------------------------------ render


def _tally(rows: list[dict], tool: str) -> dict[str, int]:
    t = {k: 0 for k in ("ok", "partial", "miss", "WRONG", "error")}
    for r in rows:
        t[r["tools"][tool]["score"]] += 1
    return t


def _cell(v: dict) -> str:
    s = v["score"]
    got = v.get("doi") or v.get("other") or ""
    mark = {"ok": "ok", "partial": "id only", "miss": "-", "WRONG": "**WRONG**", "error": "error"}[
        s
    ]
    if s in ("WRONG", "partial") and got:
        mark += f" `{got[:34]}`"
    if s == "error":
        mark += f" ({(v.get('error') or '')[:40]})"
    if v.get("refused") and s != "ok":
        mark += " (wanted live fetch)"
    return mark


def render(res: dict) -> str:
    L: list[str] = []
    env = res["env"]
    L.append(
        f"_Generated by `bash bench/run.sh` on {env['platform']}, Python {env['python']}, "
        f"network: {env['network']}._\n"
    )
    L.append("Versions: " + ", ".join(f"{k} {v}" for k, v in env["versions"].items()) + "\n")

    # Task A
    pdf = res["pdf"]
    tools = list(pdf["cases"][0]["tools"])
    L.append("### A. DOI of a PDF\n")
    L.append("| Tool | ok | wrong | missed | other id only | error | median ms/file |")
    L.append("|---|---:|---:|---:|---:|---:|---:|")
    for t in tools:
        c = _tally(pdf["cases"], t)
        base = t.split("+")[0]
        ms = f"{pdf['timing_ms'][base]['median']:.1f}" if "+" not in t else "n/a"
        L.append(
            f"| {t} | {c['ok']} | {c['WRONG']} | {c['miss']} | {c['partial']} | {c['error']} | {ms} |"
        )
    L.append(
        f"\n{len(PDF_CASES)} files. `+verify` = the tool's own registry check after extraction "
        "(CrossRef for figcite and pydfdoi, doi.org for pdf2doi), against the mock.\n"
    )
    L.append("| Case | Expected | " + " | ".join(tools) + " |")
    L.append("|---|---|" + "---|" * len(tools))
    for r in pdf["cases"]:
        L.append(
            f"| {r['id']} {r['what']} | `{r['expected'] or 'none'}`"[:200]
            + " | "
            + " | ".join(_cell(r["tools"][t]) for t in tools)
            + " |"
        )

    # Task B
    url = res["url"]
    tools = list(url["cases"][0]["tools"])
    L.append("\n### B. DOI of a web address\n")
    L.append("| Tool | ok | wrong | missed | other id only | error | verifies? | median ms/URL |")
    L.append("|---|---:|---:|---:|---:|---:|---|---:|")
    for t in tools:
        c = _tally(url["cases"], t)
        L.append(
            f"| {t} | {c['ok']} | {c['WRONG']} | {c['miss']} | {c['partial']} | {c['error']} | "
            f"{URL_VERIFIES[t]} | {url['timing_ms'][t]['median']:.2f} |"
        )
    L.append(f"\n{len(URL_CASES)} addresses.\n")
    L.append("| Case | Expected | " + " | ".join(tools) + " |")
    L.append("|---|---|" + "---|" * len(tools))
    for r in url["cases"]:
        L.append(
            f"| {r['id']} {r['note'] or r['source']} | `{r['expected'] or 'none'}` | "
            + " | ".join(_cell(r["tools"][t]) for t in tools)
            + " |"
        )

    # Task C
    img = res["images"]
    names = list(img["totals"])
    L.append("\n### C. Which registered figure is this?\n")
    L.append(
        f"Corpus: {img['corpus_size']} registered figures; {img['unregistered']} unregistered images as "
        "negatives. Cell = correct answers / queries; **!n** = n wrong answers (a figure "
        "credited to the wrong source).\n"
    )
    L.append("| Handling | " + " | ".join(names) + " |")
    L.append("|---|" + "---:|" * len(names))
    for t, cells in img["by_transform"].items():
        L.append(
            f"| {t} | "
            + " | ".join(
                f"{cells[n]['ok']}/{cells[n]['n']}"
                + (f" **!{cells[n]['WRONG']}**" if cells[n]["WRONG"] else "")
                for n in names
            )
            + " |"
        )
    L.append(
        "| **total correct / wrong** | "
        + " | ".join(f"**{img['totals'][n]['ok']} / {img['totals'][n]['WRONG']}**" for n in names)
        + " |"
    )
    L.append(
        "| index ms (whole corpus) | "
        + " | ".join(f"{img['timing_ms'][n]['index_total']:.0f}" for n in names)
        + " |"
    )
    L.append(
        "| median ms/query | "
        + " | ".join(f"{img['timing_ms'][n]['query_median']:.1f}" for n in names)
        + " |"
    )

    # Task D
    prov = res["provenance"]
    L.append("\n### D. Does the embedded source record survive?\n")
    L.append(f"{prov['figures']} figures each; cell = records read back with the right DOI.\n")
    L.append(
        "| Handling | figcite (PNG text chunks, read by `figcite audit`) | c2pa-python (signed manifest) |"
    )
    L.append("|---|---|---|")
    for h, row in prov["rows"].items():
        L.append(
            f"| {h} | {row['figcite']['read']}/{row['figcite']['n']} | {row['c2pa']['read']}/{row['c2pa']['n']} |"
        )
    tp = prov["transplant"]
    L.append(
        f"| record copied onto a different image | {tp['figcite']['claims_donor_doi']}/{tp['figcite']['n']} "
        f"report the donor's DOI, 0 flagged | {tp['c2pa']['claims_donor_doi']}/{tp['c2pa']['n']} report it, "
        f"**{tp['c2pa']['flagged_invalid']}/{tp['c2pa']['n']} flagged Invalid** |"
    )
    L.append(
        f"| median ms to embed | {prov['timing_ms']['figcite']['embed_median']:.0f} (also writes a sidecar) | "
        f"{prov['timing_ms']['c2pa']['embed_median']:.0f} (signs) |"
    )

    # network
    L.append("\n### Network requests the mock refused, by tool\n")
    L.append("| Tool | answered by mock | refused (host: count) |")
    L.append("|---|---:|---|")
    for t, v in res["network"].items():
        L.append(
            f"| {t} | {v['answered']} | {', '.join(f'{h}: {n}' for h, n in sorted(v['refused'].items())) or 'none'} |"
        )
    return "\n".join(L) + "\n"


# -------------------------------------------------------------------- main


def main() -> int:
    warnings.filterwarnings("ignore")
    logging.disable(logging.CRITICAL)
    net = MockNet(registry())
    versions = {}
    for t in TOOLS:
        try:
            versions[t] = version(t)
        except Exception:
            versions[t] = "not installed"
    res: dict = {
        "env": {
            "platform": f"{platform.system()} {platform.machine()}",
            "python": platform.python_version(),
            "network": os.environ.get("BENCH_NETWORK", "python-level guard only"),
            "versions": versions,
        }
    }
    with net.installed():
        bad = selfcheck(net)
        if bad:
            print(
                "SELF-CHECK FAILED -- the table would mean nothing:",
                *bad,
                sep="\n  ",
                file=sys.stderr,
            )
            return 1
        print("self-checks passed", file=sys.stderr)
        work = _SCRATCH / "work"
        work.mkdir()
        res["pdf"] = run_pdf(
            net, build_pdfs(work), repeats=int(os.environ.get("BENCH_REPEATS", "5"))
        )
        print("A done", file=sys.stderr)
        res["url"] = run_url(net)
        print("B done", file=sys.stderr)
        from image_tasks import run_images

        res["images"] = run_images(work / "images")
        print("C done", file=sys.stderr)
        from provenance_task import run_provenance

        with net.as_tool("c2pa / figcite embed"):
            res["provenance"] = run_provenance(work / "prov")
        print("D done", file=sys.stderr)

    tools = sorted({c.tool for c in net.calls} | {t for t, _ in net.blocked_hosts})
    res["network"] = {
        t: {"answered": net.answered_for(t), "refused": net.hosts_for(t)}
        for t in tools
        if t != "selfcheck"
    }
    OUT.mkdir(exist_ok=True)
    (OUT / "results.json").write_text(json.dumps(res, indent=1, sort_keys=True, default=str) + "\n")
    (OUT / "summary.md").write_text(render(res))
    print(f"wrote {OUT / 'summary.md'} and results.json", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
