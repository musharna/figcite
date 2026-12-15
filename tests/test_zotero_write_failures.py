"""What the two writers leave behind when a step fails.

`save_credentials` tightens an existing config before it truncates it; if the
tightening fails, the file must be left as it was (not emptied) and the
descriptor closed. `_write_whole` writes beside the snapshot and renames over
it; if the rename fails, the temporary file must not be left behind and the
error must reach the caller.
"""

from __future__ import annotations

import errno
import json
import os

import pytest

from figcite import zotero


def open_fds() -> set[str]:
    return set(os.listdir("/proc/self/fd"))


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="needs /proc")
def test_a_config_that_cannot_be_tightened_is_left_whole_and_closed(monkeypatch, tmp_path):
    cfg = tmp_path / "zotero.json"
    old = json.dumps({"api_key": "old-key", "library_id": "1"})
    cfg.write_text(old, encoding="utf-8")
    monkeypatch.setattr(zotero, "CONFIG_FILE", cfg)

    def refuse(fd, mode):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(zotero.os, "fchmod", refuse)
    before = open_fds()

    with pytest.raises(PermissionError):
        zotero.save_credentials("new-key", "2")

    assert open_fds() == before
    assert cfg.read_text(encoding="utf-8") == old

    # Positive control: with fchmod back, the same call writes.
    monkeypatch.undo()
    monkeypatch.setattr(zotero, "CONFIG_FILE", cfg)
    zotero.save_credentials("new-key", "2")
    assert json.loads(cfg.read_text(encoding="utf-8"))["api_key"] == "new-key"


def test_a_rename_that_fails_leaves_no_temporary_behind(tmp_path):
    """A directory where the snapshot belongs: the kernel refuses to rename a
    file over it (EISDIR), a real failure at the last step."""
    target = tmp_path / "user-1.json"
    target.mkdir()

    with pytest.raises(IsADirectoryError):
        zotero._write_whole(target, '{"items": []}')

    assert sorted(p.name for p in tmp_path.iterdir()) == ["user-1.json"]
    assert target.is_dir()

    # Positive control: the same write to a free name lands whole.
    target.rmdir()
    zotero._write_whole(target, '{"items": []}')
    assert target.read_text(encoding="utf-8") == '{"items": []}'
    assert sorted(p.name for p in tmp_path.iterdir()) == ["user-1.json"]


def test_a_temporary_name_is_never_reused(tmp_path, monkeypatch):
    """The temporary is created exclusively, so two writers in one process
    cannot share it; a clash is an error, not a silent overwrite."""
    target = tmp_path / "user-1.json"
    monkeypatch.setattr(zotero.os, "urandom", lambda n: b"\x00" * n)
    clash = tmp_path / f".user-1.json.{os.getpid()}.00000000.tmp"
    clash.write_text("another writer's half", encoding="utf-8")

    with pytest.raises(FileExistsError):
        zotero._write_whole(target, "{}")

    assert clash.read_text(encoding="utf-8") == "another writer's half"
    assert not target.exists()
