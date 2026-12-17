"""Configuration and environment, audited: every variable figcite reads, what
it does when unset, set, empty, malformed or in conflict with another source,
and what the user is told when it is wrong.

The variables and where they are read:

    FIGCITE_HOME                    store.py      data dir (manifest, staging, library)
    FIGCITE_LIBRARY                 store.py      where tagged images are filed
    FIGCITE_CACHE                   crossref.py   CrossRef cache (Zotero's sits beside it)
    FIGCITE_ZOTERO_CACHE            zotero.py     Zotero snapshot folder
    FIGCITE_ZOTERO_CONFIG           zotero.py     the 0600 credential file
    FIGCITE_ZOTERO_TTL_HOURS        zotero.py     snapshot freshness
    FIGCITE_CROSSREF_MIN_INTERVAL   crossref.py   CrossRef throttle
    FIGCITE_MAILTO                  crossref.py   contact address in the User-Agent
    FIGCITE_ZOTERO_{API_KEY,LIBRARY_ID,LIBRARY_TYPE} and ZOTERO_*   zotero.py
    FIGCITE_TRACEBACK               cli.py        full traceback on error
    (FIGCITE_STAGING_WIN and WSL_DISTRO_NAME have their own contract files.)

Most of the path and number variables are read ONCE, at import. A
monkeypatched environment cannot reach them in this process, so those tests
import figcite in a second Python with an environment built from nothing but
what the test names, and HOME pointed into the test's own directory so a
default can be compared exactly and nothing lands in the real home.

Tests marked `xfail(strict=True)` reproduce a bug present on the code they
were written against. Each names the exception it fails with (`raises=`), so
one that starts failing for a different reason is reported, not swallowed,
and one that starts passing fails the run until its marker is removed.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from figcite import autostart, cli, store, zotero

REPO = Path(store.__file__).resolve().parents[1]

ZOTERO_VARS = (
    "FIGCITE_ZOTERO_API_KEY",
    "ZOTERO_API_KEY",
    "FIGCITE_ZOTERO_LIBRARY_ID",
    "ZOTERO_LIBRARY_ID",
    "FIGCITE_ZOTERO_LIBRARY_TYPE",
    "ZOTERO_LIBRARY_TYPE",
)


# ------------------------------------------------------------------ helpers


def clean_env(home: Path, **overrides: str) -> dict[str, str]:
    """This process's environment minus every figcite, Zotero and Python
    variable, with HOME moved and only `overrides` added back.

    conftest exports FIGCITE_HOME and friends for the in-process tests; a
    second Python that inherited them would be measuring conftest, not the
    defaults."""
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("FIGCITE_", "ZOTERO_", "PYTHON"))
    }
    env.update(HOME=str(home), PYTHONPATH=str(REPO), PYTHONDONTWRITEBYTECODE="1")
    env.update(overrides)
    return env


DUMP = """
import json
from figcite import crossref, store, zotero
print(json.dumps({
    "DATA_DIR": str(store.DATA_DIR),
    "MANIFEST": str(store.MANIFEST),
    "STAGING": str(store.STAGING),
    "LIBRARY": str(store.LIBRARY),
    "CROSSREF_CACHE": str(crossref.CACHE),
    "ZOTERO_CACHE": str(zotero.CACHE_DIR),
    "ZOTERO_CONFIG": str(zotero.CONFIG_FILE),
    "MIN_INTERVAL": crossref._MIN_INTERVAL,
    "TTL_HOURS": zotero.DEFAULT_TTL_HOURS,
}))
"""


def run_py(code: str, env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess:
    # The timeout is a hang guard, not a budget: an import takes well under it.
    return subprocess.run(
        [sys.executable, "-c", code], env=env, cwd=cwd, capture_output=True, text=True, timeout=120
    )


def dump(tmp_path: Path, **overrides: str) -> dict:
    home = tmp_path / "home"
    work = tmp_path / "work"
    home.mkdir(exist_ok=True)
    work.mkdir(exist_ok=True)
    done = run_py(DUMP, clean_env(home, **overrides), work)
    assert done.returncode == 0, f"importing figcite failed:\n{done.stderr}"
    return json.loads(done.stdout)


def defaults(home: Path) -> dict:
    """What the source says each location is when nothing is set."""
    data = home / ".local" / "share" / "figcite"
    cache = home / ".cache" / "figcite" / "crossref"
    return {
        "DATA_DIR": str(data),
        "MANIFEST": str(data / "manifest.jsonl"),
        "STAGING": str(data / "staging"),
        "LIBRARY": str(data / "library"),
        "CROSSREF_CACHE": str(cache),
        "ZOTERO_CACHE": str(cache.parent / "zotero"),
        "ZOTERO_CONFIG": str(home / ".config" / "figcite" / "zotero.json"),
        "MIN_INTERVAL": 1.05,
        "TTL_HOURS": 168.0,
    }


def run_cli(tmp_path: Path, *argv: str, **overrides: str) -> subprocess.CompletedProcess:
    """`python -m figcite ...` in a fresh Python, with figcite's data and
    credential file inside the test's directory, so a command that reads them
    finds nothing of the developer's."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    base = {
        "FIGCITE_HOME": str(tmp_path / "data"),
        "FIGCITE_ZOTERO_CONFIG": str(tmp_path / "no-such-zotero.json"),
    }
    base.update(overrides)
    return subprocess.run(
        [sys.executable, "-m", "figcite", *argv],
        env=clean_env(home, **base),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.fixture
def zconfig(monkeypatch, tmp_path):
    """No Zotero variable set, and the credential file moved to a path in this
    test's directory that does not exist yet."""
    for var in ZOTERO_VARS:
        monkeypatch.delenv(var, raising=False)
    cfg = tmp_path / "zotero.json"
    monkeypatch.setattr(zotero, "CONFIG_FILE", cfg)
    return cfg


def write_0600(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


NOT_CONFIGURED_STATUS = (
    "Zotero: NOT CONFIGURED\n"
    "  set FIGCITE_ZOTERO_API_KEY, FIGCITE_ZOTERO_LIBRARY_ID and\n"
    "  FIGCITE_ZOTERO_LIBRARY_TYPE (user|group) to enable library-first resolution\n"
)


# ---------------------------------------------------- locations: set and unset


def test_with_nothing_set_every_location_and_number_is_the_documented_default(tmp_path):
    assert dump(tmp_path) == defaults(tmp_path / "home")


@pytest.mark.parametrize(
    "var, moved",
    [
        # FIGCITE_HOME carries the manifest, staging AND the default library.
        (
            "FIGCITE_HOME",
            lambda d: {
                "DATA_DIR": str(d),
                "MANIFEST": str(d / "manifest.jsonl"),
                "STAGING": str(d / "staging"),
                "LIBRARY": str(d / "library"),
            },
        ),
        ("FIGCITE_LIBRARY", lambda d: {"LIBRARY": str(d)}),
        # "Kept beside the CrossRef cache so FIGCITE_CACHE relocates both".
        (
            "FIGCITE_CACHE",
            lambda d: {"CROSSREF_CACHE": str(d), "ZOTERO_CACHE": str(d.parent / "zotero")},
        ),
        ("FIGCITE_ZOTERO_CACHE", lambda d: {"ZOTERO_CACHE": str(d)}),
        ("FIGCITE_ZOTERO_CONFIG", lambda d: {"ZOTERO_CONFIG": str(d)}),
    ],
)
def test_each_location_variable_moves_exactly_what_it_names(tmp_path, var, moved):
    """Compared whole, so a variable that also moved something it does not
    name (or failed to move what it does) shows up as a changed key."""
    target = tmp_path / "elsewhere" / "spot"
    want = defaults(tmp_path / "home")
    want.update(moved(target))

    assert dump(tmp_path, **{var: str(target)}) == want
    # The control: the same Python with the variable unset is the default.
    assert dump(tmp_path) == defaults(tmp_path / "home")


def test_a_library_set_on_its_own_wins_over_the_one_under_the_data_dir(tmp_path):
    """Two variables that both decide LIBRARY: FIGCITE_LIBRARY is the more
    specific one and wins; FIGCITE_HOME still moves everything else."""
    home_dir = tmp_path / "data"
    lib = tmp_path / "filed"
    got = dump(tmp_path, FIGCITE_HOME=str(home_dir), FIGCITE_LIBRARY=str(lib))
    assert got["LIBRARY"] == str(lib)
    assert got["DATA_DIR"] == str(home_dir)
    assert got["STAGING"] == str(home_dir / "staging")
    # The control: without FIGCITE_LIBRARY the library follows FIGCITE_HOME.
    assert dump(tmp_path, FIGCITE_HOME=str(home_dir))["LIBRARY"] == str(home_dir / "library")


def test_the_cache_variables_are_independent_when_both_are_set(tmp_path):
    cache = tmp_path / "cr"
    zcache = tmp_path / "zc"
    got = dump(tmp_path, FIGCITE_CACHE=str(cache), FIGCITE_ZOTERO_CACHE=str(zcache))
    assert (got["CROSSREF_CACHE"], got["ZOTERO_CACHE"]) == (str(cache), str(zcache))
    # The control: FIGCITE_CACHE alone drags the Zotero cache along with it.
    got = dump(tmp_path, FIGCITE_CACHE=str(cache))
    assert got["ZOTERO_CACHE"] == str(tmp_path / "zotero")


# ---------------------------------------------------------- numbers: set


def test_the_throttle_and_snapshot_ttl_are_read_as_numbers(tmp_path):
    got = dump(tmp_path, FIGCITE_CROSSREF_MIN_INTERVAL="0.25", FIGCITE_ZOTERO_TTL_HOURS="2")
    assert (got["MIN_INTERVAL"], got["TTL_HOURS"]) == (0.25, 2.0)
    got = dump(tmp_path)
    assert (got["MIN_INTERVAL"], got["TTL_HOURS"]) == (1.05, 168.0)


def test_the_contact_address_is_the_one_in_figcite_mailto(tmp_path):
    """The User-Agent CrossRef sees, built at import. (The address used when
    the variable is unset is not asserted here; see the PR.)"""
    home = tmp_path / "home"
    home.mkdir()
    code = "from figcite import crossref; print(crossref.UA)"
    done = run_py(code, clean_env(home, FIGCITE_MAILTO="ops@example.org"), tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout == "figcite/0.1 (https://github.com/; mailto:ops@example.org)\n"

    done = run_py(code, clean_env(home, FIGCITE_MAILTO="other@example.net"), tmp_path)
    assert done.stdout == "figcite/0.1 (https://github.com/; mailto:other@example.net)\n"


# ------------------------------------------------ empty means unset (bugs)

# The house convention for a variable that is set but empty is "unset":
# `credentials()` reads the Zotero variables with `or`, and `staging_dirs()`
# tests `if override:`. The path variables read at import use
# `os.environ.get(name, default)`, which returns "" for an empty variable, and
# `Path("")` is ".", the current directory.


@pytest.mark.parametrize(
    "var",
    [
        pytest.param(
            "FIGCITE_HOME",
            marks=pytest.mark.xfail(
                strict=True,
                raises=AssertionError,
                reason="store.py:12 FIGCITE_HOME='' makes the data dir '.', the current directory",
            ),
        ),
        pytest.param(
            "FIGCITE_LIBRARY",
            marks=pytest.mark.xfail(
                strict=True,
                raises=AssertionError,
                reason="store.py:15 FIGCITE_LIBRARY='' files tagged images into the current directory",
            ),
        ),
        pytest.param(
            "FIGCITE_CACHE",
            marks=pytest.mark.xfail(
                strict=True,
                raises=AssertionError,
                reason="crossref.py:23 FIGCITE_CACHE='' puts the CrossRef cache in '.' and Zotero's in './zotero'",
            ),
        ),
        pytest.param(
            "FIGCITE_ZOTERO_CACHE",
            marks=pytest.mark.xfail(
                strict=True,
                raises=AssertionError,
                reason="zotero.py:54 FIGCITE_ZOTERO_CACHE='' puts the Zotero snapshot in the current directory",
            ),
        ),
    ],
)
def test_an_empty_location_variable_is_the_default_not_the_current_directory(tmp_path, var):
    # The control: unset, the location is the default.
    assert dump(tmp_path) == defaults(tmp_path / "home")
    assert dump(tmp_path, **{var: ""}) == defaults(tmp_path / "home")


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="store.py:12 with FIGCITE_HOME='' store.put writes manifest.jsonl into the current directory",
)
def test_an_empty_figcite_home_does_not_write_the_manifest_where_the_shell_stands(tmp_path):
    """What the previous test means for a user: the real `store.put`, run from
    some project folder with FIGCITE_HOME exported empty."""
    home = tmp_path / "home"
    work = tmp_path / "some-project"
    home.mkdir()
    work.mkdir()
    code = (
        "from figcite import store\n"
        "from figcite.provenance import Record\n"
        "store.put(Record(sha256='ab' * 32, doi='10.1234/x'))\n"
    )
    default_manifest = home / ".local" / "share" / "figcite" / "manifest.jsonl"

    # The control: an explicit FIGCITE_HOME gets the manifest and the shell's
    # folder gets nothing.
    explicit = tmp_path / "explicit"
    done = run_py(code, clean_env(home, FIGCITE_HOME=str(explicit)), work)
    assert done.returncode == 0, done.stderr
    assert json.loads((explicit / "manifest.jsonl").read_text())["doi"] == "10.1234/x"
    assert sorted(os.listdir(work)) == []

    done = run_py(code, clean_env(home, FIGCITE_HOME=""), work)
    assert done.returncode == 0, done.stderr
    assert sorted(os.listdir(work)) == []
    assert json.loads(default_manifest.read_text())["doi"] == "10.1234/x"


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="zotero.py:81 FIGCITE_ZOTERO_CONFIG='' reads '.' as the credential file and refuses complete env credentials",
)
def test_an_empty_config_path_does_not_block_credentials_from_the_environment(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    code = (
        "import json\n"
        "from figcite import zotero\n"
        "try:\n"
        "    print(json.dumps({'credentials': list(zotero.credentials())}))\n"
        "except zotero.NotConfigured as e:\n"
        "    print(json.dumps({'refused': str(e)}))\n"
    )
    creds = {"FIGCITE_ZOTERO_API_KEY": "k", "FIGCITE_ZOTERO_LIBRARY_ID": "7"}

    # The control: the same credentials with the config variable unset.
    done = run_py(code, clean_env(home, **creds), tmp_path)
    assert json.loads(done.stdout) == {"credentials": ["k", "7", "user"]}

    done = run_py(code, clean_env(home, FIGCITE_ZOTERO_CONFIG="", **creds), tmp_path)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"credentials": ["k", "7", "user"]}


# --------------------------------------------- malformed numbers (bugs)


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(
            "abc",
            marks=pytest.mark.xfail(
                strict=True,
                raises=AssertionError,
                reason="crossref.py:39 a non-numeric FIGCITE_CROSSREF_MIN_INTERVAL crashes every command at import with a traceback that does not name it",
            ),
        ),
        pytest.param(
            "",
            marks=pytest.mark.xfail(
                strict=True,
                raises=AssertionError,
                reason="crossref.py:39 an empty FIGCITE_CROSSREF_MIN_INTERVAL crashes every command, even --help, at import",
            ),
        ),
    ],
)
def test_a_bad_crossref_interval_is_reported_by_name_not_dumped(tmp_path, value):
    """`crossref` is imported by `cli` at module level, so the value is parsed
    before `main`'s error presentation exists: the user gets a raw
    `ValueError: could not convert string to float` traceback from `figcite
    --help`, with nothing saying which setting holds it."""
    # The control: a valid value, and help prints.
    ok = run_cli(tmp_path, "--help", FIGCITE_CROSSREF_MIN_INTERVAL="0.5")
    assert (ok.returncode, ok.stderr) == (0, "")
    assert ok.stdout.startswith("usage: figcite")

    bad = run_cli(tmp_path, "--help", FIGCITE_CROSSREF_MIN_INTERVAL=value)
    assert "Traceback" not in bad.stderr, bad.stderr
    if value:
        assert "FIGCITE_CROSSREF_MIN_INTERVAL" in bad.stderr, bad.stderr
    else:  # empty is unset: help prints as with no variable at all
        assert (bad.returncode, bad.stdout) == (0, ok.stdout)


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="zotero.py:57 a non-numeric FIGCITE_ZOTERO_TTL_HOURS fails `zotero status` with 'could not convert string to float' and no variable name",
)
def test_a_bad_zotero_ttl_is_reported_by_name(tmp_path):
    # The control: a valid value, and status runs to its usual answer.
    ok = run_cli(tmp_path, "zotero", "status", FIGCITE_ZOTERO_TTL_HOURS="2")
    assert (ok.returncode, ok.stdout, ok.stderr) == (1, NOT_CONFIGURED_STATUS, "")

    bad = run_cli(tmp_path, "zotero", "status", FIGCITE_ZOTERO_TTL_HOURS="a week")
    assert "Traceback" not in bad.stderr
    assert "FIGCITE_ZOTERO_TTL_HOURS" in bad.stdout + bad.stderr, bad.stderr


