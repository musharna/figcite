"""`clipboard._stop`: let the watcher exit on its own, and kill it only if it will not.

While a handback is on the clipboard the watcher owns it; closing its stdin
asks it to write the file in for good and exit. `_stop` then waits 15 s for
that, and terminates the watcher only if it is still running.

Issue #19: the nightly mutation run left 2 of its 11 mutants alive, both on
the wait's timeout: its test's process ignored the timeout it was handed, so
waiting forever (a `figcite watch` that never returns after Ctrl-C, under a
watcher that hangs) or for 16 s went unseen. One test here runs a real child
process that ignores its closed stdin, so the timeout is seen to end the wait.
"""

from __future__ import annotations

import signal
import subprocess
import sys

from figcite import clipboard


class _Proc:
    def __init__(self, exits: bool, stdin=True, ignores_sigterm=False):
        self.events: list = []
        self.exits = exits
        self.ignores_sigterm = ignores_sigterm
        if stdin:
            proc = self

            class _In:
                def close(self):
                    proc.events.append("close")

            self.stdin = _In()
        else:
            self.stdin = None

    def wait(self, timeout=None):
        self.events.append(("wait", timeout))
        if "kill" in self.events:
            return -9
        if "terminate" in self.events and not self.ignores_sigterm:
            return -15
        if not self.exits:
            raise subprocess.TimeoutExpired("powershell.exe", timeout)
        return 0

    def terminate(self):
        self.events.append("terminate")

    def kill(self):
        self.events.append("kill")


def test_the_watcher_is_given_fifteen_seconds_and_killed_only_if_it_stays():
    exits, stays, no_stdin = _Proc(exits=True), _Proc(exits=False), _Proc(True, stdin=False)
    deaf = _Proc(exits=False, ignores_sigterm=True)

    clipboard._stop(exits)
    clipboard._stop(stays)
    clipboard._stop(no_stdin)
    clipboard._stop(deaf)

    assert exits.events == ["close", ("wait", 15)]
    # Terminated, then waited for, so it is reaped rather than left a zombie.
    assert stays.events == ["close", ("wait", 15), "terminate", ("wait", 5)]
    assert no_stdin.events == [("wait", 15)]
    # One that outlives SIGTERM too is killed, and then reaped.
    assert deaf.events == ["close", ("wait", 15), "terminate", ("wait", 5), "kill", ("wait", None)]


def test_a_real_watcher_that_ignores_its_stdin_is_terminated_after_the_wait(monkeypatch):
    """A child that never reads stdin and sleeps far past the wait. With the
    timeout shortened (so the test is quick) the wait ends, the child is
    terminated rather than left running."""
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdin=subprocess.PIPE,
    )
    waited = []
    real_wait = child.wait

    def wait(timeout=None):
        waited.append(timeout)
        return real_wait(timeout=0.5)

    monkeypatch.setattr(child, "wait", wait)
    try:
        clipboard._stop(child)
        code = real_wait(timeout=10)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()

    assert waited == [15, 5]  # the grace period, then the reap after SIGTERM
    assert code == -signal.SIGTERM  # terminated, not exited

    # Positive control: a child that exits when its stdin closes is waited
    # for and not terminated.
    polite = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"],
        stdin=subprocess.PIPE,
    )
    try:
        clipboard._stop(polite)
        assert polite.returncode == 0
    finally:
        if polite.poll() is None:
            polite.kill()
            polite.wait()
