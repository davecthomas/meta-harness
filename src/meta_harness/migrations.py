"""Schema migrations, one set per owning component.

Each component keeps its migrations in `src/meta_harness/<component>/migrations/`,
as SQL files named `NNNN_<what>.sql`, and owns the Postgres schema of the same
name. A migration runs once, in file order, in its own transaction, and is
recorded in `<schema>.schema_migrations`. An advisory lock keeps two `mh migrate`
runs from applying the same file.

A deploy applies migrations beside the running services (docs/specs/deploys-disrupt-no-work.md). A statement that
needs a lock waits LOCK_TIMEOUT for it at most, so the queries queued behind it never wait longer, and the step is
tried again, up to LOCK_TRIES times. A migration only adds: tests/test_migrations_only_add.py fails one that drops
or renames what code still names.
"""

import logging
import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

import psycopg
from psycopg import sql

from meta_harness import errors

log = logging.getLogger(__name__)
T = TypeVar("T")

PACKAGE_DIR = Path(__file__).parent
MIGRATION_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")
# Any constant works; it names the lock `mh migrate` holds while it runs.
ADVISORY_LOCK_ID = 7_200_001
# How long a statement waits for a lock a running service holds, and how often a step is tried.
LOCK_TIMEOUT = "5s"
LOCK_TRIES = 12
LONGEST_PAUSE = 15.0


class LockedOut(errors.OutsideError):
    """A migration step could not take a lock in LOCK_TRIES tries: a long transaction held it."""


def locked(step: Callable[[], T], what: str, pause: Callable[[float], None] = time.sleep) -> T:
    """Runs STEP, trying it again when a statement in it could not take its lock in LOCK_TIMEOUT: a running service
    held it. The step is one transaction, so a try that gave up changed nothing.

    Raises:
        LockedOut: Every try gave up.
    """
    for attempt in range(1, LOCK_TRIES + 1):
        try:
            return step()
        except psycopg.errors.LockNotAvailable as err:
            if attempt == LOCK_TRIES:
                raise LockedOut(
                    f"{what} could not take a lock in {LOCK_TRIES} tries: a long transaction held it. Find it with "
                    "SELECT pid, xact_start, query FROM pg_stat_activity ORDER BY xact_start, then deploy again"
                ) from err
            wait = min(2.0**attempt, LONGEST_PAUSE) * random.uniform(0.5, 1.0)
            log.warning(
                "%s waited %s for a lock a running service holds (try %s of %s); trying again in %.0f seconds",
                what,
                LOCK_TIMEOUT,
                attempt,
                LOCK_TRIES,
                wait,
                extra={"problem": "outside"},
            )
            pause(wait)
    raise AssertionError("unreachable")


@dataclass(frozen=True)
class Migration:
    component: str
    version: int
    path: Path

    @property
    def name(self) -> str:
        return self.path.name


def discover(package_dir: Path = PACKAGE_DIR) -> dict[str, list[Migration]]:
    """Every component's migrations, in file order. A misnamed or repeated version stops the run."""
    found: dict[str, list[Migration]] = {}
    for directory in sorted(package_dir.glob("*/migrations")):
        component = directory.parent.name
        migrations = []
        for path in sorted(directory.glob("*.sql")):
            match = MIGRATION_NAME.match(path.name)
            if not match:
                raise ValueError(f"{path}: rename it NNNN_<what>.sql, as every migration is named")
            migrations.append(Migration(component, int(match.group(1)), path))
        versions = [m.version for m in migrations]
        if len(versions) != len(set(versions)):
            raise ValueError(f"{directory}: two migrations share a version number. Give one of them the next number")
        if migrations:
            found[component] = migrations
    return found


def apply(conn: psycopg.Connection, package_dir: Path = PACKAGE_DIR) -> list[Migration]:
    """Apply every migration not yet applied. Returns the ones it applied."""
    applied: list[Migration] = []
    conn.autocommit = True
    conn.execute("SELECT pg_advisory_lock(%s)", (ADVISORY_LOCK_ID,))
    # After the advisory lock, which waits for another `mh migrate` as long as it runs.
    conn.execute(sql.SQL("SET lock_timeout = {}").format(sql.Literal(LOCK_TIMEOUT)))
    try:
        for component, migrations in discover(package_dir).items():
            schema = sql.Identifier(component)
            conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(schema))
            conn.execute(
                sql.SQL(
                    "CREATE TABLE IF NOT EXISTS {}.schema_migrations ("
                    "version integer PRIMARY KEY, name text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())"
                ).format(schema)
            )
            done = {row[0] for row in conn.execute(sql.SQL("SELECT version FROM {}.schema_migrations").format(schema))}
            for migration in migrations:
                if migration.version in done:
                    continue
                locked(lambda: _run(conn, schema, migration), f"{component}/{migration.name}")
                applied.append(migration)
        if package_dir == PACKAGE_DIR:
            from meta_harness import row_rules

            row_rules.apply(conn, list(discover(package_dir)))
    finally:
        conn.execute("RESET lock_timeout")
        conn.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK_ID,))
    return applied


def _run(conn: psycopg.Connection, schema: sql.Identifier, migration: Migration) -> None:
    """Applies one migration and records it, in one transaction."""
    with conn.transaction():
        conn.execute(sql.SQL("SET LOCAL search_path TO {}").format(schema))
        conn.execute(migration.path.read_text())
        conn.execute(
            sql.SQL("INSERT INTO {}.schema_migrations (version, name) VALUES (%s, %s)").format(schema),
            (migration.version, migration.name),
        )
