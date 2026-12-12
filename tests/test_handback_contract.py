r"""`clipboard._handback`: the one line that asks the watcher to put a filed figure back.

`HANDBACK <md5> <caption-base64 or -> <windows path>` goes down the watcher's
stdin; the watcher checks the md5 against what the clipboard still holds and
replaces it with the file. `watch` keeps the caption it sent under that path,
to say what a paste will add when the watcher reports HANDBACK_OK.

Issue #19: the nightly mutation run left 9 of its 33 mutants alive. Its tests
drove it through `watch` with a stdin that never failed and always a dict to
record captions in, so a process with no stdin at all, an uncaptioned figure
being recorded anyway, no dict to record in, and the message (and flush) for
a watcher that has stopped listening were never observed.
"""

from __future__ import annotations

import base64
import io
import sys

import pytest
from PIL import Image

from figcite import clipboard, store
from figcite.provenance import Record

MD5 = "3142010b5699303e1df75fdf4e27cccb"
CAPTION = "Ghafouri et al. 2026 · https://doi.org/10.1016/j.celrep.2026.117555"


def win(path) -> str:
    return "\\\\wsl.localhost\\Ubuntu" + str(path).replace("/", "\\")


class _Stdin:
    def __init__(self, fails_with=None):
        self.events: list[str] = []
        self.fails_with = fails_with

    def write(self, text):
        if self.fails_with is not None:
            raise self.fails_with
        self.events.append(f"write {text}")

    def flush(self):
        self.events.append("flush")


class _Proc:
    def __init__(self, stdin):
        self.stdin = stdin


class _Log(io.StringIO):
    """stdout as `watch.log` receives it: one entry per flush."""

    def __init__(self):
        super().__init__()
        self.flushes: list[str] = []
        self._at = 0

    def flush(self):
        text = self.getvalue()
        self.flushes.append(text[self._at :])
        self._at = len(text)

    def lines(self):
        tail = self.getvalue()[self._at :]
        return self.flushes + ([f"NEVER FLUSHED: {tail!r}"] if tail else [])


@pytest.fixture
def figures(tmp_path, monkeypatch):
    """A confirmed figure with a caption and an unconfirmed one without."""
    monkeypatch.setattr(clipboard, "wsl_to_win", win)
    captioned = tmp_path / "library" / "captioned.png"
    bare = tmp_path / "library" / "bare.png"
    captioned.parent.mkdir()
    Image.new("RGB", (40, 30), (9, 9, 9)).save(captioned)
    Image.new("RGB", (40, 30), (90, 90, 90)).save(bare)
    store.register_existing(
        captioned,
        Record(
            doi="10.1016/j.celrep.2026.117555", short_cite="Ghafouri et al. 2026", confirmed=True
        ),
    )
    store.register_existing(bare, Record(doi="10.1/guess", confirmed=False))
    return captioned, bare


def test_a_captioned_figure_is_sent_with_its_caption_and_recorded_under_its_path(figures):
    captioned, bare = figures
    stdin = _Stdin()
    captions: dict = {}

    clipboard._handback(_Proc(stdin), MD5, captioned, captions)
    clipboard._handback(_Proc(stdin), MD5, bare, captions)

    b64 = base64.b64encode(CAPTION.encode("utf-8")).decode("ascii")
    assert stdin.events == [
        f"write HANDBACK {MD5} {b64} {win(captioned)}\n",
        "flush",
        f"write HANDBACK {MD5} - {win(bare)}\n",
        "flush",
    ]
    # An uncaptioned figure is not recorded at all, not recorded as None.
    assert captions == {win(captioned): CAPTION}


def test_with_nowhere_to_record_captions_the_line_is_still_sent(figures):
    captioned, _ = figures
    stdin = _Stdin()

    clipboard._handback(_Proc(stdin), MD5, captioned)
    clipboard._handback(_Proc(stdin), MD5, captioned, None)

    b64 = base64.b64encode(CAPTION.encode("utf-8")).decode("ascii")
    assert stdin.events == [f"write HANDBACK {MD5} {b64} {win(captioned)}\n", "flush"] * 2


def test_a_process_without_a_stdin_is_not_written_to(figures, monkeypatch):
    captioned, _ = figures
    log = _Log()
    monkeypatch.setattr(sys, "stdout", log)
    captions: dict = {}

    class NoStdinAttribute:
        pass

    assert clipboard._handback(NoStdinAttribute(), MD5, captioned, captions) is None
    assert clipboard._handback(_Proc(None), MD5, captioned, captions) is None
    assert (captions, log.lines()) == ({}, [])

    # Positive control: the same call with a stdin writes the line.
    stdin = _Stdin()
    clipboard._handback(_Proc(stdin), MD5, captioned, captions)
    assert stdin.events[1:] == ["flush"] and stdin.events[0].startswith(f"write HANDBACK {MD5} ")


@pytest.mark.parametrize(
    "error",
    [
        BrokenPipeError(32, "Broken pipe"),
        OSError(22, "Invalid argument"),
        ValueError("I/O operation on closed file."),
    ],
)
def test_a_watcher_that_stopped_listening_is_reported_flushed(figures, monkeypatch, error):
    captioned, _ = figures
    log = _Log()
    monkeypatch.setattr(sys, "stdout", log)

    clipboard._handback(_Proc(_Stdin(fails_with=error)), MD5, captioned, {})
    failed = log.lines()
    clipboard._handback(_Proc(_Stdin()), MD5, captioned, {})

    assert failed == [f"    clipboard NOT updated: the watcher stopped listening ({error})\n"]
    # Positive control: a watcher that is listening gets the line, and
    # nothing is printed for it.
    assert log.lines() == failed