# ---------------------------------------- Zotero credential sources: mixing


def test_credentials_are_resolved_field_by_field_across_sources(zconfig, monkeypatch):
    """Each field takes the first source that has it, independently: an
    override of one field must not discard the file's other fields."""
    zotero.save_credentials("file-key", "111", "group")

    monkeypatch.setenv("ZOTERO_LIBRARY_ID", "222")
    assert zotero.credentials() == ("file-key", "222", "group")

    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "env-key")
    assert zotero.credentials() == ("env-key", "222", "group")

    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_TYPE", "USER")
    assert zotero.credentials() == ("env-key", "222", "user")


def test_an_empty_variable_falls_through_to_the_next_source(zconfig, monkeypatch):
    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "")
    monkeypatch.setenv("ZOTERO_API_KEY", "plain-key")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", "")
    monkeypatch.setenv("ZOTERO_LIBRARY_ID", "9")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_TYPE", "")
    monkeypatch.setenv("ZOTERO_LIBRARY_TYPE", "team")

    # An empty FIGCITE_ZOTERO_LIBRARY_TYPE did not hide ZOTERO_LIBRARY_TYPE:
    # that one's bad value is what is refused.
    with pytest.raises(zotero.NotConfigured) as e:
        zotero.credentials()
    assert str(e.value) == "library type must be 'user' or 'group', got 'team'"
    assert zotero.configured() is False

    monkeypatch.setenv("ZOTERO_LIBRARY_TYPE", "group")
    assert zotero.credentials() == ("plain-key", "9", "group")
    assert zotero.configured() is True


