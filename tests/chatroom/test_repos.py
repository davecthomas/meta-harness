"""A room uses its owner's access, even when a different operator runs the goal."""

from collections.abc import Iterator

import pytest
from psycopg import Connection

from meta_harness import acting, code_hosts, errors, github_user, migrations, owners, work
from meta_harness.chatroom import repos
from meta_harness.planner import muxxy_devs, reach
from meta_harness.planner import repos as registry
from meta_harness.work import Work

OWNER = "nell@example.com"
OPERATOR = "other@example.com"
NAME = "kiteyard/tickets"
SCOPE = {"repo_id": "github:12", "repo_name": "Kiteyard/Tickets", "account_id": "7", "visibility": "private"}
ABOUT = {"id": 12, "full_name": "Kiteyard/Tickets", "owner": {"id": 7}, "visibility": "private"}


class Host:
    def __init__(self) -> None:
        self.connected = {OWNER, OPERATOR}
        self.registered: dict[str, registry.Repo] = {}
        self.offers = [{"name": NAME, "access": "write"}]
        self.answer = {**ABOUT, "permissions": {"push": True}}
        self.reads: list[tuple[str, str]] = []

    async def offered(self, who: str, transport: object = None) -> dict:
        assert who == OWNER
        return {"repos": self.offers}


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> Iterator[Host]:
    fake = Host()

    async def about(self: code_hosts.GitHub, repo: str) -> dict:
        assert self.work == work.current() and self.work.for_user == OWNER
        fake.reads.append((self.acts_as, repo))
        return fake.answer

    monkeypatch.setattr(code_hosts.GitHub, "about", about)
    monkeypatch.setattr(github_user, "settings", lambda: object())
    monkeypatch.setattr(acting, "connected", fake.connected.__contains__)
    monkeypatch.setattr(registry, "registry", lambda: fake.registered)
    monkeypatch.setattr(reach, "offered", fake.offered)
    with Work.as_user(OWNER).acting(OPERATOR).run():
        yield fake


async def test_resolve_uses_the_owner_and_keeps_only_the_host_scope(host: Host) -> None:
    assert await repos.resolve(NAME.upper()) == SCOPE
    assert host.reads == [(OWNER, NAME)]
    assert work.current().acts_as == OPERATOR


@pytest.mark.parametrize("owner", [None, "  ", owners.SYSTEM, "planner"])
async def test_service_work_has_no_room_even_with_an_operator(host: Host, owner: str | None) -> None:
    with Work.as_user(owner).acting(OPERATOR).run(), pytest.raises(errors.NotNow):
        await repos.resolve(NAME)
    assert not host.reads


async def test_goal_work_cannot_substitute_for_the_room_owner(host: Host) -> None:
    with Work.for_goal({"owner": OWNER, "acts_as": OWNER, "repos": [NAME]}).run(), pytest.raises(errors.NotNow):
        await repos.check(SCOPE)
    assert not host.reads


@pytest.mark.parametrize("access", ["disconnected", "read", "missing"])
async def test_neither_the_registry_nor_the_goals_operator_grants_the_owner_access(host: Host, access: str) -> None:
    host.registered[NAME] = registry.Repo(NAME, "github", [])
    if access == "disconnected":
        host.connected.remove(OWNER)
    elif access == "read":
        host.offers[0]["access"] = "read"
    else:
        host.offers.clear()
    with pytest.raises(errors.NotNow, match="Check your access in Settings"):
        await repos.check(SCOPE)
    assert not host.reads


