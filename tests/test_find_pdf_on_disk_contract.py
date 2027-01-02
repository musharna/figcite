"""`clipboard.find_pdfs_on_disk`: which folders are searched, how, and what comes back.

`infer_source` hands it the PDF name read off a reader's window title. Each
path it returns is opened and read, and a figure is credited to the paper only
if they agree, so a file missed -- or a wrong one found -- changes what a
figure is credited to.

mutmut run on the function alone left 30 of its 65 mutants alive; issue #19
lists the nightly run's survivors. The tests before these asked whether a
file was found in one root, so nothing observed the order of the roots, the
Windows profile's four folders, `extra`, the defaults used when no roots are
given, the `find` command line, the 45 s timeout, or a root whose search
raised being skipped rather than ending the search.

So each test here compares complete values: every `find` command run, in
order, with every keyword it was run with, and the exact path returned. The
`find` stand-in is checked against the real `find` in the last tests, which
drive the real binary over a real tree. Only the real binary shows what a
misspelt `-maxdepth` costs: GNU `find` reads a word that does not start with
`-` as one more path to search, so the search runs on, unbounded, and still
finds a file at depth 4 -- it is the file at depth 5 that tells them apart.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from figcite import clipboard

PROFILE = r"C:\Users\ada"


class _Done:
    def __init__(self, stdout=""):
        self.returncode, self.stdout, self.stderr = 0, stdout, ""


class _Find:
    """A `subprocess.run` stand-in that records every call whole.

    `hits` maps a root to the stdout its `find` prints; `raises` maps a root
    to the exception its `find` raises. Any other root prints nothing.
    """

    def __init__(self, hits=None, raises=None):
        self.calls = []
        self.hits = {str(k): v for k, v in (hits or {}).items()}
        self.raises = {str(k): v for k, v in (raises or {}).items()}

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        root = args[0][1]
        if root in self.raises:
            raise self.raises[root]
        return _Done(self.hits.get(root, ""))


def _call(root, name):
    """The one `find` call the function makes for `root`, as recorded."""
    return (
        (["find", str(root), "-maxdepth", "4", "-type", "f", "-iname", name],),
        {"capture_output": True, "text": True, "timeout": 45},
    )


def _dirs(*paths):
    for p in paths:
        p.mkdir(parents=True, exist_ok=True)
    return list(paths)


@pytest.fixture
def wsl(tmp_path, monkeypatch):
    """The Windows profile `C:\\Users\\ada`, translated to a real directory
    holding its four searched folders. Returns (home, converted), where
    `converted` lists every path handed to `win_to_wsl`."""
    home = tmp_path / "mnt-c-users-ada"
    _dirs(
        home / "Downloads",
        home / "Documents",
        home / "Zotero" / "storage",
        home / "Desktop",
    )
    converted = []

    def to_wsl(p):
        converted.append(p)
        return str(home) if p == PROFILE else "/nowhere"

    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: PROFILE)
    monkeypatch.setattr(clipboard, "win_to_wsl", to_wsl)
    return home, converted


# ------------------------------------------------- which roots, in which order


def test_roots_then_the_profiles_four_folders_then_extra_each_searched_once(
    tmp_path, monkeypatch, wsl
):
    home, converted = wsl
    a, b, e1, e2 = _dirs(tmp_path / "a", tmp_path / "b", tmp_path / "e1", tmp_path / "e2")
    searched = [
        a,
        b,
        home / "Downloads",
        home / "Documents",
        home / "Zotero" / "storage",
        home / "Desktop",
        e1,
        e2,
    ]

    # Found nowhere: every root is searched, in this order, and nothing comes back.
    find = _Find()
    monkeypatch.setattr(subprocess, "run", find)
    assert clipboard.find_pdfs_on_disk("Paper.PDF", roots=[a, b], extra=[e1, e2]) == []
    assert find.calls == [_call(r, "Paper.PDF") for r in searched]
    assert converted == [PROFILE]

    # Positive control: a hit in the very last root is returned, after every
    # root ahead of it was searched.
    hit = f"{e2}/x/Paper.pdf"
    find = _Find(hits={e2: hit + "\n"})
    monkeypatch.setattr(subprocess, "run", find)
    assert clipboard.find_pdfs_on_disk("Paper.PDF", roots=[a, b], extra=[e1, e2]) == [hit]
    assert find.calls == [_call(r, "Paper.PDF") for r in searched]


@pytest.mark.parametrize("profile", [None, ""])
def test_with_no_windows_profile_only_roots_and_extra_are_searched(tmp_path, monkeypatch, profile):
    """`_win_userprofile` returns None when PowerShell cannot be run, and ""
    when it runs and prints nothing; neither names a folder to search."""
    a, e = _dirs(tmp_path / "a", tmp_path / "e")
    converted = []
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: profile)
    monkeypatch.setattr(clipboard, "win_to_wsl", lambda p: converted.append(p) or str(tmp_path))

    find = _Find()
    monkeypatch.setattr(subprocess, "run", find)
    assert clipboard.find_pdfs_on_disk("p.pdf", roots=[a], extra=[e]) == []
    assert find.calls == [_call(a, "p.pdf"), _call(e, "p.pdf")]
    assert converted == []

    # Positive control: the same roots still find a file.
    find = _Find(hits={a: f"{a}/p.pdf\n"})
    monkeypatch.setattr(subprocess, "run", find)
    assert clipboard.find_pdfs_on_disk("p.pdf", roots=[a], extra=[e]) == [f"{a}/p.pdf"]
    assert find.calls == [_call(a, "p.pdf"), _call(e, "p.pdf")]


@pytest.mark.parametrize("roots", [None, []])
def test_no_roots_means_the_default_roots_which_are_left_unchanged(
    tmp_path, monkeypatch, wsl, roots
):
    home, _ = wsl
    d1, d2 = _dirs(tmp_path / "Downloads", tmp_path / "wiki")
    defaults = [d1, d2]
    monkeypatch.setattr(clipboard, "SEARCH_ROOTS", defaults)

    find = _Find(hits={d2: f"{d2}/p.pdf\n"})
    monkeypatch.setattr(subprocess, "run", find)
    assert clipboard.find_pdfs_on_disk("p.pdf", roots=roots) == [f"{d2}/p.pdf"]
    assert find.calls[:2] == [_call(d1, "p.pdf"), _call(d2, "p.pdf")]

    # The profile's folders and `extra` are added to a copy: a second search
    # sees the same two defaults, not the defaults plus the first one's roots.
    find = _Find()
    monkeypatch.setattr(subprocess, "run", find)
    e = _dirs(tmp_path / "e")[0]
    assert clipboard.find_pdfs_on_disk("p.pdf", roots=roots, extra=[e]) == []
    assert defaults == [d1, d2]
    assert find.calls == [
        _call(r, "p.pdf")
        for r in [
            d1,
            d2,
            home / "Downloads",
            home / "Documents",
            home / "Zotero" / "storage",
            home / "Desktop",
            e,
        ]
    ]


def test_the_callers_roots_and_extra_lists_are_left_unchanged(tmp_path, monkeypatch, wsl):
    a, e = _dirs(tmp_path / "a", tmp_path / "e")
    roots, extra = [a], [e]
    find = _Find(hits={e: f"{e}/p.pdf\n"})
    monkeypatch.setattr(subprocess, "run", find)

    assert clipboard.find_pdfs_on_disk("p.pdf", roots=roots, extra=extra) == [f"{e}/p.pdf"]
    assert roots == [a] and extra == [e]
    assert len(find.calls) == 6


# ------------------------------------------------- a root that cannot be searched


def test_a_missing_root_is_skipped_and_the_search_goes_on(tmp_path, monkeypatch):
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: None)
    missing = tmp_path / "missing"
    a, b = _dirs(tmp_path / "a", tmp_path / "b")
    find = _Find(hits={b: f"{b}/p.pdf\n"})
    monkeypatch.setattr(subprocess, "run", find)

    assert clipboard.find_pdfs_on_disk("p.pdf", roots=[missing, a, b]) == [f"{b}/p.pdf"]
    assert find.calls == [_call(a, "p.pdf"), _call(b, "p.pdf")]


@pytest.mark.parametrize(
    "error",
    [
        subprocess.TimeoutExpired(["find"], 45),
        FileNotFoundError(2, "No such file or directory", "find"),
    ],
    ids=["timeout", "no-find"],
)
def test_a_root_whose_search_raises_is_skipped_and_the_search_goes_on(tmp_path, monkeypatch, error):
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: None)
    a, b, c = _dirs(tmp_path / "a", tmp_path / "b", tmp_path / "c")
    find = _Find(hits={c: f"{c}/p.pdf\n"}, raises={a: error, b: error})
    monkeypatch.setattr(subprocess, "run", find)

    assert clipboard.find_pdfs_on_disk("p.pdf", roots=[a, b, c]) == [f"{c}/p.pdf"]
    assert find.calls == [_call(a, "p.pdf"), _call(b, "p.pdf"), _call(c, "p.pdf")]


# ------------------------------------------------- which lines of `find` are returned


def test_every_line_naming_the_file_exactly_is_returned_stripped(tmp_path, monkeypatch):
    """`find -iname` matches a glob, case-blind, and its stdout is read line
    by line, so each line is checked again: blank lines, other files, and a
    name that only contains the one asked for are passed over, and every line
    whose file name is the one asked for, in any case, is returned in order."""
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: None)
    a = _dirs(tmp_path / "a")[0]
    out = "\n".join(
        [
            "",
            "   ",
            f"{a}/other.pdf",
            f"{a}/old-Paper.PDF",
            f"{a}/Paper.PDF.bak",
            f"{a}/sub/PAPER.pdf",
            f"{a}/Paper.PDF",
        ]
    )
    find = _Find(hits={a: out + "\n"})
    monkeypatch.setattr(subprocess, "run", find)

    assert clipboard.find_pdfs_on_disk("Paper.PDF", roots=[a]) == [
        f"{a}/sub/PAPER.pdf",
        f"{a}/Paper.PDF",
    ]


def test_lines_naming_other_files_are_not_a_hit(tmp_path, monkeypatch):
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: None)
    a, b = _dirs(tmp_path / "a", tmp_path / "b")
    find = _Find(
        hits={
            a: f"\n{a}/other.pdf\n{a}/Paper.pdf.part\n",
            b: f"{b}/paper.pdf\n",
        }
    )
    monkeypatch.setattr(subprocess, "run", find)

    # Nothing in `a` is the file; `b` has it.
    assert clipboard.find_pdfs_on_disk("paper.pdf", roots=[a, b]) == [f"{b}/paper.pdf"]
    assert find.calls == [_call(a, "paper.pdf"), _call(b, "paper.pdf")]

    # And a search over `a` alone finds nothing.
    assert clipboard.find_pdfs_on_disk("paper.pdf", roots=[a]) == []


# ------------------------------------------------- the real `find`


needs_find = pytest.mark.skipif(shutil.which("find") is None, reason="no find binary")


@needs_find
def test_the_real_find_finds_a_file_four_levels_down_case_blind(tmp_path, monkeypatch):
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: None)
    root = tmp_path / "root"
    deep4 = root / "a" / "b" / "c"
    deep4.mkdir(parents=True)
    (deep4 / "Paper.PDF").write_bytes(b"%PDF-1.4")
    (root / "a" / "other.pdf").write_bytes(b"%PDF-1.4")

    assert clipboard.find_pdfs_on_disk("paper.pdf", roots=[root]) == [str(deep4 / "Paper.PDF")]


@needs_find
def test_the_real_find_does_not_go_five_levels_down_or_return_a_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(clipboard, "_win_userprofile", lambda: None)
    root = tmp_path / "root"
    deep5 = root / "a" / "b" / "c" / "d"
    deep5.mkdir(parents=True)
    (deep5 / "paper.pdf").write_bytes(b"%PDF-1.4")
    (root / "a" / "paper.pdf").mkdir()  # a folder by that name, not a file

    assert clipboard.find_pdfs_on_disk("paper.pdf", roots=[root]) == []

    # Positive control: one level up, the same file is found.
    (root / "a" / "b" / "c" / "paper.pdf").write_bytes(b"%PDF-1.4")
    assert clipboard.find_pdfs_on_disk("paper.pdf", roots=[root]) == [
        str(root / "a" / "b" / "c" / "paper.pdf")
    ]
