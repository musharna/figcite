"""`service.apply` and `_default_out`: writing provenance into a deck or PDF.

mutmut left 10 of `apply`'s 56 mutants alive and ran none of `_default_out`'s
8 (issue #19): no test called `apply` without `out`, with an `out` that
already exists, with a PDF, with an option to forward, or with a picture
that matched no record, and each refusal was matched by a word. So the
default output name, the `force` default, routing a PDF to `pdfdeck`, the
options handed on and the unmatched row's `record` of `None` went unread.

Here `deck.apply` and `pdfdeck.apply` are replaced by spies bound to the real
functions' signatures, so each call is recorded as the complete argument set
the real one would receive, and every result and refusal is compared whole.
The last test drives a real deck through the real `deck.apply`.
"""

from __future__ import annotations

import inspect
from dataclasses import asdict

import pytest

from figcite import deck, pdfdeck, service
from figcite.provenance import Record

REC = Record(sha256="4e" * 32, dhash="0f" * 8, doi="10.1/a", confirmed=True)
ROWS = [
    {"slide": 1, "shape": "Picture 2", "record": REC, "matched_by": "manifest-sha256"},
    {"slide": 2, "shape": "Picture 5", "record": None, "matched_by": "none"},
]


@pytest.fixture
def calls(monkeypatch):
    seen: list[tuple[str, dict]] = []

    def spy_for(name, real):
        sig = inspect.signature(real)

        def spy(*a, **kw):
            bound = sig.bind(*a, **kw)
            bound.apply_defaults()
            seen.append((name, dict(bound.arguments)))
            return {"captioned": 1, "rows": [dict(r) for r in ROWS]}

        return spy

    monkeypatch.setattr(deck, "apply", spy_for("deck", deck.apply))
    monkeypatch.setattr(pdfdeck, "apply", spy_for("pdfdeck", pdfdeck.apply))
    return seen


def _args(path, out, **over):
    """What the real apply receives from `service.apply` by default."""
    return {
        "captions": True,
        "credits": True,
        "caption_own_work": False,
        "manifest_path": None,
        "allow_unconfirmed": False,
        "min_inches": 1.0,
        **over,
        ("pdf_path" if str(path).lower().endswith(".pdf") else "pptx_path"): str(path),
        "out_path": str(out),
    }


NORMALIZED = {
    "captioned": 1,
    "rows": [
        {**ROWS[0], "record": asdict(REC)},
        {**ROWS[1], "record": None},
    ],
}


def _src(tmp_path, name):
    p = tmp_path / name
    p.write_bytes(b"never read by a spy")
    return p


@pytest.mark.parametrize(
    "name,default_out",
    [
        ("talk.pptx", "talk.cited.pptx"),
        ("talk.v2.PDF", "talk.v2.cited.PDF"),
        ("talk", "talk.cited"),
    ],
)
def test_default_out_sits_beside_the_input_with_cited_before_the_suffix(
    tmp_path, name, default_out
):
    assert service._default_out(str(tmp_path / name)) == str(tmp_path / default_out)
    assert service._default_out(tmp_path / name) == str(tmp_path / default_out)


def test_with_no_out_a_deck_is_written_beside_itself(tmp_path, calls):
    src = _src(tmp_path, "talk.pptx")

    assert service.apply(str(src), credits=False, min_inches=0.5) == NORMALIZED
    assert calls == [
        ("deck", _args(src, tmp_path / "talk.cited.pptx", credits=False, min_inches=0.5))
    ]


def test_a_pdf_goes_to_the_pdf_writer_and_its_rows_are_normalized(tmp_path, calls):
    src = _src(tmp_path, "talk.PDF")

    assert service.apply(str(src), captions=False) == NORMALIZED
    assert calls == [("pdfdeck", _args(src, tmp_path / "talk.cited.PDF", captions=False))]


def test_a_caller_cannot_turn_allow_unconfirmed_on(tmp_path, calls):
    src = _src(tmp_path, "talk.pdf")
    out = tmp_path / "out.pdf"

    service.apply(str(src), out=str(out), allow_unconfirmed=True, caption_own_work=True)
    assert calls == [("pdfdeck", _args(src, out, caption_own_work=True))]


def test_a_result_without_rows_is_returned_as_given(tmp_path, monkeypatch):
    src = _src(tmp_path, "talk.pptx")
    monkeypatch.setattr(deck, "apply", lambda *a, **kw: {"captioned": 0})

    assert service.apply(str(src)) == {"captioned": 0}


def test_an_existing_out_is_refused_unless_forced(tmp_path, calls):
    src = _src(tmp_path, "talk.pptx")
    out = _src(tmp_path, "talk.cited.pptx")

    with pytest.raises(ValueError) as e:
        service.apply(str(src), out=str(out))
    assert e.value.args == (f"{out} already exists; pass force=True to overwrite it",)
    with pytest.raises(ValueError):
        service.apply(str(src))  # the default out is that same file
    assert calls == []

    assert service.apply(str(src), force=True) == NORMALIZED
    assert calls == [("deck", _args(src, out))]


def test_the_input_is_never_the_output(tmp_path, calls):
    src = _src(tmp_path, "talk.pptx")

    for same in (src, tmp_path / "sub" / ".." / "talk.pptx"):
        with pytest.raises(ValueError) as e:
            service.apply(str(src), out=str(same), force=True)
        assert e.value.args == ("apply refuses to overwrite its input",)
    assert calls == []

    service.apply(str(src), out=str(tmp_path / "talk-2.pptx"), force=True)
    assert calls == [("deck", _args(src, tmp_path / "talk-2.pptx"))]


def test_an_output_suffix_unlike_the_input_s_is_refused_by_name(tmp_path, calls):
    src = _src(tmp_path, "talk.pptx")

    with pytest.raises(ValueError) as e:
        service.apply(str(src), out=str(tmp_path / "talk.pdf"))
    assert e.value.args == (
        "apply refuses an output suffix '.pdf' that does not match the input's '.pptx'",
    )
    assert calls == []

    # The comparison ignores case.
    service.apply(str(src), out=str(tmp_path / "TALK.PPTX"))
    assert calls == [("deck", _args(src, tmp_path / "TALK.PPTX"))]


def test_a_real_deck_with_an_unmatched_picture_comes_back_json_ready(tmp_path):
    """The real `deck.apply`, on a real deck: an image no record matches is
    reported with `record` None, and the whole result survives json.dumps,
    which is what `/api/apply` does with it."""
    import io
    import json

    from PIL import Image
    from pptx import Presentation
    from pptx.util import Inches

    buf = io.BytesIO()
    Image.new("RGB", (300, 200), (200, 30, 30)).save(buf, "PNG")
    buf.seek(0)
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(buf, Inches(1), Inches(1), Inches(3), Inches(2))
    src = tmp_path / "talk.pptx"
    prs.save(src)

    result = service.apply(str(src))

    assert (tmp_path / "talk.cited.pptx").is_file()
    assert [r["record"] for r in result["rows"]] == [None]
    json.dumps(result)