# ------------------------------------- Zotero credential file: bad shapes (bugs)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            text,
            marks=pytest.mark.xfail(
                strict=True,
                raises=AttributeError,
                reason="zotero.py:120 a credential file whose JSON is not an object raises AttributeError, not NotConfigured",
            ),
            id=ident,
        )
        for ident, text in [("list", "[]"), ("null", "null"), ("string", '"k"'), ("number", "42")]
    ],
)
def test_a_config_that_is_not_an_object_is_not_configured_and_names_the_file(zconfig, text):
    # The control: the same path holding an object is read.
    write_0600(zconfig, '{"api_key": "k", "library_id": "1"}')
    assert zotero.credentials() == ("k", "1", "user")

    write_0600(zconfig, text)
    assert zotero.configured() is False
    with pytest.raises(zotero.NotConfigured) as e:
        zotero.credentials()
    assert str(zconfig) in str(e.value)


@pytest.mark.xfail(
    strict=True,
    raises=AttributeError,
    reason="zotero.py:120 resolve(), 'tolerant of an unconfigured library', raises AttributeError on a credential file holding []",
)
def test_resolve_degrades_on_a_config_that_is_not_an_object(zconfig):
    # The control: no file at all is "not configured", carried in evidence.
    r = zotero.resolve("Auxin transport in the root apex")
    assert (r["available"], r["doi"], r["candidates"]) == (False, None, [])
    assert r["evidence"].startswith("Zotero not configured (no Zotero credentials.")

    write_0600(zconfig, "[]")
    r = zotero.resolve("Auxin transport in the root apex")
    assert (r["available"], r["doi"], r["candidates"]) == (False, None, [])
    assert str(zconfig) in r["evidence"]


