# Created by Muxxy in run t-a00110722f47:run-2 on harness:pi-careful/claude:claude-opus-5-5.

"""The order of the configuration kinds: GET /v1/config reads each kind in the order of KINDS, and on a new deployment
that read saves each kind's first version. A first version that reads a later kind would save that kind's first
version out of order, from inside another kind's seed, so each kind's first version reads only kinds before it."""

import dataclasses
from typing import Any, Callable

import pytest

from meta_harness.config import kinds, store

# The tabs of the Configuration page, in the order a goal runs. Repositories and Router tiers have no tab.
TABS = [
    "trackers",
    "planning",
    "task_policy",
    "ai_models",
    "profiles",
    "skills",
    "system_health",
    "trust",
    "machine_prices",
    "other_harnesses",
    "advanced",
]


def _recorded(monkeypatch: pytest.MonkeyPatch, database: bool) -> Callable[[str], set[str]]:
    """Wraps each kind's seed so a seed that reads another kind, directly or through the store, is recorded.
    Returns what seeds a kind and answers the kinds its first version read."""
    reading: list[str] = []
    found: set[str] = set()

    def wrapped(name: str, seed: Callable[[], dict[str, Any]]) -> Callable[[], dict[str, Any]]:
        def run() -> dict[str, Any]:
            if reading:
                found.add(name)
            reading.append(name)
            try:
                return seed()
            finally:
                reading.pop()

        return run

    for name, kind in list(kinds.KINDS.items()):
        monkeypatch.setitem(kinds.KINDS, name, dataclasses.replace(kind, seed=wrapped(name, kind.seed)))
    # The store's readers answer each kind's first version, so a seed that reads the database is recorded too.
    monkeypatch.setattr(store, "from_database", lambda: database)
    monkeypatch.setattr(store, "active_document", lambda kind: (1, kinds.KINDS[kind].seed()))
    monkeypatch.setattr(store, "settled_document", lambda kind: kinds.KINDS[kind].seed())
    monkeypatch.setattr(store, "current_document", lambda kind: kinds.KINDS[kind].seed())
    monkeypatch.setattr(store, "active", lambda conn, kind: {"document": kinds.KINDS[kind].seed()})

    def reads(name: str) -> set[str]:
        found.clear()
        kinds.KINDS[name].seed()
        return set(found)

    return reads


@pytest.mark.parametrize("database", [False, True], ids=["files", "database"])
def test_no_first_version_reads_a_later_kind(monkeypatch: pytest.MonkeyPatch, database: bool) -> None:
    reads = _recorded(monkeypatch, database)
    order = list(kinds.KINDS)
    later = {name: sorted(read for read in reads(name) if order.index(read) > order.index(name)) for name in order}
    assert {name: found for name, found in later.items() if found} == {}, (
        "a kind's first version reads a kind after it in KINDS: move the kind it reads before it"
    )


def test_the_recorder_sees_what_a_first_version_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without this, a recorder that saw nothing would pass the test above.
    reads = _recorded(monkeypatch, database=True)
    assert {"planning", "task_policy"} <= reads("advanced")
    assert {"tiers", "planning", "task_policy"} <= reads("ai_models")


def test_the_kinds_with_a_tab_run_in_the_order_a_goal_runs() -> None:
    order = list(kinds.KINDS)
    assert [name for name in order if name in TABS] == TABS
    # A kind with no tab sits beside its tab.
    assert order.index("repos") == order.index("trackers") + 1
    assert order.index("tiers") == order.index("ai_models") - 1
