"""`figcite.cli.build_parser`: every command line, every refusal and every
help screen, compared whole.

`build_parser` is 217 lines of declarations and was the largest pool of
surviving mutants in the nightly run (issue #19): 402 of its 874. Nothing in
the suite could tell, because the suite reached the parser only on the way to
something else:

  * Seven commands were never typed at it at all. `images`, `dismiss`,
    `resolve`, `search` and `zotero configure / sync / resolve` could each be
    RENAMED by a mutant and every test passed, because their tests call `cmd_*`
    with a hand-built namespace. The command a user types and the function a
    test calls were joined by nothing.
  * A default was read only where a test happened to pass no flag. `--dpi 300`,
    `--hours 8.0`, `--port 8765`, `--rows 5`, `--min-inches 1.0` and `--type
    user` each survived being changed. So did `dismiss --reason ""`, the empty
    default that makes a dismissal with no reason a refusal: mutated to "XXXX",
    `figcite dismiss m0` would have dismissed the capture and recorded "XXXX"
    as why.
  * A `type=` or `required=True` was read only where a test passed a value and
    then did arithmetic on it. `images --page` could lose both.
  * Not one `help=` string, the description or `--version` was read by anything.

So this file states the parser's whole contract three ways, each as what a
user at a terminal gets back:

  LINES    a command line -> the complete namespace its handler is given,
           handler included. Equality on the whole dict, and on the types, so
           an option that stops converting (`"3"` for `3`) or a default that
           moves is a difference.
  HELP     `--help` for all 28 parsers -> the screen.
  REFUSED  a command line that must be turned away -> the exit status and
           everything argparse printed, next to a line it accepts.

## Why the screens are compared modulo line breaks

The words on a help screen, and their order, are figcite's. Where a line wraps
is argparse's, and it has moved: Python 3.13 keeps `{tag,grab,...} ...` on one
line where 3.12 put the `...` on the next, and prints `-o, --out OUT` where
3.12 printed `-o OUT, --out OUT`. The screens below are verbatim what 3.13 and
3.14 print at 80 columns; the comparison collapses runs of whitespace on both
sides and spells the one worded difference out (`_screen`). Every other
character is compared.

## Why a complaint's list of choices is compared without its quotes

They are argparse's too, and they do not follow the minor version. `(choose
from 'user', 'group')` is `(choose from user, group)` in 3.12.8 to 3.12.13,
3.13.1 to 3.13.13 and 3.14.0 to 3.14.4, and quoted again from 3.13.14 and
3.14.5. `_complaint` drops the quotes from what was printed; the names and
their order are figcite's and are still compared, as is the quoted value that
was refused.

## Why the terminal is pinned

argparse reads the terminal on every call. The width decides more than where
lines break: below about 65 columns it starts splitting hyphenated words
(`machine-` / `guessed`), which collapsing whitespace does not undo. And from
Python 3.14 `FORCE_COLOR` / `PYTHON_COLORS` make it colour what it prints even
when that is not going to a terminal, so a run under `FORCE_COLOR=1` (common in
CI) would compare escape sequences. `_plain_terminal` fixes both for every test
here.

Nothing here opens a file, starts a process or reaches the network: a parser
turns a list of strings into a namespace, or prints and exits.
"""

from __future__ import annotations

import re
import shlex
import sys

import pytest

import figcite
from figcite import cli


@pytest.fixture(autouse=True)
def _plain_terminal(monkeypatch):
    """80 columns, no colour, whatever the shell running the suite says."""
    monkeypatch.setenv("COLUMNS", "80")
    # NO_COLOR outranks FORCE_COLOR. PYTHON_COLORS=1 outranks NO_COLOR, so it
    # has to go rather than be outvoted.
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.delenv("PYTHON_COLORS", raising=False)


def _argv(line: str) -> list[str]:
    """A command line as the shell hands it over, minus the program name."""
    program, *argv = shlex.split(line)
    assert program == "figcite", line
    return argv


def _parse(line: str) -> dict:
    """What the handler is handed: the namespace as a plain dict."""
    return vars(cli.build_parser().parse_args(_argv(line)))


def _flat(text: str) -> str:
    """Collapse every run of whitespace: the words, without the layout."""
    return " ".join(text.split())


def _complaint(err: str) -> str:
    """stderr as one line of words, its list of choices without quotes."""
    return re.sub(r"\(choose from [^)]*\)", lambda m: m.group().replace("'", ""), _flat(err))


