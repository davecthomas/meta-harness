"""The console's users as the edge knows them: who may sign in, and each one's role.

The planner keeps the users (meta_harness.planner.users) and an admin changes them from the console. The edge
reads the list and decides each request by it, rereading every few seconds, so a deprovisioned user's session
ends at their next request and a new role takes effect at once.

Until there are users, the edge's first access list decides, as it always did: MH_CONSOLE_OPERATORS and
MH_CONSOLE_ADMINS. The first time the edge finds the planner with no users, it hands that list over (the seed),
and from then on the planner's list decides and the two variables are read only to seed. A planner that cannot
be reached changes nothing: the edge goes on with the list it last read.

An edge that has never read the planner's users does not know who was deprovisioned or who is an admin, so it
decides nothing by the first access list: `ready` is false and the edge answers 503 until a read succeeds. It
asks again every second, not every REFRESH_SECONDS, so that lasts no longer than the planner's restart.
"""

import logging
import threading
import time
from typing import Any

import httpx

from meta_harness import owners
from meta_harness import remote

log = logging.getLogger("meta_harness.edge")
# How long a read of the users serves requests before the edge reads again.
REFRESH_SECONDS = 10.0
TIMEOUT_SECONDS = 3.0
# How soon the planner is asked again while no read has ever succeeded.
FIRST_READ_SECONDS = 1.0


