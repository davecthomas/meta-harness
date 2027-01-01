"""What a sysadmin, or Muxxy, asks a deploy for: the servers that hold only task sandboxes there should be, each with its
machine type (docs/technical-design.md, Scale and cost).

The ask is kept here (`ask_servers`), so it outlives the deploy started for it: GitHub cancels a waiting deploy when a
newer one queues. A deploy reads it once the main server runs the commit (`mh deploy servers`, deploy/vm/servers.sh),
which counts a try. So the deploy of a merge applies an open ask too. With none open, a deploy keeps the servers there
are, so a merge never adds or removes one. One ask may be open: a new one replaces it whole.

It is done when each server in it is ready and every other added one is gone (`met`), whatever brought that about. The
pass in autoscale.py settles it then (`settle`), and a deploy takes it no more. It fails once MAX_TRIES deploys took it.

A server an ask leaves out gets no new run from then on, and no deploy takes the ask while such a server holds a run. So
no deploy waits for a run, and none stops one.

A row from before added servers asks for a machine type for the main server. Nothing applies one any more: an open one
is canceled (`cancel_sizes`), and the page lists the others (resizes.py).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import LiteralString

import psycopg
from psycopg.types.json import Jsonb

from meta_harness import code_hosts, db, errors
from meta_harness.costs import added, machine
from meta_harness.run_service.shared import server_said
from meta_harness.scheduler import servers

log = logging.getLogger(__name__)

MAX_TRIES = 3
WORKFLOW = "deploy.yml"
BRANCH = "main"
OPEN, DONE, FAILED, REPLACED, CANCELED = None, "done", "failed", "replaced", "canceled"
COLUMNS = "asked_at, machine_type, asked_by, tries, settled_at, outcome, when_quiet, deploy_at, servers, self_started_at, over_at"
# The two kinds of row: for a machine type, from before added servers, and for the servers that hold only task sandboxes.
FOR_SIZE: LiteralString = "servers IS NULL"
FOR_SERVERS: LiteralString = "servers IS NOT NULL"
# What the deploy takes as the name of an added server, and as a machine type (.github/workflows/deploy.yml).
SERVER_NAME = re.compile(r"mh-server-([1-9][0-9]*)")
MACHINE_TYPE = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)+")
# Who asked, for an ask Muxxy made by itself.
AUTO = machine.AUTO
# The longest a deploy runs, as deploy.yml's `timeout-minutes` ends it: one started before that is over, though it never
# said so.
DEPLOY_MOST = timedelta(minutes=360)
# Muxxy starts at most one deploy by itself in this long, for whatever it asks.
ONE_START_IN = timedelta(hours=24)
# Why Configuration's history says auto-scaling went off.
TURNED_OFF = "a person added or removed a server on Scale and cost"


@dataclass(frozen=True)
class Ask:
    """What a sysadmin, or Muxxy, asked a deploy for, and how far it got."""

    asked_at: datetime
    machine_type: str
    asked_by: str
    tries: int
    settled_at: datetime | None
    outcome: str | None
    # Whether its first deploy starts at the first moment no server it removes holds a run, since the person who asked
    # started it. Any other start Muxxy makes is one of its own.
    when_quiet: bool = False
    # When the newest deploy for it was started, or took it. None once one that could not apply it left it.
    deploy_at: datetime | None = None
    # Every added server there should be, by name, with its machine type. None for a row that asks for a machine type for
    # the main server. An ask for servers keeps the one that server runs in machine_type.
    servers: dict[str, str] | None = None
    # When Muxxy last started a deploy for it by itself.
    self_started_at: datetime | None = None
    # When a deploy started for it, or that took it, last said it was over.
    over_at: datetime | None = None

    @property
    def muxxys(self) -> bool:
        """Whether Muxxy asked by itself."""
        return self.asked_by == AUTO

    @property
    def wanted(self) -> dict[str, str]:
        """The added servers there should be, each name with its machine type."""
        return dict(self.servers or {})


@contextmanager
def deciding(conn: psycopg.Connection) -> Iterator[None]:
    """One decision about the servers at a time: the planner's pass (autoscale.py) and each person's button (by_hand.py)
    read the servers there are, the open ask and the auto-scaling switch, then change them, in here."""
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('costs.size_ask'))")
        yield


def _newest(conn: psycopg.Connection, lock: LiteralString = "") -> Ask | None:
    """The newest ask for servers, settled or not."""
    row = conn.execute(
        f"SELECT {COLUMNS} FROM costs.size_ask WHERE {FOR_SERVERS} ORDER BY asked_at DESC LIMIT 1 {lock}"
    ).fetchone()
    return Ask(*row) if row else None


def open_ask(conn: psycopg.Connection, lock: LiteralString = "") -> Ask | None:
    """The ask a deploy applies: the newest one, while it is not settled."""
    found = _newest(conn, lock)
    return found if found and found.settled_at is None else None


def failed(conn: psycopg.Connection) -> Ask | None:
    """The newest ask that failed, None once a person asked for servers after it. Muxxy's own asks since then change
    nothing of that: it asks for the same again only when a person does (autoscale.py)."""
    row = conn.execute(
        f"SELECT {COLUMNS} FROM costs.size_ask found WHERE {FOR_SERVERS} AND outcome = %s AND NOT EXISTS ("
        "SELECT 1 FROM costs.size_ask later WHERE later.servers IS NOT NULL AND later.asked_by <> %s "
        "AND later.asked_at > found.asked_at) ORDER BY asked_at DESC LIMIT 1",
        (FAILED, AUTO),
    ).fetchone()
    return Ask(*row) if row else None


def ask_servers(
    conn: psycopg.Connection, wanted: Mapping[str, str], by: str, now: datetime, when_quiet: bool = False
) -> Ask:
    """Records an ask for the added servers there should be, each name with its machine type, which replaces the open
    one. An empty one asks for none. when_quiet: a person asked, and its deploy starts once no server it removes holds a
    run.

    A server it leaves out gets no new run from here on, and no deploy takes the ask while such a server holds a run
    (`servers_for_deploy`), so removing one stops no task. One that an earlier ask left out, and this one names, gets
    runs again. Called inside `deciding`, as every change of an ask is.

    Every way to add a server records its ask here, so this is where each is held to the limit on their cost
    (added.check): an ask names every added server there may be, so no two asks can pass it together.

    Raises:
        YoursToFix: A name is not an added server's, or a machine type is not one of Google Cloud's.
        OverLimit: Together they would cost more than the most to spend on added servers per month.
        SettingError: That limit or a server's price is not known, and the ask adds a server.
        NotNow: A deploy that runs now is removing one of them.
    """
    for name, machine_type in wanted.items():
        if not SERVER_NAME.fullmatch(name):
            raise errors.YoursToFix(
                f"{name!r} is not the name of a server that holds only task sandboxes.",
                "Name each mh-server- and a number, such as mh-server-1.",
            )
        if not MACHINE_TYPE.fullmatch(machine_type):
            raise errors.YoursToFix(
                f"{machine_type!r} is not a machine type.", "Pick one of Google Cloud's, such as e2-highmem-8."
            )
    if going := being_removed(conn, now) & set(wanted):
        names = ", ".join(server_said(name) for name in sorted(going))
        raise errors.NotNow(f"A deploy is removing {names} now.", "Wait for that deploy to end, then add a server.")
    added.check(added.budget(), wanted, servers.added_names(conn))
    runs, before = machine.last(conn), _newest(conn)
    # The newest ask is the open one, so each is later than the one before it, also when the clock was set back.
    at = max(now, before.asked_at + timedelta(microseconds=1)) if before else now
    made = Ask(at, runs.machine_type if runs else "", by, 0, None, OPEN, when_quiet, servers=dict(wanted))
    with conn.transaction():
        conn.execute(
            f"UPDATE costs.size_ask SET settled_at = %s, outcome = %s WHERE settled_at IS NULL AND {FOR_SERVERS}",
            (at, REPLACED),
        )
        conn.execute(
            "INSERT INTO costs.size_ask (asked_at, machine_type, asked_by, when_quiet, servers) "
            "VALUES (%s, %s, %s, %s, %s)",
            (made.asked_at, made.machine_type, made.asked_by, made.when_quiet, Jsonb(made.servers)),
        )
        servers.keep_only(conn, wanted)
    return made


def _settle(conn: psycopg.Connection, found: Ask, now: datetime, outcome: str) -> None:
    conn.execute(
        "UPDATE costs.size_ask SET settled_at = %s, outcome = %s WHERE asked_at = %s", (now, outcome, found.asked_at)
    )


def cancel(conn: psycopg.Connection, found: Ask, now: datetime) -> None:
    """Settles an open ask as canceled. The servers it was to remove get runs again, all but one that a deploy is
    removing now."""
    going = being_removed(conn, now)
    _settle(conn, found, now, CANCELED)
    servers.keep_only(conn, set(servers.added_names(conn)) - going)


def cancel_sizes(conn: psycopg.Connection, now: datetime) -> None:
    """Cancels an open ask for a machine type for the main server, from before servers were added: nothing applies one."""
    conn.execute(
        f"UPDATE costs.size_ask SET settled_at = %s, outcome = %s WHERE settled_at IS NULL AND {FOR_SIZE}",
        (now, CANCELED),
    )


def next_number(conn: psycopg.Connection) -> int:
    """The number of the next server that is new: one more than any server had, in any ask or any server there was. So
    a name in a log, a task's Timeline or the list of what was added always means one server."""
    asked = conn.execute(f"SELECT DISTINCT jsonb_object_keys(servers) FROM costs.size_ask WHERE {FOR_SERVERS}")
    names = [name for (name,) in asked.fetchall()] + servers.names_used(conn)
    return 1 + max((int(found[1]) for name in names if (found := SERVER_NAME.fullmatch(name))), default=0)


