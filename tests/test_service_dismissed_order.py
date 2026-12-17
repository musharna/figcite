"""`dismissed_items` lists the newest capture last, as its docstring says.

`figcite pending` prints this list and `figcite dismiss --undo dN` numbers
into it, so its order is the address a user types. It was sorted by the ref,
`filed:<sha256>`, which is no order a person can predict: the last capture
dismissed could print first. It is now sorted by capture time (UTC), with the
ref breaking a tie so the numbering stays stable between two runs.
"""

from __future__ import annotations

from figcite import service, store
from figcite.provenance import Record


def _dismissed(sha, when):
    store.put(Record(sha256=sha, source_kind="clipboard", captured_utc=when, dismissed="blank"))


def test_dismissed_items_list_the_newest_capture_last():
    _dismissed("1" * 64, "2026-03-01T00:00:00+00:00")
    _dismissed("2" * 64, "2026-01-01T00:00:00+00:00")
    _dismissed("3" * 64, "2026-02-01T00:00:00+00:00")

    assert [i.ref for i in service.dismissed_items()] == [
        "filed:" + "2" * 64,
        "filed:" + "3" * 64,
        "filed:" + "1" * 64,
    ]


def test_captures_from_the_same_moment_keep_a_stable_order():
    for sha in ("c" * 64, "a" * 64, "b" * 64):
        _dismissed(sha, "2026-01-01T00:00:00+00:00")
    _dismissed("0" * 64, "2026-01-02T00:00:00+00:00")

    assert [i.ref[6:7] for i in service.dismissed_items()] == ["a", "b", "c", "0"]
