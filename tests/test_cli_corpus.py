"""`figcite corpus` and `figcite whereis`.

The CLI's job here is to not lose the distinctions the service worked to keep:
why a DOI is uncovered, and whether an empty answer means "not in your corpus"
or "I could not look".
"""

from figcite import cli, corpus, service


def test_build_reports_every_uncovered_doi_with_its_reason(capsys, monkeypatch):
    monkeypatch.setattr(
        corpus,
        "build",
        lambda dois, limit=None: [
            corpus.BuildOutcome("10.1/a", "PMC1", "indexed"),
            corpus.BuildOutcome("10.1/b", "PMC2", "not-open-access"),
            corpus.BuildOutcome("10.1/c", "", "no-pmc-copy"),
            corpus.BuildOutcome("10.1/d", "", "not-in-europe-pmc"),
            corpus.BuildOutcome("10.1/e", "PMC5", "failed", "connection reset"),
        ],
    )
    monkeypatch.setattr(cli, "_corpus_dois", lambda: ["10.1/%s" % c for c in "abcde"])

    class A:
        limit = None

    cli.cmd_corpus_build(A())
    out = capsys.readouterr().out
    for reason in ("indexed", "not-open-access", "no-pmc-copy", "not-in-europe-pmc"):
        assert reason in out, f"{reason} never reached the user"
    assert "connection reset" in out, "a failure must name its reason"


def test_whereis_prints_could_not_decide_with_the_reason(capsys, monkeypatch):
    monkeypatch.setattr(
        service,
        "whereis",
        lambda p: {
            "verdict": "could-not-decide",
            "matches": [],
            "reason": "too smooth",
        },
    )

    class A:
        image = "x.png"

    cli.cmd_whereis(A())
    out = capsys.readouterr().out
    assert "could not" in out.lower()
    assert "too smooth" in out


def test_whereis_distinguishes_a_real_no_match(capsys, monkeypatch):
    """Positive control: the two outcomes must not print the same words."""
    monkeypatch.setattr(
        service,
        "whereis",
        lambda p: {"verdict": "no-match", "matches": [], "reason": ""},
    )

    class A:
        image = "x.png"

    cli.cmd_whereis(A())
    out = capsys.readouterr().out.lower()
    assert "no match" in out or "not in your corpus" in out
    assert "could not" not in out


def test_whereis_shows_how_each_candidate_was_found(capsys, monkeypatch):
    """An open-tab lead and a pixel match must not read as equal evidence."""
    monkeypatch.setattr(
        service,
        "whereis",
        lambda p: {
            "verdict": "match",
            "reason": "",
            "matches": [
                {
                    "source": "orb",
                    "score": 91.0,
                    "doi": "10.1/pixel",
                    "title": "A figure",
                    "container": "PMC1",
                    "year": "",
                    "type": "figure",
                    "evidence": True,
                },
                {
                    "source": "open-tab",
                    "score": "",
                    "doi": "10.1/tab",
                    "title": "A tab",
                    "container": "example.org",
                    "year": "",
                    "type": "",
                    "evidence": False,
                },
            ],
        },
    )

    class A:
        image = "x.png"

    cli.cmd_whereis(A())
    out = capsys.readouterr().out
    assert "orb" in out and "open-tab" in out
    assert "10.1/pixel" in out and "10.1/tab" in out
    assert "confirm" in out.lower(), "no way to act on the answer"
    # This test's docstring claimed the two must not read as equal evidence
    # and then asserted only that both strings appear -- which a single
    # undifferentiated numbered list satisfies perfectly. It could not fail
    # for the reason it names. The distinction, asserted:
    lead_at = out.index("10.1/tab")
    assert "lead" in out[:lead_at].lower(), (
        "the tab DOI is printed with nothing before it marking it a lead:\n" + out
    )
    assert out.index("10.1/pixel") < lead_at, "a lead outranked the pixel match"


def test_corpus_status_reports_the_size(capsys, monkeypatch):
    monkeypatch.setattr(corpus, "status", lambda: {"figures": 1200, "papers": 205})

    class A:
        pass

    cli.cmd_corpus_status(A())
    out = capsys.readouterr().out
    assert "1200" in out and "205" in out


def _tab(doi="10.1/tab"):
    return {
        "source": "open-tab",
        "score": "",
        "doi": doi,
        "title": "A tab",
        "container": "example.org",
        "year": "",
        "type": "",
        "evidence": False,
    }


