"""Property-based tests for `figcite/cli.py`'s own invariants.

Each property is one a user relies on, checked over generated input rather
than the few values a hand-written test picks:

- the labels `figcite pending` prints are exactly the labels `confirm` and
  `dismiss` act on, each on its own item, and every other string acts on
  nothing (a negative index once acted on the last capture);
- `--pick` hands the service only a number `pending` could have printed;
- `--rect` either reaches the crop as four floats or is refused with exit 2,
  never exit 1 ("figcite broke");
- the advice translated into CLI words names no keyword argument;
- an audit row names its record the same way on both routes, and never
  `None` or nothing;
- `corpus build` is handed each library DOI once.

Deterministic and fast, as in `test_property_fuzz.py`: `derandomize=True`, no
example database, a bounded `max_examples`; collaborators that would reach
the network, Windows or a deck are replaced per example through their real
signatures.
"""

from __future__ import annotations

import inspect
import string
from contextlib import contextmanager

import pymupdf
import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from figcite import cli, corpus, deck, pdfdeck, pdfgrab, service, zotero
from figcite.provenance import Record
from figcite.service import PendingItem


def _fast(n: int):
    return settings(
        max_examples=n,
        derandomize=True,
        database=None,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
    )


@contextmanager
def _patched(*triples):
    mp = pytest.MonkeyPatch()
    try:
        for target, name, value in triples:
            mp.setattr(target, name, value)
        yield
    finally:
        mp.undo()


def _bound_to(real, body):
    """A stand-in that refuses any call the real function would refuse."""
    sig = inspect.signature(real)

    def stand_in(*args, **kwargs):
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        return body(**bound.arguments)

    stand_in.__signature__ = sig  # type: ignore[attr-defined]
    return stand_in


def _queue(kinds: list[str]) -> list[PendingItem]:
    """Items as `service.pending_items` labels them: `mN` per filed capture,
    `N` per staged one, each counted in list order."""
    items, filed_n, staged_n = [], 0, 0
    for i, kind in enumerate(kinds):
        it = PendingItem(
            ref=f"filed:{i:064x}" if kind == "filed" else f"staged:clip-{i}.png",
            kind=kind,
            context="",
        )
        if kind == "filed":
            it.cli_ref, filed_n = f"m{filed_n}", filed_n + 1
        else:
            it.cli_ref, staged_n = str(staged_n), staged_n + 1
        items.append(it)
    return items


def _main(argv):
    """`cli.main`'s exit code, including argparse's own refusal."""
    try:
        return cli.main(argv)
    except SystemExit as e:
        return e.code


kinds_st = st.lists(st.sampled_from(["filed", "staged"]), max_size=6)
# Labels near the real ones: digits with every prefix and sign the parser
# could misread, plus arbitrary short text.
label_st = st.one_of(
    st.builds(
        lambda pre, sign, n: f"{pre}{sign}{n}",
        st.sampled_from(["", "m", "d", "M", " "]),
        st.sampled_from(["", "-", "+", " ", "0"]),
        st.integers(min_value=0, max_value=8),
    ),
    st.text(max_size=4),
)


# ------------------------------------------------------- pending labels


@_fast(300)
@given(kinds=kinds_st, label=label_st)
@example(kinds=["filed", "filed"], label="-1")
@example(kinds=["staged", "staged"], label="m-1")
@example(kinds=["filed"], label="m0")
def test_confirm_acts_on_exactly_the_item_pending_labelled(kinds, label, capsys):
    items = _queue(kinds)
    asked: list[str] = []

    def confirm(ref, **_kw):
        asked.append(ref)
        raise ValueError("recorded")

    with _patched(
        (service, "pending_items", lambda: items),
        (service, "confirm", _bound_to(service.confirm, confirm)),
    ):
        rc = _main(["confirm", label, "--cite", "X"])
    err = capsys.readouterr().err

    labelled = {it.cli_ref: it.ref for it in items}
    if label.startswith("-") and not label[1:].isdigit():
        # argparse reads it as an option and refuses the command line.
        assert (rc, asked) == (2, [])
    elif label in labelled:
        assert (rc, asked) == (2, [labelled[label]])
        assert err == "recorded\n"
    else:
        # Leading zeros name the same number, so `m01` is `m1`.
        prefix = "m" if label.startswith("m") else ""
        digits = label[len(prefix) :]
        same = f"{prefix}{int(digits)}" if digits.isascii() and digits.isdigit() else None
        if same in labelled:
            assert (rc, asked) == (2, [labelled[same]])
        else:
            assert (rc, asked) == (2, []), (label, labelled)
            pool = sum(1 for it in items if (it.kind == "filed") == (prefix == "m"))
            assert err == f"no pending item {label} (have {pool})\n"