# ------------------------------------------------- what a command line means

DOI = "10.1111/mec.12953"
ORIGINAL = "10.1038/nature12373"

# What each command's handler is given when nothing optional is typed: every
# default, and the handler itself.
TAG = dict(
    cmd="tag",
    image="fig.png",
    doi=None,
    cite=None,
    url=None,
    adapted_from=None,
    source_kind="download",
    note="",
    out=None,
    func=cli.cmd_tag,
)
GRAB = dict(
    cmd="grab",
    pdf="paper.pdf",
    page=3,
    rect=None,
    frac=False,
    image_index=None,
    dpi=300,
    doi=None,
    adapted_from=None,
    note="",
    out=None,
    func=cli.cmd_grab,
)
WATCH = dict(cmd="watch", hours=8.0, no_auto_confirm=False, no_handback=False, func=cli.cmd_watch)
CORPUS_BUILD = dict(cmd="corpus", corpus_cmd="build", limit=None, func=cli.cmd_corpus_build)
UI = dict(cmd="ui", port=8765, open=False, func=cli.cmd_ui)
AUTOSTART_INSTALL = dict(
    cmd="autostart", action="install", hours=24.0, no_start=False, func=cli.cmd_autostart_install
)
CONFIRM = dict(
    cmd="confirm",
    index="0",
    doi=None,
    pick=None,
    cite=None,
    own_work=False,
    adapted_from=None,
    note="",
    out=None,
    func=cli.cmd_confirm,
)
DISMISS = dict(cmd="dismiss", index="m0", reason="", undo=False, func=cli.cmd_dismiss)
REGISTER = dict(
    cmd="register",
    image="fig.png",
    doi=None,
    cite=None,
    url=None,
    this_work=False,
    adapted_from=None,
    source_kind="download",
    note="",
    func=cli.cmd_register,
)
SEARCH = dict(cmd="search", query="Some paper title", rows=5, func=cli.cmd_search)
ZOTERO_CONFIGURE = dict(
    cmd="zotero",
    zotero_cmd="configure",
    api_key="k3y",
    library_id="4824",
    type="user",
    func=cli.cmd_zotero_configure,
)
BIB = dict(
    cmd="bib", source=None, out=None, include_unconfirmed=False, check=False, func=cli.cmd_bib
)
AUDIT = dict(cmd="audit", pptx="deck.pptx", min_inches=1.0, func=cli.cmd_audit)
APPLY = dict(
    cmd="apply",
    pptx="deck.pptx",
    out=None,
    no_captions=False,
    no_credits=False,
    caption_own_work=False,
    manifest=None,
    no_manifest=False,
    allow_unconfirmed=False,
    min_inches=1.0,
    func=cli.cmd_apply,
)

# One line per command with every option it has, under its long spelling. No
# two options on a line share a value, and each number differs from its
# default, so an option read into the wrong place, left as a string or ignored
# is a different dict.
#
# These are lines the PARSER takes. Whether the command then accepts the
# combination is its handler's business: `confirm` goes on to refuse more than
# one of --doi / --pick / --cite / --own-work, and nothing here runs a handler.
TAG_EVERYTHING = (
    f"figcite tag fig.png --doi {DOI} --cite 'Example Org, 2026' --url https://example.org/page"
    f" --adapted-from {ORIGINAL} --source-kind screenshot --note 'panel b only'"
    " --out fig.tagged.png"
)
GRAB_EVERYTHING = (
    "figcite grab paper.pdf --page 7 --rect 0.1,0.1,0.9,0.5 --frac --image-index 2 --dpi 150"
    f" --doi {DOI} --adapted-from {ORIGINAL} --note 'panel b only' --out fig.png"
)
CONFIRM_EVERYTHING = (
    f"figcite confirm m0 --doi {DOI} --pick 1 --cite 'Example Org, 2026' --own-work"
    f" --adapted-from {ORIGINAL} --note 'panel b only' --out fig.png"
)
REGISTER_EVERYTHING = (
    f"figcite register fig.png --doi {DOI} --cite 'Example Org, 2026'"
    f" --url https://example.org/page --this-work --adapted-from {ORIGINAL}"
    " --source-kind screenshot --note 'panel b only'"
)
APPLY_EVERYTHING = (
    "figcite apply deck.pptx --out deck.cited.pptx --no-captions --no-credits --caption-own-work"
    " --manifest deck.sources --no-manifest --allow-unconfirmed --min-inches 0.25"
)

