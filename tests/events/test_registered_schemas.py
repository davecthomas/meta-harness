"""A registered event type's schema never changes: the event service refuses to start when one does.

The deployment's event service keeps every (name, version) schema it has
registered, and stops at startup when the code's schema for one differs
("changed its schema; give it a new version"). CI starts from an empty
database, so only this snapshot catches it before a deploy.
"""

import json
import re
from pathlib import Path

import pytest

from meta_harness.events import types

SNAPSHOT = Path(__file__).with_name("registered_schemas.json")


def _registry() -> dict[str, dict]:
    return {f"{t.name} v{t.schema_version}": t.json_schema for t in types.REGISTRY}


def test_no_registered_schema_changes():
    shipped = json.loads(SNAPSHOT.read_text())
    changed = [key for key, schema in shipped.items() if key in _registry() and _registry()[key] != schema]
    assert not changed, (
        f"{changed}: a deployed event type's schema changed, and the event service would refuse to start. "
        "Keep the schema, or register a new version beside it"
    )
    removed = [key for key in shipped if key not in _registry()]
    assert not removed, f"{removed}: a deployed event type was removed; remove it in a later pull request"


def test_every_new_event_type_is_in_the_snapshot():
    missing = [key for key in _registry() if key not in json.loads(SNAPSHOT.read_text())]
    assert not missing, f"add {missing} to {SNAPSHOT.name}, so a later change to it is caught"


SRC = Path(types.__file__).parents[1]


@pytest.mark.parametrize(
    ("stopped", "named_in"),
    [
        # A person can still send one by hand: `mh events emit`.
        ("debug_ping", {"events/types.py", "cli.py"}),
        ("service_problem_interval", {"events/problem.py"}),
        ("health_edge_coverage", {"events/types.py"}),
        ("health_edge_minute", {"events/types.py"}),
    ],
)
def test_no_service_sends_an_event_that_says_only_that_time_passed(stopped: str, named_in: set[str]) -> None:
    """Services sent these four each minute, with or without news: most of what the log held. Each stays registered
    for the events already stored."""
    assert (stopped, 1) in types.by_key()
    files = {str(path.relative_to(SRC)): path.read_text() for path in SRC.rglob("*.py")}
    assert {name for name, text in files.items() if f'"{stopped}"' in text} == named_in
    assert [
        name for name, text in files.items() if re.search(r"(emit|new_event)\(\s*(problem\.)?INTERVAL\b", text)
    ] == []
