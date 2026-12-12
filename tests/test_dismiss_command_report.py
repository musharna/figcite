"""`figcite dismiss`, asserted whole, through the real service and store.

Issue #19 (the nightly mutation run) found no test that reached
`cmd_dismiss`: all 65 of its mutants were "no tests", and mutmut 3.8.1 run on
`figcite.cli`, before this file, agreed. The service's dismissal is tested in
tests/test_dismiss.py, which never calls the command; what the command adds -- which list an index
addresses, with or without its `m`/`d` prefix, what it prints and where, and
its exit codes -- was not.

Two unconfirmed clipboard captures are filed into the test's own store
(conftest), the staging folder is the test's own and empty, and the service
is the real code. The one stand-in is for a `KeyError` no real route raises
between listing and dismissing; it is bound to `service.dismiss`'s signature
and followed by the real service as its positive control.
"""

from __future__ import annotations

import inspect

import pytest

from figcite import cli, service, store
from figcite.provenance import Record

A = "a" * 64
B = "b" * 64
REASON = "a stray Ctrl+C over a blank region"
UNDO_HINT = "  (no citation was written; `figcite dismiss --undo` puts it back)\n"


def _capture(sha: str, utc: str, title: str) -> Record:
    return Record(
        sha256=sha,
        dhash="0" * 16,
        source_kind="clipboard",
        confirmed=False,
        captured_utc=utc,
        captured_local=utc,
        source_detail={"clipboard_capture": {"process": "firefox", "title": title}},
    )


@pytest.fixture
def queue(tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(staging))
    store.put(_capture(A, "2026-12-01T09:00:00+00:00", "First page"))
    store.put(_capture(B, "2026-12-02T09:00:00+00:00", "Second page"))
    # Premise: m0 is A and m1 is B.
    assert [i.ref for i in service.pending_items()] == [f"filed:{A}", f"filed:{B}"]


def _run(capsys, *argv):
    rc = cli.main(["dismiss", *argv])
    got = capsys.readouterr()
    return rc, got.out, got.err


def _dismissed() -> dict[str, str]:
    return {sha: r.dismissed for sha, r in store.all_records().items()}


def test_dismiss_m1_records_the_reason_on_the_second_capture(queue, capsys):
    assert _run(capsys, "m1", "--reason", f"  {REASON}  ") == (
        0,
        f"dismissed m1: {REASON}\n" + UNDO_HINT,
        "",
    )
    assert _dismissed() == {A: "", B: REASON}


def test_an_index_without_its_prefix_addresses_the_same_list(queue, capsys):
    assert _run(capsys, "1", "--reason", REASON) == (
        0,
        f"dismissed 1: {REASON}\n" + UNDO_HINT,
        "",
    )
    assert _dismissed() == {A: "", B: REASON}


@pytest.mark.parametrize("index", ["m2", "mx", "2"])
def test_an_index_naming_no_capture_is_refused_with_the_count(queue, capsys, index):
    assert _run(capsys, index, "--reason", REASON) == (
        2,
        "",
        f"no pending item {index} (have 2)\n",
    )
    assert _dismissed() == {A: "", B: ""}

    # Positive control: an index that names one is dismissed.
    assert _run(capsys, "m0", "--reason", REASON)[0] == 0
    assert _dismissed() == {A: REASON, B: ""}


def test_a_dismissal_without_a_reason_is_refused_by_the_service(queue, capsys):
    assert _run(capsys, "m0") == (
        2,
        "",
        "a dismissal needs a reason: say why this is not attributable\n",
    )
    assert _dismissed() == {A: "", B: ""}

    # Positive control: the same capture, with a reason.
    assert _run(capsys, "m0", "--reason", REASON) == (
        0,
        f"dismissed m0: {REASON}\n" + UNDO_HINT,
        "",
    )


@pytest.mark.parametrize(
    ("raised", "printed"),
    [(KeyError("no filed record 'filed:x'"), "no filed record 'filed:x'\n"), (KeyError(), "\n")],
    ids=["with-message", "bare"],
)
def test_a_key_error_is_refused_in_its_own_words(queue, monkeypatch, capsys, raised, printed):
    real = service.dismiss
    sig = inspect.signature(real)

    def dismiss(*args, **kwargs):
        sig.bind(*args, **kwargs)
        raise raised

    monkeypatch.setattr(service, "dismiss", dismiss)
    assert _run(capsys, "m0", "--reason", REASON) == (2, "", printed)

    # Positive control: the real service, given the same arguments.
    monkeypatch.setattr(service, "dismiss", real)
    assert _run(capsys, "m0", "--reason", REASON)[0] == 0
    assert _dismissed() == {A: REASON, B: ""}


# ---------------------------------------------------------------- --undo


@pytest.mark.parametrize("index", ["d1", "1"])
def test_undo_restores_the_dismissed_capture_it_names(queue, capsys, index):
    for m in ("m1", "m0"):
        assert _run(capsys, m, "--reason", REASON)[0] == 0
    # Premise: both are dismissed, d0 is A and d1 is B.
    assert [i.ref for i in service.dismissed_items()] == [f"filed:{A}", f"filed:{B}"]

    assert _run(capsys, index, "--undo") == (0, f"restored {index} to the pending queue\n", "")
    assert _dismissed() == {A: REASON, B: ""}
    assert [i.ref for i in service.pending_items()] == [f"filed:{B}"]


@pytest.mark.parametrize("index", ["d1", "dx", "m0"])
def test_undo_of_an_index_naming_no_dismissal_is_refused_with_the_count(queue, capsys, index):
    assert _run(capsys, "m0", "--reason", REASON)[0] == 0

    assert _run(capsys, index, "--undo") == (2, "", f"no dismissed item {index} (have 1)\n")
    assert _dismissed() == {A: REASON, B: ""}

    # Positive control: d0 names the one dismissal.
    assert _run(capsys, "d0", "--undo") == (0, "restored d0 to the pending queue\n", "")
    assert _dismissed() == {A: "", B: ""}
