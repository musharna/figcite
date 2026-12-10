"""`service.confirm`, compared whole, on every route it takes.

Issue #19: the nightly mutation run left 40 of `confirm`'s mutants alive (38
in a local run of mutmut 3.8.1 on master). Confirming a staged capture files
it, and everything that produces is observable: the `ConfirmResult`, the
record in the manifest, the sidecar and the PNG, the library and staging
folders, and what CrossRef was asked. The tests that reached `confirm`
checked properties of that (`rec.doi`, `confirmed is True`, `pytest.raises`
with no message), and four things went unread:

- `source_detail`, which nothing compared, so a key could be respelt or a
  value dropped. Its `clipboard_capture` is how the watcher finds a capture's
  library file when the same image is copied again
  (`clipboard._filed_copy_of` reads every sidecar's), and the inference's
  kind and evidence are the record of how the source was found.
- The text of three refusals: an unknown ref, a guessed DOI, and nothing to
  confirm with. Both front ends show that text to the user, the CLI with its
  flag names in place of the keywords.
- `out=` and `note`'s default. Nothing passed `out`, so dropping it filed
  into the library instead, and a default note of "XXXX" passed as well.
- A filed capture confirmed through `confirm` with a citation, a note or an
  upstream source. Those reached `_confirm_filed` only in tests that called
  it directly, so dropping them on the way through went unseen.

So each test here compares the whole of it. Replaced: `crossref.fetch_work`
(the network: `record_from_doi` runs for real around it) and the clock.
Staging, the store, the library, the PNG embedding and the clean-up all run
for real, and one route has its `.pending.json` written by the real
`clipboard.enrich`.
"""

from __future__ import annotations

import copy
import json
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from figcite import _actions, clipboard, crossref, service, store
from figcite.provenance import Record, dhash_bytes, read_embedded, sha256_bytes

# `now_stamps`, as `record_for` and `record_from_doi` both call it, and the
# stamp `_actions.library_dest` cuts from LOCAL for the library file's name.
UTC = "2026-12-10T15:04:05+00:00"
LOCAL = "2026-12-10T10:04:05-05:00"
STAMP = "20261210T100405"

# What the PowerShell watcher writes to <capture>.capture.json.
CAPTURE = {
    "png": r"C:\Users\me\.figcite\staging\clip-20261210-100359-0A1B2C3D.png",
    "title": "Leaf venation in Capsicum - Mozilla Firefox",
    "process": "firefox",
    "process_path": r"C:\Program Files\Mozilla Firefox\firefox.exe",
    "captured_local": "2026-12-10T10:03:59.1234567-05:00",
    "width": 64,
    "height": 48,
}
CLIP = "clip-20261210-100359-0A1B2C3D"
REF = f"staged:{CLIP}.png"

# --- two works CrossRef knows: the "message" of /works/<doi> for each, and
# the fields `record_from_doi` builds from it.

DOI = "10.5555/capsicum.2025.07"
WORK = {
    "DOI": DOI,
    "type": "journal-article",
    "title": ["Leaf venation in Capsicum"],
    "container-title": ["Journal of Improbable Botany"],
    "volume": "12",
    "page": "100-112",
    "author": [
        {"given": "Ada", "family": "Okafor", "sequence": "first"},
        {"given": "Bo", "family": "Lindqvist", "sequence": "additional"},
        {"given": "Chen", "family": "Mbeki", "sequence": "additional"},
    ],
    "issued": {"date-parts": [[2025, 3, 14]]},
    "license": [{"URL": "http://creativecommons.org/licenses/by/4.0/"}],
}
FROM_WORK = {
    "doi": DOI,
    "url": f"https://doi.org/{DOI}",
    "citation": (
        "Okafor, Ada et al. (2025). Leaf venation in Capsicum. "
        "Journal of Improbable Botany 12: 100-112."
    ),
    "short_cite": "Okafor et al. 2025",
    "authors": ["Okafor, Ada", "Lindqvist, Bo", "Mbeki, Chen"],
    "year": 2025,
    "title": "Leaf venation in Capsicum",
    "container": "Journal of Improbable Botany",
    "license_url": "http://creativecommons.org/licenses/by/4.0/",
    "reuse": "reuse-ok-attribution-required",
}
DOI_FILE = f"10.5555-capsicum.2025.07--{STAMP}.png"