# command line -> the complete namespace.
LINES = {
    "figcite tag fig.png": TAG,
    "figcite tag fig.png -o fig.tagged.png": {**TAG, "out": "fig.tagged.png"},
    TAG_EVERYTHING: {
        **TAG,
        "doi": DOI,
        "cite": "Example Org, 2026",
        "url": "https://example.org/page",
        "adapted_from": ORIGINAL,
        "source_kind": "screenshot",
        "note": "panel b only",
        "out": "fig.tagged.png",
    },
    "figcite grab paper.pdf --page 3": GRAB,
    "figcite grab paper.pdf --page 3 -o fig.png": {**GRAB, "out": "fig.png"},
    GRAB_EVERYTHING: {
        **GRAB,
        "page": 7,
        "rect": "0.1,0.1,0.9,0.5",
        "frac": True,
        "image_index": 2,
        "dpi": 150,
        "doi": DOI,
        "adapted_from": ORIGINAL,
        "note": "panel b only",
        "out": "fig.png",
    },
    "figcite images paper.pdf --page 3": dict(
        cmd="images", pdf="paper.pdf", page=3, func=cli.cmd_images
    ),
    "figcite watch": WATCH,
    "figcite watch --hours 0.5 --no-auto-confirm --no-handback": {
        **WATCH,
        "hours": 0.5,
        "no_auto_confirm": True,
        "no_handback": True,
    },
    "figcite corpus build": CORPUS_BUILD,
    "figcite corpus build --limit 25": {**CORPUS_BUILD, "limit": 25},
    "figcite corpus status": dict(cmd="corpus", corpus_cmd="status", func=cli.cmd_corpus_status),
    "figcite whereis fig.png": dict(cmd="whereis", image="fig.png", func=cli.cmd_whereis),
    "figcite ui": UI,
    "figcite ui --port 9001 --open": {**UI, "port": 9001, "open": True},
    "figcite pending": dict(cmd="pending", func=cli.cmd_pending),
    "figcite autostart install": AUTOSTART_INSTALL,
    "figcite autostart install --hours 12.5 --no-start": {
        **AUTOSTART_INSTALL,
        "hours": 12.5,
        "no_start": True,
    },
    "figcite autostart status": dict(
        cmd="autostart", action="status", func=cli.cmd_autostart_status
    ),
    "figcite autostart uninstall": dict(
        cmd="autostart", action="uninstall", func=cli.cmd_autostart_uninstall
    ),
    "figcite confirm 0": CONFIRM,
    "figcite confirm 0 -o fig.png": {**CONFIRM, "out": "fig.png"},
    CONFIRM_EVERYTHING: {
        **CONFIRM,
        "index": "m0",
        "doi": DOI,
        "pick": 1,
        "cite": "Example Org, 2026",
        "own_work": True,
        "adapted_from": ORIGINAL,
        "note": "panel b only",
        "out": "fig.png",
    },
    "figcite dismiss m0": DISMISS,
    "figcite dismiss m0 --reason 'blank region, not a figure'": {
        **DISMISS,
        "reason": "blank region, not a figure",
    },
    "figcite dismiss --undo d0": {**DISMISS, "index": "d0", "undo": True},
    "figcite register fig.png": REGISTER,
    REGISTER_EVERYTHING: {
        **REGISTER,
        "doi": DOI,
        "cite": "Example Org, 2026",
        "url": "https://example.org/page",
        "this_work": True,
        "adapted_from": ORIGINAL,
        "source_kind": "screenshot",
        "note": "panel b only",
    },
    f"figcite resolve {DOI}": dict(cmd="resolve", doi=DOI, func=cli.cmd_resolve),
    "figcite search 'Some paper title'": SEARCH,
    "figcite search 'Some paper title' --rows 12": {**SEARCH, "rows": 12},
    "figcite zotero configure --api-key k3y --library-id 4824": ZOTERO_CONFIGURE,
    # Both values of --type are typed out. argparse does not check a DEFAULT
    # against `choices`, so the line above passes with "user" missing from them.
    "figcite zotero configure --api-key k3y --library-id 4824 --type user": ZOTERO_CONFIGURE,
    "figcite zotero configure --api-key k3y --library-id 4824 --type group": {
        **ZOTERO_CONFIGURE,
        "type": "group",
    },
    "figcite zotero sync": dict(cmd="zotero", zotero_cmd="sync", func=cli.cmd_zotero_sync),
    "figcite zotero status": dict(cmd="zotero", zotero_cmd="status", func=cli.cmd_zotero_status),
    "figcite zotero resolve 'Some paper title'": dict(
        cmd="zotero", zotero_cmd="resolve", title="Some paper title", func=cli.cmd_zotero_resolve
    ),
    "figcite bib": BIB,
    "figcite bib deck.pptx -o deck.bib": {**BIB, "source": "deck.pptx", "out": "deck.bib"},
    "figcite bib deck.pptx --out deck.bib --include-unconfirmed --check": {
        **BIB,
        "source": "deck.pptx",
        "out": "deck.bib",
        "include_unconfirmed": True,
        "check": True,
    },
    "figcite audit deck.pptx": AUDIT,
    "figcite audit deck.pptx --min-inches 0.25": {**AUDIT, "min_inches": 0.25},
    "figcite apply deck.pptx": APPLY,
    "figcite apply deck.pptx -o deck.cited.pptx": {**APPLY, "out": "deck.cited.pptx"},
    # The README's two lines for a deck exported as PDF. Both commands take
    # one, and the handler is handed the path under the name `pptx` all the
    # same: the parser must not start caring what the file is called.
    "figcite audit board.pdf": {**AUDIT, "pptx": "board.pdf"},
    "figcite apply board.pdf -o board.cited.pdf": {
        **APPLY,
        "pptx": "board.pdf",
        "out": "board.cited.pdf",
    },
    APPLY_EVERYTHING: {
        **APPLY,
        "out": "deck.cited.pptx",
        "no_captions": True,
        "no_credits": True,
        "caption_own_work": True,
        "manifest": "deck.sources",
        "no_manifest": True,
        "allow_unconfirmed": True,
        "min_inches": 0.25,
    },
}


