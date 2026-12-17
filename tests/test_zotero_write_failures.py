"""What the two writers leave behind when a step fails.

Both the snapshot and the credentials file are written beside the file they
replace and renamed over it. A write that fails partway must leave the old
file whole (a cut-short config is a configuration that no longer parses, and
the working key gone with it), the temporary must not be left behind, the
descriptor must be closed, and the error must reach the caller.

The partial-write tests run a second Python under a real `RLIMIT_FSIZE`, so
the kernel refuses the write, not a stand-in.
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
import textwrap

import pytest

from figcite import zotero


def open_fds() -> set[str]:
    return set(os.listdir("/proc/self/fd"))


CONFIG_CHILD = textwrap.dedent(
    """
    import os, resource, signal, sys
    from pathlib import Path
    from figcite import zotero

    cfg = Path(sys.argv[1])
    zotero.CONFIG_FILE = cfg
    zotero.save_credentials("old-key", "1", "group")        # the working config
    good = cfg.read_bytes()

    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)            # EFBIG, not a kill
    resource.setrlimit(resource.RLIMIT_FSIZE, (len(good), resource.RLIM_INFINITY))
    try:
        zotero.save_credentials("k" * 4096, "2", "user")     # longer than the limit
    except OSError as e:
        print("raised", e.errno)
    else:
        print("no error")
    resource.setrlimit(resource.RLIMIT_FSIZE, (resource.RLIM_INFINITY,) * 2)
    print("intact" if cfg.read_bytes() == good else "damaged")
    print(oct(cfg.stat().st_mode & 0o777))
    print(sorted(p.name for p in cfg.parent.iterdir()))
    """
)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="RLIMIT_FSIZE semantics")
def test_a_credentials_write_that_fails_partway_leaves_the_working_config(tmp_path):
    out = subprocess.run(
        [sys.executable, "-c", CONFIG_CHILD, str(tmp_path / "figcite" / "zotero.json")],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert out.returncode == 0, out.stderr
    assert out.stdout.splitlines() == [
        f"raised {errno.EFBIG}",
        "intact",
        "0o600",
        "['zotero.json']",  # and no half-written temporary beside it
    ]


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="needs /proc")
def test_a_credentials_rename_that_fails_leaves_the_config_and_closes_the_file(
    monkeypatch, tmp_path
):
    cfg = tmp_path / "zotero.json"
    old = json.dumps({"api_key": "old-key", "library_id": "1"})
    cfg.write_text(old, encoding="utf-8")
    cfg.chmod(0o600)
    monkeypatch.setattr(zotero, "CONFIG_FILE", cfg)

    def refuse(src, dst):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(zotero.os, "replace", refuse)
    before = open_fds()

    with pytest.raises(PermissionError):
        zotero.save_credentials("new-key", "2")

    assert open_fds() == before
    assert cfg.read_text(encoding="utf-8") == old
    assert sorted(p.name for p in tmp_path.iterdir()) == ["zotero.json"]

    # Positive control: with the rename back, the same call writes.
    monkeypatch.undo()
    monkeypatch.setattr(zotero, "CONFIG_FILE", cfg)
    zotero.save_credentials("new-key", "2")
    assert json.loads(cfg.read_text(encoding="utf-8"))["api_key"] == "new-key"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["zotero.json"]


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