GUESS = "10.5555/badger.2019"
GUESS_WORK = {
    "DOI": GUESS,
    "type": "journal-article",
    "title": ["Badgers in orbit: a review"],
    "container-title": ["Annals of Improbable Reviews"],
    "author": [{"given": "Yui", "family": "Tanaka", "sequence": "first"}],
    "issued": {"date-parts": [[2019]]},
}
FROM_GUESS_WORK = {
    "doi": GUESS,
    "url": f"https://doi.org/{GUESS}",
    "citation": "Tanaka, Yui (2019). Badgers in orbit: a review. Annals of Improbable Reviews.",
    "short_cite": "Tanaka 2019",
    "authors": ["Tanaka, Yui"],
    "year": 2019,
    "title": "Badgers in orbit: a review",
    "container": "Annals of Improbable Reviews",
    "license_url": None,
    "reuse": "unknown-ask-publisher",
}
GUESS_FILE = f"10.5555-badger.2019--{STAMP}.png"

WORKS = {DOI: WORK, GUESS: GUESS_WORK}

CITE = "Band et al. 2014, Fig. 3"
CITE_FILE = f"Band-et-al.-2014-Fig.-3--{STAMP}.png"
OWN_FILE = f"This-work--{STAMP}.png"

# --- what `enrich` can leave in a .pending.json: `infer_source`'s answer

GROUNDED = {
    "kind": "clipboard-from-web",
    "doi": DOI,
    "doi_evidence": (
        f"exact-title in Firefox history -> https://example.org/doi/{DOI} "
        "-> DOI from the URL itself (verified in CrossRef)"
    ),
    "candidates": [],
    "pdf": None,
    "url": f"https://example.org/doi/{DOI}",
    "grounded": True,
    "error": None,
}
# A nearest-visit guess, and two CrossRef candidates for a human to pick from.
GUESSED = {
    "kind": "clipboard-from-web",
    "doi": GUESS,
    "doi_evidence": "nearest Firefox visit to the capture -- confirm before citing",
    "candidates": [
        {
            "doi": GUESS,
            "score": 22.7,
            "title": "Badgers in orbit: a review",
            "year": 2019,
            "container": "Annals of Improbable Reviews",
            "type": "journal-article",
            "source": "crossref",
        },
        {
            "doi": DOI,
            "score": 41.2,
            "title": "Leaf venation in Capsicum",
            "year": 2025,
            "container": "Journal of Improbable Botany",
            "type": "journal-article",
            "source": "crossref",
        },
    ],
    "pdf": None,
    "url": "https://example.org/capsicum",
    "grounded": False,
    "error": None,
}
NOTHING = {
    "kind": "clipboard-from-pdf",
    "doi": None,
    "doi_evidence": "window title named 'capsicum.pdf' but no such file was found on disk",
    "candidates": [],
    "pdf": None,
    "url": None,
    "grounded": False,
    "error": "CrossRef search failed: 503 Service Unavailable",
}

# Another capture waiting in staging. Confirming one capture must remove that
# capture's three files and nothing else.
BYSTANDER = "clip-20261210-100800-BBBBBBBB"


def detail(inference):
    """The `source_detail` a staged capture's inference turns into."""
    return {
        "clipboard_capture": CAPTURE,
        "inference_kind": inference["kind"],
        "doi_evidence": inference["doi_evidence"],
    }


def enriched(inference):
    return {"capture": CAPTURE, "inference": inference}


def stage(staging, name, fields, *, shade):
    """Leave a capture in staging the way the watcher does.

    The PNG and its .capture.json always; the .pending.json `enrich` writes,
    holding {"png": ..., **fields}, unless `fields` is None (never enriched).
    `shade` keeps two captures' pixels, and so their records, apart.
    """
    png = staging / f"{name}.png"
    Image.new("RGB", (64, 48), (shade, 90, 140)).save(png)
    (staging / f"{name}.capture.json").write_text(json.dumps(CAPTURE), encoding="utf-8")
    if fields is not None:
        (staging / f"{name}.pending.json").write_text(
            json.dumps({"png": str(png), **fields}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return png


def contents(folder: Path) -> dict:
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())} if folder.exists() else {}


def state(world):
    """Everything a confirm can change, to show a refusal changed none of it."""
    manifest = store.MANIFEST.read_text(encoding="utf-8") if store.MANIFEST.exists() else None
    return contents(world.staging), manifest, contents(store.LIBRARY)