class Directory:
    def __init__(
        self,
        base_url: str | None,
        service_key: str,
        operators: set[str],
        admins: set[str],
        transport: httpx.BaseTransport | None = None,
        refresh_seconds: float = REFRESH_SECONDS,
    ) -> None:
        """base_url None: there is no planner to ask, and the first access list decides (tests, mostly)."""
        self.operators, self.admins = operators, admins
        # Who may come in before the planner has any user: the admins, and nobody else. Muxxy is invitation
        # only, so the access list's other addresses are not let in and are not made users: an admin invites
        # them. With no admin list, a deployment with one operator has that operator; one with several has
        # nobody until MH_CONSOLE_ADMINS names an admin.
        # With no planner to ask (a test, or the console run alone) nobody can be invited, and the access list
        # decides as it always did.
        self.first = operators if base_url is None else (admins or (operators if len(operators) == 1 else set()))
        if not self.first and operators:
            log.error(
                "MH_CONSOLE_ADMINS names nobody and MH_CONSOLE_OPERATORS names %d addresses, so nobody can sign "
                "in. Set MH_CONSOLE_ADMINS to the admin's address, then deploy",
                len(operators),
                extra={"problem": "setup", "fix_at": "environment:MH_CONSOLE_ADMINS"},
            )
        self.refresh_seconds = refresh_seconds
        self.http = (
            remote.connect_sync(
                "planner",
                base_url,
                {**remote.bearer(service_key), "X-MH-Actor": "edge"},
                transport=transport,
                timeout=TIMEOUT_SECONDS,
            )
            if base_url
            else None
        )
        # The users last read, by email; None until a read has found some.
        self.users: dict[str, dict[str, Any]] | None = None
        self.read_at = float("-inf")
        self.version = self.read_version = 0
        # Whether a read has ever reached the planner. Until one has, nothing is known of who may come in.
        self.known = self.http is None
        self.lock = threading.Lock()
        # Sign-ins the planner could not be told of yet; told again after the next read that reaches it.
        self.unrecorded: set[str] = set()
        # First names Google gave at sign-in, sent again with a sign-in told late.
        self.first_names: dict[str, str] = {}

    def _fresh(self) -> bool:
        # Until the first read succeeds the edge serves nobody, so ask again soon.
        wait = self.refresh_seconds if self.known else min(self.refresh_seconds, FIRST_READ_SECONDS)
        return self.read_version == self.version and time.monotonic() - self.read_at < wait

    def _read(self) -> None:
        if self.http is None or self._fresh():
            return
        with self.lock:
            if self._fresh():
                return
            # Requests may use the last list during a routine read. After an edit they wait for its version.
            version = self.version
            self.read_at = time.monotonic()
            try:
                found = self.http.get("/v1/admin/users")["users"]
                if not found and self.first:
                    seed = [{"email": email, "role": "admin"} for email in sorted(self.first)]
                    found = self.http.post("/v1/admin/users/seed", json={"users": seed})["users"]
                    # The first start's normal seeding, which asks nothing of anyone.
                    log.info("handed the planner the console's first %d users", len(found))
                if found:
                    self.users = {user["email"]: user for user in found}
                self.known = True
            except Exception as err:  # noqa: BLE001 - the list last read goes on deciding
                log.warning("could not read the console's users: %s", err, extra={"problem": "outside"})
                # Back off from the failure, even when the retries outlasted the refresh interval.
                self.read_at = time.monotonic()
                return
            finally:
                # An edit during the read still needs another read.
                self.read_version = version
            for who in sorted(self.unrecorded):
                self._record(who)

    def ready(self) -> bool:
        """Whether the edge knows who may use the console: a read of the planner's users has succeeded, or
        there is no planner to ask. False means decide nothing yet, and say to try again."""
        self._read()
        return self.known

    def allowed(self, who: str) -> bool:
        """Whether this identity may use the console. Nobody, until the planner's users have been read once,
        and never `system`, the owner of the sysadmin goals: signing in as it would show them to anyone."""
        self._read()
        if not self.known or owners.is_system(who):
            return False
        if self.users is None:
            return who in self.first
        return who in self.users and self.users[who]["status"] != "deprovisioned"

    def emails(self) -> list[str]:
        """Every user's email, as last read, those whose access ended included: a model call made for one still
        names them. Until a read has found users, the first access list."""
        self._read()
        return sorted(self.first if self.users is None else self.users)

    def is_admin(self, who: str) -> bool:
        self._read()
        if not self.known:
            return False
        if self.users is None:
            if self.http is None:
                # No planner and no admin list: every operator is an admin.
                return who in self.operators and (not self.admins or who in self.admins)
            return who in self.first
        return self.allowed(who) and self.users[who]["role"] == "admin"

    def role(self, who: str) -> str:
        """The role the users' record gives this identity: admin, muxxy_dev or user (planner/users.py ROLES). A user
        for anyone the edge does not let in, and for everyone while only the first access list decides, which names
        no Muxxy dev. Whether an admin is the deployment's sysadmin is the edge's to decide (MH_SYSADMINS)."""
        if self.is_admin(who):
            return "admin"
        if self.users is None or not self.allowed(who):
            return "user"
        return "muxxy_dev" if self.users[who]["role"] == "muxxy_dev" else "user"

    def is_trusted(self, who: str) -> bool:
        """Whether the users' record says this person is a trusted Muxxy dev (planner/trust.py), as last read. The
        edge has no database, so it reads the level with the users. It decides only what the console offers: each
        service asks the record itself."""
        return self.role(who) == "muxxy_dev" and (self.users or {})[who].get("trust_level") == "trusted"

    def signed_in(self, who: str, first_name: str | None = None) -> None:
        """Tells the planner of a sign-in, so an invited user becomes active and the sign-in shows on the Users
        page. A planner that cannot be reached is told after the next read that reaches it, since a session
        lasts for days and its user may not sign in again until it ends."""
        if self.http is None:
            return
        if first_name:
            self.first_names[who] = first_name
        self._record(who)

    def _record(self, who: str) -> None:
        try:
            self.http.post(f"/v1/admin/users/{who}/signed-in", json={"first_name": self.first_names.get(who)})
        except Exception as err:  # noqa: BLE001
            log.warning("could not record %s's sign-in: %s", who, err, extra={"problem": "outside"})
            self.unrecorded.add(who)
        else:
            self.unrecorded.discard(who)

    def changed(self) -> None:
        """An admin changed the users through this edge: read them again at the next request."""
        self.version += 1
