"""What `figcite watch` hands the clipboard watcher, every argument at once.

Issue #19 (the nightly mutation run) left 3 of `cmd_watch`'s mutants alive,
all on `handback`: dropped, set to None, or set to the flag rather than its
negation. tests/test_cli_negated_flags.py checks `auto_confirm` in both
polarities and `max_hours`, but never read `handback`, so `--no-handback`
could hand the filed file back to the clipboard anyway.

`clipboard.watch` runs PowerShell, which the unit suite never starts, so it
is stood in here -- bound to its real signature with defaults applied, so a
dropped argument shows as the watcher's own default and not as absent.
tests/test_capture_trail.py covers what the watcher does with `handback`.
"""

from __future__ import annotations

import inspect

import pytest

from figcite import cli, clipboard


@pytest.fixture
def watched(monkeypatch):
    calls: list[dict] = []
    sig = inspect.signature(clipboard.watch)

    def watch(*args, **kwargs):
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        calls.append(dict(bound.arguments))
        return 0

    monkeypatch.setattr(clipboard, "watch", watch)
    return calls


def test_watch_hands_back_by_default(watched):
    assert cli.main(["watch"]) == 0
    assert watched == [{"max_hours": 8.0, "resolve": True, "auto_confirm": True, "handback": True}]


def test_no_handback_turns_only_the_handback_off(watched):
    assert cli.main(["watch", "--no-handback", "--hours", "0.5"]) == 0
    assert cli.main(["watch", "--no-auto-confirm"]) == 0
    assert watched == [
        {"max_hours": 0.5, "resolve": True, "auto_confirm": True, "handback": False},
        {"max_hours": 8.0, "resolve": True, "auto_confirm": False, "handback": True},
    ]
