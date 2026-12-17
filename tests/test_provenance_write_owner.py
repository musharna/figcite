"""A sidecar or image that `_replace_with` replaces keeps its owner and group.

Before the atomic write, `write_sidecar` truncated the sidecar in place and
`embed` let Pillow open the existing destination, so the inode -- and with it
the owner and group a shared drive or a deliberate `chown` had set -- survived
a retag. A rename gives the path a new inode owned by whoever ran figcite; the
permission bits were copied across and the owner was not (review of #124).

Changing a file's owner needs root, so the tests that set a foreign owner run
only as root; without root, a group the writer belongs to can still be kept,
and that test runs wherever the writer has a second group. Where the owner cannot be kept --
not root and not a member of the group -- the write still happens and the
file takes the writer's owner, as any new file would: that fallback is
deliberate and tested here with `os.chown` refusing.
"""

from __future__ import annotations

import os
import sys

import pytest
from PIL import Image

from figcite import provenance
from figcite.provenance import (
    Record,
    embed,
    read_embedded,
    read_sidecar,
    sidecar_path,
    write_sidecar,
)

posix_root = pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() != 0, reason="setting a foreign owner needs root"
)
OTHER_UID, OTHER_GID = 12345, 23456


@posix_root
def test_a_replaced_sidecar_keeps_its_owner_and_group(tmp_path):
    img = tmp_path / "fig.png"
    write_sidecar(img, Record(citation="old"))
    side = sidecar_path(img)
    # Positive control: a sidecar written fresh belongs to the writer.
    assert (os.stat(side).st_uid, os.stat(side).st_gid) == (os.geteuid(), os.getegid())

    os.chown(side, OTHER_UID, OTHER_GID)
    os.chmod(side, 0o640)
    write_sidecar(img, Record(citation="new"))
    st = os.stat(side)
    assert read_sidecar(img).citation == "new"
    assert (st.st_uid, st.st_gid) == (OTHER_UID, OTHER_GID)
    assert st.st_mode & 0o7777 == 0o640


@posix_root
def test_a_retagged_image_keeps_its_owner_and_group(tmp_path):
    src = tmp_path / "fig.png"
    Image.effect_noise((32, 24), 50).convert("RGB").save(src)
    os.chown(src, OTHER_UID, OTHER_GID)
    embed(src, src, Record(citation="Harris 2020"))
    st = os.stat(src)
    assert read_embedded(src.read_bytes()).citation == "Harris 2020"
    assert (st.st_uid, st.st_gid) == (OTHER_UID, OTHER_GID)


def _other_group():
    if sys.platform == "win32":
        return None
    return next((g for g in os.getgroups() if g != os.getegid()), None)


@pytest.mark.skipif(_other_group() is None, reason="the writer belongs to one group only")
def test_a_replaced_sidecar_keeps_a_group_the_writer_belongs_to(tmp_path):
    """No root needed: a file's owner may move it to any group they are in."""
    img = tmp_path / "fig.png"
    write_sidecar(img, Record(citation="old"))
    assert os.stat(sidecar_path(img)).st_gid != _other_group()  # positive control
    os.chown(sidecar_path(img), -1, _other_group())
    write_sidecar(img, Record(citation="new"))
    assert read_sidecar(img).citation == "new"
    assert os.stat(sidecar_path(img)).st_gid == _other_group()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX owners")
def test_where_the_owner_cannot_be_kept_the_write_still_happens(tmp_path, monkeypatch):
    """Not root: chown to another user is refused (EPERM). Keeping the group
    alone is tried next; if that is refused too, the file is the writer's."""
    img = tmp_path / "fig.png"
    write_sidecar(img, Record(citation="old"))
    os.chmod(sidecar_path(img), 0o640)
    calls = []

    def refusing_chown(path, uid, gid):
        calls.append((uid, gid))
        raise PermissionError(1, "Operation not permitted", path)

    monkeypatch.setattr(provenance.os, "chown", refusing_chown)
    write_sidecar(img, Record(citation="new"))
    st = os.stat(sidecar_path(img))
    assert read_sidecar(img).citation == "new"
    assert (st.st_uid, st.st_gid) == (os.geteuid(), os.getegid())
    assert st.st_mode & 0o777 == 0o640  # the permission bits are still kept
    assert calls == [(st.st_uid, st.st_gid), (-1, st.st_gid)]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["fig.png.figcite.json"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX owners")
def test_a_new_file_is_not_chowned(tmp_path, monkeypatch):
    """Nothing to keep: a file that did not exist is created as any file is."""
    calls = []
    monkeypatch.setattr(provenance.os, "chown", lambda *a: calls.append(a))
    write_sidecar(tmp_path / "fig.png", Record(citation="x"))
    assert calls == []
    assert read_sidecar(tmp_path / "fig.png").citation == "x"