def _pixel(doi="10.1/pixel"):
    return {
        "source": "orb",
        "score": 91.0,
        "score_label": "91 inliers",
        "doi": doi,
        "title": "A figure",
        "container": "PMC1",
        "year": "",
        "type": "figure",
        "evidence": True,
    }


def test_a_no_match_still_reports_the_leads_it_was_given(capsys, monkeypatch):
    """The CLI dropped them on the floor.

    `service.whereis` returns open tabs on EVERY verdict -- it ranks them
    last, it does not withhold them. `cmd_whereis` only ever looked at
    `matches` inside its `match` branch, so on a no-match the user was told
    "not in your corpus" and never shown the leads the service had just
    handed over. Information the service worked to produce, discarded by the
    printer.
    """
    monkeypatch.setattr(
        service,
        "whereis",
        lambda p: {"verdict": "no-match", "reason": "", "matches": [_tab()]},
    )

    class A:
        image = "x.png"

    cli.cmd_whereis(A())
    out = capsys.readouterr().out

    assert "not in your corpus" in out, out
    assert "10.1/tab" in out, "the lead the service returned was dropped:\n" + out
    lead_at = out.index("10.1/tab")
    assert "lead" in out[:lead_at].lower(), out


def test_a_no_match_does_not_offer_to_confirm_a_lead(capsys, monkeypatch):
    """The other half of the above, and the reason it is delicate.

    Printing the leads on a no-match is right; inviting the user to cite one
    is not. "accept one with figcite confirm --doi ..." under a verdict that
    found no evidence would turn a tab into a citation, which is the exact
    move this tool exists to refuse.
    """
    monkeypatch.setattr(
        service,
        "whereis",
        lambda p: {"verdict": "no-match", "reason": "", "matches": [_tab()]},
    )

    class A:
        image = "x.png"

    cli.cmd_whereis(A())
    out = capsys.readouterr().out.lower()

    assert "10.1/tab" in out
    assert "confirm" not in out, "offered to cite a lead on a no-match:\n" + out


def test_could_not_decide_keeps_both_its_reason_and_its_leads(capsys, monkeypatch):
    monkeypatch.setattr(
        service,
        "whereis",
        lambda p: {
            "verdict": "could-not-decide",
            "reason": "too smooth",
            "matches": [_tab()],
        },
    )

    class A:
        image = "x.png"

    cli.cmd_whereis(A())
    out = capsys.readouterr().out

    assert "too smooth" in out, out
    assert "10.1/tab" in out, out
    assert "not in your corpus" not in out, out


def test_no_leads_means_no_leads_heading(capsys, monkeypatch):
    """Positive control for the three above: the heading is conditional, so a
    run with nothing to lead with must not print an empty section."""
    monkeypatch.setattr(
        service,
        "whereis",
        lambda p: {"verdict": "match", "reason": "", "matches": [_pixel()]},
    )

    class A:
        image = "x.png"

    cli.cmd_whereis(A())
    out = capsys.readouterr().out

    assert "10.1/pixel" in out, out
    assert "lead" not in out.lower(), "printed an empty leads section:\n" + out
    assert "confirm" in out.lower(), "a real match must still be actionable"


def test_an_unlabelled_candidate_is_treated_as_a_lead(capsys, monkeypatch):
    """Fail safe, not open.

    A candidate arriving without `evidence` -- an older producer, a new
    source added upstream -- must fall to the lead side. Promoting an
    unlabelled thing to evidence is the failure that actually costs
    something; demoting it only under-claims.
    """
    bare = {k: v for k, v in _pixel().items() if k != "evidence"}
    monkeypatch.setattr(
        service,
        "whereis",
        lambda p: {"verdict": "match", "reason": "", "matches": [bare]},
    )

    class A:
        image = "x.png"

    cli.cmd_whereis(A())
    out = capsys.readouterr().out

    lead_at = out.index("10.1/pixel")
    assert "lead" in out[:lead_at].lower(), (
        "an unlabelled candidate was presented as evidence:\n" + out
    )