@_fast(300)
@given(kinds=kinds_st, label=label_st, undo=st.booleans())
@example(kinds=["filed", "filed"], label="-1", undo=False)
@example(kinds=["filed", "filed"], label="d-1", undo=True)
def test_dismiss_acts_on_exactly_the_item_its_listing_labelled(kinds, label, undo, capsys):
    items = _queue(kinds)
    filed = [it for it in items if it.kind == "filed"]
    asked: list[tuple[str, str]] = []

    with _patched(
        (service, "pending_items", lambda: items),
        # The dismissed list is numbered d0, d1, ... over its own items.
        (service, "dismissed_items", lambda: filed),
        (
            service,
            "dismiss",
            _bound_to(service.dismiss, lambda ref, reason: asked.append(("dismiss", ref))),
        ),
        (
            service,
            "undismiss",
            _bound_to(service.undismiss, lambda ref: asked.append(("undo", ref))),
        ),
    ):
        argv = ["dismiss", label] + (["--undo"] if undo else ["--reason", "blank"])
        rc = _main(argv)
    capsys.readouterr()

    prefix = "d" if undo else "m"
    digits = label[1:] if label.startswith(prefix) else label
    if digits.isascii() and digits.isdigit() and int(digits) < len(filed):
        assert (rc, asked) == (0, [("undo" if undo else "dismiss", filed[int(digits)].ref)])
    else:
        assert (rc, asked) == (2, [])


# ------------------------------------------------------------ --pick


@_fast(100)
@given(pick=st.integers(min_value=-(10**6), max_value=10**6), filed=st.booleans())
@example(pick=-1, filed=True)
@example(pick=0, filed=False)
def test_a_pick_reaches_the_service_only_if_pending_could_print_it(pick, filed, capsys):
    items = _queue(["filed" if filed else "staged"])
    asked: list = []

    def confirm(ref, *, pick=None, **_kw):
        asked.append((ref, pick))
        raise KeyError(f"no candidate {pick} on {ref}")

    with _patched(
        (service, "pending_items", lambda: items),
        (service, "confirm", _bound_to(service.confirm, confirm)),
    ):
        rc = cli.main(["confirm", items[0].cli_ref, "--pick", str(pick)])
    err = capsys.readouterr().err

    assert rc == 2
    assert err == f"no candidate {pick} on {items[0].ref}\n"
    assert asked == ([] if pick < 0 else [(items[0].ref, pick)])


# ------------------------------------------------------------ --rect


@pytest.fixture(scope="module")
def a_pdf(tmp_path_factory):
    path = tmp_path_factory.mktemp("pdf") / "paper.pdf"
    doc = pymupdf.open()
    doc.new_page(width=100, height=100)
    doc.save(str(path))
    doc.close()
    return path


number_text = st.one_of(
    st.floats(allow_nan=True, allow_infinity=True).map(repr),
    st.integers(min_value=-(10**6), max_value=10**6).map(str),
)
rect_st = st.one_of(
    st.lists(number_text, min_size=0, max_size=6).map(",".join),
    st.text(alphabet=string.digits + ",.-+e x;", max_size=16),
    st.text(max_size=12),
)


@_fast(300)
@given(rect=rect_st)
@example(rect="1,2,3,x")
@example(rect=" 1, 2 ,3,4")
@example(rect="1,2,3")
def test_a_rect_is_four_floats_or_refused_with_exit_2(rect, a_pdf, tmp_path, capsys):
    asked: list = []

    def crop(pdf, page, out_path, *, rect=None, frac=False, dpi=300, image_index=None):
        asked.append(rect)
        raise ValueError("stop at the crop")

    with _patched((pdfgrab, "crop", crop), (cli.store, "DATA_DIR", tmp_path / "data")):
        # `--rect=`: a value that starts with "-" is otherwise read as a flag.
        rc = cli.main(["grab", str(a_pdf), "--page", "1", f"--rect={rect}"])
    err = capsys.readouterr().err

    if not rect:
        # An empty --rect is no rect: the whole page is cropped.
        assert (rc, asked) == (1, [None])
        return
    try:
        want = tuple(float(x) for x in rect.replace(" ", "").split(","))
    except ValueError:
        want = ()
    if len(want) == 4:
        assert rc == 1 and err.startswith("error: stop at the crop\n"), err
        assert len(asked) == 1
        # NaN is not equal to itself; compare spellings.
        assert [repr(v) for v in asked[0]] == [repr(v) for v in want]
    else:
        assert (rc, err, asked) == (2, "--rect wants x0,y0,x1,y1\n", [])


# --------------------------------------------------- advice in CLI words

KWARGS = ("doi=", "pick=", "cite=", "own_work=True")


# Shaped as the service writes its advice: keyword arguments among words, each
# followed by a separator. (A kwarg followed by its own "=" -- `doi==` -- is not
# a sentence the service writes, and its translation `--doi=` reads as a flag.)
word_st = st.text(alphabet=st.characters(blacklist_characters="="), max_size=6)
separator_st = st.sampled_from([", ", " ", ",", ": ", "; ", " or "])


