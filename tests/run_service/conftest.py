"""What every run service test starts from."""

import functools

import pytest

from meta_harness import code_hosts, db, migrations

# The code host's own read, kept for the test of it: the fixture below replaces it everywhere else.
_PENDING_SUITES = code_hosts.GitHub.pending_suites


@pytest.fixture
def pending_suites():
    return functools.partial(_PENDING_SUITES, code_hosts.of())


@pytest.fixture
def store():
    """The run service's store, on the test Postgres. Without one, a test that uses it skips."""
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001 - no Postgres: these tests skip
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


@pytest.fixture(autouse=True)
def no_queued_workflows(monkeypatch):
    """No workflow is queued on any commit, unless a test says one is: the checks wait reads the head commit's
    check suites from the code host, and no test calls GitHub."""

    async def none(repo: str, sha: str) -> int:
        return 0

    monkeypatch.setattr(code_hosts.GitHub, "pending_suites", staticmethod(none))


@pytest.fixture(autouse=True)
def no_own_checks(monkeypatch):
    """A repo runs no checks of its own, unless a test says it does: a coding or fix run's prompt reads them from
    the code host (run_service/own_checks.py), and no test calls GitHub."""

    async def none(repo: str, found: list | None = None) -> list[str]:
        return []

    monkeypatch.setattr(code_hosts.GitHub, "check_names", staticmethod(none))


@pytest.fixture(autouse=True)
def named_work():
    """The work these tests call a feature for is named, as a service's own request names it: a model call for work that names nobody is refused (meta_harness/ai.py)."""
    from meta_harness import work

    with work.Work.from_request(None).run():
        yield
