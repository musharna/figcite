"""`figcite whereis`, asserted whole: every line it prints, on every verdict.

Issue #19 (the nightly mutation run) counted 52 of `cmd_whereis`'s mutants
alive, and mutmut 3.8.1 run on the module, before this file, left the same 52
of its 101. `tests/test_cli_whereis_verdicts.py` checks which of the three
verdict lines appears, by substring, through a stand-in for `service.whereis`
that ignored the image it was handed and answered with no candidates. So:

- the image `whereis` was asked about was never compared, and `None` passed;
- nothing printed a candidate, so the score (the matcher's label, or the bare
  number when there is none), the source, the title and its cut at 76
  characters, the "accept one with" hint and the whole list of open-tab leads
  could be dropped, emptied, or print `None` or `XXXX`;
- no answer lacked `matches`, which `res.get("matches", [])` exists for;
- the exit code was never read.

So every test here compares stdout, stderr and the exit code whole, and the
stand-in records what it was handed. The candidates come in the shapes the
service builds them (`service.whereis` and `session_tabs.tab_candidates`),
plus one with only the keys `cmd_whereis` indexes, and titles long enough to
reach the cut. The last test replaces nothing: a real corpus row, the real
dhash matcher, and a real Firefox session file read by the real
`session_tabs`, so the shape asserted above is the producers' and not only
this file's belief about it.
"""

from __future__ import annotations

import json
import struct

import pytest
from PIL import Image, ImageDraw

from figcite import cli, corpus, service, session_tabs
from figcite.corpus import FigureRow
from figcite.provenance import dhash_bytes

# 90 characters: the line shows the first 76, so the 77th ("X") is the tell.
LONG_TITLE = (
    "Auxin response factors bind DNA as dimers in the nucleus of the root cell an" + "X" * 14
)
assert len(LONG_TITLE) == 90 and LONG_TITLE[75] == "n" and LONG_TITLE[76] == "X"

# `service.whereis`'s pixel hit, as it builds it from a `match.Match`.
DHASH_HIT = {
    "source": "dhash",
    "score": 0.0,
    "score_label": "hamming 0",
    "doi": "10.3390/horticulturae6040087",
    "title": LONG_TITLE,
    "container": "PMC7712345",
    "year": "",
    "type": "figure",
    "evidence": True,
}
# A hit from a matcher that wrote no label: the bare number is all there is.
UNLABELLED_HIT = {**DHASH_HIT, "source": "orb", "score": 71.0, "score_label": "", "doi": "10.1/orb"}
# Only the keys `cmd_whereis` indexes. The service always writes the rest;
# the command reads them with `.get(..., "")`, and this is what it prints then.
BARE_HIT = {"doi": "10.5555/bare", "evidence": True}

# `session_tabs.tab_candidates`, as `service.whereis` relabels it.
TAB = {
    "source": "open-tab",
    "score": "",
    "doi": "10.1038/s41477-025-02113-0",
    "title": LONG_TITLE,
    "container": "www.nature.com",
    "year": "",
    "type": "",
    "url": "https://www.nature.com/articles/s41477-025-02113-0",
    "evidence": False,
    "score_label": "",
}
BARE_TAB = {"doi": "10.5555/bare-tab", "evidence": False}

ACCEPT = "\n  accept one with: figcite confirm <ref> --doi <a DOI above>\n"
LEADS = (
    "\n"
    "  leads from your open tabs -- what you had on screen, never\n"
    "  evidence that the figure came from any of them:\n"
)


@pytest.fixture
def answer(monkeypatch):
    """Stand in for `service.whereis`, recording what it is asked about."""
    asked: list = []

    def _install(result):
        def whereis(ref_or_path):
            asked.append(ref_or_path)
            return result

        monkeypatch.setattr(service, "whereis", whereis)
        return asked

    return _install


def _run(capsys, image="fig-3.png"):
    rc = cli.main(["whereis", image])
    got = capsys.readouterr()
    return rc, got.out, got.err


def test_a_match_prints_its_evidence_then_the_leads(answer, capsys):
    asked = answer({"verdict": "match", "matches": [DHASH_HIT, UNLABELLED_HIT, TAB], "reason": ""})

    rc, out, err = _run(capsys, "staged:clip-7.png")

    assert asked == ["staged:clip-7.png"]
    assert out == (
        "  found in your corpus\n"
        "  [0] 10.3390/horticulturae6040087  [dhash] hamming 0\n"
        f"      {LONG_TITLE[:76]}\n"
        "  [1] 10.1/orb  [orb] 71.0\n"
        f"      {LONG_TITLE[:76]}\n"
        f"{ACCEPT}"
        f"{LEADS}"
        "      10.1038/s41477-025-02113-0  [open-tab]\n"
        f"      {LONG_TITLE[:76]}\n"
    ), out
    assert (rc, err) == (0, "")


