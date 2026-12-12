"""`figcite.mplhook`, read whole: every value it sends out and files.

mutmut on the module left 139 of its 293 mutants alive (issue #19). The tests
in `test_mplhook.py` count manifest rows; they never read what a row, a
sidecar, the PNG metadata or the `git` command line holds. And they need
matplotlib, which is the caller's dependency rather than figcite's: an
environment built from uv.lock (the nightly mutation job's) has none, so that
whole file is skipped there and every mutant in this module goes unobserved.

So these tests do not import matplotlib. `install()` is driven against a
stand-in `matplotlib.figure` module whose `Figure.savefig` writes a real PNG,
and `savefig()` against a stand-in figure. The real matplotlib is driven once,
at the end, where it is installed. `git` is driven for real in a throwaway
repository: it is the one other process this module talks to.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from figcite import mplhook

# --------------------------------------------------------------------- helpers

_GIT_ENV = {
    # A private, predictable git: no user or system config (a global hooks
    # path, signing or an `init.defaultBranch` on the host must not leak in),
    # and an identity that is a placeholder, not anyone's.
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "figcite-test",
    "GIT_AUTHOR_EMAIL": "figcite-test@example.invalid",
    "GIT_COMMITTER_NAME": "figcite-test",
    "GIT_COMMITTER_EMAIL": "figcite-test@example.invalid",
}


def _git(repo: Path, *args: str) -> str:
    env = {**os.environ, **_GIT_ENV}
    out = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env=env,
        timeout=60,
    )
    return out.stdout.strip()


@pytest.fixture
def repo(tmp_path) -> tuple[Path, str]:
    """A real git repository with one commit, and that commit's full id."""
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q")
    _git(r, "commit", "-q", "--allow-empty", "-m", "one")
    head = _git(r, "rev-parse", "HEAD")
    assert len(head) == 40, head
    return r, head


# ------------------------------------------------------------------ _git_head


def test_git_head_reads_the_commit_of_the_directory_it_is_given(repo, tmp_path, monkeypatch):
    """The real `git`, asked about a repository that is NOT the process's cwd.

    The process sits in a second repository with a different commit, so a
    command that dropped `-C <cwd>` (or spelled it `-c`) would answer for the
    wrong tree or not at all, and one that captured nothing would crash on
    `None.strip()` and read as "no commit".
    """
    r, head = repo
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    _git(other, "commit", "-q", "--allow-empty", "-m", "two")
    other_head = _git(other, "rev-parse", "HEAD")
    assert other_head != head
    monkeypatch.chdir(other)

    assert mplhook._git_head(str(r)) == head
    assert mplhook._git_head(str(other)) == other_head

    # Refusal in the same test: a directory that is not a repository has no
    # commit, and git saying so is not an exception.
    plain = tmp_path / "plain"
    plain.mkdir()
    assert mplhook._git_head(str(plain)) is None


def test_git_head_sends_one_exact_command(monkeypatch, tmp_path):
    """What is handed to `subprocess.run`, compared whole.

    The timeout is the part no real repository can show: without it a git
    stuck on a lock or a network filesystem hangs the user's plotting script
    in `savefig`, forever, for the sake of a provenance field.
    """
    calls = []

    def fake_run(*args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args[0], 0, stdout="  abc123\n", stderr="")

    monkeypatch.setattr(mplhook.subprocess, "run", fake_run)
    assert mplhook._git_head(str(tmp_path)) == "abc123"
    assert calls == [
        (
            (["git", "-C", str(tmp_path), "rev-parse", "HEAD"],),
            {"capture_output": True, "text": True, "timeout": 10},
        )
    ]


def test_git_head_that_times_out_is_no_commit(monkeypatch, tmp_path):
    """A git that outlives its timeout is "no commit", never a crash in savefig."""
    answers = iter(
        [
            subprocess.TimeoutExpired(["git"], 10),
            subprocess.CompletedProcess(["git"], 0, stdout="def456\n", stderr=""),
        ]
    )

    def fake_run(*_a, **_kw):
        a = next(answers)
        if isinstance(a, BaseException):
            raise a
        return a

    monkeypatch.setattr(mplhook.subprocess, "run", fake_run)
    assert mplhook._git_head(str(tmp_path)) is None
    # Positive control: the same stand-in's next answer is a commit, and is used.
    assert mplhook._git_head(str(tmp_path)) == "def456"


# ------------------------------------------------------- _busy and _handling


def test_busy_is_false_not_merely_falsy_on_a_thread_that_never_claimed_it():
    """`_busy() -> bool`. A thread that never claimed the flag has no
    `in_hook` attribute at all, so the answer there is the getattr default;
    `None` would pass every `if _busy():` and still break the annotation the
    function promises (and `_handling` would then restore `None`)."""
    import threading

    seen = []

    def probe():
        seen.append(mplhook._busy())
        with mplhook._handling():
            seen.append(mplhook._busy())
            with mplhook._handling():
                seen.append(mplhook._busy())
            seen.append(mplhook._busy())
        seen.append(mplhook._busy())
        seen.append(getattr(mplhook._state, "in_hook", "absent"))

    t = threading.Thread(target=probe)
    t.start()
    t.join()
    assert seen == [False, True, True, True, False, False]
    assert [type(v) for v in seen] == [bool] * 6