def mark_started(conn: psycopg.Connection, found: Ask, now: datetime, by_itself: bool = False) -> Ask:
    """Records that a deploy is started for an ask, before it is. by_itself: Muxxy starts it with no person's press,
    which counts toward its one in 24 hours whether or not GitHub starts it."""
    conn.execute(
        "UPDATE costs.size_ask SET deploy_at = %(now)s, when_quiet = false, "
        "self_started_at = CASE WHEN %(by_itself)s THEN %(now)s ELSE self_started_at END WHERE asked_at = %(asked_at)s",
        {"now": now, "by_itself": by_itself, "asked_at": found.asked_at},
    )
    return replace(found, deploy_at=now, when_quiet=False, self_started_at=now if by_itself else found.self_started_at)


def next_start(conn: psycopg.Connection, found: Ask | None) -> datetime | None:
    """When Muxxy may next start a deploy by itself for an ask: a day after the last it started, for any ask, and after
    the last one for this ask, whoever started that. None before the first."""
    row = conn.execute("SELECT max(self_started_at) FROM costs.size_ask").fetchone()
    last = [at for at in (row[0] if row else None, found.deploy_at if found else None) if at]
    return max(last) + ONE_START_IN if last else None


def under_way(found: Ask, now: datetime) -> bool:
    """Whether a deploy started for an ask, or one that took it, may still run: until it says it is over (`over`), and for
    as long as a deploy may run."""
    if found.deploy_at is None or now - found.deploy_at >= DEPLOY_MOST:
        return False
    return found.over_at is None or found.over_at < found.deploy_at


