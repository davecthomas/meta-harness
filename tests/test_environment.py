"""The environment is read in one module (meta_harness.environment), where each setting is declared once."""

import re
from pathlib import Path

from meta_harness import environment
from meta_harness.outbound import credentials

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"
# The package's own version line, which a pull request leaves as main has it (AGENTS.md).
ALLOWED = {"environment.py", "__init__.py"}
READS = re.compile(r"\bos\.(environ|getenv|putenv)\b")


def test_no_module_but_environment_reads_the_environment():
    found = sorted(
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if str(path.relative_to(SRC)) not in ALLOWED and READS.search(path.read_text(encoding="utf-8"))
    )
    assert not found, f"declare the setting in meta_harness/environment.py and read it there: {found}"


def test_a_setting_is_declared_once_under_its_own_name():
    declared = {name: value for name, value in vars(environment).items() if isinstance(value, environment.Setting)}
    assert declared
    for name, setting in declared.items():
        assert setting.name == name


def test_a_setting_named_as_a_secret_is_marked_as_one():
    """The mark is what keeps it off a server that holds only task sandboxes (sandbox_agent.check_settings). A database's
    address holds its password."""
    named = {
        name
        for name, value in vars(environment).items()
        if isinstance(value, environment.Setting)
        and (credentials.SECRET_NAME.search(name) or name.endswith("DATABASE_URL"))
    }
    assert named == {setting.name for setting in environment.secrets()}, "declare a secret with secret=True"


def test_a_setting_is_read_when_called_and_falls_back_to_its_default(monkeypatch):
    monkeypatch.delenv("TEMPORAL_NAMESPACE", raising=False)
    assert environment.TEMPORAL_NAMESPACE() == "default"
    monkeypatch.setenv("TEMPORAL_NAMESPACE", "other")
    assert environment.TEMPORAL_NAMESPACE() == "other"


def test_a_child_process_gets_this_environment_with_its_own_values_over_it(monkeypatch):
    monkeypatch.setenv("MH_PROJECT", "here")
    child = environment.for_child({"GIT_TERMINAL_PROMPT": "0"})
    assert child["MH_PROJECT"] == "here" and child["GIT_TERMINAL_PROMPT"] == "0"


def test_the_label_watch_runs_every_300_seconds_unless_set(monkeypatch):
    monkeypatch.delenv("MH_LABEL_WATCH_SECONDS", raising=False)
    assert environment.MH_LABEL_WATCH_SECONDS() == "300"
    monkeypatch.setenv("MH_LABEL_WATCH_SECONDS", "60")
    assert environment.MH_LABEL_WATCH_SECONDS() == "60"
