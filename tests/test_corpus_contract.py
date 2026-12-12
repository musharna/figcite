"""`figcite.corpus`, compared whole, function by function (issue #19).

The nightly mutation run left 50 of this module's mutants alive and 7 with no
test at all. Its tests read one or two fields of what each function returns or
writes, over inputs that never reached the branch in question: `build` ran on
flat single-colour images (so its descriptor cache was never written), one
figure per paper (so a second figure's folder already existing was never met),
no `limit`, and no DOI after an early `continue`; `_download` was replaced by
a lambda in every test; `can_compare_dhash` was never handed an empty or
non-hex hash.

Each section below drives one function through its real collaborators where
they are local (SQLite, the file system, OpenCV) and replaces the network at
`requests`' transport adapter, one layer below `requests.get`, so the request
compared is the one that would leave this machine. Nothing leaves: the adapter
answers from a queue, and conftest blocks sockets besides.
"""

from __future__ import annotations

import sqlite3

import pytest

from figcite import corpus


@pytest.fixture()
def where(tmp_path, monkeypatch):
    """Every corpus location, each in a folder whose parents do not exist yet,
    as on a first run where `~/.local/share/figcite` has never been made. The
    image and descriptor folders are deliberately NOT under the corpus folder:
    each must be made wherever it is configured, not only as a side effect of
    making its neighbour."""
    paths = {
        "CORPUS_DIR": tmp_path / "share" / "figcite" / "corpus",
        "DB_PATH": tmp_path / "share" / "figcite" / "corpus" / "figures.sqlite",
        "IMAGE_DIR": tmp_path / "pictures" / "figcite" / "images",
        "DESCRIPTOR_DIR": tmp_path / "cache" / "figcite" / "descriptors",
    }
    for name, path in paths.items():
        monkeypatch.setattr(corpus, name, path)
    return paths


# ------------------------------------------------------------------ connect

COLUMNS = [
    # (name, type, notnull, default, primary-key position) as PRAGMA reports them
    ("pmcid", "TEXT", 1, None, 1),
    ("doi", "TEXT", 1, None, 0),
    ("label", "TEXT", 1, None, 2),
    ("caption", "TEXT", 1, "''", 0),
    ("licence", "TEXT", 1, "''", 0),
    ("source_url", "TEXT", 1, "''", 0),
    ("dhash", "TEXT", 1, "''", 0),
    ("width", "INTEGER", 1, "0", 0),
    ("height", "INTEGER", 1, "0", 0),
    ("image_path", "TEXT", 1, "''", 0),
]


def _schema(db_path) -> list[tuple]:
    other = sqlite3.connect(db_path)
    try:
        return [tuple(r[1:]) for r in other.execute("PRAGMA table_info(figures)")]
    finally:
        other.close()


def test_connect_makes_every_folder_and_the_table_on_a_first_run(where):
    """A first run has none of the corpus folders, nor their parents.

    `connect` must make the corpus folder and the image folder, each with its
    parents, and the table with its schema. An image folder made without
    `parents` survived, because every test put it inside the corpus folder,
    which had just been made.
    """
    assert not where["CORPUS_DIR"].parent.exists()
    assert not where["IMAGE_DIR"].parent.exists()

    conn = corpus.connect()
    try:
        assert isinstance(conn, sqlite3.Connection)
        assert where["CORPUS_DIR"].is_dir()
        assert where["IMAGE_DIR"].is_dir()
        assert where["DB_PATH"].is_file()
        assert _schema(where["DB_PATH"]) == COLUMNS
        assert corpus.count(conn) == 0
    finally:
        conn.close()


def test_connect_again_opens_the_same_index_without_losing_a_row(where):
    """A second run finds every folder already there; that is not an error,
    and the table it made the first time is the one it opens."""
    first = corpus.connect()
    corpus.upsert(first, _row())
    first.close()

    again = corpus.connect()
    try:
        assert corpus.all_rows(again) == [_row()]
        assert _schema(where["DB_PATH"]) == COLUMNS
    finally:
        again.close()


def _row(**over) -> corpus.FigureRow:
    """A row whose every field differs from every other, so a column read
    into the wrong field cannot compare equal."""
    base = dict(
        pmcid="PMC1",
        doi="10.5555/a",
        label="Figure 1",
        caption="A caption",
        licence="CC BY",
        source_url="https://example.org/f1.png",
        dhash="00ff00ff00ff00ff",
        width=100,
        height=80,
        image_path="PMC1/f1.png",
    )
    base.update(over)
    return corpus.FigureRow(**base)