@pytest.mark.parametrize("line", LINES)
def test_a_command_line_means_exactly_this(line, capsys):
    """The whole namespace, and nothing printed on the way to it.

    Equality on the dict catches a renamed command or option, a moved default,
    a dropped `type=`, a flag that started taking a value and a handler that is
    no longer the one the command names. The second assertion is there because
    `==` alone would let `8` stand in for `8.0` and `1` for `True`.
    """
    expected = LINES[line]

    got = _parse(line)

    assert got == expected
    assert {k: type(v) for k, v in got.items()} == {k: type(v) for k, v in expected.items()}
    assert capsys.readouterr() == ("", "")


# ------------------------------------------------------ what --help tells you

# parser -> its screen, verbatim as Python 3.13 and 3.14 print it at 80 columns.
HELP = {
    "figcite": """
        usage: figcite [-h] [--version]
                       {tag,grab,images,watch,corpus,whereis,ui,pending,autostart,confirm,dismiss,register,resolve,search,zotero,bib,audit,apply} ...

        Keep DOI/citation provenance attached to images through to your slides.

        positional arguments:
          {tag,grab,images,watch,corpus,whereis,ui,pending,autostart,confirm,dismiss,register,resolve,search,zotero,bib,audit,apply}
            tag                 attach provenance to an existing image file
            grab                crop a figure out of a PDF, DOI attached
            images              list embedded images on a PDF page with bboxes
            watch               watch the Windows clipboard for snipped images
            corpus              the local figure index `whereis` searches
            whereis             find which paper a figure came from
            ui                  open the browser UI for pending captures and decks
            pending             list captured-but-unconfirmed clipboard images
            autostart           keep the clipboard watcher running across logons
            confirm             attach a DOI to a pending capture
            dismiss             resolve a capture as NOT attributable, with a reason
            register            record provenance for an existing image WITHOUT
                                modifying it
            resolve             show the citation + license for a DOI
            search              find a DOI by title (candidates only)
            zotero              resolve captures against your Zotero library first
            bib                 emit BibTeX for the works a deck's figures came from,
                                for ghostcite
            audit               report provenance coverage of a .pptx or .pdf
            apply               write alt-text, captions, credits slide, manifest

        options:
          -h, --help            show this help message and exit
          --version             show program's version number and exit
    """,
    "figcite tag": """
        usage: figcite tag [-h] [--doi DOI] [--cite CITE] [--url URL]
                           [--adapted-from ADAPTED_FROM] [--source-kind SOURCE_KIND]
                           [--note NOTE] [-o OUT]
                           image

        positional arguments:
          image

        options:
          -h, --help            show this help message and exit
          --doi DOI
          --cite CITE           freeform citation when there is no DOI
          --url URL
          --adapted-from ADAPTED_FROM
                                DOI of the ORIGINAL source, if this figure was
                                reproduced
          --source-kind SOURCE_KIND
          --note NOTE
          -o, --out OUT
    """,
    "figcite grab": """
        usage: figcite grab [-h] --page PAGE [--rect RECT] [--frac]
                            [--image-index IMAGE_INDEX] [--dpi DPI] [--doi DOI]
                            [--adapted-from ADAPTED_FROM] [--note NOTE] [-o OUT]
                            pdf

        positional arguments:
          pdf

        options:
          -h, --help            show this help message and exit
          --page PAGE           1-based
          --rect RECT           x0,y0,x1,y1 in PDF points (or fractions with --frac)
          --frac                treat --rect as 0-1 fractions of the page
          --image-index IMAGE_INDEX
                                crop embedded image N (see `figcite images`)
          --dpi DPI
          --doi DOI             override the DOI discovered in the PDF
          --adapted-from ADAPTED_FROM
          --note NOTE
          -o, --out OUT
    """,
    "figcite images": """
        usage: figcite images [-h] --page PAGE pdf

        positional arguments:
          pdf

        options:
          -h, --help   show this help message and exit
          --page PAGE
    """,
    "figcite watch": """
        usage: figcite watch [-h] [--hours HOURS] [--no-auto-confirm] [--no-handback]

        options:
          -h, --help         show this help message and exit
          --hours HOURS
          --no-auto-confirm  leave even GROUNDED captures pending instead of filing
                             them
          --no-handback      do not put the filed, tagged file back on the clipboard
    """,
    "figcite corpus": """
        usage: figcite corpus [-h] {build,status} ...

        positional arguments:
          {build,status}
            build         index figures for your Zotero DOIs
            status        what the corpus covers

        options:
          -h, --help      show this help message and exit
    """,
    "figcite corpus build": """
        usage: figcite corpus build [-h] [--limit LIMIT]

        options:
          -h, --help     show this help message and exit
          --limit LIMIT
    """,
    "figcite corpus status": """
        usage: figcite corpus status [-h]

        options:
          -h, --help  show this help message and exit
    """,
    "figcite whereis": """
        usage: figcite whereis [-h] image

        positional arguments:
          image

        options:
          -h, --help  show this help message and exit
    """,
    "figcite ui": """
        usage: figcite ui [-h] [--port PORT] [--open]

        options:
          -h, --help   show this help message and exit
          --port PORT
          --open       open a browser window too
    """,
    "figcite pending": """
        usage: figcite pending [-h]

        options:
          -h, --help  show this help message and exit
    """,
    "figcite autostart": """
        usage: figcite autostart [-h] {install,status,uninstall} ...

        positional arguments:
          {install,status,uninstall}
            install             install the startup launcher (no admin needed)
            status              is the clipboard actually being watched?
            uninstall           remove the launcher; captures are kept

        options:
          -h, --help            show this help message and exit
    """,
    "figcite autostart install": """
        usage: figcite autostart install [-h] [--hours HOURS] [--no-start]

        options:
          -h, --help     show this help message and exit
          --hours HOURS  watcher deadline; the launcher restarts it when this lapses
          --no-start     install only; do not start it now
    """,
    "figcite autostart status": """
        usage: figcite autostart status [-h]

        options:
          -h, --help  show this help message and exit
    """,
    "figcite autostart uninstall": """
        usage: figcite autostart uninstall [-h]

        options:
          -h, --help  show this help message and exit
    """,
    "figcite confirm": """
        usage: figcite confirm [-h] [--doi DOI] [--pick PICK] [--cite CITE]
                               [--own-work] [--adapted-from ADAPTED_FROM]
                               [--note NOTE] [-o OUT]
                               index

        positional arguments:
          index

        options:
          -h, --help            show this help message and exit
          --doi DOI
          --pick PICK           accept candidate N from `figcite pending`
          --cite CITE
          --own-work            this figure is yours; cite it as 'This work'
          --adapted-from ADAPTED_FROM
          --note NOTE
          -o, --out OUT
    """,
    "figcite dismiss": """
        usage: figcite dismiss [-h] [--reason REASON] [--undo] index

        positional arguments:
          index

        options:
          -h, --help       show this help message and exit
          --reason REASON  why this is not attributable (required unless --undo)
          --undo           return a dismissed capture to the queue
    """,
    "figcite register": """
        usage: figcite register [-h] [--doi DOI] [--cite CITE] [--url URL]
                                [--this-work] [--adapted-from ADAPTED_FROM]
                                [--source-kind SOURCE_KIND] [--note NOTE]
                                image

        positional arguments:
          image

        options:
          -h, --help            show this help message and exit
          --doi DOI
          --cite CITE
          --url URL
          --this-work           your own figure; records the producing git commit
          --adapted-from ADAPTED_FROM
          --source-kind SOURCE_KIND
          --note NOTE
    """,
    "figcite resolve": """
        usage: figcite resolve [-h] doi

        positional arguments:
          doi

        options:
          -h, --help  show this help message and exit
    """,
    "figcite search": """
        usage: figcite search [-h] [--rows ROWS] query

        positional arguments:
          query

        options:
          -h, --help   show this help message and exit
          --rows ROWS
    """,
    "figcite zotero": """
        usage: figcite zotero [-h] {configure,sync,status,resolve} ...

        positional arguments:
          {configure,sync,status,resolve}
            configure           store credentials 0600 so the watcher can read them
            sync                refresh the local snapshot of the library
            status              is the library configured, and how much of it
                                resolves?
            resolve             look one title up in the library

        options:
          -h, --help            show this help message and exit
    """,
    "figcite zotero configure": """
        usage: figcite zotero configure [-h] --api-key API_KEY --library-id LIBRARY_ID
                                        [--type {user,group}]

        options:
          -h, --help            show this help message and exit
          --api-key API_KEY
          --library-id LIBRARY_ID
          --type {user,group}
    """,
    "figcite zotero sync": """
        usage: figcite zotero sync [-h]

        options:
          -h, --help  show this help message and exit
    """,
    "figcite zotero status": """
        usage: figcite zotero status [-h]

        options:
          -h, --help  show this help message and exit
    """,
    "figcite zotero resolve": """
        usage: figcite zotero resolve [-h] title

        positional arguments:
          title

        options:
          -h, --help  show this help message and exit
    """,
    "figcite bib": """
        usage: figcite bib [-h] [-o OUT] [--include-unconfirmed] [--check] [source]

        positional arguments:
          source                a .pptx, a .pdf, an apply-manifest .json, or omit for
                                the whole store

        options:
          -h, --help            show this help message and exit
          -o, --out OUT         write here (default: <source>.bib; stdout for a .json
                                manifest or the whole store)
          --include-unconfirmed
                                also emit machine-guessed figure-to-DOI links (off:
                                they are the ghost citations this is meant to prevent,
                                and no checker can catch them)
          --check               run ghostcite over the result; exit 1 if it finds
                                anything
    """,
    "figcite audit": """
        usage: figcite audit [-h] [--min-inches MIN_INCHES] pptx

        positional arguments:
          pptx

        options:
          -h, --help            show this help message and exit
          --min-inches MIN_INCHES
    """,
    "figcite apply": """
        usage: figcite apply [-h] [-o OUT] [--no-captions] [--no-credits]
                             [--caption-own-work] [--manifest MANIFEST]
                             [--no-manifest] [--allow-unconfirmed]
                             [--min-inches MIN_INCHES]
                             pptx

        positional arguments:
          pptx

        options:
          -h, --help            show this help message and exit
          -o, --out OUT
          --no-captions
          --no-credits
          --caption-own-work    also caption figures you generated (off: captions are
                                for other people's figures)
          --manifest MANIFEST   path stem for the .csv/.json manifest
          --no-manifest
          --allow-unconfirmed   print machine-guessed citations onto slides (off by
                                default)
          --min-inches MIN_INCHES
                                pictures smaller than this in both dimensions count as
                                decorative
    """,
}