@_fast(300)
@given(
    parts=st.lists(
        st.tuples(st.sampled_from(KWARGS) | word_st, separator_st),
        max_size=10,
    )
)
@example(
    parts=[
        ("pass ", ""),
        ("doi=", ", "),
        ("pick=", ", "),
        ("cite=", ", or "),
        ("own_work=True", ""),
    ]
)
def test_advice_in_cli_words_names_no_keyword_argument(parts):
    msg = "".join(token + sep for token, sep in parts)
    out = cli._in_cli_words(msg)
    assert not any(k in out for k in KWARGS), out
    # Each kwarg became its flag, in place; every other word is untouched.
    flags = dict(zip(KWARGS, ("--doi", "--pick N", "--cite", "--own-work")))
    assert out == "".join(flags.get(token, token) + sep for token, sep in parts)
    if "=" not in msg:
        assert out == msg


# ------------------------------------------------------- audit labels

text_st = st.text(max_size=12)
record_st = st.builds(
    lambda short, doi, process, title, confirmed: Record(
        short_cite=short,
        doi=doi,
        source_kind="clipboard",
        confirmed=confirmed,
        source_detail={"clipboard_capture": {"process": process, "title": title}},
    ),
    short=st.sampled_from(["", "None"]) | text_st,
    doi=st.none() | st.just("") | text_st,
    process=st.none() | text_st,
    title=st.none() | text_st,
    confirmed=st.booleans(),
)


@_fast(200)
@given(rec=record_st)
@example(rec=Record(source_kind="clipboard", confirmed=False))
def test_both_audit_routes_name_a_record_alike_and_never_none(rec, capsys):
    label = cli._audit_label(rec)
    first = next(
        (x for x in (rec.short_cite, rec.doi, rec.context_line()[:60]) if x), "(context only)"
    )
    assert label == first and label
    mark = "ok " if rec.confirmed else "UNC"

    head = {"pictures": 1, "tagged": 1, "unconfirmed": 0, "untagged_substantive": 0}
    pdf_rep = {**head, "file": "a.pdf", "rows": [{"page": 1, "matched_by": "m", "record": rec}]}
    deck_rep = {
        **head,
        "pptx": "a.pptx",
        "rows": [{"slide": 1, "shape": "P", "decorative": False, "matched_by": "m", "record": rec}],
    }
    with _patched(
        (pdfdeck, "audit", _bound_to(pdfdeck.audit, lambda **_kw: pdf_rep)),
        (deck, "audit", _bound_to(deck.audit, lambda **_kw: deck_rep)),
    ):
        assert cli.main(["audit", "a.pdf"]) == 0
        pdf_row = capsys.readouterr().out.split("\n", 1)[1]
        assert cli.main(["audit", "a.pptx"]) == 0
        deck_row = capsys.readouterr().out.split("\n", 1)[1]

    # Split at the header's own "\n" only: a label may hold any character.
    assert pdf_row == f"  page   1  {mark} {label}  [m]\n"
    assert deck_row == f"  slide   1  {'P':28} {mark} {label} [m]\n"


# ---------------------------------------------------- library DOIs, once

doi_st = st.builds(
    lambda stem, upper: stem.upper() if upper else stem,
    st.sampled_from(["10.1/a", "10.1/b", "10.2/Ab", "10.3/x.y"]) | st.text(max_size=6),
    st.booleans(),
)


@_fast(200)
@given(dois=st.lists(st.none() | st.just("") | doi_st, max_size=10))
@example(dois=["10.1/A", "10.1/a", None, "10.1/b"])
def test_each_library_doi_reaches_the_build_once_in_first_seen_spelling(dois):
    items = [{"key": str(i), "title": "", "doi": d} for i, d in enumerate(dois)]
    with _patched((zotero, "library", _bound_to(zotero.library, lambda **_kw: items))):
        got = cli._corpus_dois()

    present = [d for d in dois if d]
    want: list[str] = []
    for d in present:
        if d.lower() not in {w.lower() for w in want}:
            want.append(d)
    assert got == want
    assert len({g.lower() for g in got}) == len(got)
    assert {g.lower() for g in got} == {d.lower() for d in present}


def test_the_build_is_handed_what_the_library_holds_once(capsys):
    """The property above, through the command: the count printed is DOIs."""
    items = [{"key": k, "title": "", "doi": d} for k, d in (("a", "10.1/X"), ("b", "10.1/x"))]
    asked: list = []
    with _patched(
        (zotero, "library", _bound_to(zotero.library, lambda **_kw: items)),
        (
            corpus,
            "build",
            _bound_to(
                corpus.build,
                lambda dois, limit: asked.append((list(dois), limit)) or [],
            ),
        ),
    ):
        assert cli.main(["corpus", "build", "--limit", "3"]) == 0
    assert asked == [(["10.1/X"], 3)]
    assert capsys.readouterr().out.startswith("1 DOI(s) in your library;")
