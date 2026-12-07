"""The code host is one interface with one adapter (docs/specs/service-classes/09-code-host.md).

`code_hosts.of(work)` gives the `CodeHost` for a piece of work, and its GitHub adapter reads whose access to use from
`Work.acts_as`. GitHub's API is called from the adapter, the GitHub tracker and the token modules, and nowhere else.
"""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"

# A call to GitHub's API made on a token, a connection or an installation.
GITHUB_CALL = re.compile(r"acting\.(call|github|token)\(|github_app\._call\(|https://api\.github\.com")
# The files that may make one: the adapter, the GitHub tracker, and the modules that hold the tokens.
CALLS_GITHUB = {
    "code_hosts/github.py",
    "trackers/github.py",
    "github_app.py",
    "github_user.py",
    "acting.py",
}


def _files() -> dict[str, str]:
    return {str(path.relative_to(SRC)): path.read_text() for path in SRC.rglob("*.py")}


def test_only_the_adapter_the_tracker_and_the_token_modules_call_github() -> None:
    calling = sorted(name for name, text in _files().items() if GITHUB_CALL.search(text))
    outside = [name for name in calling if name not in CALLS_GITHUB]
    assert not outside, f"call the code host through code_hosts.of(work): {outside}"


def test_a_caller_names_the_package_and_never_the_adapter() -> None:
    naming = sorted(
        name
        for name, text in _files().items()
        if not name.startswith("code_hosts/") and re.search(r"code_hosts\.github\b|code_hosts import github", text)
    )
    assert not naming, f"use code_hosts.of(work) and the names code_hosts gives: {naming}"


def test_the_old_module_is_gone() -> None:
    assert not (SRC / "run_service" / "code_host.py").exists()
    importing = sorted(
        name
        for name, text in _files().items()
        if re.search(r"run_service[ .]import[^\n]*\bcode_host\b|run_service\.code_host\b", text)
    )
    assert not importing, importing


def test_whose_access_a_call_uses_is_read_only_from_the_work() -> None:
    reading = sorted(
        name
        for name, text in _files().items()
        if re.search(r"acting\._acting|acting\.current\(", text)
        or (name != "work.py" and re.search(r"(?<!\w)_acts_as\b", text) is not None)
    )
    assert not reading, f"read whose access to use as Work.acts_as: {reading}"