def _screen(parser: str) -> str:
    """The words `--help` must print for a parser, as this Python spells them."""
    words = _flat(HELP[parser])
    if sys.version_info < (3, 13):
        # Before 3.13 the value name followed EACH spelling of an option.
        words = words.replace("-o, --out OUT", "-o OUT, --out OUT")
    return words


def _usage(parser: str) -> str:
    """A screen's first paragraph: what argparse repeats above a complaint."""
    return _flat(re.split(r"\n[ \t]*\n", HELP[parser].strip())[0])


def _subcommands(parser: str) -> list[str]:
    """The parsers a screen's usage line sends you on to: `{build,status} ...`."""
    named = re.search(r"\{([^}]*)\} \.\.\.", _usage(parser))
    return [f"{parser} {name}" for name in named.group(1).split(",")] if named else []


@pytest.mark.parametrize("parser", HELP)
def test_help_prints_this_screen(parser, capsys):
    """Every word of the screen, in order, on stdout, and exit status 0.

    This is where the description, each command's one-line summary and every
    `help=` are read. It also reads what the usage line derives from the rest:
    the spelling of each option, which are bracketed as optional (`--page PAGE`
    on `grab` and `images` is not), `[source]` for the one positional that may
    be left out, and `{user,group}` for the one option with a fixed set.
    """
    with pytest.raises(SystemExit) as stop:
        cli.build_parser().parse_args([*_argv(parser), "--help"])

    assert stop.value.code == 0
    out, err = capsys.readouterr()
    assert err == ""
    assert _flat(out) == _screen(parser)


