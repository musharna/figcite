"""Reading Firefox's history: `_visit_dt`, `snapshot_history`, `lookup_by_time`.

Issue #19: the nightly mutation run left survivors in each. Their tests read
a match's URL and title, but never a visit time that no clock can show, the
folder a snapshot is copied into, or which visits the capture-time window
lets in at its edges and which of two visits counts as the nearest.

Firefox's side of the boundary runs for real here: places.sqlite files with
the two tables figcite reads, copied by `snapshot_history` and queried
read-only by the lookups. Nothing here touches the network.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone

import pytest

from figcite import browser as B

# One instant, in the microseconds since the epoch that Firefox stores, and
# as `_visit_dt` reads it in UTC.
VISIT_US = 1_787_109_132_123_456
VISIT_UTC = "2026-08-19T03:12:12"


@pytest.fixture
def utc():
    """`_visit_dt` reads a local time. Pin the zone so it is one known value.

    Not through `monkeypatch`: its undo runs after this fixture's teardown,
    and `tzset` has to run after the zone is restored, not before.
    """
    before = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    yield
    if before is None:
        del os.environ["TZ"]
    else:
        os.environ["TZ"] = before
    time.tzset()


# --------------------------------------------------------------- _visit_dt


def test_a_visit_time_no_clock_can_show_reads_as_no_time(utc):
    """Firefox's visit dates are integers in a sqlite file, and a damaged or
    hand-edited profile can hold any integer. One past the year 9999 has no
    date to show, and reads as an empty string rather than raising out of a
    lookup that did find its page."""
    # The largest integer sqlite stores: about 292,000 years of microseconds.
    too_late = 2**63 - 1
    with pytest.raises((ValueError, OverflowError, OSError)):
        datetime.fromtimestamp(too_late / 1e6)  # the premise: no clock shows it

    assert B._visit_dt(too_late) == ""

    # Positive control: a real visit time reads to the second.
    assert B._visit_dt(VISIT_US) == VISIT_UTC
    assert VISIT_UTC == datetime.fromtimestamp(VISIT_US // 10**6, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S"
    )
