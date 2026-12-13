r"""`clipboard.staging_dirs`: the Windows path of the capture queue and its WSL view.

The watcher writes captures there and `figcite pending`, `watch` and the web
UI read them back, so a wrong path is a queue nobody drains.

Issue #19: the nightly mutation run left 6 of its 25 mutants alive. No test
read the default path at all: conftest sets `FIGCITE_STAGING_WIN` for every
test, so the override was the only route ever taken, and nothing compared the
path built from the Windows profile, the trimming of its trailing backslash,
what an empty override means, or the refusal's wording.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from figcite import clipboard


def test_the_staging_override_is_used_as_given_and_translated(monkeypatch):
    converted = []
    monkeypatch.setenv("FIGCITE_STAGING_WIN", "D:\\queue\\figcite")
    monkeypatch.setattr(
        clipboard, "win_to_wsl", lambda p: converted.append(p) or "/mnt/d/queue/figcite"
    )
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: pytest.fail("asked for the profile"))

    assert clipboard.staging_dirs() == ("D:\\queue\\figcite", Path("/mnt/d/queue/figcite"))
    assert converted == ["D:\\queue\\figcite"]


@pytest.mark.parametrize("override", [None, ""])
def test_staging_is_under_the_windows_profile_and_refused_without_one(monkeypatch, override):
    """An unset or empty `FIGCITE_STAGING_WIN` names no queue, so the default,
    `<profile>\\.figcite\\staging`, is used. With no profile there is no
    default, and the refusal names the PowerShell it tried."""
    if override is None:
        monkeypatch.delenv("FIGCITE_STAGING_WIN", raising=False)
    else:
        monkeypatch.setenv("FIGCITE_STAGING_WIN", override)
    converted = []
    monkeypatch.setattr(clipboard, "win_to_wsl", lambda p: converted.append(p) or "/mnt/c/staging")

    # A trailing backslash on the profile does not double the separator, and
    # only backslashes are trimmed: a user named MAX keeps the X.
    for profile in ("C:\\Users\\MAX", "C:\\Users\\MAX\\\\"):
        monkeypatch.setattr(clipboard, "_win_userprofile", lambda p=profile: p)
        assert clipboard.staging_dirs() == (
            "C:\\Users\\MAX\\.figcite\\staging",
            Path("/mnt/c/staging"),
        )
    assert converted == ["C:\\Users\\MAX\\.figcite\\staging"] * 2

    for profile in (None, ""):
        monkeypatch.setattr(clipboard, "_win_userprofile", lambda p=profile: p)
        with pytest.raises(RuntimeError) as refused:
            clipboard.staging_dirs()
        assert str(refused.value) == (
            "could not read $env:USERPROFILE via powershell.exe -- is this WSL with "
            f"Windows interop enabled? (tried {clipboard.PS_EXE})"
        )
    assert converted == ["C:\\Users\\MAX\\.figcite\\staging"] * 2
