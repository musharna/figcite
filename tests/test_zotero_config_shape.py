"""The credentials file: its shape when read, and its mode while written.

1. `_from_file` caught a file that does not parse, but not one that parses to
   the wrong shape. A JSON list, string or number raised AttributeError
   (`.get` on it), and a non-string `library_type` raised AttributeError from
   `.lower()` in `credentials()`. Neither is NotConfigured, so each escaped
   `configured()` and `resolve()`, whose contract is to report an unusable
   configuration rather than raise.

2. `save_credentials` over an EXISTING file: `os.open`'s 0600 applies only to
   a file it creates, so an existing 0644 file was truncated and given the new
   key while still 0644, and only the `chmod` after the write closed it -- the
   window the comment in `save_credentials` says it rules out. (The existing
   test of that window saves to a new file.)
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
    for var in ALL_VARS:
        monkeypatch.delenv(var, raising=False)
    cfg = tmp_path / "figcite" / "zotero.json"
    cfg.parent.mkdir()
    monkeypatch.setattr(zotero, "CONFIG_FILE", cfg)
    return cfg


def write(cfg, obj) -> None:
    cfg.write_text(json.dumps(obj), encoding="utf-8")
    cfg.chmod(0o600)


@pytest.mark.parametrize(
    "obj, kind",
    [([], "list"), (["k", "1"], "list"), ("k", "str"), (42, "int"), (None, "NoneType")],
)
def test_a_config_that_is_not_an_object_is_not_configured(config, obj, kind):
    write(config, obj)

    with pytest.raises(zotero.NotConfigured) as e:
        zotero.credentials()
    assert str(e.value) == (
        f"{config} holds a JSON {kind} where an object with api_key and library_id was expected"
    )
    assert zotero.configured() is False
    r = zotero.resolve("Root hair growth in badger burrows")
    assert r["available"] is False
    assert r["evidence"] == f"Zotero not configured ({e.value})"

    # Positive control: the same file holding an object is read.
    write(config, {"api_key": "k", "library_id": "1", "library_type": "group"})
    assert zotero.credentials() == ("k", "1", "group")
    assert zotero.configured() is True


@pytest.mark.parametrize(
    "field, value, kind",
    [
        ("api_key", ["k"], "list"),
        ("api_key", {"k": 1}, "dict"),
        ("library_id", 1.5, "float"),
        ("library_id", True, "bool"),
    ],
)
def test_a_field_of_the_wrong_type_is_not_configured_by_name(config, field, value, kind):
    good = {"api_key": "k", "library_id": "1", "library_type": "group"}
    write(config, {**good, field: value})

    with pytest.raises(zotero.NotConfigured) as e:
        zotero.credentials()
    assert str(e.value) == f"{config}: {field} must be a string, not a JSON {kind}"
    assert zotero.configured() is False

    write(config, good)
    assert zotero.credentials() == ("k", "1", "group")


@pytest.mark.parametrize("value", [1, ["group"], True, {"type": "group"}])
def test_a_library_type_that_is_not_a_string_is_refused_as_a_type(config, value):
    """Refused in the words `credentials()` uses for a type string Zotero has
    no library for: a number or a list is one more value that is neither."""
    good = {"api_key": "k", "library_id": "1", "library_type": "group"}
    write(config, {**good, "library_type": value})

    with pytest.raises(zotero.NotConfigured) as e:
        zotero.credentials()
    assert str(e.value) == f"library type must be 'user' or 'group', got {value!r}"
    assert zotero.configured() is False

    write(config, good)
    assert zotero.credentials() == ("k", "1", "group")


def test_a_hand_written_numeric_library_id_is_read_as_its_digits(config):
    """A library ID IS a number, and `"library_id": 6532713` is the natural
    way to write one by hand; it worked before this check, and still does."""
    write(config, {"api_key": "k", "library_id": 6532713, "library_type": "group"})

    assert zotero.credentials() == ("k", "6532713", "group")


def test_a_null_field_is_absent_not_wrong(config, monkeypatch):
    write(config, {"api_key": "k", "library_id": "1", "library_type": None})
    assert zotero.credentials() == ("k", "1", "user")

    write(config, {"api_key": None, "library_id": "1"})
    with pytest.raises(zotero.NotConfigured) as e:
        zotero.credentials()
    assert str(e.value).startswith("no Zotero credentials.")
    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "from-env")
    assert zotero.credentials() == ("from-env", "1", "user")


@pytest.fixture
def umask_022():
    old = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(old)


def test_saving_over_a_loose_file_never_holds_the_key_in_it(config, umask_022, monkeypatch):
    # What this guards: the key is only ever written into a 0600 file, and the
    # config ends up holding exactly the new JSON. `save_credentials` writes a
    # new file and renames it over this one, so there is no truncate step
    # today; the old file is kept LONGER than its replacement so that a change
    # back to writing in place, without truncating, leaves a tail and fails the
    # byte-for-byte check below.
    old = json.dumps({"api_key": "an-old-key-" + "x" * 80, "library_id": "123456789"})
    config.write_text(old, encoding="utf-8")
    config.chmod(0o644)
    new = json.dumps({"api_key": "new-secret", "library_id": "7", "library_type": "group"})
    assert len(new) < len(old)
    seen = []
    real_dump = json.dump

    def dump_and_look(obj, fh, *a, **kw):
        seen.append(stat.S_IMODE(os.fstat(fh.fileno()).st_mode))
        return real_dump(obj, fh, *a, **kw)

    monkeypatch.setattr(zotero.json, "dump", dump_and_look)

    assert zotero.save_credentials("new-secret", "7", "group") == config

    assert seen == [0o600], f"the key was written into a file of mode {seen[0]:o}"
    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    assert config.read_text(encoding="utf-8") == new
    assert zotero.credentials() == ("new-secret", "7", "group")


def test_saving_writes_through_a_symlinked_config(config, tmp_path):
    """A config kept in a dotfiles folder and linked into place stays a link:
    the key is written to the file it names, as before."""
    real = tmp_path / "dotfiles" / "zotero.json"
    real.parent.mkdir()
    real.write_text("{}", encoding="utf-8")
    real.chmod(0o600)
    config.symlink_to(real)

    zotero.save_credentials("k", "1")

    assert config.is_symlink()
    assert json.loads(real.read_text(encoding="utf-8"))["api_key"] == "k"
    assert stat.S_IMODE(real.stat().st_mode) == 0o600
