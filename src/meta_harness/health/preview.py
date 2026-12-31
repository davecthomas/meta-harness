"""Keep approval and restartable preparation separate from live Health permissions."""

import json
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from itertools import batched
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from meta_harness import errors
from meta_harness.health import store

CHANGED = "The cleanup changed. Review the new preview before approving it."
BLOCKED = "Some records still need review. Resolve them and check the preview again."


@dataclass(frozen=True)
class Preview:
    prior_run: UUID | None
    rollback: bool
    policy: str
    cutoffs: dict[str, Any]
    sources: dict[str, list[dict[str, Any]]]
    refusal: str

    def rows(self) -> Iterator[tuple[str, str, dict[str, Any]]]:
        for source, items in sorted(self.sources.items()):
            seen = set()
            for item in sorted(items, key=lambda row: row["id"]):
                identity = item["id"]
                if identity in seen:
                    raise errors.Fault("The cleanup lists the same record twice.")
                seen.add(identity)
                yield source, identity, item

    def digest(self) -> str:
        """Bind every disposition to the policy and direction. Recheck advancing clocks separately."""
        return _digest(self.prior_run, self.rollback, self.policy, self.rows())

    def counts(self) -> dict[str, int]:
        counts: Counter[str] = Counter(dict.fromkeys((*self.sources, "before", "after", "blocked"), 0))
        for source, _, item in self.rows():
            counts[source] += 1
            counts["blocked"] += int(item["blocked"])
            if item["id"].startswith("ask:") and source == "problems":
                counts["before"] += int(bool(item["before"]))
                counts["after"] += int(bool(item["after"]))
        return dict(counts)

    def require(self, digest: str) -> None:
        if self.refusal:
            raise errors.NotNow(self.refusal)
        if self.digest() != digest:
            raise errors.NotNow(CHANGED)
        if any(item["blocked"] for _, _, item in self.rows()):
            raise errors.NotNow(BLOCKED)


def _digest(
    prior_run: UUID | None, rollback: bool, policy: str, rows: Iterable[tuple[str, str, dict[str, Any]]]
) -> str:
    """Hash ordered records with their source, so identical references in two stores cannot collide."""
    digest = sha256(json.dumps([str(prior_run), rollback, policy]).encode())
    for row in rows:
        digest.update(json.dumps(row, sort_keys=True, allow_nan=False).encode())
    return digest.hexdigest()


def _saved(conn: psycopg.Connection, run_id: UUID) -> Iterator[tuple[str, str, dict[str, Any]]]:
    with conn.cursor(name="health_dispositions") as cur:
        cur.itersize = store.PAGE
        cur.execute(
            "SELECT source, identity, disposition FROM planner.health_disposition WHERE run_id=%s "
            'ORDER BY source COLLATE "C", identity COLLATE "C"',
            (run_id,),
        )
        yield from cur


def prepare(conn: psycopg.Connection, preview: Preview, run_id: UUID, digest: str, actor: str, now: datetime) -> None:
    """Resume the same approval after interruption. A partial run never counts as ready to apply."""
    preview.require(digest)
    with conn.transaction():
        conn.execute(
            "INSERT INTO planner.health_switch (id,prior_run,rollback,policy,digest,operator,approved_at,"
            "approved_cutoffs,counts) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (
                run_id,
                preview.prior_run,
                preview.rollback,
                preview.policy,
                digest,
                actor,
                now,
                Jsonb(preview.cutoffs),
                Jsonb(preview.counts()),
            ),
        )
        saved = conn.execute(
            "SELECT digest, operator, prepared_at FROM planner.health_switch WHERE id=%s FOR UPDATE", (run_id,)
        ).fetchone()
        if not saved or saved[:2] != (digest, actor):
            raise errors.NotNow(CHANGED)
        if saved[2]:
            return
    for batch in batched(preview.rows(), store.PAGE):
        with conn.transaction(), conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO planner.health_disposition (run_id,source,identity,disposition) "
                "VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                [(run_id, source, key, Jsonb(item)) for source, key, item in batch],
            )
    with conn.transaction():
        if _digest(preview.prior_run, preview.rollback, preview.policy, _saved(conn, run_id)) != digest:
            raise errors.NotNow(CHANGED)
        conn.execute(
            "UPDATE planner.health_switch SET prepared_at=%s WHERE id=%s AND prepared_at IS NULL", (now, run_id)
        )


def approved(conn: psycopg.Connection, run_id: UUID, actor: str, current: Preview) -> None:
    """Revalidate the exact saved run under the generation lock, before changing either reader."""
    saved = conn.execute(
        "SELECT digest FROM planner.health_switch WHERE id=%s AND operator=%s AND prepared_at IS NOT NULL "
        "AND applied_at IS NULL FOR UPDATE",
        (run_id, actor),
    ).fetchone()
    if not saved:
        raise errors.NotNow(CHANGED)
    current.require(saved[0])
    if _digest(current.prior_run, current.rollback, current.policy, _saved(conn, run_id)) != saved[0]:
        raise errors.NotNow(CHANGED)