def filed_as(dest: Path, **fields) -> Record:
    """The record a confirmed staged capture carries, filed at `dest`.

    Only what the route decides is passed in: every one of them is a
    clipboard record, stamped at UTC/LOCAL, confirmed, and named by the hash
    of the bytes it was filed as.
    """
    blob = dest.read_bytes()
    return Record(
        sha256=sha256_bytes(blob),
        dhash=dhash_bytes(blob),
        source_kind="clipboard",
        captured_utc=UTC,
        captured_local=LOCAL,
        confirmed=True,
        **fields,
    )


def assert_filed(world, res, dest: Path, *, asked, staging_left, **fields):
    """`res` filed exactly `fields` at `dest`, and the disk agrees everywhere."""
    assert res.path == dest
    assert dest.is_file(), f"nothing was filed at {dest}"
    expected = filed_as(dest, **fields)
    # Field by field first, so that a failure names the field.
    assert asdict(res.record) == asdict(expected)
    assert res == service.ConfirmResult(record=expected, path=dest)
    assert store.all_records() == {expected.sha256: expected}
    sidecar = Path(f"{dest}.figcite.json")
    assert json.loads(sidecar.read_text(encoding="utf-8")) == asdict(expected)
    assert read_embedded(dest.read_bytes()) == expected
    assert world.asked == asked
    assert contents(world.staging) == staging_left


@pytest.fixture
def world(tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir()
    # The real `staging_dirs`: the override is the documented way to give a
    # process its own queue.
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(staging))
    for module in (_actions, crossref):
        monkeypatch.setattr(module, "now_stamps", lambda: (UTC, LOCAL))
    asked: list[str] = []

    def fetch_work(doi, *, use_cache=True):
        asked.append(doi)
        return copy.deepcopy(WORKS.get(doi))

    monkeypatch.setattr(crossref, "fetch_work", fetch_work)
    stage(staging, BYSTANDER, enriched(NOTHING), shade=200)
    return SimpleNamespace(staging=staging, asked=asked, bystander=contents(staging))


def in_library(name: str) -> Path:
    return store.LIBRARY / name


# ------------------------------------------------------------------ routes


def test_no_selector_files_a_grounded_capture_under_its_own_doi(world, monkeypatch):
    """`figcite confirm 0` on a grounded capture: the DOI `enrich` grounded.

    The .pending.json here is written by the real `enrich`, with only
    `infer_source` answered, so this route also checks that `confirm` reads
    the file the watcher's side writes.
    """
    png = stage(world.staging, CLIP, None, shade=10)
    seen = []

    def infer_source(capture):
        seen.append(capture)
        return copy.deepcopy(GROUNDED)

    monkeypatch.setattr(clipboard, "infer_source", infer_source)
    clipboard.enrich(png)
    assert seen == [CAPTURE]

    res = service.confirm(REF)

    assert_filed(
        world,
        res,
        in_library(DOI_FILE),
        **FROM_WORK,
        source_detail=detail(GROUNDED),
        asked=[DOI],
        staging_left=world.bystander,
    )


def test_a_typed_doi_is_filed_with_its_note_and_upstream_source(world):
    """`--doi`, `--note` and `--adapted-from` together, over an ungrounded guess.

    The guess (GUESS) is not what gets filed: the typed DOI is. The upstream
    DOI is normalised; the note is kept as typed.
    """
    stage(world.staging, CLIP, enriched(GUESSED), shade=20)

    res = service.confirm(
        REF,
        doi=DOI,
        note="panel B only, recoloured",
        adapted_from="https://doi.org/10.5555/upstream.2020",
    )

    assert_filed(
        world,
        res,
        in_library(DOI_FILE),
        **FROM_WORK,
        adapted_from="10.5555/upstream.2020",
        note="panel B only, recoloured",
        source_detail=detail(GUESSED),
        asked=[DOI],
        staging_left=world.bystander,
    )


def test_a_picked_candidate_is_filed_under_that_candidate_s_doi(world):
    stage(world.staging, CLIP, enriched(GUESSED), shade=30)

    res = service.confirm(REF, pick=1)

    assert_filed(
        world,
        res,
        in_library(DOI_FILE),
        **FROM_WORK,
        source_detail=detail(GUESSED),
        asked=[DOI],
        staging_left=world.bystander,
    )


def test_a_typed_citation_is_filed_without_asking_crossref(world):
    stage(world.staging, CLIP, enriched(NOTHING), shade=40)

    res = service.confirm(REF, cite=CITE)

    assert_filed(
        world,
        res,
        in_library(CITE_FILE),
        citation=CITE,
        short_cite=CITE,
        source_detail=detail(NOTHING),
        asked=[],
        staging_left=world.bystander,
    )