def any_under_way(conn: psycopg.Connection, now: datetime) -> bool:
    """Whether a deploy started for any ask, or one that took it, may still run (`under_way`), also for an ask that was
    replaced since."""
    rows = conn.execute(
        f"SELECT {COLUMNS} FROM costs.size_ask WHERE {FOR_SERVERS} AND deploy_at > %s", (now - DEPLOY_MOST,)
    ).fetchall()
    return any(under_way(Ask(*row), now) for row in rows)


def over(conn: psycopg.Connection, began: datetime, now: datetime) -> None:
    """Records that the deploy which began then is over, whatever came of it: for each ask it took, and each it was
    started for. One deploy runs at a time, so any that took an ask before it is over too. A deploy started since it
    began still waits its turn, and says so for itself."""
    conn.execute(
        f"UPDATE costs.size_ask SET over_at = %s WHERE {FOR_SERVERS} AND deploy_at IS NOT NULL "
        "AND (tries > 0 OR deploy_at <= %s)",
        (now, began),
    )


def being_removed(conn: psycopg.Connection, now: datetime) -> set[str]:
    """The added servers a deploy that took an ask is removing now. The ask may have been replaced since: that deploy
    removes them all the same, so none of them is asked for again until it is over."""
    rows = conn.execute(
        f"SELECT {COLUMNS} FROM costs.size_ask WHERE {FOR_SERVERS} AND tries > 0 AND deploy_at > %s "
        "AND coalesce(outcome, '') NOT IN (%s, %s)",
        (now - DEPLOY_MOST, DONE, FAILED),
    ).fetchall()
    taken = [found for row in rows if under_way(found := Ask(*row), now)]
    return {
        server.name
        for server in servers.added(conn)
        for found in taken
        if found.deploy_at and server.created_at < found.deploy_at and server.name not in found.wanted
    }