def test_a_candidate_with_only_the_keys_it_needs_prints_blanks(answer, capsys):
    """No source, score or title: each prints empty, never `None` or a
    placeholder, on both lists."""
    asked = answer({"verdict": "match", "matches": [BARE_HIT, BARE_TAB], "reason": ""})

    rc, out, err = _run(capsys)

    assert asked == ["fig-3.png"]
    assert out == (
        "  found in your corpus\n"
        "  [0] 10.5555/bare  [] \n"
        "      \n"
        f"{ACCEPT}"
        f"{LEADS}"
        "      10.5555/bare-tab  []\n"
        "      \n"
    ), out
    assert (rc, err) == (0, "")


def test_no_match_still_prints_the_leads_it_was_handed(answer, capsys):
    answer({"verdict": "no-match", "matches": [TAB], "reason": ""})

    rc, out, err = _run(capsys)

    assert out == (
        "  no match: this figure is not in your corpus\n"
        f"{LEADS}"
        "      10.1038/s41477-025-02113-0  [open-tab]\n"
        f"      {LONG_TITLE[:76]}\n"
    ), out
    assert (rc, err) == (0, "")


def test_could_not_decide_with_nothing_to_offer_is_one_line(answer, capsys):
    answer(
        {
            "verdict": "could-not-decide",
            "matches": [],
            "reason": "the query image has no gradients to compare",
        }
    )

    rc, out, err = _run(capsys)

    assert out == "  could not decide: the query image has no gradients to compare\n", out
    assert (rc, err) == (0, "")


def test_an_answer_without_matches_is_read_as_none(answer, capsys):
    """`res.get("matches", [])`. The service always sends the key; the default
    is the command's own guard, and with it gone this is a TypeError."""
    answer({"verdict": "no-match", "reason": ""})

    rc, out, err = _run(capsys)

    assert out == "  no match: this figure is not in your corpus\n", out
    assert (rc, err) == (0, "")

    # Positive control: the same answer with a lead prints it, so the line
    # above is not short because this verdict never prints candidates.
    answer({"verdict": "no-match", "reason": "", "matches": [BARE_TAB]})
    rc, out, err = _run(capsys)
    assert out == (
        f"  no match: this figure is not in your corpus\n{LEADS}      10.5555/bare-tab  []\n      \n"
    ), out
    assert (rc, err) == (0, "")


# ------------------------------------------------------------ real producers


def _lz4_literals(payload: bytes) -> bytes:
    """A valid LZ4 block that is one literal run (as tests/test_session_tabs.py)."""
    n = len(payload)
    out = bytearray()
    if n < 15:
        out.append(n << 4)
    else:
        out.append(15 << 4)
        rem = n - 15
        while rem >= 255:
            out.append(255)
            rem -= 255
        out.append(rem)
    return bytes(out) + payload


def _figure(path):
    """Structure, not a flat fill: dhash compares adjacent-pixel gradients."""
    im = Image.new("RGB", (64, 48), (250, 250, 250))
    d = ImageDraw.Draw(im)
    d.rectangle([4, 6, 22, 40], fill=(10, 120, 200))
    d.ellipse([28, 10, 44, 36], fill=(20, 20, 20))
    im.save(path)
    return path


def test_the_real_service_corpus_and_session_store(tmp_path, monkeypatch, capsys):
    query = _figure(tmp_path / "query.png")
    conn = corpus.connect()
    corpus.upsert(
        conn,
        FigureRow(
            pmcid="PMC999999",
            doi="10.1/indexed",
            label="Figure 1",
            caption=LONG_TITLE,
            licence="cc-by",
            source_url="https://example.invalid/fig",
            dhash=dhash_bytes(query.read_bytes()),
            width=64,
            height=48,
            image_path=str(query),
        ),
    )
    conn.close()

    session = {
        "windows": [
            {
                "tabs": [
                    {
                        "index": 1,
                        "entries": [
                            {
                                "url": "https://www.nature.com/articles/s41477-025-02113-0",
                                "title": "Root hair growth tracks soil water potential",
                            }
                        ],
                    }
                ]
            }
        ]
    }
    raw = json.dumps(session).encode()
    store_file = tmp_path / "recovery.jsonlz4"
    store_file.write_bytes(b"mozLz40\0" + struct.pack("<I", len(raw)) + _lz4_literals(raw))
    monkeypatch.setattr(session_tabs, "session_store_path", lambda: store_file)

    rc, out, err = _run(capsys, str(query))

    assert out == (
        "  found in your corpus\n"
        "  [0] 10.1/indexed  [dhash] hamming 0\n"
        f"      {LONG_TITLE[:76]}\n"
        f"{ACCEPT}"
        f"{LEADS}"
        "      10.1038/s41477-025-02113-0  [open-tab]\n"
        "      Root hair growth tracks soil water potential\n"
    ), out
    assert (rc, err) == (0, "")
