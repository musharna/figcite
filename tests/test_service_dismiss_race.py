"""`dismiss` and `undismiss` read and write the record under one lock hold.

`dismiss` refuses a confirmed record so as not to "discard a citation
someone accepted". But it read the record, checked it, built its copy, and
only then took `_WRITE_LOCK` to write -- so a confirm from another of the web
server's threads could land between the read and the write, and the stale,
unconfirmed copy overwrote it: the accepted citation was gone and the
capture read as dismissed. `undismiss` had the same window.

The race is made deterministic without a sleep: at the moment the verb reads
the record, another thread runs `_confirm_filed`'s critical section
(`with _WRITE_LOCK: store.put(rec)`) with a non-blocking acquire. If the lock
is free, the confirm lands there and then -- the interleaving the lock exists
to rule out. If it is held, the confirm is queued and made once the verb
returns, which is when a real waiting thread would make it.
"""

from __future__ import annotations

import threading

import pytest

from figcite import service, store
from figcite.provenance import Record

SHA = "5e" * 32


def _race(monkeypatch, landing: Record):
    real_get = store.get
    queued: list[Record] = []

    def get(sha):
        found = real_get(sha)
        monkeypatch.setattr(store, "get", real_get)  # only the first read races

        def other_thread():
            if service._WRITE_LOCK.acquire(blocking=False):
                try:
                    store.put(landing)
                finally:
                    service._WRITE_LOCK.release()
            else:
                queued.append(landing)

        t = threading.Thread(target=other_thread)
        t.start()
        t.join()
        return found

    monkeypatch.setattr(store, "get", get)
    return queued


def _confirmed():
    return Record(sha256=SHA, source_kind="clipboard", doi="10.1/accepted", confirmed=True)


@pytest.mark.parametrize("verb", ["dismiss", "undismiss"])
def test_a_confirm_that_lands_mid_dismissal_is_not_discarded(monkeypatch, verb):
    store.put(
        Record(
            sha256=SHA,
            source_kind="clipboard",
            dismissed="blank" if verb == "undismiss" else "",
        )
    )
    queued = _race(monkeypatch, _confirmed())

    if verb == "dismiss":
        service.dismiss(f"filed:{SHA}", reason="blank")
    else:
        service.undismiss(f"filed:{SHA}")
    for rec in queued:
        store.put(rec)

    final = store.get(SHA)
    assert (final.confirmed, final.doi, final.dismissed) == (True, "10.1/accepted", "")


def test_dismiss_and_undismiss_still_work_uncontended():
    """Positive control: both verbs do their job, and the refusal stands."""
    store.put(Record(sha256=SHA, source_kind="clipboard", note="kept"))

    rec = service.dismiss(f"filed:{SHA}", reason=" blank ")
    assert (rec.dismissed, store.get(SHA).dismissed, store.get(SHA).note) == (
        "blank",
        "blank",
        "kept",
    )
    rec = service.undismiss(f"filed:{SHA}")
    assert (rec.dismissed, store.get(SHA).dismissed) == ("", "")

    store.put(_confirmed())
    with pytest.raises(ValueError):
        service.dismiss(f"filed:{SHA}", reason="blank")
    assert store.get(SHA).confirmed is True
    with pytest.raises(KeyError):
        service.dismiss("filed:" + "0" * 64, reason="blank")
