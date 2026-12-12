"""Zotero credentials on disk and in the environment, compared whole.

Issue #19: the nightly mutation run left `save_credentials`, `_from_file` and
`credentials` with 31 surviving mutants between them. Their tests checked that
a saved key could be read back and that a loosened file was refused, so
nothing looked at the default library type, a config folder whose parents do
not exist yet, the mode the file is created with (as opposed to the mode it is
`chmod`-ed to afterwards), the encoding the file is read in, the unprefixed
`ZOTERO_*` variables, or the wording of any refusal.

So each test here compares what is written, read or raised exactly, and every
test that asserts a refusal also asserts the valid input beside it succeeding.
The encoding test reads the file in a second Python under a real non-UTF-8
locale, because this process runs in UTF-8 mode and cannot show the difference.

conftest points `FIGCITE_ZOTERO_CONFIG` at a scratch file and unsets every
Zotero variable; each test here moves `CONFIG_FILE` again, into its own
`tmp_path`.
"""

from __future__ import annotations

import json
import os
import stat

import pytest

from figcite import zotero

ALL_VARS = (
    "FIGCITE_ZOTERO_API_KEY",
    "ZOTERO_API_KEY",
    "FIGCITE_ZOTERO_LIBRARY_ID",
    "ZOTERO_LIBRARY_ID",
    "FIGCITE_ZOTERO_LIBRARY_TYPE",
    "ZOTERO_LIBRARY_TYPE",
)


@pytest.fixture
def config(monkeypatch, tmp_path):
    """A config file whose folder and the folder's parent do not exist yet, as
    on a first `figcite zotero configure`, and no Zotero variable set."""
    for var in ALL_VARS:
        monkeypatch.delenv(var, raising=False)
    cfg = tmp_path / "home" / ".config" / "figcite" / "zotero.json"
    monkeypatch.setattr(zotero, "CONFIG_FILE", cfg)
    return cfg


@pytest.fixture
def umask_022():
    """The usual umask, set explicitly: the creation-mode test reads the
    permission bits `os.open` leaves, and a umask of 077 would hide a wrong
    mode by clearing it."""
    old = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(old)


# ------------------------------------------------------------ save_credentials


def test_save_writes_the_three_fields_and_defaults_to_a_user_library(config):
    """Called without a type, as `figcite zotero configure` does for a
    personal library. A default other than "user" refuses that call outright.
    The folder and its parent are made: a first run has neither."""
    assert not config.parent.parent.exists(), "control: the folder's parent is not there yet"

    returned = zotero.save_credentials("secret-key", "6532713")

    assert returned == config
    assert config.read_bytes() == (
        b'{"api_key": "secret-key", "library_id": "6532713", "library_type": "user"}'
    )
    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    assert zotero.credentials() == ("secret-key", "6532713", "user")


def test_save_writes_a_group_library_when_asked(config):
    zotero.save_credentials("k2", "42", "group")
    assert json.loads(config.read_text(encoding="utf-8")) == {
        "api_key": "k2",
        "library_id": "42",
        "library_type": "group",
    }


def test_save_refuses_a_type_zotero_has_no_library_for_and_writes_nothing(config):
    """The refusal names both legal types and the one given, and leaves no
    file behind. The control in the same test: a legal type is written."""
    with pytest.raises(ValueError) as e:
        zotero.save_credentials("k", "1", "team")
    assert str(e.value) == "library type must be 'user' or 'group', got 'team'"
    assert not config.exists()

    zotero.save_credentials("k", "1", "group")
    assert zotero.credentials() == ("k", "1", "group")


def test_the_file_is_created_0600_not_chmodded_to_it_afterwards(config, umask_022, monkeypatch):
    """`os.open(..., 0o600)` makes the file private from its first byte. Left
    to the default mode, it is 0o755 under this umask while the key is being
    written, and only the `chmod` after the write closes it: the window the
    comment in `save_credentials` exists to rule out. The final mode alone
    cannot show this, so the mode is read while the key is being written."""
    seen = []
    real_dump = json.dump

    def dump_and_look(obj, fh, *a, **kw):
        seen.append(stat.S_IMODE(os.fstat(fh.fileno()).st_mode))
        return real_dump(obj, fh, *a, **kw)

    monkeypatch.setattr(zotero.json, "dump", dump_and_look)

    zotero.save_credentials("secret-key", "1")

    assert seen == [0o600], f"the key was written into a file of mode {seen[0]:o}"
    assert stat.S_IMODE(config.stat().st_mode) == 0o600


def test_saving_over_a_loosened_file_tightens_it(config, umask_022):
    """`os.open`'s mode applies only when it CREATES the file; an existing
    0644 file keeps 0644 unless it is `chmod`-ed."""
    config.parent.mkdir(parents=True)
    config.write_text("{}", encoding="utf-8")
    config.chmod(0o644)

    zotero.save_credentials("new-key", "7")

    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    assert zotero.credentials() == ("new-key", "7", "user")
