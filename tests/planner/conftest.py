import pytest

from meta_harness import kept
from meta_harness.planner import talk_lines

# What keeps a line of what Muxxy understood, kept for real_talk_lines to put back.
_WRITE = talk_lines._write


@pytest.fixture(autouse=True)
def talk_lines_in_memory(monkeypatch) -> list:
    """What Muxxy understood in a conversation is kept in memory, as (work, line), so a test that holds one needs
    no database (planner/talk_lines.py). The tests of the table itself take `real_talk_lines`."""
    kept_lines: list = []
    monkeypatch.setattr(talk_lines, "_write", lambda work, line: kept_lines.append((work, line)))
    return kept_lines


@pytest.fixture
def real_talk_lines(monkeypatch) -> None:
    """Lines of what Muxxy understood are written to planner.talk_line."""
    monkeypatch.setattr(talk_lines, "_write", _WRITE)


@pytest.fixture(autouse=True)
def no_gateway(monkeypatch):
    """No planner test reaches a real HTTP Gateway. A service built without a sizer sizes no issue: its sizer
    answers as sizing turned off does (no_model_for_issues, tests/conftest.py), and the issue runs unsized. (A
    sizing call that fails would leave the issue waiting for the next sweep.) A test that wants the gateway sets it
    to a mock."""
    monkeypatch.delenv("GATEWAY_URL", raising=False)
    monkeypatch.delenv("GATEWAY_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def named_work():
    """The work these tests call a feature for is named, as a service's own request names it: a model call for work that names nobody is refused (meta_harness/ai.py)."""
    from meta_harness import work

    with work.Work.from_request(None).run():
        yield


@pytest.fixture(autouse=True)
def nothing_kept():
    """Each test starts with nothing kept (meta_harness/kept.py), as a planner that has just started does. A
    timed answer stands until its limit, so one a module keeps for every app would reach the next test."""
    kept.reset()
    yield
    kept.reset()


@pytest.fixture
def filed_without_a_database(monkeypatch) -> dict[str, dict]:
    """filings with no database: each filing is made at once (test_filings.py covers filing once), and what the
    issue builder keeps on a filing is kept in memory. Returns what is kept, by the filing's key."""
    from meta_harness.planner import filings, muxxy_devs

    kept: dict[str, dict] = {}

    def kept_of(key: str) -> dict:
        return {"drafted": {}, "sizing": None, "not_completed": None, **kept.get(key, {})}

    monkeypatch.setattr(filings, "once", lambda key, writer, repo, create, *a, **k: create())
    monkeypatch.setattr(filings, "permit_for", lambda ref, *, health=False: None)
    monkeypatch.setattr(filings, "kept", kept_of)
    monkeypatch.setattr(filings, "keep", lambda key, **values: kept.setdefault(key, {}).update(values))

    # Whose words each issue holds is read and kept in the database (test_issue_authors.py covers it).
    async def keep_filed(ref: str, goal_id: str, split_from: str = "", source: object = None) -> None:
        return None

    monkeypatch.setattr(muxxy_devs, "keep_filed", keep_filed)
    return kept