def test_own_work_is_filed_as_this_work(world):
    stage(world.staging, CLIP, enriched(NOTHING), shade=50)

    res = service.confirm(REF, own_work=True)

    assert_filed(
        world,
        res,
        in_library(OWN_FILE),
        citation="This work",
        short_cite="This work",
        source_detail=detail(NOTHING),
        asked=[],
        staging_left=world.bystander,
    )


def test_a_capture_the_watcher_never_enriched_is_filed_with_what_staging_knows(world):
    """A PNG with no .pending.json: the watcher died before `enrich` ran.

    `list_pending` stands in an inference of {"kind": "unenriched"} and an
    empty capture, so the evidence is the empty default, not null.
    """
    stage(world.staging, CLIP, None, shade=60)

    res = service.confirm(REF, cite=CITE)

    assert_filed(
        world,
        res,
        in_library(CITE_FILE),
        citation=CITE,
        short_cite=CITE,
        source_detail={
            "clipboard_capture": {},
            "inference_kind": "unenriched",
            "doi_evidence": "",
        },
        asked=[],
        staging_left=world.bystander,
    )


def test_a_pending_entry_naming_only_its_png_is_filed_with_empty_context(world):
    """No `capture` and no `inference`: each part of the context is empty, not null.

    `enrich` writes both keys, and has since figcite 0.1.0, so this entry
    comes from somewhere else, such as a hand edit. Null is not harmless
    here: when the same image is copied again, `clipboard._filed_copy_of`
    calls `.get` on every library sidecar's `clipboard_capture` outside its
    `try`, so a null one raises out of the watcher's re-copy branch.
    """
    stage(world.staging, CLIP, {}, shade=70)

    res = service.confirm(REF, cite=CITE)

    assert_filed(
        world,
        res,
        in_library(CITE_FILE),
        citation=CITE,
        short_cite=CITE,
        source_detail={"clipboard_capture": {}, "inference_kind": "", "doi_evidence": ""},
        asked=[],
        staging_left=world.bystander,
    )


def test_out_files_the_tagged_image_where_the_caller_asked(world, tmp_path):
    """`figcite confirm 0 -o <path>`: the tagged file lands there, not in the library."""
    stage(world.staging, CLIP, enriched(NOTHING), shade=80)
    out = tmp_path / "deck" / "figure-3.png"
    out.parent.mkdir()

    res = service.confirm(REF, cite=CITE, out=str(out))

    assert_filed(
        world,
        res,
        out,
        citation=CITE,
        short_cite=CITE,
        source_detail=detail(NOTHING),
        asked=[],
        staging_left=world.bystander,
    )
    assert contents(out.parent).keys() == {"figure-3.png", "figure-3.png.figcite.json"}
    assert contents(store.LIBRARY) == {}


def test_out_naming_the_capture_itself_tags_it_in_place_and_keeps_it(world):
    """The one case where the clean-up must leave the PNG: it is the output.

    Its two JSON files go, as on every route; the tagged PNG and its sidecar
    stay where the caller put them.
    """
    png = stage(world.staging, CLIP, enriched(NOTHING), shade=90)
    sidecar = Path(f"{png}.figcite.json")

    res = service.confirm(REF, cite=CITE, out=str(png))

    assert png.is_file(), "the clean-up deleted the file it had just tagged"
    assert_filed(
        world,
        res,
        png,
        citation=CITE,
        short_cite=CITE,
        source_detail=detail(NOTHING),
        asked=[],
        staging_left={
            **world.bystander,
            png.name: png.read_bytes(),
            sidecar.name: sidecar.read_bytes(),
        },
    )
    assert contents(store.LIBRARY) == {}


def test_a_filed_capture_is_confirmed_with_everything_confirm_was_given(world):
    """A `filed:` ref goes to `_confirm_filed` with the citation, note and upstream source.

    The bytes are already in the library, so the manifest gains a confirmed
    record under the same hash and capture time, and nothing is written to
    the library or touched in staging.
    """
    trail = Record(
        sha256="5f" * 32,
        dhash="0f1e2d3c4b5a6978",
        source_kind="clipboard",
        source_detail=detail(NOTHING),
        captured_utc="2026-12-10T15:03:59+00:00",
        captured_local="2026-12-10T10:03:59-05:00",
        confirmed=False,
        note=NOTHING["doi_evidence"],
    )
    store.put(trail)

    res = service.confirm(
        f"filed:{trail.sha256}",
        cite=CITE,
        note="panel B only, recoloured",
        adapted_from="doi:10.5555/upstream.2020",
    )

    expected = Record(
        sha256=trail.sha256,
        dhash=trail.dhash,
        citation=CITE,
        short_cite=CITE,
        adapted_from="10.5555/upstream.2020",
        source_kind="clipboard",
        source_detail=detail(NOTHING),
        captured_utc=trail.captured_utc,
        captured_local=trail.captured_local,
        confirmed=True,
        note="panel B only, recoloured",
    )
    assert asdict(res.record) == asdict(expected)
    assert res == service.ConfirmResult(record=expected, path=None)
    assert store.all_records() == {trail.sha256: expected}
    assert world.asked == []
    assert contents(world.staging) == world.bystander
    assert contents(store.LIBRARY) == {}


