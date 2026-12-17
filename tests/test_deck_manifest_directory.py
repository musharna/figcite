"""`apply`'s manifest goes in a directory that does not exist yet, as the deck does.

`deck.apply` creates the output deck's parent directory before saving, so
`figcite apply talk.pptx -o build/talk.cited.pptx` works on a fresh checkout.
`--manifest build/credits/talk` did not: `_write_manifest` opened the CSV
without creating its directory, so the command died with FileNotFoundError
AFTER the cited deck had been written -- a traceback and half the output.
Driven through the real CLI entry point, as a user types it.
"""

from __future__ import annotations

import json

from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from figcite import cli, deck


def _deck(tmp_path):
    img = tmp_path / "fig.png"
    Image.new("RGB", (120, 80), (30, 90, 160)).save(img)
    prs = Presentation()
    prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_picture(
        str(img), Inches(1), Inches(1), width=Inches(3)
    )
    src = tmp_path / "talk.pptx"
    prs.save(str(src))
    return src


def _manifest_rows(json_path):
    return [(r["slide"], r["n"], r["record"]) for r in json.loads(json_path.read_text("utf-8"))]


def test_a_manifest_into_an_existing_directory(tmp_path, monkeypatch, capsys):
    """Positive control: the path that already worked still does."""
    monkeypatch.chdir(tmp_path)
    src = _deck(tmp_path)

    rc = cli.main(["apply", str(src), "-o", "out.pptx", "--manifest", "m.pptx"])

    assert rc == 0
    assert (tmp_path / "out.pptx").is_file()
    assert _manifest_rows(tmp_path / "m.json") == [(1, None, None)]
    assert (tmp_path / "m.csv").read_text("utf-8").splitlines()[0].startswith("n,slide,shape")


def test_a_manifest_into_a_directory_that_does_not_exist(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    src = _deck(tmp_path)

    rc = cli.main(["apply", str(src), "-o", "out.pptx", "--manifest", "build/credits/talk.pptx"])

    assert rc == 0
    assert _manifest_rows(tmp_path / "build" / "credits" / "talk.json") == [(1, None, None)]
    assert (tmp_path / "build" / "credits" / "talk.csv").is_file()
    assert "manifest: build/credits/talk.csv" in capsys.readouterr().out


def test_write_manifest_makes_its_directory(tmp_path):
    written = deck._write_manifest(tmp_path / "a" / "b" / "m.pptx", [])

    assert written == {"csv": str(tmp_path / "a/b/m.csv"), "json": str(tmp_path / "a/b/m.json")}
    assert json.loads((tmp_path / "a" / "b" / "m.json").read_text("utf-8")) == []
