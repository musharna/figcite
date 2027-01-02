# figcite against the closest alternatives

Run on 2026-12-12 with figcite 0.2.2. To reproduce, from a checkout:

```bash
bash bench/run.sh      # ~90 s; needs uv; writes bench/results/summary.md and results.json
```

It builds `bench/.venv` (Python 3.14, because pydfdoi 0.1.4 requires it) with
the competitors pinned in `bench/requirements.txt`, and installs figcite from
the checkout with its dependencies held to the `uv.lock` versions. The run
happens inside an empty network namespace (`unshare -rn`, checked to be offline
before it starts). Every registry answer comes from one mock, `bench/mocknet.py`,
which all tools share. Nothing in it opens PowerPoint or any other GUI program.
The per-case tables are in [`bench/results/summary.md`](../bench/results/summary.md),
and every raw answer is in `bench/results/results.json`.

## Summary

No other tool covers figcite's whole job: keeping a figure's source attached
from capture to a credits slide. A search of PyPI, GitHub and the web found
tools for single steps of it, so each step was benchmarked against those tools.

- **DOI of a PDF.** pdf2doi got more right (10 of 15) than figcite (9 of 15).
  It reads a custom `/doi` metadata key and searches past page 2, and figcite
  does neither. pydfdoi was the only tool that rejoined a DOI broken across two
  lines. All three tools reported a DOI from the reference list as the
  document's own DOI (p15). That is the error that matters most here, because
  figcite files a DOI read from a PDF as *confirmed*. (Fixed since this run:
  figcite still reports that DOI, but no longer as the document's own.) figcite
  is the only tool that read a DOI stored only in the XMP metadata (p03).
- **DOI of a web address.** figcite got the most right (19 of 24) and gave no
  wrong answers. It is the only tool tested that turns Elsevier/Cell PIIs,
  PubMed IDs and PMC IDs into DOIs. It rejected a valid DataCite DOI (Zenodo)
  that metapub, citation-url and a plain regex all accepted, because figcite
  checks every DOI against CrossRef only. citation-url was the only tool that
  read old-style bioRxiv addresses. metapub and citation-url each produced
  wrong DOIs on common publisher URLs, and metapub read the date in an old
  bioRxiv address as a volume, issue and page.
- **Recognising a figure after export.** On re-encoding, rescaling and PDF
  export, figcite's dhash and imagehash's dhash/phash agree, with no wrong
  answers. imagehash matched one image that figcite refused by design: a page
  scan whose hash carries no information. On crops, slide margins and rotation,
  figcite's ORB fallback recovered the most (195 of 229) with no wrong answers.
  imagehash's crop-resistant hash recovered mirrored images, which no figcite
  matcher does, but it named the wrong figure 29 times.
- **Embedded source record.** figcite's PNG chunks and a C2PA manifest behave
  the same way. Both survive a file copy and insertion into a .pptx, and both
  are lost on any re-encode. C2PA detects a record copied onto a different
  image (5 of 5 marked Invalid). figcite's audit accepts such a record with no
  warning.

## What was compared

| Tool | Version | What it is | Tasks |
|---|---|---|---|
| figcite | 0.2.2 (this checkout) | the tool under test | A, B, C, D |
| [pdf2doi](https://pypi.org/project/pdf2doi/) | 1.7 | library/CLI: DOI or arXiv ID of a paper PDF | A |
| [pydfdoi](https://pypi.org/project/pydfdoi/) | 0.1.4 | library/CLI: DOI from PDF metadata or text, then CrossRef | A, B (its DOI regex, as a baseline) |
| [metapub](https://pypi.org/project/metapub/) | 0.7.5 | PubMed toolkit; `urlreverse` maps publisher URLs to DOIs | B |
| [citation-url](https://pypi.org/project/citation-url/) | 0.2.2 | parses publisher URLs into DOI / PubMed / PMC / arXiv ids | B |
| [imagehash](https://pypi.org/project/ImageHash/) | 4.3.2 | perceptual hashes, including a crop-resistant hash | C |
| [c2pa-python](https://pypi.org/project/c2pa-python/) | 0.39.1 | CAI/C2PA Content Credentials: signed provenance in the file | D |

### Found but not run

| Tool | Why it was not run |
|---|---|
| SlideCite (Google Slides add-on) | Runs only inside Google Slides, with a Google account. It is not a library or a CLI. |
| CitePoint (Zotero add-in for PowerPoint) | Needs Windows and a running PowerPoint, and this benchmark does not open PowerPoint. |
| Microsoft "accessibility-pass" agent skill (alt-text check) | Its script lives in a GitHub repository outside the one this session may read. From its description it checks whether alt text exists, not where a figure came from. |
| imagededup | `imagededup.methods` imports its torch-based CNN module unconditionally, even for the hash methods. The PyPI torch wheel for Linux pulls several GB of CUDA libraries, and the CPU-only index is not reachable from this environment. Its results are not guessed here. |
| pdf2doi's Google-search methods | They need live search, so they were turned off (`websearch=False`). |
| metapub `UrlReverse` (PubMed lookups) | Needs live NCBI efetch. Only its URL-parsing layer, `get_article_info_from_url`, was run. In 0.7.5's source the PMID-to-DOI step is commented out (`#self.doi = pmid2doi(self.pmid)`). That comes from reading the code; it was not executed. |

## Method

**One input set, one answer key, one network.** Every tool gets the same files
and addresses (`bench/cases.py`, `bench/image_tasks.py`). Each known answer is
labelled with where it comes from:

- *repo-live*: verified against the real registry by figcite's own live tests.
  The project under test wrote these, so a bias toward its own reading is
  possible.
- *url-text*: the DOI is spelled out in the address.
- *convention*: a publisher's documented address-to-DOI rule.
- *built*: the input was generated here.

**The mock** answers CrossRef `/works/{doi}`, CrossRef alternative-id (PII), doi.org,
NCBI esummary and the PMC id converter, all from one registry. CrossRef knows
only CrossRef DOIs. doi.org also knows the two DataCite DOIs. Publisher pages
and search engines are refused. When a tool missed after trying such a fetch,
the case is marked "wanted live fetch": the result of that fetch is not known,
so the case is not counted as a capability the tool lacks.

**Scoring.** *ok* means the right DOI, or nothing where there is no DOI. *wrong*
means any other DOI, including a DOI where there should be none. A wrong
answer is worse than a miss, because a wrong DOI is what ends up on a slide.
*other id only* means the tool returned the right PMID, PMCID or arXiv id
where a DOI was asked for. A non-DOI id that differs from the answer key, or
one returned where the key has none, counts as wrong, the same as a DOI.

**Inputs.**

- *PDFs* (15): fourteen were generated with PyMuPDF and pypdf to reproduce
  layouts seen in real papers. The fifteenth is the repo's
  `demo/affinity-board-export.pdf`. No real paper PDFs were reachable from this
  environment, so real-world text extraction quirks beyond those built in here
  were not tested.
- *Web addresses* (24): 13 come from figcite's own tests and 11 are public
  address patterns.
- *Images*: the repo's real figure `demo/capsicum-traits.png` and its real crop
  `docs/img/whereis-query.png`, 18 sample images bundled in the
  scikit-image wheel, and 10 chart-style figures drawn in one house style.
  The `skimage.data` docstrings mark 16 of the 18 as public domain or CC0;
  `page` and `moon` state no licence. They are read locally and not
  committed here.
  The charts stand in for near-duplicate plots, the case where a matcher is
  most likely to name the wrong figure.

**Controls.** Before any task runs, `run_bench.py` checks itself. The scorer
must score planted wrong answers as wrong. The mock must refuse an unregistered
DOI, a DataCite DOI at CrossRef, and an unknown host. A raw socket must fail.
Each of these checks was run against a deliberately broken harness (a mock
that answers everything, a scorer that accepts any DOI) and failed as it
should. `run.sh` also refuses to start if its network namespace can resolve
a host.

**Speed** is local work only. The mock answers instantly, and figcite's
1.05 s spacing between CrossRef calls is switched off for the run
(`FIGCITE_CROSSREF_MIN_INTERVAL=0`). In real use that spacing dominates figcite's
time per looked-up URL; pdf2doi, pydfdoi and metapub have no equivalent
(from reading their code). PDF timings are the median of 5 runs per file;
URL and image timings come from one pass. Absolute numbers depend on the host.

## Results

### A. DOI of a PDF (15 files)

| Tool | ok | wrong | missed | other id only | median ms/file |
|---|---:|---:|---:|---:|---:|
| figcite | 9 | 3 | 3 | 0 | 0.8 |
| figcite + its CrossRef check (what `figcite grab` files) | 8 | 2 | 5 | 0 | |
| pdf2doi | 10 | 2 | 3 | 0 | 0.7 |
| pdf2doi + its doi.org check | 10 | 1 | 4 | 0 | |
| pydfdoi | 8 | 5 | 2 | 0 | 0.7 |
| pydfdoi + its CrossRef check | 7 | 3 | 5 | 0 | |

Where the competitors win:

- **p02, `/doi` Info key**: pdf2doi and pydfdoi read it. figcite reads only the
  standard metadata fields PyMuPDF exposes, so it misses.
- **p05, DOI broken across a line**: pydfdoi rejoins it. figcite and pdf2doi
  return the truncated `10.1016/j.celrep`. figcite's CrossRef check rejects
  that, so nothing wrong is filed and the result is a miss.
- **p06, DOI on page 3**: pdf2doi scans every page and pydfdoi scans three.
  figcite scans two by design.
- **p07, a DOI cited in parentheses with no DOI of the document's own**: pdf2doi
  correctly returns nothing. This is an accident of its parser, which does not
  recognise a DOI followed by `),`. Given the same cited DOI as a plain
  reference-list line (p15), pdf2doi reports it too.
- **p12, a DataCite DOI**: every tool reads it. figcite's and pydfdoi's
  CrossRef checks then reject it. pdf2doi's doi.org check accepts it.

Where figcite wins: it reads a DOI from `/Subject` (p01; pydfdoi returns the
cited DOI instead), it reads a DOI stored only in XMP (`prism:doi`, p03), it
keeps a SICI DOI intact (p09), and it drops trailing punctuation (p10; pydfdoi
appends the next line).

No tool read a DOI that exists only as pixels in a scanned page (p13). pdf2doi's arXiv support could not be shown offline: with
validation off it raises internally
(`AttributeError: 'bool' object has no attribute 'keys'`) and returns nothing,
and with validation on it needs export.arxiv.org.

### B. DOI of a web address (24 addresses)

| Tool | ok | wrong | missed | other id only | checks before answering | median ms/URL |
|---|---:|---:|---:|---:|---|---:|
| figcite | 19 | 0 | 5 | 0 | every answer (CrossRef) | 0.48 |
| figcite, URL text only (no lookups) | 15 | 0 | 9 | 0 | no | 0.01 |
| metapub | 13 | 3 | 7 | 1 | some publishers (doi.org) | 0.11 |
| citation-url | 7 | 3 | 13 | 1 | no | 0.20 |
| plain DOI regex (pydfdoi's, on the decoded URL) | 12 | 3 | 9 | 0 | no | 0.02 |

Where the competitors win:

- **u23, a Zenodo DOI** (DataCite): metapub, citation-url and the regex return
  it. figcite rejects it because CrossRef does not hold it.
- **u14, the old bioRxiv path** `content/early/…/174094`: only citation-url
  derives `10.1101/174094`. metapub reads the date in the path as volume
  2017, issue 08, page 09 and returns that, which is scored wrong.
- **u17, a percent-encoded DOI in the query string** (`id=10.1371%2F…`): only
  the regex baseline finds it, and only because the benchmark decodes the URL
  before applying it. figcite's URL regex runs before decoding, so it then
  tries the page.
- **u24, arXiv**: citation-url returns the arXiv id. No tool produced the arXiv
  DataCite DOI.

For u14, u15, u17 and u24 figcite tried to read the page's `citation_doi` tag,
which the mock refused. Whether the real pages would have answered was not
tested.

Where figcite wins: u07–u11, where the URL carries a PII, PMID or PMCID rather
than a DOI. figcite resolves those through CrossRef and NCBI. metapub returned
a PMCID for u11, and for u08 it returned the PII-shaped `10.1016/S1674-2052(18)30156-4`
without checking it. metapub turned a current Nature address (u06) into
`10.1038/s.4159.8`; its Nature rule carries a `TODO: check validity` and
predates `s41598-…` article ids. citation-url kept path segments inside the
DOI on Springer and Taylor & Francis addresses (u03, u20, u21).

### C. Which registered figure is this? (17 registered, 12 unregistered)

Cell = correct answers / queries. **!n** = n wrong answers, i.e. a figure
credited to the wrong source.

| Handling | figcite dhash | figcite whereis (dhash+ORB) | imagehash dhash ≤6 | imagehash dhash ≤10 | imagehash phash ≤10 | imagehash whash ≤10 | imagehash crop_resistant |
|---|---:|---:|---:|---:|---:|---:|---:|
| re-saved PNG | 16/17 | 17/17 | 17/17 | 17/17 | 17/17 | 17/17 | 17/17 |
| downscaled 50% | 16/17 | 17/17 | 17/17 | 17/17 | 17/17 | 17/17 | 17/17 |
| thumbnail 160px wide | 15/17 | 16/17 | 17/17 | 17/17 | 17/17 | 17/17 | 17/17 |
| JPEG q75 | 16/17 | 17/17 | 17/17 | 17/17 | 17/17 | 17/17 | 17/17 |
| JPEG q30 | 16/17 | 17/17 | 17/17 | 17/17 | 17/17 | 17/17 | 17/17 |
| CMYK round trip | 16/17 | 17/17 | 17/17 | 17/17 | 17/17 | 17/17 | 17/17 |
| PDF export, re-rasterised 96dpi | 16/17 | 17/17 | 17/17 | 17/17 | 17/17 | 17/17 | 17/17 |
| snip with 12% slide margin | 0/17 | 11/17 | 0/17 | 0/17 | 0/17 | 1/17 **!1** | 12/17 **!3** |
| crop 10% each edge | 0/17 | 14/17 | 1/17 | 2/17 | 0/17 | 6/17 | 14/17 **!3** |
| centre panel (middle 50%) | 0/17 | 13/17 | 0/17 | 0/17 | 0/17 | 2/17 **!1** | 5/17 **!7** |
| rotated 90° | 0/17 | 14/17 | 0/17 | 0/17 **!1** | 0/17 | 0/17 **!1** | 3/17 **!6** |
| mirrored | 0/17 | 0/17 | 0/17 | 0/17 | 0/17 | 0/17 | 5/17 **!4** |
| real crop from the repo | 0/1 | 1/1 | 0/1 | 0/1 | 0/1 | 0/1 | 1/1 |
| unregistered image | 12/12 | 12/12 | 12/12 | 12/12 | 12/12 | 9/12 **!3** | 9/12 **!3** |
| unregistered, JPEG q75 | 12/12 | 12/12 | 12/12 | 12/12 | 12/12 | 9/12 **!3** | 9/12 **!3** |
| **total correct / wrong** | **135 / 0** | **195 / 0** | **144 / 0** | **145 / 1** | **143 / 0** | **146 / 9** | **177 / 29** |
| index ms (whole corpus) | 128 | 426 | 128 | 130 | 1885 | 556 | 3349 |
| median ms/query | 2.7 | 10.7 | 2.9 | 2.8 | 3.8 | 10.1 | 177.5 |

Index time is one measurement per run, so it is noisier than the per-query
medians: across five runs on the same host, the whash index took about 340 ms
in three and about 1.9 s in two.

The imagehash thresholds were not tuned on this data. 10 is imagededup's
documented default for hash methods, 6 is figcite's own dhash threshold, and
crop_resistant uses the library's default `matches()` test.

figcite's dhash is the same algorithm as imagehash's. The one difference is
`skimage:page.png`, a scanned text page with a smooth brightness gradient. Its
hash has every bit equal, and figcite refuses to compare such hashes, because
two featureless images would hash the same. imagehash compared it and was
right every time.

ORB recovers crops, margins and 90° rotations without a wrong answer. No
figcite matcher recovers a mirrored figure. imagehash's crop-resistant hash
recovered 5 of the 17 mirrored figures, and across the whole set it gave 29
wrong answers, among them 3 of the 12 unregistered images credited to a
registered source.

### D. Does the embedded source record survive? (5 figures)

| Handling | figcite (PNG text chunks, read by `figcite audit`) | c2pa-python (signed manifest) |
|---|---|---|
| file copied unchanged | 5/5 | 5/5 |
| inserted into .pptx (python-pptx), saved, extracted | 5/5 | 5/5 |
| re-saved as PNG (pixels re-encoded) | 0/5 | 0/5 |
| JPEG q90 | 0/5 | 0/5 |
| downscaled 50% | 0/5 | 0/5 |
| PDF export, re-rasterised 96dpi | 0/5 | 0/5 |
| record copied onto a different image | 5/5 report the donor's DOI, none flagged | 5/5 report it, **5/5 marked Invalid** |
| median ms to embed | 81 (also writes a sidecar) | 52 (signs) |

The two embedded layers behave the same until a record is moved onto pixels it
does not describe. C2PA's hash binding catches that. figcite's audit
(`deck.match_picture`) accepts the embedded record without comparing it to the
image. After re-encoding, figcite falls back to its manifest's perceptual hash,
which is Task C. C2PA defines soft bindings (watermarks, fingerprints) for that
situation. None was configured here, so recovery through one was not tested. The C2PA certificate was generated for the run, so its
state reads "Valid … signingCredential.untrusted".

## What each tool can and cannot do

"yes" and "no" are measured in this run, with the case named. "doc" means it
is stated in the tool's own documentation and was not measured here.

| Capability | figcite | pdf2doi | pydfdoi | metapub | citation-url | imagehash | c2pa |
|---|---|---|---|---|---|---|---|
| DOI from PDF standard metadata | yes (p01) | yes (p01) | no (p01) | – | – | – | – |
| DOI from a custom `/doi` key | no (p02) | yes | yes | – | – | – | – |
| DOI from XMP | yes (p03) | no | no | – | – | – | – |
| DOI broken across lines | no (p05; the check rejects the stub) | no | yes | – | – | – | – |
| DOI beyond page 2 | no (p06, by design) | yes | yes (3 pages) | – | – | – | – |
| tells a cited DOI from its own | no (p15; since fixed) | no (p15) | no (p15) | – | – | – | – |
| arXiv id | no | doc (failed offline) | no | no | yes (u24) | – | – |
| DOI in the address | yes | – | – | yes | some publishers | – | – |
| PII / PMID / PMCID to DOI | yes (u07–u11) | – | – | no (returns PMCID) | no | – | – |
| accepts DataCite DOIs | no (u23, p12) | yes (p12) | no after its check (p12) | yes (u23) | yes (u23) | – | – |
| checks a DOI exists before answering | yes (CrossRef) | yes (doi.org) | yes (CrossRef) | sometimes | no | – | – |
| recognises a re-encoded / rescaled figure | yes | – | – | – | – | yes | – |
| recognises a cropped / margined / rotated figure | yes (ORB) | – | – | – | – | crop_resistant, with wrong answers | – |
| recognises a mirrored figure | no | – | – | – | – | crop_resistant 5/17, with wrong answers | – |
| embedded record survives copy and .pptx insert | yes | – | – | – | – | – | yes |
| embedded record survives re-encoding | no | – | – | – | – | – | no |
| detects a record moved onto other pixels | no | – | – | – | – | – | yes |
| signed / tamper-evident record | no | – | – | – | – | – | yes |
| deck audit, alt text, captions, credits slide | yes (doc; not benchmarked: nothing to compare against) | – | – | – | – | – | – |

## Limits of this benchmark

- The PDFs are generated, not real papers. Real extraction trouble that is not
  built into the cases, such as ligatures, two-column order or odd encodings,
  was not tested.
- The answer key for 13 of the 24 addresses comes from figcite's own live
  tests.
- Registry behaviour is modelled, not observed. The mock assumes CrossRef
  holds no DataCite DOIs and that a PII-shaped DOI such as
  `10.1016/S1674-2052(18)30156-4` is not registered for current Elsevier
  articles.
- No publisher page was fetched, so `citation_doi` scraping (figcite) and page
  scraping (metapub) are untested.
- Speed covers local work on small inputs, not network latency.
- Each tool ran once per input, except the PDF timings. The correctness
  columns were identical across all five full runs made while writing this.
- figcite ran on Python 3.14, which is outside the 3.11–3.13 listed in its
  classifiers. pydfdoi needs 3.14 and every tool shares one environment.
  No failure was attributable to the Python version.