@pytest.mark.xfail(
    strict=True,
    raises=AttributeError,
    reason="zotero.py:135 a non-string library_type in the credential file raises AttributeError ('int' has no 'lower')",
)
def test_a_non_string_library_type_in_the_file_is_refused_by_name(zconfig):
    # The control: a string type in any case is read.
    write_0600(zconfig, '{"api_key": "k", "library_id": "1", "library_type": "Group"}')
    assert zotero.credentials() == ("k", "1", "group")

    write_0600(zconfig, '{"api_key": "k", "library_id": "1", "library_type": 1}')
    with pytest.raises(zotero.NotConfigured) as e:
        zotero.credentials()
    assert str(e.value).startswith("library type must be 'user' or 'group', got ")


@pytest.mark.xfail(
    strict=True,
    raises=zotero.NotConfigured,
    reason="zotero.py:130 an unparseable credential file blocks credentials the environment supplies in full",
)
def test_a_complete_environment_overrides_a_torn_credential_file(zconfig, monkeypatch):
    """`credentials()` says "Environment first so a shell can override for one
    run", but parses the file before looking at the environment, so the one
    run that needs the override -- the file is broken -- cannot have it."""
    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "env-key")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", "5")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_TYPE", "group")
    # The control: with no file, the environment alone is a configuration...
    assert zotero.credentials() == ("env-key", "5", "group")

    # ...and the torn file on its own is refused, by name.
    write_0600(zconfig, '{"api_key": ')
    for var in ZOTERO_VARS:
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(zotero.NotConfigured) as e:
        zotero.credentials()
    assert str(e.value).startswith(f"could not read {zconfig}: ")

    monkeypatch.setenv("FIGCITE_ZOTERO_API_KEY", "env-key")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_ID", "5")
    monkeypatch.setenv("FIGCITE_ZOTERO_LIBRARY_TYPE", "group")
    assert zotero.credentials() == ("env-key", "5", "group")


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="cli.py:629 `zotero status` drops the NotConfigured reason (a 0640 file) and tells the user to set env vars instead",
)
def test_status_says_why_the_credential_file_was_refused(zconfig, capsys):
    """`configured()` turns every NotConfigured into False, so `status` cannot
    tell "you never configured it" from "your file is mode 640, run chmod".
    `zotero resolve` on the same file does carry the reason; status does not."""
    # The control: no file at all prints the setup advice, exactly.
    assert cli.main(["zotero", "status"]) == 1
    assert capsys.readouterr() == (NOT_CONFIGURED_STATUS, "")

    zotero.save_credentials("k", "1", "group")
    zconfig.chmod(0o640)
    assert cli.main(["zotero", "status"]) == 1
    out, err = capsys.readouterr()
    assert f"chmod 600 {zconfig}" in out + err, out


