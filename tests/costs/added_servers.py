"""Servers that hold only task sandboxes, as the tests of adding and removing them need them: in any state, with runs on
them, and the planner's pass over them at a time the test sets."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest

from meta_harness import clients, code_hosts, db
from meta_harness.config import store as config
from meta_harness.costs import added, autoscale, by_hand, machine, restart, scale, sizing
from meta_harness.scheduler import admission, drain

from .test_sizing import Events, record

NOW = datetime(2026, 12, 10, 18, tzinfo=UTC)
HOUR, MINUTE = timedelta(hours=1), timedelta(minutes=1)
LONG_AGO = NOW - timedelta(days=40)
SMALL, LARGE = "e2-highmem-8", "n2-highmem-8"
# Production's main server.
MAIN = machine.Size("e2-highmem-16", 12)
KINDS = {name: added.Kind(name, 7, Decimal("278.82")) for name in (SMALL, LARGE)}
TABLES = (
    "scheduler.demand_minute",
    "scheduler.sandbox_slot",
    "scheduler.server",
    "costs.size_plan",
    "costs.machine_size",
    "costs.size_ask",
)


@contextmanager
def one_main_server() -> Iterator[psycopg.Connection]:
    """A deployment with the main server alone, and nothing asked for."""
    with db.connect(autocommit=True) as conn:

        def clear() -> None:
            for table in TABLES:
                conn.execute(f"DELETE FROM {table}")
            # A drain that a deploy ended in another file's test is later than NOW, so it would end this file's deploys.
            admission.set_draining(False, "test", None)

        clear()
        conn.execute(
            "INSERT INTO scheduler.server (name, machine_type, room, ready, commit, state) "
            "VALUES ('control', %s, %s, true, 'c1', 'ready')",
            (MAIN.machine_type, MAIN.slots),
        )
        machine.write(conn, MAIN, LONG_AGO, None, "planner")
        yield conn
        clear()


def there(conn: psycopg.Connection, name: str, state: str = "ready", since: datetime = LONG_AGO, runs: int = 0) -> None:
    """A deploy made this server at a time, and it stands so since then."""
    ready, starts = state == "ready", state == "starting"
    conn.execute("DELETE FROM scheduler.server WHERE name = %s", (name,))
    conn.execute(
        "INSERT INTO scheduler.server (name, address, machine_type, room, ready, commit, why, answered_at, created_at, "
        "state, unready_since, silent_since, silent_at) VALUES (%(name)s, '10.10.1.9', %(kind)s, %(room)s, %(ready)s, "
        "%(commit)s, %(why)s, CASE WHEN %(starts)s THEN NULL WHEN %(lost)s THEN now() - interval '1 hour' ELSE now() END, "
        "%(since)s, %(state)s, %(unready)s, CASE WHEN %(lost)s THEN now() - interval '1 hour' END, "
        "CASE WHEN %(lost)s THEN now() END)",
        {
            "name": name,
            "kind": SMALL,
            "room": None if starts else 7,
            "ready": ready,
            "commit": "" if starts else "c1",
            "why": "" if ready or starts else "Docker does not answer",
            "starts": starts,
            "lost": state == "not_answering",
            "since": since,
            "state": state,
            "unready": None if ready else since,
        },
    )
    for n in range(runs):
        holds(conn, name, f"{name}-t-{n}")


def gone(conn: psycopg.Connection, name: str) -> None:
    """A deploy removed this server, or a person deleted it on Google Cloud."""
    conn.execute("UPDATE scheduler.server SET removed_at = now(), state = 'removed' WHERE name = %s", (name,))


def holds(conn: psycopg.Connection, name: str, run_id: str) -> None:
    conn.execute(
        "INSERT INTO scheduler.sandbox_slot (run_id, server, asked_at, given_at) VALUES (%s, %s, now(), now())",
        (run_id, name),
    )


def ends(conn: psycopg.Connection, name: str) -> None:
    """Every run on this server ends."""
    conn.execute("UPDATE scheduler.sandbox_slot SET released_at = now() WHERE server = %s", (name,))


def recorded(conn: psycopg.Connection, *names: str, at: datetime = LONG_AGO + HOUR) -> None:
    """The servers there are were recorded, these added ones among them."""
    size = MAIN.with_servers({name: machine.added(SMALL, 7) for name in names})
    machine.write(conn, size, at, machine.last(conn), "planner")


def wants(conn: psycopg.Connection, sandboxes: int, days: int = 28, today: date = NOW.date()) -> None:
    """The work wanted this many sandboxes on each of the last days."""
    conn.execute("DELETE FROM scheduler.demand_minute")
    for n in range(days):
        record(conn, today - timedelta(days=n), sandboxes)


def asks(conn: psycopg.Connection) -> list[tuple[Any, ...]]:
    """Each ask for servers, oldest first: the names, who asked, and how it went."""
    rows = conn.execute(
        "SELECT servers, asked_by, outcome FROM costs.size_ask WHERE servers IS NOT NULL ORDER BY asked_at"
    ).fetchall()
    return [(sorted(servers), by, outcome) for servers, by, outcome in rows]


class Planner:
    """The planner's pass at a time the test sets, with every deploy started on GitHub."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, on: bool = True, limit: int = 300) -> None:
        self.now = NOW
        self.on, self.limit, self.spare = on, limit, 0
        self.kind: added.Kind | None = KINDS[SMALL]
        self.events = Events()
        self.deploys: list[dict[str, str]] = []
        self.github: Exception | None = None
        self.policies: list[Any] = []
        planner = self

        class Clock(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return planner.now

        async def start_workflow(host: Any, repo: str, workflow: str, branch: str, inputs: dict[str, str]) -> None:
            assert (repo, workflow, branch) == ("octo/muxxy", "deploy.yml", "main")
            planner.deploys.append(inputs)
            if planner.github:
                raise planner.github

        for module in (autoscale, by_hand):
            monkeypatch.setattr(module, "datetime", Clock)
        monkeypatch.setattr(sizing, "rule", lambda: sizing.Rule(10, 2, 28, on=planner.on, spare_percent=planner.spare))
        monkeypatch.setattr(added, "budget", lambda: added.Budget(Decimal(planner.limit), planner.kind, KINDS))
        monkeypatch.setattr(scale, "server_per_month", lambda kind, disk_gb=150, document=None: Decimal("542.57"))
        monkeypatch.setattr(clients, "has_servers_key", lambda: True)
        monkeypatch.setattr(restart, "own_repo", lambda: ("octo/muxxy", ""))
        monkeypatch.setattr(code_hosts.GitHub, "start_workflow", start_workflow)
        monkeypatch.setattr(
            config, "follow_the_servers", lambda conn, before, now: planner.policies.append((before, now))
        )

    def turn(self, after: timedelta = timedelta(0)) -> str:
        """Runs the pass, after some time. Returns where adding and removing servers stands."""
        self.now += after
        asyncio.run(autoscale.turn(self.events))
        return self.stands()

    def stands(self) -> str:
        with db.connect(autocommit=True) as conn:
            return autoscale.served(conn, self.now)["waits"]

    def sent(self, name: str) -> list[dict[str, Any]]:
        return [payload for sent, payload in self.events.sent if sent == name]


def deploy_takes(conn: psycopg.Connection, at: datetime) -> dict[str, str] | None:
    """A deploy reads the ask once the main server runs the commit."""
    return restart.servers_for_deploy(conn, at)


def deploy_ends(at: datetime) -> None:
    """A deploy that ran is over: it ends its drain last."""
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE scheduler.kill_switch SET draining = false, changed_by = %s, changed_at = %s WHERE id = 1",
            (drain.DEPLOY, at),
        )
