"""What the servers that hold only task sandboxes may cost, and the one check that holds them to it
(docs/technical-design.md, Scale and cost).

The limit is an Advanced setting, "Most to spend on added servers per month". It is a hard cap on all added servers
together, at list price: each one's machine and its disk (scale.server_per_month). Whoever asks for a server goes
through `check`: restart.ask_servers calls it before it writes an ask down, and a deploy calls `Budget.allows` again
before it makes one (restart.servers_for_deploy), since the limit or a price may have changed since.

A limit that cannot be read allows no new server, and removes none. So does a server with no price.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from meta_harness import capacity, display, errors
from meta_harness.config import advanced
from meta_harness.costs import scale

SETTING = "added_servers_month_usd"
# The most task sandboxes a machine type may hold for Muxxy to add a server of it, so a server that stops interrupts
# few runs.
MOST_ROOM = 8


class OverLimit(errors.YoursToFix):
    """The servers asked for would cost more than the limit."""

    fix_field = SETTING


@dataclass(frozen=True)
class Kind:
    """A machine type an added server may have: the task sandboxes it holds, and what a server of it costs per month."""

    machine_type: str
    room: int
    usd_per_month: Decimal


@dataclass(frozen=True)
class Budget:
    """The limit and the prices added servers are held to, read together (`budget`). limit: None when it cannot be read.
    kind: what a new server is, None when Machine prices lists no type that fits. kinds: every type with a price, those
    Muxxy ships with among them, since a server goes on costing after its type has left Machine prices."""

    limit: Decimal | None
    kind: Kind | None
    kinds: Mapping[str, Kind] = field(default_factory=dict)

    def cost(self, servers: Mapping[str, str]) -> Decimal | None:
        """What added servers cost per month together, each name with its machine type. None when one has no price."""
        found = [self.kinds.get(machine_type) for machine_type in servers.values()]
        return None if None in found else sum((kind.usd_per_month for kind in found if kind), Decimal(0))

    def room(self, machine_type: str) -> int:
        """The task sandboxes an added server of a machine type holds, 0 for a type nothing is known of."""
        kind = self.kinds.get(machine_type)
        return kind.room if kind else 0

    def allows(self, servers: Mapping[str, str], there: Collection[str]) -> bool:
        """Whether these may be all the added servers there are. there: the names of those there are now. Servers that
        cost more than the limit are never allowed, though each is there: a deploy makes one again that was deleted by
        hand. With no limit or price to go by, only fewer servers are."""
        cost = self.cost(servers)
        if self.limit is None or cost is None:
            return not set(servers) - set(there)
        return cost <= self.limit

    def more(self, servers: Mapping[str, str]) -> int:
        """How many new servers fit under the limit beside these."""
        cost = self.cost(servers)
        if self.limit is None or cost is None or self.kind is None:
            return 0
        return max(int((self.limit - cost) // self.kind.usd_per_month), 0)

    def fitting(self, servers: Mapping[str, str], first_to_go: Iterable[str]) -> dict[str, str]:
        """The servers that are left once enough have gone for the rest to fit the limit, taken in the order given. All of
        them while the limit or a price is not known: a read that failed removes no server."""
        left = dict(servers)
        for name in first_to_go:
            if self.limit is None or (cost := self.cost(left)) is None or cost <= self.limit:
                break
            left.pop(name, None)
        return left


def budget() -> Budget:
    """The limit and the prices in force now. A saved limit the check refuses counts as one that cannot be read, since
    its default could be more than the sysadmin meant."""
    setting = advanced.SETTINGS[SETTING]
    found, document = advanced.values(SETTING)
    saved = document if isinstance(document, dict) else {}
    readable = document is not None and not (SETTING in saved and advanced.problems(setting, saved[SETTING], {}))
    limit = Decimal(found[SETTING]) if readable else None
    prices = scale._document(None)
    listed = _kinds(prices)
    fits = [kind for kind in listed.values() if 1 <= kind.room <= MOST_ROOM]
    return Budget(
        limit=limit,
        # The lowest price for each task sandbox. Of two alike, the one that holds more.
        kind=min(fits, key=lambda kind: (kind.usd_per_month / kind.room, -kind.room, kind.machine_type), default=None),
        kinds={**_kinds({**scale.seed(), scale.DISK_KEY: prices.get(scale.DISK_KEY)}), **listed},
    )


def together(found: Budget, main: str, disk_gib: float, servers: Mapping[str, str]) -> float | None:
    """What the main server and these added ones cost per month, at list price. main: its machine type, and disk_gib: its
    disks. None when one of them has no price."""
    own, others = scale.server_per_month(main, disk_gb=disk_gib), found.cost(servers)
    return None if own is None or others is None else float(own + others)


def _kinds(prices: dict[str, Any]) -> dict[str, Kind]:
    """Each machine type in a Machine prices document, as an added server would be."""
    sandbox = scale.sandbox_gb()
    found = {}
    for entry in scale.machines(prices):
        name = entry["machine_type"]
        cost = scale.server_per_month(name, document=prices)
        if cost is not None:
            room = capacity.server_room(entry["memory_gib"] * capacity.KERNEL_SHARE, sandbox)
            found[name] = Kind(name, room, cost)
    return found


def check(found: Budget, wanted: Mapping[str, str], there: Collection[str]) -> None:
    """Refuses servers the limit does not allow. Every ask for added servers passes here (restart.ask_servers).

    Raises:
        SettingError: The limit cannot be read, or a server has no price in Machine prices.
        OverLimit: Together they would cost more than the limit.
    """
    if found.allows(wanted, there):
        return
    if found.limit is None:
        err = errors.SettingError(
            "Muxxy cannot read the most to spend on added servers, so it adds none.",
            f"Save {advanced.SETTINGS[SETTING].label} on Scale and cost.",
        )
        err.fix_field = SETTING
        raise err
    if found.cost(wanted) is None:
        unpriced = ", ".join(sorted({kind for kind in wanted.values() if kind not in found.kinds}))
        lacking = errors.SettingError(
            f"Machine prices has no price for {unpriced}, so Muxxy adds no server.",
            "Add it in Configuration, Machine prices.",
        )
        lacking.fix_at = f"config:{scale.KIND}"
        raise lacking
    first_to_go = sorted(wanted, key=lambda name: name in there)
    raise OverLimit(
        f"{over_said(len(wanted) - len(found.fitting(wanted, first_to_go)))} the {display.money_whole(found.limit)} limit.",
        f"Raise {advanced.SETTINGS[SETTING].label} on Scale and cost, or remove a server.",
    )


def over_said(more: int) -> str:
    """The start of the sentence that says this many more servers pass the limit: "Another server goes over"."""
    return "Another server goes over" if more == 1 else f"{display.number(more)} more servers go over"