def servers_for_deploy(conn: psycopg.Connection, now: datetime) -> dict[str, str] | None:
    """The added servers a deploy makes there be: the open ask's, each name with its machine type, counted as one of its
    tries. None, which keeps the servers there are, when no ask is open, or when the open one has had its tries, which
    fails it.

    Also None, with no try counted: once the servers are the ones asked for, so an ask is applied once; while a server
    the ask removes still holds a run; and when the servers asked for cost more than the limit does now, since it or a
    price changed. The planner then asks again for what fits (autoscale.py)."""
    with conn.transaction():
        found = open_ask(conn, "FOR UPDATE")
        if found is None or met(conn, found):
            return None
        if found.tries >= MAX_TRIES:
            _fail(conn, found, now)
            return None
        if not _fits(conn, found) or not servers.emptied(conn):
            conn.execute("UPDATE costs.size_ask SET deploy_at = NULL WHERE asked_at = %s", (found.asked_at,))
            return None
        conn.execute(
            "UPDATE costs.size_ask SET tries = tries + 1, deploy_at = %s, when_quiet = false WHERE asked_at = %s",
            (now, found.asked_at),
        )
    return found.wanted


def _fits(conn: psycopg.Connection, asked: Ask) -> bool:
    """Whether the limit still allows the servers an ask names."""
    fits = added.budget().allows(asked.wanted, servers.added_names(conn))
    if not fits:
        log.info("the servers asked for no longer fit the limit on their cost, so the deploy keeps the ones there are")
    return fits


def met(conn: psycopg.Connection, found: Ask) -> bool:
    """Whether the added servers are the ones an ask names: each is ready, and every other one is gone."""
    there = servers.added(conn)
    return {server.name for server in there} == set(found.wanted) and all(server.state == "ready" for server in there)


def settle(conn: psycopg.Connection, now: datetime) -> Ask | None:
    """Settles the newest ask, and returns it once it is done: when the servers are the ones it names, even after the last
    deploy for it failed. An open one whose every try is spent fails once its last deploy is over."""
    found = _newest(conn, "FOR UPDATE")
    if found is None or found.outcome not in (OPEN, FAILED):
        return None
    if met(conn, found):
        _settle(conn, found, now, DONE)
        log.info("the added servers are the ones asked for: %s", ", ".join(sorted(found.wanted)) or "none")
        return replace(found, settled_at=now, outcome=DONE)
    if found.outcome is OPEN and found.tries >= MAX_TRIES and not under_way(found, now):
        _fail(conn, found, now)
    return None


def _fail(conn: psycopg.Connection, found: Ask, now: datetime) -> None:
    _settle(conn, found, now, FAILED)
    # Nothing asks for a server to go any more, so each one that is still there gets runs again.
    servers.keep_only(conn, None)
    log.error(
        "%s deploys could not bring the added servers to what was asked for: %s. Open the last deploy's run on "
        "GitHub, under Actions, to see why, then ask again on Scale and cost",
        found.tries,
        ", ".join(f"{name} at {machine_type}" for name, machine_type in sorted(found.wanted.items())) or "none",
        extra={"problem": "outside"},
    )


async def started(found: Ask, repo: str) -> str:
    """Starts a deploy of main in Muxxy's own repo, as the GitHub App, for an ask marked as started (mark_started). The
    deploy reads the ask from the main server. Returns "", or why GitHub would not start it: the ask then waits for the
    next deploy, and Muxxy starts one by itself a day later."""
    try:
        await code_hosts.of().start_workflow(repo, WORKFLOW, BRANCH, {})
    except code_hosts.CodeHostError as err:
        log.warning("could not start a deploy for the added servers: %s", err, extra={"problem": "outside"})
        await asyncio.to_thread(not_started, found)
        return str(err)
    return ""


def not_started(found: Ask) -> None:
    """Records that no deploy began for an ask marked as started. It counts as a start of Muxxy's own, so it does not
    try again at each turn of its pass."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE costs.size_ask SET deploy_at = NULL, self_started_at = deploy_at "
            "WHERE asked_at = %s AND deploy_at = %s",
            (found.asked_at, found.deploy_at),
        )


def deploys_url(repo: str) -> str:
    """Where the deploys of Muxxy's own repo are listed on GitHub; "" when the repo is not known."""
    return f"https://github.com/{repo}/actions/workflows/{WORKFLOW}" if repo else ""


def own_repo() -> tuple[str, str]:
    """Muxxy's own repo, which the deploy runs from, and why it is not known when it is not."""
    from meta_harness.health import settings as health

    return health.own_repo(None)


def known_repo() -> str:
    """Muxxy's own repo, for a button that starts a deploy of it.

    Raises:
        SettingError: It is not known, so no deploy can start.
    """
    repo, why = own_repo()
    if not repo:
        raise errors.SettingError(why)
    return repo
