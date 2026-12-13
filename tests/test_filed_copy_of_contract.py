r"""`clipboard._filed_copy_of`: which library file a re-copied image is matched to.

When the watcher sees an image copied again that it has already filed, it
announces `RECOPIED <md5> <width> <height>`, and `watch` hands back whatever
this returns. The wrong file handed back puts another figure, with another
figure's caption, on the user's clipboard.

Issue #19: the nightly mutation run left 10 of its mutants alive. Its tests
put one or two sidecars in the library and asked whether a handback line was
sent, so nothing observed the prefix length, its case, a sidecar that cannot
be read being skipped rather than ending the search, a sidecar whose image is
gone, which of two matches wins, or the encoding a sidecar is read in.

The library is listed in name order here (a real directory lists in whatever
order its filesystem keeps), so a sidecar that cannot be read sorts ahead of
the match and a search that stops at it is seen to miss.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest

from figcite import clipboard, store

MD5 = "3142010b5699303e1df75fdf4e27cccb"


class _SortedDir(type(Path())):
    """A library folder whose listing comes back in name order."""

    def glob(self, pattern, *args, **kwargs):
        return iter(sorted(super().glob(pattern, *args, **kwargs)))


@pytest.fixture
def library(tmp_path, monkeypatch):
    lib = _SortedDir(tmp_path / "library")
    lib.mkdir()
    monkeypatch.setattr(store, "LIBRARY", lib)
    return lib


# Newer than every real match below, so a decoy the search wrongly takes in
# wins `max(..., key=mtime)` and changes the answer instead of losing to it.
DECOY_MTIME = 1_700_000_900


def _filed(lib, name, *, png, width=40, height=30, mtime=DECOY_MTIME, image=True):
    """A library image and the sidecar filing writes beside it."""
    if image:
        (lib / name).write_bytes(b"\x89PNG stand-in")
        os.utime(lib / name, (mtime, mtime))
    capture = {"png": png, "width": width, "height": height}
    (lib / f"{name}.figcite.json").write_text(
        json.dumps({"source_detail": {"clipboard_capture": capture}}, ensure_ascii=False),
        encoding="utf-8",
    )
    return lib / name


def _staged(md5_8: str, folder: str = r"C:\Users\Jane Doe\.figcite\staging") -> str:
    return rf"{folder}\clip-20261209-101112-{md5_8}.png"


def test_the_newest_filed_image_with_this_prefix_and_size_is_the_match(library):
    # Each of these sorts ahead of the matches and must be passed over, not
    # end the search. Each decoy that has an image is the newest file in the
    # library, so a search that took one in would return it.
    (library / "a-not-json.png.figcite.json").write_text("{", encoding="utf-8")
    (library / "b-no-detail.png.figcite.json").write_text("{}", encoding="utf-8")
    (library / "c-not-a-dict.png.figcite.json").write_text(
        json.dumps({"source_detail": []}), encoding="utf-8"
    )
    (library / "d-folder.png.figcite.json").mkdir()
    _filed(library, "e-image-gone.png", png=_staged("3142010B"), image=False)
    _filed(library, "f-other-capture.png", png=_staged("AAAABBBB"))
    # The prefix is the md5's first EIGHT characters: nine would not match.
    _filed(library, "g-nine.png", png=_staged("3142010B5"))
    _filed(library, "h-seven.png", png=_staged("3142010-"))
    # Only the file's NAME carries the prefix, not the folder it was in: a
    # search of the whole path would match this one, the right size, and
    # return it as the newest.
    _filed(library, "i-in-folder-name.png", png=_staged("AAAABBBB", r"C:\x-3142010B.y"))
    _filed(library, "j-wrong-width.png", png=_staged("3142010B"), width=41)
    _filed(library, "k-wrong-height.png", png=_staged("3142010B"), height=31)
    _filed(library, "l-no-png.png", png=None)
    newest = _filed(library, "m-newest.png", png=_staged("3142010b"), mtime=1_700_000_200)
    _filed(library, "n-older.png", png=_staged("3142010B"), mtime=1_700_000_100)
    _filed(library, "o-oldest.png", png=_staged("3142010B"), mtime=1_700_000_000)
    assert max(1_700_000_200, 1_700_000_100) < DECOY_MTIME

    assert clipboard._filed_copy_of(MD5, "40", "30") == newest
    # Upper-case md5 from the watcher matches a lower-case name, and the other
    # way about.
    assert clipboard._filed_copy_of(MD5.upper(), "40", "30") == newest
    # The size must agree too; and nothing at all matching is None.
    assert clipboard._filed_copy_of(MD5, "41", "30") == library / "j-wrong-width.png"
    assert clipboard._filed_copy_of(MD5, "40", "31") == library / "k-wrong-height.png"
    assert clipboard._filed_copy_of(MD5, "40", "32") is None
    assert clipboard._filed_copy_of("ffffffff" + MD5[8:], "40", "30") is None


def test_an_empty_library_has_no_match(library):
    assert clipboard._filed_copy_of(MD5, "40", "30") is None
    only = _filed(library, "only.png", png=_staged("3142010B"))
    assert clipboard._filed_copy_of(MD5, "40", "30") == only


def test_a_sidecar_is_read_as_utf_8_whatever_the_locale(library, monkeypatch):
    r"""Filing writes the sidecar as UTF-8. A profile folder named "Ágnes"
    encodes "Á" as C3 81, and 0x81 has no character in Windows-1252, so read
    in that locale's encoding the sidecar fails to decode and the figure is
    never found. pathlib asks `io.text_encoding` what an unnamed encoding
    means, so the locale is modelled there."""
    monkeypatch.setattr(io, "text_encoding", lambda encoding, stacklevel=2: encoding or "cp1252")
    probe = library / "probe.txt"
    probe.write_bytes("Á".encode("utf-8"))
    with pytest.raises(UnicodeDecodeError):
        probe.read_text()
    probe.unlink()

    filed = _filed(library, "fig.png", png=_staged("3142010B", r"C:\Users\Ágnes\.figcite\staging"))
    assert clipboard._filed_copy_of(MD5, "40", "30") == filed
