"""The servers there are, the ones asked for, and which there should be (docs/technical-design.md, Scale and cost).

`read` gives them all at one moment (`Fleet`). The planner's pass (autoscale.py), the page and each button (by_hand.py)
work from it, so they agree on what a server holds, which goes first and what a new one is called:

- `Fleet.demand` is the rule for how many servers the work needs: as many as hold the task sandboxes it wanted.
- `Fleet.to_go` is the order servers go in: the one with the fewest runs first.
- `Fleet.within_limit` takes servers off in that order until the rest cost no more than the limit.
- `Fleet.replacing` puts a new server in the place of each one that has not been ready for REPLACE_AFTER.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg

from meta_harness.costs import added, machine, restart, scale
from meta_harness.scheduler import servers

# How long a server may go without being ready before Muxxy asks for another in its place.
REPLACE_AFTER = timedelta(minutes=30)


@dataclass
class Names:
    """The names new servers get. A server that is asked for and not there yet keeps the name it was asked for by, so the
    same ask comes out of each turn. Any other new one gets a number no server ever had. pending: those names, each
    with its machine type. number: the next number that is new."""

    pending: dict[str, str]
    number: int

    def new(self, machine_type: str) -> str:
        for name, kind in self.pending.items():
            if kind == machine_type:
                del self.pending[name]
                return name
        self.number += 1
        return f"mh-server-{self.number - 1}"


@dataclass(frozen=True)
class Demand:
    """What the work needs of a set of added servers. more: how many more servers. spare: those the rest hold the work
    without, the first to go first. listed: whether Machine prices has a type for a new server, so `more` is a count and
    not only a sign that more are needed."""

    more: int = 0
    spare: tuple[str, ...] = ()
    listed: bool = True


@dataclass(frozen=True)
class Fleet:
    """The servers at one moment.

    main: the main server alone, as last recorded. recorded: the added servers the record holds, so one that is not in it
    was never seen ready. there: each added server that is not removed. going: those a deploy is removing now. asked:
    the open ask, and failed: the one that failed and that no person asked again since. budget: the limit and the prices.
    disk_gib: the main server's disks. number: the number the next new server gets. under_way: whether a deploy for the
    open ask runs. next_start: when Muxxy may next start one by itself, None before its first."""

    now: datetime
    main: machine.Size
    recorded: Mapping[str, Mapping[str, object]]
    there: Mapping[str, servers.Added]
    going: frozenset[str]
    budget: added.Budget
    asked: restart.Ask | None = None
    failed: restart.Ask | None = None
    disk_gib: float = 0.0
    number: int = 1
    under_way: bool = False
    next_start: datetime | None = None

    @property
    def taken(self) -> bool:
        """Whether a deploy took the open ask and still runs, so what it does to the servers is settled."""
        return bool(self.asked and self.asked.tries and self.under_way)

    @property
    def standing(self) -> dict[str, str]:
        """The machine type of each added server there is, without those a deploy is removing now."""
        return {name: server.machine_type for name, server in self.there.items() if name not in self.going}

    def names(self, besides: Mapping[str, str]) -> Names:
        """The names new servers get beside these, in one working out of what there should be."""
        wanted = self.asked.wanted if self.asked else {}
        there = {*self.there, *besides}
        return Names({name: kind for name, kind in wanted.items() if name not in there}, self.number)

    def holds(self, name: str, machine_type: str) -> int:
        """The task sandboxes an added server holds, or will once it is there. One that never got ready, and that no open
        ask names, holds none."""
        server = self.there.get(name)
        if server and server.room is not None:
            return server.room
        return self.budget.room(machine_type) if server is None or self.asked else 0

    def room(self, wanted: Mapping[str, str]) -> int:
        """The task sandboxes the main server and these added ones run together."""
        return (self.main.slots or 0) + sum(self.holds(name, kind) for name, kind in wanted.items())

    def usd_per_month(self, wanted: Mapping[str, str]) -> float | None:
        """What the main server, with its disks, and these added ones cost per month. None when one has no price."""
        return added.together(self.budget, self.main.machine_type, self.disk_gib, wanted)

    def to_go(self, wanted: Mapping[str, str]) -> list[str]:
        """These added servers in the order they would go in: one that is not there or never got ready, one that was asked
        to go already, the one with the fewest runs, then the newest. A server that was asked to go stays the first while
        the runs on each change, so Muxxy asks for the same as before."""
        last = self.asked or self.failed
        left_out = set(self.there) - set(last.wanted) if last else set()

        def turn(name: str) -> tuple[bool, bool, int, int]:
            server = self.there.get(name)
            if server is None or server.room is None:
                return (False, False, 0, -_number(name))
            return (True, name not in left_out, server.runs, -_number(name))

        return sorted(wanted, key=turn)

    def demand(self, wanted: Mapping[str, str], needed: int) -> Demand:
        """What the work needs of these added servers. needed: the task sandboxes it needs, its spare room among them."""
        room, kind = self.room(wanted), self.budget.kind
        if room < needed:
            if kind is None:
                return Demand(more=1, listed=False)
            return Demand(more=-((room - needed) // kind.room))
        spare = []
        for name in self.to_go(wanted):
            holds = self.holds(name, wanted[name])
            if room - holds >= needed:
                room -= holds
                spare.append(name)
        return Demand(spare=tuple(spare))

    def within_limit(self, wanted: Mapping[str, str]) -> dict[str, str]:
        """The added servers that are left once those that pass the limit have gone."""
        return self.budget.fitting(wanted, self.to_go(wanted))

    @property
    def most(self) -> int:
        """The most added servers there may be under the limit: the ones there are that fit it, and as many new ones as
        still fit beside them. While the limit cannot be read, the ones there are."""
        fits = self.within_limit(self.standing)
        return len(fits) + self.budget.more(fits)

    def at(self, count: int) -> dict[str, str]:
        """The added servers there would be at another number: the ones there are less the first to go, or with new ones
        beside them."""
        servers, kind = self.standing, self.budget.kind
        for name in self.to_go(servers)[: max(len(servers) - count, 0)]:
            del servers[name]
        names = self.names(servers)
        while kind and len(servers) < count:
            servers[names.new(kind.machine_type)] = kind.machine_type
        return servers

    @property
    def unpriced(self) -> str:
        """A machine type among the servers that has no price, the main server's first. "" when each has one."""
        if scale.server_per_month(self.main.machine_type) is None:
            return self.main.machine_type
        return next((kind for kind in self.standing.values() if kind not in self.budget.kinds), "")

    def replacing(self, wanted: Mapping[str, str], names: Names) -> dict[str, str]:
        """These added servers with a new one in the place of each that has not been ready for REPLACE_AFTER, of the same
        machine type, so at the same cost. One whose first deploys are still trying to make it ready is left to them."""
        found = {}
        for name, machine_type in wanted.items():
            broken = self.is_broken(name) and self.budget.room(machine_type) > 0
            found[names.new(machine_type) if broken else name] = machine_type
        return found

    def is_broken(self, name: str) -> bool:
        """Whether an added server has not been ready for REPLACE_AFTER. One that never was, and that the open ask names, is
        not: the deploys for that ask are what gets it ready."""
        server = self.there.get(name)
        if server is None or server.unready_since is None or self.now - server.unready_since < REPLACE_AFTER:
            return False
        first = server.room is None
        return not (first and self.asked and name in self.asked.wanted)


def _number(name: str) -> int:
    found = restart.SERVER_NAME.fullmatch(name)
    return int(found[1]) if found else 0


def read(conn: psycopg.Connection, now: datetime) -> Fleet | None:
    """The servers now. None while what the main server runs is not known: its size was never recorded, as on a laptop,
    or it sets no ceiling and Machine prices lacks its machine type."""
    last = machine.last(conn)
    if last and last.slots is None:
        last = machine.Size(last.machine_type, scale.listed_slots(last.machine_type)).with_servers(last.servers)
    if last is None or last.slots is None:
        return None
    asked = restart.open_ask(conn)
    return Fleet(
        now=now,
        main=last.main,
        recorded=last.servers,
        there={server.name: server for server in servers.added(conn)},
        going=frozenset(restart.being_removed(conn, now)),
        budget=added.budget(),
        asked=asked,
        failed=restart.failed(conn),
        disk_gib=servers.disk_gib(conn),
        number=restart.next_number(conn),
        under_way=bool(asked and restart.under_way(asked, now)),
        next_start=restart.next_start(conn, asked),
    )
