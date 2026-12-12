"""`figcite confirm`, asserted whole, through the real service.

Issue #19 (the nightly mutation run) counted 8 of `cmd_confirm`'s mutants
alive, and mutmut 3.8.1 run on `figcite.cli`, before this file, left the same
8. tests/test_cli_confirm_characterization.py reads this command's output by
substring, which a line wrapped in other text still contains, and a refused
`--pick` read as `str(KeyError)` -- the message in quotes -- still contains
its message. Nothing passed `--own-work` or `-o` to `confirm` at all, so
dropping either on the way to the service went unseen.

Here a capture really sits in a staging folder (the documented
`FIGCITE_STAGING_WIN` override), the store is the test's own (conftest), and
the service and its filing are the real code. Own work and a typed citation
are filed without asking CrossRef, and a refused pick is refused before it;
the one route that asks it (`--doi`) is answered at requests' transport
adapter.
"""

from __future__ import annotations

import hashlib
import http
import inspect
import json
from typing import Any

import pytest
import requests
from PIL import Image
from requests.adapters import HTTPAdapter

from figcite import cli, crossref, service, store
from figcite.provenance import Record, now_stamps


@pytest.fixture
def staged(tmp_path, monkeypatch):
    """One capture waiting in staging, with one CrossRef candidate."""
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setenv("FIGCITE_STAGING_WIN", str(staging))
    png = staging / "clip-1.png"
    Image.new("RGB", (40, 40), (10, 90, 140)).save(png)
    (staging / "clip-1.pending.json").write_text(
        json.dumps(
            {
                "png": str(png),
                "capture": {"process": "firefox", "title": "A paper"},
                "inference": {
                    "kind": "browser",
                    "candidates": [{"score": 88, "doi": "10.5555/figcite.pick", "title": "T"}],
                },
            }
        ),
        encoding="utf-8",
    )
    return png


def _run(capsys, *argv):
    rc = cli.main(["confirm", *argv])
    got = capsys.readouterr()
    return rc, got.out, got.err


def test_own_work_is_filed_where_out_says(staged, tmp_path, capsys):
    (tmp_path / "out").mkdir()
    dest = tmp_path / "out" / "fig.png"

    rc, out, err = _run(capsys, "0", "--own-work", "-o", str(dest))

    assert (rc, err) == (0, ""), err
    sha = hashlib.sha256(dest.read_bytes()).hexdigest()
    assert out == (
        f"tagged -> {dest}\n"
        "  This work\n"
        "  license: not stated by publisher (unknown)\n"
        f"  sha256: {sha[:16]}...  (insert THIS file into your deck)\n"
    )
    rec = store.all_records()[sha]
    assert (rec.citation, rec.confirmed, rec.source_kind) == ("This work", True, "clipboard")
    assert not staged.exists()


def test_a_pick_with_no_such_candidate_is_refused_in_its_own_words(staged, capsys):
    assert _run(capsys, "0", "--pick", "7") == (
        2,
        "",
        "no candidate 7 on staged:clip-1.png\n",
    )
    assert staged.exists(), "a refusal must not consume the capture"

    # Positive control: the same capture, confirmed with a typed citation.
    rc, out, err = _run(capsys, "0", "--cite", "Band et al. 2014")
    assert (rc, err) == (0, ""), err
    assert out.splitlines()[1] == "  Band et al. 2014"
    assert not staged.exists()


def test_a_key_error_with_no_message_is_refused_not_a_traceback(staged, monkeypatch, capsys):
    """`except KeyError` reads the message from `args`, and a KeyError raised
    with none still exits 2 with an empty line rather than a traceback. Stood
    in for `service.confirm` through its real signature, since no real route
    raises a bare KeyError."""
    real = service.confirm
    sig = inspect.signature(real)

    def confirm(*args, **kwargs):
        sig.bind(*args, **kwargs)
        raise KeyError

    monkeypatch.setattr(service, "confirm", confirm)
    assert _run(capsys, "0", "--cite", "Band et al. 2014") == (2, "", "\n")
    assert staged.exists()

    # Positive control: the real service, given the same arguments, files it.
    monkeypatch.setattr(service, "confirm", real)
    rc, out, err = _run(capsys, "0", "--cite", "Band et al. 2014")
    assert (rc, err) == (0, ""), err
    assert out.startswith("tagged -> ")