# ---------------------------------------------------------------- refusals
#
# Each refusal is compared whole (its type and its text, which both front
# ends show) and must leave everything as it was; then the same capture,
# asked properly, files.


@pytest.mark.parametrize(
    "selectors, count",
    [
        ({"doi": DOI, "pick": 1}, 2),
        ({"cite": CITE, "own_work": True}, 2),
        ({"doi": DOI, "pick": 1, "cite": CITE}, 3),
        ({"doi": DOI, "pick": 1, "cite": CITE, "own_work": True}, 4),
    ],
    ids=["doi+pick", "cite+own_work", "three", "all-four"],
)
def test_more_than_one_selector_is_refused_with_the_count(world, selectors, count):
    stage(world.staging, CLIP, enriched(GUESSED), shade=100)
    before = state(world)

    with pytest.raises(ValueError) as refused:
        service.confirm(REF, **selectors)

    assert type(refused.value) is ValueError
    assert refused.value.args == (
        f"confirm takes at most one of doi=, pick=, cite=, own_work=True (got {count})",
    )
    assert state(world) == before
    assert world.asked == []

    assert_filed(
        world,
        service.confirm(REF, cite=CITE),
        in_library(CITE_FILE),
        citation=CITE,
        short_cite=CITE,
        source_detail=detail(GUESSED),
        asked=[],
        staging_left=world.bystander,
    )


def test_a_ref_naming_no_pending_capture_is_refused_by_name(world):
    stage(world.staging, CLIP, enriched(NOTHING), shade=110)
    before = state(world)

    with pytest.raises(KeyError) as refused:
        service.confirm("staged:clip-20261210-101500-99999999.png", cite=CITE)

    assert type(refused.value) is KeyError
    assert refused.value.args == ("no pending item 'staged:clip-20261210-101500-99999999.png'",)
    assert state(world) == before

    assert_filed(
        world,
        service.confirm(REF, cite=CITE),
        in_library(CITE_FILE),
        citation=CITE,
        short_cite=CITE,
        source_detail=detail(NOTHING),
        asked=[],
        staging_left=world.bystander,
    )


def test_a_guessed_doi_is_refused_until_it_is_named(world):
    """Zero selectors take only a GROUNDED DOI; naming the guess accepts it."""
    stage(world.staging, CLIP, enriched(GUESSED), shade=120)
    before = state(world)

    with pytest.raises(service.NotGrounded) as refused:
        service.confirm(REF)

    assert type(refused.value) is service.NotGrounded
    assert refused.value.args == ("that DOI was only guessed; name it explicitly to accept it",)
    assert state(world) == before
    assert world.asked == []

    assert_filed(
        world,
        service.confirm(REF, doi=GUESS),
        in_library(GUESS_FILE),
        **FROM_GUESS_WORK,
        source_detail=detail(GUESSED),
        asked=[GUESS],
        staging_left=world.bystander,
    )


def test_nothing_to_confirm_with_is_refused_and_leaves_the_capture_queued(world):
    """Zero selectors on a capture with no DOI at all: refused, nothing filed.

    Filing here would mean an uncited record, and deleting the .pending.json
    that holds the error and the evidence -- see Controller Ruling 4 in
    `confirm`.
    """
    stage(world.staging, CLIP, enriched(NOTHING), shade=130)
    before = state(world)

    with pytest.raises(ValueError) as refused:
        service.confirm(REF)

    assert type(refused.value) is ValueError
    assert refused.value.args == (
        "nothing to confirm with: pass doi=, pick=, cite=, or own_work=True",
    )
    assert state(world) == before
    assert world.asked == []

    assert_filed(
        world,
        service.confirm(REF, cite=CITE),
        in_library(CITE_FILE),
        citation=CITE,
        short_cite=CITE,
        source_detail=detail(NOTHING),
        asked=[],
        staging_left=world.bystander,
    )