# -------------------------------------------------------------- FIGCITE_TRACEBACK


def test_an_empty_traceback_variable_is_off(monkeypatch, capsys):
    def boom(_args):
        raise OSError("disk on fire")

    parser = cli.build_parser()
    real_parse = parser.parse_args

    def parse(argv=None):
        ns = real_parse(argv)
        ns.func = boom
        return ns

    monkeypatch.setattr(parser, "parse_args", parse)
    monkeypatch.setattr(cli, "build_parser", lambda: parser)

    monkeypatch.setenv(cli.TRACEBACK_ENV, "")
    assert cli.main(["pending"]) == 1
    assert capsys.readouterr().err == (
        "error: disk on fire\n  (FIGCITE_TRACEBACK=1 for the full traceback)\n"
    )

    # The control: set to 1, the traceback is printed instead of the hint.
    monkeypatch.setenv(cli.TRACEBACK_ENV, "1")
    assert cli.main(["pending"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("error: disk on fire\nTraceback (most recent call last):\n"), err
    assert err.endswith("OSError: disk on fire\n")
    assert "for the full traceback" not in err


# ------------------------------------------- FIGCITE_HOME and the launcher (bug)


def launcher_shell_command(monkeypatch, data_dir: Path, launcher: Path) -> str:
    """The bash command line the generated .vbs hands to `wsl.exe ... bash -lc`,
    with the VBScript quoting undone."""
    monkeypatch.setattr(store, "DATA_DIR", data_dir)
    monkeypatch.setattr(autostart, "_launcher", lambda: str(launcher))
    monkeypatch.setattr(autostart, "_distro", lambda: "Ubuntu")
    monkeypatch.setattr(autostart, "wsl_to_win", lambda p: r"C:\fake\watch.log")
    src = autostart.vbs_source(24.0)
    (line,) = [ln.strip() for ln in src.splitlines() if ln.strip().startswith("sh.Run ")]
    literal = line[len("sh.Run ") :].rsplit(", 0, True", 1)[0]
    assert literal[0] == literal[-1] == '"', literal
    cmd = literal[1:-1].replace('""', '"')
    head, sep, inner = cmd.partition(' -lc "')
    assert sep and inner.endswith('"'), cmd
    return inner[:-1]


def run_launcher(monkeypatch, tmp_path: Path, data_name: str) -> tuple[Path, Path]:
    bash = shutil.which("bash")
    assert bash, "this test drives the real bash the launcher runs under"
    root = tmp_path / data_name.replace(" ", "_")
    data_dir = root / data_name
    data_dir.mkdir(parents=True)
    stub = root / "figcite-stub"
    stub.write_text('#!/bin/sh\necho "watcher ran: $*"\n', encoding="utf-8")
    stub.chmod(0o755)
    cwd = root / "cwd"
    cwd.mkdir()
    inner = launcher_shell_command(monkeypatch, data_dir, stub)
    done = subprocess.run(
        [bash, "--noprofile", "--norc", "-c", inner],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    return data_dir / "watch.log", cwd


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="autostart.py:139 the launcher leaves the log path unquoted, so a data dir with a space splits it and the watcher gets a stray argument",
)
def test_the_launcher_logs_into_a_data_dir_whose_path_has_a_space(monkeypatch, tmp_path):
    """On WSL a FIGCITE_HOME under /mnt/c/Users/<First Last>/ has a space in
    it. The generated command is run here by the real bash, with a stub in
    place of figcite that prints its arguments."""
    # The control: no space, and the log holds the session banner and exactly
    # the arguments the watcher was started with.
    log, cwd = run_launcher(monkeypatch, tmp_path, "data")
    lines = log.read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("=== figcite watch session ")
    assert lines[1:] == ["watcher ran: watch --hours 24"]
    assert os.listdir(cwd) == []

    log, cwd = run_launcher(monkeypatch, tmp_path, "My Data")
    # Unquoted, `>> .../My Data/watch.log` is a redirect to `.../My` plus a
    # stray argument `Data/watch.log` handed to the watcher.
    beside = sorted(os.listdir(log.parent.parent))
    assert log.is_file(), f"no log in {log.parent}; its parent holds {beside}"
    lines = log.read_text(encoding="utf-8").splitlines()
    assert lines[1:] == ["watcher ran: watch --hours 24"]
    assert os.listdir(cwd) == []