def test_a_filed_capture_is_resolved_in_place(staged, capsys):
    u, loc = now_stamps()
    filed = Record(
        sha256="c" * 64,
        dhash="2" * 16,
        source_kind="clipboard",
        confirmed=False,
        captured_utc=u,
        captured_local=loc,
        source_detail={"clipboard_capture": {"process": "firefox", "title": "A paper"}},
    )
    store.put(filed)

    assert _run(capsys, "m0", "--cite", "Resolved et al. 2020") == (
        0,
        "resolved m0: Resolved et al. 2020\n"
        "  (the image file itself is unchanged; the manifest now carries the citation)\n",
        "",
    )
    rec = store.get("c" * 64)
    assert rec is not None
    assert (rec.citation, rec.confirmed) == ("Resolved et al. 2020", True)
    assert staged.exists(), "resolving a filed capture leaves the staged one queued"


# ------------------------------------------------------- what the service says


def test_a_confirm_with_nothing_to_go_on_names_the_real_flags(staged, capsys):
    """The service's advice names its keyword arguments; the command says the
    flags a shell accepts instead, every one of them."""
    assert _run(capsys, "0") == (
        2,
        "",
        "nothing to confirm with: pass --doi, --pick N, --cite, or --own-work\n",
    )
    assert staged.exists()

    # Positive control: given one of them, the same capture is filed.
    rc, out, err = _run(capsys, "0", "--own-work")
    assert (rc, err) == (0, ""), err
    assert out.splitlines()[1] == "  This work"


RETRACTED = "10.5555/figcite.retracted"


class Unexpected(BaseException):
    """A request no test planned for; `fetch_work`'s `except Exception`
    cannot swallow it."""


def test_a_retracted_source_is_flagged_where_it_is_filed(staged, tmp_path, monkeypatch, capsys):
    asked: list[str] = []

    def send(adapter, request, **_kw: Any) -> requests.Response:
        asked.append(request.url)
        if request.url != f"https://api.crossref.org/works/{RETRACTED}":
            raise Unexpected(request.url)
        work = {
            "DOI": RETRACTED,
            "type": "journal-article",
            "title": ["Badgers in orbit"],
            "author": [{"given": "Ada", "family": "Okafor"}],
            "issued": {"date-parts": [[2019]]},
            "container-title": ["Annals of Improbable Reviews"],
            "update-to": [{"type": "retraction", "DOI": "10.5555/notice"}],
        }
        response = requests.Response()
        response.status_code = 200
        response.reason = http.HTTPStatus(200).phrase
        response._content = json.dumps({"status": "ok", "message": work}).encode()
        response.encoding = "utf-8"
        response.url = request.url
        response.request = request
        return response

    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setattr(crossref, "CACHE", tmp_path / "crossref-cache")
    monkeypatch.setattr(crossref, "_MIN_INTERVAL", 0.0)
    (tmp_path / "out").mkdir()
    dest = tmp_path / "out" / "fig.png"

    rc, out, err = _run(capsys, "0", "--doi", RETRACTED, "-o", str(dest))

    assert (rc, err) == (0, ""), err
    sha = hashlib.sha256(dest.read_bytes()).hexdigest()
    assert out == (
        f"tagged -> {dest}\n"
        f"  RETRACTED — Okafor, Ada (2019). Badgers in orbit. Annals of Improbable Reviews. "
        f"https://doi.org/{RETRACTED}\n"
        "  license: not stated by publisher (unknown-ask-publisher)\n"
        "  ** THIS WORK IS FLAGGED AS RETRACTED IN CROSSREF **\n"
        f"  sha256: {sha[:16]}...  (insert THIS file into your deck)\n"
    )
    assert asked == [f"https://api.crossref.org/works/{RETRACTED}"]