def test_version_prints_the_program_name_and_the_installed_version(capsys):
    """`figcite --version` -> `figcite <version>` on stdout, exit status 0.

    The name is the literal `figcite`, not whatever the process was started as:
    with `prog=` gone argparse falls back to `sys.argv[0]`, and under pytest
    this line would name pytest.
    """
    assert figcite.__version__

    with pytest.raises(SystemExit) as stop:
        cli.build_parser().parse_args(["--version"])

    assert stop.value.code == 0
    assert capsys.readouterr() == (f"figcite {figcite.__version__}\n", "")


# ---------------------------------------------- what a command line is refused

# (the line, the parser that turns it away, its complaint, a line from LINES
# that is accepted with the same piece present and well-formed). One row for
# each thing `build_parser` insists on: a command, a subcommand, a positional,
# a `required=True` option, a `type=` and the one `choices=`.
CONFIGURE = "figcite zotero configure"
REFUSED = [
    ("figcite", "figcite", "the following arguments are required: cmd", "figcite pending"),
    (
        "figcite corpus",
        "figcite corpus",
        "the following arguments are required: corpus_cmd",
        "figcite corpus status",
    ),
    (
        "figcite autostart",
        "figcite autostart",
        "the following arguments are required: action",
        "figcite autostart status",
    ),
    (
        "figcite zotero",
        "figcite zotero",
        "the following arguments are required: zotero_cmd",
        "figcite zotero status",
    ),
    (
        "figcite tag",
        "figcite tag",
        "the following arguments are required: image",
        "figcite tag fig.png",
    ),
    (
        "figcite grab --page 3",
        "figcite grab",
        "the following arguments are required: pdf",
        "figcite grab paper.pdf --page 3",
    ),
    (
        "figcite grab paper.pdf",
        "figcite grab",
        "the following arguments are required: --page",
        "figcite grab paper.pdf --page 3",
    ),
    (
        "figcite grab paper.pdf --page three",
        "figcite grab",
        "argument --page: invalid int value: 'three'",
        "figcite grab paper.pdf --page 3",
    ),
    (
        "figcite grab paper.pdf --page 3 --image-index first",
        "figcite grab",
        "argument --image-index: invalid int value: 'first'",
        GRAB_EVERYTHING,
    ),
    (
        "figcite grab paper.pdf --page 3 --dpi high",
        "figcite grab",
        "argument --dpi: invalid int value: 'high'",
        GRAB_EVERYTHING,
    ),
    (
        "figcite images --page 3",
        "figcite images",
        "the following arguments are required: pdf",
        "figcite images paper.pdf --page 3",
    ),
    (
        "figcite images paper.pdf",
        "figcite images",
        "the following arguments are required: --page",
        "figcite images paper.pdf --page 3",
    ),
    (
        "figcite images paper.pdf --page three",
        "figcite images",
        "argument --page: invalid int value: 'three'",
        "figcite images paper.pdf --page 3",
    ),
    (
        "figcite watch --hours all-day",
        "figcite watch",
        "argument --hours: invalid float value: 'all-day'",
        "figcite watch --hours 0.5 --no-auto-confirm --no-handback",
    ),
    (
        "figcite corpus build --limit all",
        "figcite corpus build",
        "argument --limit: invalid int value: 'all'",
        "figcite corpus build --limit 25",
    ),
    (
        "figcite whereis",
        "figcite whereis",
        "the following arguments are required: image",
        "figcite whereis fig.png",
    ),
    (
        "figcite ui --port http",
        "figcite ui",
        "argument --port: invalid int value: 'http'",
        "figcite ui --port 9001 --open",
    ),
    (
        "figcite autostart install --hours all-day",
        "figcite autostart install",
        "argument --hours: invalid float value: 'all-day'",
        "figcite autostart install --hours 12.5 --no-start",
    ),
    (
        "figcite confirm",
        "figcite confirm",
        "the following arguments are required: index",
        "figcite confirm 0",
    ),
    (
        "figcite confirm 0 --pick first",
        "figcite confirm",
        "argument --pick: invalid int value: 'first'",
        CONFIRM_EVERYTHING,
    ),
    (
        "figcite dismiss --undo",
        "figcite dismiss",
        "the following arguments are required: index",
        "figcite dismiss --undo d0",
    ),
    (
        "figcite register",
        "figcite register",
        "the following arguments are required: image",
        "figcite register fig.png",
    ),
    (
        "figcite resolve",
        "figcite resolve",
        "the following arguments are required: doi",
        f"figcite resolve {DOI}",
    ),
    (
        "figcite search",
        "figcite search",
        "the following arguments are required: query",
        "figcite search 'Some paper title'",
    ),
    (
        "figcite search 'Some paper title' --rows few",
        "figcite search",
        "argument --rows: invalid int value: 'few'",
        "figcite search 'Some paper title' --rows 12",
    ),
    (
        f"{CONFIGURE} --library-id 4824",
        CONFIGURE,
        "the following arguments are required: --api-key",
        f"{CONFIGURE} --api-key k3y --library-id 4824",
    ),
    (
        f"{CONFIGURE} --api-key k3y",
        CONFIGURE,
        "the following arguments are required: --library-id",
        f"{CONFIGURE} --api-key k3y --library-id 4824",
    ),
    (
        f"{CONFIGURE} --api-key k3y --library-id 4824 --type team",
        CONFIGURE,
        "argument --type: invalid choice: 'team' (choose from user, group)",
        f"{CONFIGURE} --api-key k3y --library-id 4824 --type group",
    ),
    (
        "figcite zotero resolve",
        "figcite zotero resolve",
        "the following arguments are required: title",
        "figcite zotero resolve 'Some paper title'",
    ),
    (
        "figcite audit",
        "figcite audit",
        "the following arguments are required: pptx",
        "figcite audit deck.pptx",
    ),
    (
        "figcite audit deck.pptx --min-inches small",
        "figcite audit",
        "argument --min-inches: invalid float value: 'small'",
        "figcite audit deck.pptx --min-inches 0.25",
    ),
    (
        "figcite apply",
        "figcite apply",
        "the following arguments are required: pptx",
        "figcite apply deck.pptx",
    ),
    (
        "figcite apply deck.pptx --min-inches small",
        "figcite apply",
        "argument --min-inches: invalid float value: 'small'",
        APPLY_EVERYTHING,
    ),
]


