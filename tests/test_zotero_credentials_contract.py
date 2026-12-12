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
import subprocess
import sys
from pathlib import Path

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


# ------------------------------------------------------------------ _from_file


def test_an_unreadable_config_names_the_file_and_the_parse_error(config):
    """A truncated or hand-mangled file is "not configured", and the message
    says which file and what is wrong with it. The control: the same path,
    once valid, is read."""
    config.parent.mkdir(parents=True)
    fd = os.open(config, os.O_WRONLY | os.O_CREAT, 0o600)
    os.close(fd)
    torn = '{"api_key": "k", '
    config.write_text(torn, encoding="utf-8")
    # The parser's own words for this text, which differ between Pythons.
    with pytest.raises(json.JSONDecodeError) as parse:
        json.loads(torn)

    with pytest.raises(zotero.NotConfigured) as e:
        zotero.credentials()
    assert str(e.value) == f"could not read {config}: {parse.value}"
    assert isinstance(e.value.__cause__, json.JSONDecodeError)

    config.write_text('{"api_key": "k", "library_id": "5"}', encoding="utf-8")
    assert zotero.credentials() == ("k", "5", "user")


def test_a_loosened_config_is_refused_with_the_fix_and_tightened_is_read(config):
    zotero.save_credentials("k", "1", "group")
    config.chmod(0o640)

    with pytest.raises(zotero.NotConfigured) as e:
        zotero.credentials()
    assert str(e.value) == (
        f"{config} is mode 640 and holds a live API key; "
        f"refusing to read it. Fix with: chmod 600 {config}"
    )

    config.chmod(0o600)
    assert zotero.credentials() == ("k", "1", "group")


# A second Python reads the config the way the clipboard watcher does: no
# exported variables, the file alone. It prints what `credentials()` returned,
# or the refusal.
DRIVER = """
import json
from figcite import zotero
try:
    print(json.dumps({"credentials": list(zotero.credentials())}))
except zotero.NotConfigured as e:
    print(json.dumps({"refused": str(e)}))
"""


def read_under_ascii_locale(cfg: Path) -> dict:
    """Run DRIVER against this checkout's `figcite` (under mutmut, the mutated
    copy, with the same mutant active) in a C locale with UTF-8 mode off, so
    the locale encoding is ASCII."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("LC_", "PYTHON")) and k not in ALL_VARS
    }
    env.update(
        LANG="C",
        LC_ALL="C",
        PYTHONUTF8="0",
        PYTHONCOERCECLOCALE="0",
        PYTHONPATH=str(Path(zotero.__file__).resolve().parents[1]),
        FIGCITE_ZOTERO_CONFIG=str(cfg),
    )
    probe = "import locale, sys; print(sys.flags.utf8_mode, locale.getpreferredencoding(False))"
    # The control that this runs where it matters: not in UTF-8 mode, and
    # under a locale encoding that is not UTF-8. The timeouts are hang guards.
    mode = subprocess.run(
        [sys.executable, "-c", probe], env=env, capture_output=True, text=True, timeout=60
    )
    utf8_mode, encoding = mode.stdout.split()
    assert utf8_mode == "0"
    assert "utf" not in encoding.lower().replace("-", ""), encoding

    done = subprocess.run(
        [sys.executable, "-c", DRIVER], env=env, capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, f"the driver failed:\n{done.stderr}"
    return json.loads(done.stdout)


def test_a_utf8_config_is_read_under_a_non_utf8_locale(config):
    """The config is JSON, and JSON is UTF-8. A file another tool wrote with
    its text unescaped (here a note beside the key) cannot be decoded in an
    ASCII locale, so read in the locale's encoding it was refused as
    "could not read", and the watcher, which reads nothing else, never
    resolved against the library. `encoding=None` survived."""
    zotero.save_credentials("k", "1", "group")
    config.write_bytes(
        '{"api_key": "k", "library_id": "1", "library_type": "group", '
        '"note": "Gruppe für Größe"}'.encode("utf-8")
    )

    # The control: this process, in UTF-8 mode, reads it either way. (It also
    # tells mutmut this test covers `_from_file`; the second Python is not
    # traced.)
    assert zotero.credentials() == ("k", "1", "group")

    assert read_under_ascii_locale(config) == {"credentials": ["k", "1", "group"]}


# ----------------------------------------------------------------- credentials


def test_the_unprefixed_zotero_variables_are_read(config, monkeypatch):
    """`ZOTERO_API_KEY` and friends are what other Zotero tools already use, so
    a shell that has them set needs nothing more. Nothing set this file up."""
    monkeypatch.setenv("ZOTERO_API_KEY", "plain-key")
    monkeypatch.setenv("ZOTERO_LIBRARY_ID", "77")
    monkeypatch.setenv("ZOTERO_LIBRARY_TYPE", "group")

    assert zotero.credentials() == ("plain-key", "77", "group")
    assert not config.exists()


def test_each_source_is_overridden_by_the_one_before_it(config, monkeypatch):
    """FIGCITE_* over ZOTERO_* over the file, field by field."""
    zotero.save_credentials("file-key", "111", "user")
    assert zotero.credentials() == ("file-key", "111", "user")

    monkeypatch.setenv("ZOTERO_API_KEY", "plain-key")
    monkeypatch.setenv("ZOTERO_LIBRARY_ID", "222")
    monkeypatch.setenv("ZOTERO_LIBRARY_TYPE", "group")
    assert zotero.credentials() == ("plain-key", "222", "group")

    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "figcite-key")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", "333")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_TYPE", "user")
    assert zotero.credentials() == ("figcite-key", "333", "user")


def test_the_library_type_is_read_in_any_case_and_defaults_to_user(config, monkeypatch):
    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "k")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", "1")
    assert zotero.credentials() == ("k", "1", "user")

    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_TYPE", "Group")
    assert zotero.credentials() == ("k", "1", "group")


NOT_CONFIGURED = (
    "no Zotero credentials. Run `figcite zotero configure --api-key ... "
    "--library-id ... --type group`, or set FIGCITE_ZOTERO_API_KEY and "
    "FIGCITE_ZOTERO_LIBRARY_ID"
)


@pytest.mark.parametrize("missing", ["FIGCITE_ZOTERO_API_KEY", "FIGCITE_ZOTERO_LIBRARY_ID"])
def test_a_missing_key_or_library_says_how_to_configure_one(config, monkeypatch, missing):
    """Either half alone is not a configuration. The refusal is the user's
    only instruction, so it is compared whole. The control: both halves set."""
    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "k")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", "1")
    assert zotero.credentials() == ("k", "1", "user")

    monkeypatch.delenv(missing)
    with pytest.raises(zotero.NotConfigured) as e:
        zotero.credentials()
    assert str(e.value) == NOT_CONFIGURED
    assert zotero.configured() is False


def test_a_library_type_zotero_has_no_library_for_is_refused_by_name(config, monkeypatch):
    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "k")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", "1")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_TYPE", "Team")

    with pytest.raises(zotero.NotConfigured) as e:
        zotero.credentials()
    assert str(e.value) == "library type must be 'user' or 'group', got 'team'"

    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_TYPE", "group")
    assert zotero.credentials() == ("k", "1", "group")