async def test_a_deployment_without_user_connections_checks_registered_repos_as_the_app(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(github_user, "settings", lambda: None)
    host.connected.clear()
    host.registered[NAME] = registry.Repo(NAME, "github", [])
    host.answer = ABOUT
    assert await repos.resolve(NAME) == SCOPE
    host.registered.clear()
    with pytest.raises(errors.NotNow):
        await repos.check(SCOPE)
    assert host.reads == [("", NAME)]


@pytest.mark.db
async def test_only_a_current_dev_can_use_the_app_on_muxxys_own_repo(
    host: Host, conn: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrations.apply(conn)
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: NAME)
    conn.execute(
        "INSERT INTO planner.console_user (email, role, muxxy_dev, status, invited_by) "
        "VALUES (%s, 'user', true, 'active', 'test') "
        "ON CONFLICT (email) DO UPDATE SET role = 'user', muxxy_dev = true, status = 'active'",
        (OWNER,),
    )
    host.answer = ABOUT
    with Work.as_user(OWNER, "muxxy_dev").run():
        assert await repos.resolve(NAME) == SCOPE
        conn.execute("UPDATE planner.console_user SET muxxy_dev = false WHERE email = %s", (OWNER,))
        with pytest.raises(errors.NotNow):
            await repos.check(SCOPE)
    assert host.reads == [("", NAME)]


@pytest.mark.parametrize(
    "change",
    [
        {"id": None},
        {"id": 0},
        {"id": True},
        {"id": "12"},
        {"owner": None},
        {"owner": {}},
        {"owner": {"id": False}},
        {"owner": {"id": -1}},
        {"full_name": "tickets"},
        {"full_name": "kiteyard/.."},
        {"full_name": "kiteyard/tickets/issues"},
        {"visibility": "unknown"},
        {"visibility": None},
    ],
)
def test_incomplete_or_malformed_host_answers_do_not_identify_a_repo(change: dict) -> None:
    with pytest.raises(errors.NotNow):
        repos.scope_of({**ABOUT, **change})


@pytest.mark.parametrize(
    "change",
    [
        {"id": 13},
        {"owner": {"id": 8}},
        {"visibility": "public"},
        {"visibility": "internal"},
        {"archived": True},
        {"permissions": {"push": False}},
        {"permissions": {}},
        {"permissions": {"push": "yes"}},
        {"full_name": "other/tickets"},
        {"id": True},
    ],
)
async def test_a_picker_entry_cannot_override_changed_or_missing_host_facts(host: Host, change: dict) -> None:
    saved = await repos.resolve(NAME)
    host.answer.update(change)
    with pytest.raises(errors.NotNow):
        await repos.check(saved)
    assert host.reads == [(OWNER, NAME), (OWNER, NAME)]


@pytest.mark.parametrize("keep_old_name", [False, True])
async def test_a_rename_keeps_the_scope_and_leaves_the_posting_name_alone(host: Host, keep_old_name: bool) -> None:
    saved = await repos.resolve(NAME)
    host.answer["full_name"] = "Kiteyard/Receipts"
    if not keep_old_name:
        host.offers.clear()
    host.offers.append({"id": 12, "name": "kiteyard/receipts", "access": "write"})
    assert await repos.check(saved) == {**SCOPE, "repo_name": "Kiteyard/Receipts"}
    assert host.reads[-1] == (OWNER, NAME if keep_old_name else "kiteyard/receipts")
    assert saved == SCOPE
    assert await repos.resolve("kiteyard/receipts") == {**SCOPE, "repo_name": "Kiteyard/Receipts"}


@pytest.mark.parametrize("change", [{"id": 13}, {"owner": {"id": 8}}, {"visibility": "public"}, {"archived": True}])
async def test_a_renamed_repo_still_needs_the_saved_scope_and_current_access(host: Host, change: dict) -> None:
    host.offers = [{"id": 12, "name": "kiteyard/receipts", "access": "write"}]
    host.answer.update(full_name="Kiteyard/Receipts", **change)
    with pytest.raises(errors.NotNow):
        await repos.check(SCOPE)
    assert host.reads == [(OWNER, "kiteyard/receipts")]


@pytest.mark.parametrize("key", list(SCOPE))
async def test_a_missing_saved_fact_never_counts_as_a_match(host: Host, key: str) -> None:
    with pytest.raises(errors.NotNow):
        await repos.check({k: v for k, v in SCOPE.items() if k != key})


async def test_the_same_number_on_another_host_is_not_this_repo(host: Host) -> None:
    with pytest.raises(errors.NotNow):
        await repos.check({**SCOPE, "repo_id": "other:12"})


async def test_a_failed_host_read_refuses_access_without_repeating_external_details(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refused(self: code_hosts.GitHub, repo: str) -> dict:
        raise code_hosts.CodeHostError("private host details")

    monkeypatch.setattr(code_hosts.GitHub, "about", refused)
    with pytest.raises(errors.NotNow) as failure:
        await repos.check(SCOPE)
    assert str(failure.value) == "Muxxy can't reach this repo. Check your access in Settings."