def test_only_the_failed_doi_is_printed_as_a_failure(capsys, monkeypatch):
    """The test above lists five outcomes and asserts each reason reaches the
    user -- and cannot see the failure branch widen.

    `o.status == "failed"` decides which DOIs get a `FAILED` line. Widened to
    `>=` every other status qualifies ("indexed" > "failed", and so does every
    `not-*`), so all five print as failures. The existing assertions still
    pass, because the reasons it checks for are also printed by the tally
    underneath: the strings are all still there, attached to the wrong claim.

    The count is what distinguishes them. One of these failed.
    """
    monkeypatch.setattr(
        corpus,
        "build",
        lambda dois, limit=None: [
            corpus.BuildOutcome("10.1/a", "PMC1", "indexed"),
            corpus.BuildOutcome("10.1/b", "PMC2", "not-open-access"),
            corpus.BuildOutcome("10.1/c", "", "no-pmc-copy"),
            corpus.BuildOutcome("10.1/e", "PMC5", "failed", "connection reset"),
        ],
    )
    monkeypatch.setattr(cli, "_corpus_dois", lambda: ["10.1/%s" % c for c in "abce"])

    class A:
        limit = None

    cli.cmd_corpus_build(A())
    out = capsys.readouterr().out

    failed_lines = [ln for ln in out.splitlines() if "FAILED" in ln]
    assert len(failed_lines) == 1, (
        f"exactly one DOI failed; {len(failed_lines)} were reported as "
        f"failures:\n" + "\n".join(failed_lines)
    )
    assert "10.1/e" in failed_lines[0], failed_lines[0]
    # Positive control: a run where nothing failed must print no FAILED line,
    # so "count == 1" is not satisfied by a formatter that always prints one.
    assert "connection reset" in failed_lines[0], failed_lines[0]


def test_a_build_with_no_failures_prints_no_failure_lines(capsys, monkeypatch):
    """The other half of the control above."""
    monkeypatch.setattr(
        corpus,
        "build",
        lambda dois, limit=None: [
            corpus.BuildOutcome("10.1/a", "PMC1", "indexed"),
            corpus.BuildOutcome("10.1/b", "PMC2", "not-open-access"),
        ],
    )
    monkeypatch.setattr(cli, "_corpus_dois", lambda: ["10.1/a", "10.1/b"])

    class A:
        limit = None

    cli.cmd_corpus_build(A())
    out = capsys.readouterr().out
    assert "FAILED" not in out, f"a clean build reported failures:\n{out}"


def test_build_asks_about_every_doi_in_the_synced_library(capsys, monkeypatch):
    """`corpus build` reads DOIs from the snapshot `zotero sync` wrote.

    The snapshot stores each item's DOI under `doi`, already extracted from
    Zotero's `DOI` field or a doi.org `url`. `_corpus_dois` ran Zotero's
    raw-item extractor over it instead, which looks for `DOI` and so found a
    DOI only where the snapshot still had a doi.org url: every paper whose DOI
    came from Zotero's DOI field was dropped before the build saw it, and got
    no outcome at all.

    Zotero is replaced at requests' transport adapter, so `sync` builds the
    request and writes the snapshot through its real code, and the CLI reads
    that file from disk. Only `corpus.build`, which would ask Europe PMC, is
    a recorder.
    """
    import json

    import requests
    from requests.adapters import HTTPAdapter

    from figcite import zotero

    raw_items = [
        {
            "key": "F1",
            "data": {
                "key": "F1",
                "itemType": "journalArticle",
                "title": "DOI in the DOI field",
                "DOI": "10.1111/field.1",
            },
        },
        {
            "key": "U1",
            "data": {
                "key": "U1",
                "itemType": "webpage",
                "title": "DOI in the url",
                "url": "https://doi.org/10.1111/url.2",
            },
        },
        {
            "key": "N1",
            "data": {
                "key": "N1",
                "itemType": "webpage",
                "title": "No DOI anywhere",
                "url": "https://example.org/page",
            },
        },
    ]

    def zotero_api(adapter, request, **kw):
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(raw_items).encode()
        response.url = request.url or ""
        response.request = request
        return response

    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "not-a-real-key")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", "7070707")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_TYPE", "group")
    monkeypatch.setattr(HTTPAdapter, "send", zotero_api)
    zotero.sync()
    snapshot = {i["key"]: i["doi"] for i in zotero.library()}
    assert snapshot == {"F1": "10.1111/field.1", "U1": "10.1111/url.2", "N1": ""}

    asked: list[list[str]] = []

    def build(dois, limit=None):
        asked.append(list(dois))
        return [corpus.BuildOutcome(d, "", "no-pmc-copy") for d in dois]

    monkeypatch.setattr(corpus, "build", build)
    assert cli.main(["corpus", "build"]) == 0
    out = capsys.readouterr().out

    # The DOI-field paper is the one that went missing; the doi.org one was
    # always found, and the item with no DOI must still be left out.
    assert asked == [["10.1111/field.1", "10.1111/url.2"]]
    assert "2 DOI(s) in your library" in out, out
    assert "no-pmc-copy          2" in out, out