@pytest.mark.parametrize("line, parser, complaint, accepted", REFUSED, ids=[r[0] for r in REFUSED])
def test_a_line_missing_what_its_command_needs_is_turned_away(
    line, parser, complaint, accepted, capsys
):
    """Exit status 2, and on stderr that parser's usage line and the complaint,
    whole. Then a line with the same piece in place, which is accepted, whole.

    The complaint is compared, not just the exit: `SystemExit(2)` is what
    argparse raises for ANY line it dislikes, so without the text a row would
    keep passing after the option it is about was renamed (the line would be
    refused as an unrecognised argument instead). The accepted line is what
    shows the refusal is about the one thing the row left out or broke.
    """
    with pytest.raises(SystemExit) as stop:
        _parse(line)

    assert stop.value.code == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert _complaint(err) == f"{_usage(parser)} {parser}: error: {complaint}"

    assert _parse(accepted) == LINES[accepted]
    assert capsys.readouterr() == ("", "")


def test_the_tables_cover_every_command():
    """A command added to the parser cannot stay out of the tables above.

    Adding one changes the top-level screen, which fails until HELP is updated;
    from there this test insists on a screen of its own for everything a screen
    lists, and on at least one parsed line (so its handler and defaults are
    read) for everything that can be run. Without it the next `figcite images`
    is a command no test types.
    """
    listed = {child for parser in HELP for child in _subcommands(parser)}
    assert listed == set(HELP) - {"figcite"}

    def parser_of(line: str) -> str:
        words = shlex.split(line)
        return max((p for p in HELP if words[: len(p.split())] == p.split()), key=len)

    runnable = {parser for parser in HELP if not _subcommands(parser)}
    assert {parser_of(line) for line in LINES} == runnable
