"""Property-based tests for `figcite.zotero`'s main invariants.

Each property states something every input must satisfy, not one example:

- `normalize_title` is a canonical key: idempotent, lower-case, no
  punctuation, single-spaced, and blind to case and dash style.
- `title_variants` offers the literal title first, then strictly shorter
  prefixes, each cut at the LAST separator, never more than three.
- The snapshot text round-trips every string, surrogates included, and is
  always encodable as UTF-8.
- `_doi_of` answers a DOI-shaped string or nothing, and a DOI-shaped field is
  kept as it is.
- `_get` answers a 200 and refuses every other status as an outage.
- `resolve_title` grounds only on a DOI every exact-title record names, and
  its answer does not depend on the order of the library.
- `fetch_library` keeps one entry per titled item, in order, whatever the
  other items hold.
- `save_credentials` -> `credentials` round-trips any key and library ID.

The network is replaced at `requests`' transport adapter; nothing leaves.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pytest
import requests
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from requests.adapters import HTTPAdapter

from figcite import zotero
from figcite.crossref import LookupUnavailable, normalize_doi


def _fast(n: int):
    return settings(
        max_examples=n,
        derandomize=True,
        database=None,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
    )


# Every code point, surrogates (category Cs) included.
any_text = st.text(alphabet=st.characters(exclude_categories=()), max_size=60)
SEPS = ["|", "-", "–", "—", "·"]
# A site name: a few words with no separator in them.
site_word = st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJ", min_size=1, max_size=10)
site = st.lists(site_word, min_size=1, max_size=8).map(" ".join).filter(lambda s: len(s) <= 60)


@contextmanager
def wire(replies):
    """Answer each request with the next (status, bytes) at the adapter."""
    queue = list(replies)
    sent: list[str] = []

    def send(adapter, request, **_kw):
        sent.append(request.url or "")
        status, body = queue.pop(0)
        r = requests.Response()
        r.status_code = status
        r.headers["Content-Type"] = "application/json"
        r._content = body
        r.encoding = "utf-8"
        r.url = request.url or ""
        r.request = request
        return r

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(HTTPAdapter, "send", send)
        mp.setattr(zotero.time, "sleep", lambda s: None)
        mp.setenv("FIGCITE_ZOTERO_API_KEY", "not-a-real-key")
        mp.setenv("FIGCITE_ZOTERO_LIBRARY_ID", "1")
        mp.delenv("FIGCITE_ZOTERO_LIBRARY_TYPE", raising=False)
        mp.delenv("ZOTERO_LIBRARY_TYPE", raising=False)
        yield sent


# ------------------------------------------------------------ normalize_title


@_fast(400)
@given(any_text)
@example("Ａｒｒａｙ  programming—with NumPy’s ﬁne points")
@example("ß")
@example("ı")
@example("ᴬ")
def test_normalize_title_is_a_canonical_key(t):
    k = zotero.normalize_title(t)

    assert zotero.normalize_title(k) == k
    assert k == k.strip()
    assert "  " not in k
    assert not re.search(r"[^\w\s]", k)
    assert zotero.normalize_title(t.upper()) == zotero.normalize_title(t.lower())


@_fast(200)
@given(st.lists(site_word, min_size=2, max_size=6), st.sampled_from(["-", "–", "—", "'", "’"]))
def test_dash_and_apostrophe_style_do_not_change_the_key(words, mark):
    plain = " ".join(words)
    marked = f" {mark} ".join(words)
    assert zotero.normalize_title(marked) == zotero.normalize_title(plain)


# ------------------------------------------------------------- title_variants


@_fast(400)
@given(any_text)
def test_title_variants_are_shrinking_prefixes_of_the_literal_title(t):
    v = zotero.title_variants(t)

    assert len(v) <= 3
    if v:
        assert v[0] == t.strip()
    else:
        assert not t.strip()
    for longer, shorter in zip(v, v[1:]):
        assert len(shorter) < len(longer)
        assert longer.startswith(shorter)
    assert len({x.lower() for x in v}) == len(v)


@_fast(300)
@given(
    st.text(alphabet=st.characters(exclude_categories=("Cc", "Cs", "Zl", "Zp")), max_size=40),
    st.sampled_from(SEPS),
    site,
)
@example("Deep learning – a primer", "-", "Nature Methods")
@example("Gene X - a regulator", "|", "Plant Cell")
def test_a_site_name_is_cut_at_the_last_separator_only(head, sep, tail):
    head = head.strip()
    title = f"{head} {sep} {tail}"
    v = zotero.title_variants(title)

    assert v[0] == title.strip()
    if head and head.lower() != title.lower():
        # The second form is the head WHOLE, separators inside it and all.
        assert v[1] == head


# -------------------------------------------------------------- snapshot text


@_fast(300)
@given(st.lists(st.fixed_dictionaries({"key": any_text, "title": any_text}), max_size=5))
@example([{"key": "A", "title": "lone \ud83d high"}, {"key": "B", "title": "\udc00 low"}])
@example([{"key": "A", "title": "Größe α 😀"}])
def test_the_snapshot_text_round_trips_every_string_and_encodes(items):
    payload = {"fetched_utc": "2026-01-01T00:00:00Z", "library": "users/1", "items": items}

    text = zotero._snapshot_text(payload)

    assert json.loads(text.encode("utf-8").decode("utf-8")) == payload
    # Non-ASCII text that UTF-8 can carry is carried as is, not escaped.
    for it in items:
        for ch in it["title"]:
            if not 0xD800 <= ord(ch) <= 0xDFFF and ord(ch) > 0x7F and ch.isprintable():
                assert ch in text


@_fast(60)
@given(st.lists(st.fixed_dictionaries({"key": any_text, "title": any_text}), max_size=4))
def test_the_snapshot_file_reads_back_as_written(items):
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "user-1.json"
        payload = {"items": items}
        zotero._write_whole(path, zotero._snapshot_text(payload))

        assert json.loads(path.read_text(encoding="utf-8")) == payload
        assert os.listdir(d) == ["user-1.json"]


# -------------------------------------------------------------------- _doi_of

ONE_DOI = re.compile(r"10\.\d+(?:\.\d+)*/\S+")


@_fast(400)
@given(st.one_of(any_text, st.none()), st.one_of(any_text, st.none()))
@example("n/a", "")
@example("DOI 10.1038/x", "")
@example("", "https://doi.org/10.1038/abc")
def test_doi_of_answers_a_doi_or_nothing(field, url):
    doi, where = zotero._doi_of({"DOI": field, "url": url})

    assert (doi == "") == (where == "")
    if doi:
        assert where in ("doi-field", "url")
        assert ONE_DOI.fullmatch(doi), doi


@_fast(300)
@given(
    st.from_regex(r"10\.[0-9]{1,9}(\.[0-9]{1,3})?/[!-~]{1,30}", fullmatch=True),
    st.sampled_from(["", "doi:", "DOI: ", "https://doi.org/", "http://dx.doi.org/"]),
)
def test_a_doi_shaped_field_is_kept_as_it_is(doi, prefix):
    want = normalize_doi(doi)
    if not want or not ONE_DOI.fullmatch(want):
        return  # trailing punctuation ate the suffix: covered by the property above
    assert zotero._doi_of({"DOI": prefix + doi}) == (want, "doi-field")


# ----------------------------------------------------------------------- _get


@_fast(150)
@given(st.integers(min_value=100, max_value=599))
@example(200)
@example(403)
@example(429)
@example(404)
def test_get_answers_a_200_and_refuses_every_other_status(status):
    with wire([(status, b"[]")]) as sent:
        if status == 200:
            assert zotero._get("/users/1/items", "k").status_code == 200
        else:
            with pytest.raises(LookupUnavailable) as e:
                zotero._get("/users/1/items", "k")
            assert str(status) in str(e.value)
    assert sent == ["https://api.zotero.org/users/1/items"]


# -------------------------------------------------------------- resolve_title

lib_item = st.fixed_dictionaries(
    {
        "key": st.text(alphabet="ABCDEFGH12345678", min_size=1, max_size=8),
        "title": st.sampled_from(
            [
                "Root hair growth in badger burrows",
                "root-hair growth in badger burrows!",
                "Root hair growth",
                "Badger burrows: a field guide",
                "",
            ]
        ),
        "doi": st.sampled_from(["", "10.1000/a", "10.1000/A", "10.1000/b"]),
        "date": st.sampled_from(["", "2020", "March 1999"]),
        "itemType": st.just("journalArticle"),
        "creators": st.lists(st.sampled_from(["Brock", "Meles", ""]), max_size=3),
    }
)
queries = st.sampled_from(
    [
        "Root hair growth in badger burrows",
        "ROOT HAIR GROWTH IN BADGER BURROWS",
        "Root hair growth",
        "badger burrows",
        "Unrelated paper about moles",
        "short",
    ]
)


@_fast(400)
@given(queries, st.lists(lib_item, max_size=6), st.randoms(use_true_random=False))
def test_resolve_grounds_only_on_the_one_doi_every_exact_record_names(q, items, rnd):
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(zotero, "library", lambda max_age_hours=None: items)
        r = zotero.resolve_title(q)
        shuffled = list(items)
        rnd.shuffle(shuffled)
        mp.setattr(zotero, "library", lambda max_age_hours=None: shuffled)
        r2 = zotero.resolve_title(q)

    key = zotero.normalize_title(q)
    exact = [i for i in items if zotero.normalize_title(i["title"]) == key]
    if r["grounded"]:
        assert exact and all(i["doi"] for i in exact)
        assert {i["doi"].lower() for i in exact} == {r["doi"].lower()}
        assert all(c["score"] == 100.0 for c in r["candidates"])
    else:
        assert r["doi"] is None
    # The library's order decides nothing but which duplicate is quoted.
    assert r2["grounded"] == r["grounded"]
    assert (r2["doi"] or "").lower() == (r["doi"] or "").lower()
    assert len(r2["candidates"]) == len(r["candidates"])
    assert len(r["candidates"]) <= 5


@_fast(200)
@given(any_text, st.lists(lib_item, max_size=4))
def test_resolve_never_raises_and_says_whether_it_could_look(title, items):
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(zotero, "library", lambda max_age_hours=None: items)
        r = zotero.resolve(title)
        p = zotero.resolve_page_title(title)
    for out in (r, p):
        assert out["available"] is True
        assert isinstance(out["evidence"], str) and out["evidence"]
        assert out["grounded"] is bool(out["doi"])


# -------------------------------------------------------------- fetch_library

raw_item = st.fixed_dictionaries(
    {
        "data": st.fixed_dictionaries(
            {
                "key": st.text(alphabet="ABCDEFGH12345678", min_size=8, max_size=8),
                "title": st.one_of(st.just(""), any_text),
                "DOI": st.one_of(st.just(""), any_text, st.just("10.1234/x")),
                "url": st.one_of(st.just(""), any_text),
                "date": any_text,
                "itemType": st.sampled_from(["journalArticle", "webpage"]),
                "creators": st.lists(
                    st.one_of(
                        st.fixed_dictionaries({"lastName": any_text}),
                        st.fixed_dictionaries({"name": any_text}),
                        st.just({}),
                    ),
                    max_size=3,
                ),
            }
        )
    }
)


def _body(obj) -> bytes:
    """JSON as a server sends it: surrogates as escapes, the rest as UTF-8."""
    return zotero._snapshot_text(obj).encode("utf-8")


@_fast(150)
@given(st.lists(raw_item, max_size=7))
def test_fetch_library_keeps_every_titled_item_in_order(raw):
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(zotero, "PAGE", 3)
        pages = [raw[i : i + 3] for i in range(0, len(raw), 3)]
        if len(raw) % 3 == 0:
            pages.append([])  # a full last page is followed by an empty one
        with wire([(200, _body(p)) for p in pages]) as sent:
            got = zotero.fetch_library()

    want = [it["data"] for it in raw if it["data"]["title"]]
    assert [g["key"] for g in got] == [d["key"] for d in want]
    assert [g["title"] for g in got] == [d["title"] for d in want]
    for g, d in zip(got, want):
        assert len(g["creators"]) == len(d["creators"])
        assert (g["doi"] == "") == (g["doi_source"] == "")
    assert len(sent) == len(pages)
    assert all(f"start={3 * n}" in u for n, u in enumerate(sent))


# ---------------------------------------------------------------- credentials

secret = st.text(
    alphabet=st.characters(exclude_categories=("Cs",), exclude_characters="\x00"),
    min_size=1,
    max_size=40,
)


@_fast(100)
@given(secret, secret, st.sampled_from(["user", "group"]))
def test_saved_credentials_read_back_exactly(key, lib, typ):
    with tempfile.TemporaryDirectory() as d, pytest.MonkeyPatch.context() as mp:
        for var in (
            "FIGCITE_ZOTERO_API_KEY",
            "ZOTERO_API_KEY",
            "FIGCITE_ZOTERO_LIBRARY_ID",
            "ZOTERO_LIBRARY_ID",
            "FIGCITE_ZOTERO_LIBRARY_TYPE",
            "ZOTERO_LIBRARY_TYPE",
        ):
            mp.delenv(var, raising=False)
        mp.setattr(zotero, "CONFIG_FILE", Path(d) / "zotero.json")

        zotero.save_credentials(key, lib, typ)

        assert zotero.credentials() == (key, lib, typ)
        assert (os.stat(zotero.CONFIG_FILE).st_mode & 0o777) == 0o600
