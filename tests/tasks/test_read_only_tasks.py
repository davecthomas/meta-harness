"""The tasks of goals a role may read but not change (docs/technical-design.md, "Users"; access_levels.py).

A Muxxy dev reads a system goal's tasks, from the edge and through the planner, and changes none of them. An admin
approves the merge of a task on a Muxxy dev's goal on Muxxy's own repo, and changes nothing else of it.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from meta_harness import access_levels, db, owners, work
from meta_harness.planner import muxxy_devs
from meta_harness.planner.change_authors import Standing
from meta_harness.run_service import change_gate

from .test_task_service import SERVICE_KEY, _as, _task, api, events, migrated  # noqa: F401
import goal_rows
from read_only import READ_ONLY, SYSADMIN_DOES_IT, example, person, url

pytestmark = pytest.mark.db

REPO = "davecthomas/meta-harness"
# The routes that only Muxxy's own services may call: each refuses a browser's request, whoever sends it and whatever
# goal it names, with its own words, so none reaches the goal's check (tasks/service.py service_only).
SERVICE_ONLY = {
    "/v1/tasks/{task_id}/drive",
    "/v1/tasks/{task_id}/name",
    "/v1/tasks/{task_id}/pull_stands",
    "/v1/tasks/{task_id}/recover",
    "/v1/tasks/{task_id}/reopen",
    "/v1/tasks/{task_id}/splitting",
    "/v1/tasks/{task_id}/status",
    "/v1/tasks/{task_id}/stopped-by-switch",
    "/v1/tasks/{task_id}/text",
    "/v1/tasks/{task_id}/waits_on",
}

# A body a route checks before it loads the task, filled in so the request reaches the goal's check.
BODIES = {"/v1/tasks/{task_id}/messages": {"text": "Stop after this turn."}}


def _for(user: str, role: str) -> dict:
    """The headers the edge sends for a signed-in console user."""
    return {**_as(SERVICE_KEY), "X-MH-Actor": user, "X-MH-Role": role}


@pytest.fixture(autouse=True)
def nobody_asking():
    yield
    work.Work.from_request(None).begin()


def _goal_with_a_task(api, owner: str, **columns: Any) -> tuple[str, dict]:  # noqa: F811
    """A goal of the owner's, with one task waiting on its pull request's merge."""
    with db.connect(autocommit=True) as conn:
        goal_id = goal_rows.insert(conn, owner, label=None, repos=[REPO], **columns)
    made = api.post("/v1/tasks", json=_task(goal_id=goal_id, repo=REPO), headers=_as(SERVICE_KEY))
    assert made.status_code in (200, 201), made.text
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE tasks.task SET status = 'ready', pr_url = %s WHERE id = %s",
            (f"https://github.com/{REPO}/pull/{uuid.uuid4().int % 10_000}", made.json()["id"]),
        )
    return goal_id, made.json()


def test_a_muxxy_dev_reads_a_system_goals_task_from_the_edge_and_through_the_planner(api):  # noqa: F811
    goal_id, task = _goal_with_a_task(api, owners.SYSTEM, audience=owners.SYSADMIN)
    dev, user = person("muxxy_dev"), person("user")

    shown = api.get(f"/v1/tasks/{task['id']}", headers=_for(dev, "muxxy_dev"))
    assert shown.status_code == 200, shown.text
    assert shown.json()["access"] == "read"
    listed = api.get(f"/v1/tasks?goal_id={goal_id}", headers=_for(dev, "muxxy_dev")).json()["tasks"]
    assert [t["id"] for t in listed] == [task["id"]] and listed[0]["access"] == "read"
    assert api.get(f"/v1/tasks/{task['id']}", headers=_for(user, "user")).status_code == 404

    # The planner calls for the person with their role beside the admin flag (owners.for_headers).
    planner = {**_as(SERVICE_KEY), owners.FOR_USER: dev, owners.FOR_ROLE: "muxxy_dev"}
    assert api.get(f"/v1/tasks/{task['id']}", headers=planner).json()["access"] == "read"
    # A planner from before the role sends none, and the person reads as a user until it is replaced.
    assert api.get(f"/v1/tasks/{task['id']}", headers={**_as(SERVICE_KEY), owners.FOR_USER: dev}).status_code == 404
    # A sysadmin changes it, and a service's own work too.
    assert api.get(f"/v1/tasks/{task['id']}", headers=_for(person("admin"), "admin")).json()["access"] == "change"
    assert api.get(f"/v1/tasks/{task['id']}", headers=_as(SERVICE_KEY)).json()["access"] == "change"


def test_an_admin_approves_the_merge_of_a_muxxy_devs_task_on_muxxys_repo_and_changes_nothing_else(
    api,  # noqa: F811
    monkeypatch,
):
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: REPO)
    owner, dev, admin = person("muxxy_dev"), person("muxxy_dev"), person("admin")
    _, task = _goal_with_a_task(api, owner)

    assert api.get(f"/v1/tasks/{task['id']}", headers=_for(admin, "admin")).json()["access"] == "approve"
    canceled = api.post(f"/v1/tasks/{task['id']}/cancel", json={"reason": "no"}, headers=_for(admin, "admin"))
    assert canceled.status_code == 403
    assert canceled.json()["detail"] == f"{READ_ONLY} change it. Only its owner, {owner}, can do that. Ask them."
    # A Muxxy dev reads it, and approves nothing until trusted.
    refused = api.post(f"/v1/tasks/{task['id']}/merge", headers=_for(dev, "muxxy_dev"))
    assert refused.status_code == 403
    assert refused.json()["detail"] == (
        f"{READ_ONLY} approve its changes. Only its owner, {owner}, or a sysadmin can do that. Ask one of them."
    )
    # The planner says whose change it is (tests/tasks/test_approval_api.py presses on one).
    monkeypatch.setattr(change_gate, "ask_standing", lambda task_id: Standing(task_id, on_muxxy=True))
    merged = api.post(f"/v1/tasks/{task['id']}/merge", headers=_for(admin, "admin"))
    assert merged.status_code == 202, merged.text


def test_a_team_goals_task_shows_its_spend_to_its_owner_alone(api, events, monkeypatch):  # noqa: F811
    """Spend stays the owner's on a goal the Muxxy devs share: another dev reads its task, with none of what it spent
    or may spend. A sysadmin sees it, as they see what every task they read spent, and a Muxxy dev sees a system goal's
    task's spend."""
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: REPO)
    owner, dev, admin = person("muxxy_dev"), person("muxxy_dev"), person("admin")
    goal_id, task = _goal_with_a_task(api, owner)
    finished = {"attempt": 1, "candidate": "a", "decision": "final", "detail": "done", "spent_usd": "2.50"}
    when = datetime.now(UTC).isoformat()
    events.emit("attempt_finished", finished, task_id=task["id"], time_utc=when, position=1, run_id="r-1")
    spend = {key for key in api.get(f"/v1/tasks/{task['id']}", headers=_for(owner, "muxxy_dev")).json()
             if owners.SPEND_FIELD.search(key)}  # fmt: skip
    assert {"max_usd", "spent_carried_usd"} <= spend
    assert api.get(f"/v1/tasks/{task['id']}/spend", headers=_for(owner, "muxxy_dev")).status_code == 200
    shown = api.get(f"/v1/tasks/{task['id']}", headers=_for(dev, "muxxy_dev")).json()
    listed = api.get(f"/v1/tasks?goal_id={goal_id}", headers=_for(dev, "muxxy_dev")).json()["tasks"]
    assert not [key for row in (shown, *listed) for key in row if owners.SPEND_FIELD.search(key)]
    refused = api.get(f"/v1/tasks/{task['id']}/spend", headers=_for(dev, "muxxy_dev"))
    assert refused.status_code == 403
    assert refused.json()["detail"] == f"Only the goal's owner sees what it spent. Ask its owner, {owner}."
    assert "max_usd" in api.get(f"/v1/tasks/{task['id']}", headers=_for(admin, "admin")).json()
    assert api.get(f"/v1/tasks/{task['id']}/spend", headers=_for(admin, "admin")).status_code == 200
    # Performance adds up a person's own cost: the goals they run, not those they read.
    for reader, role in ((dev, "muxxy_dev"), (admin, "admin")):
        assert api.get("/v1/performance", headers=_for(reader, role)).json()["tasks"] == 0
    assert api.get("/v1/performance", headers=_for(owner, "muxxy_dev")).json()["tasks"] == 1
    _, systems = _goal_with_a_task(api, owners.SYSTEM, audience=owners.SYSADMIN)
    assert "max_usd" in api.get(f"/v1/tasks/{systems['id']}", headers=_for(dev, "muxxy_dev")).json()
    assert api.get(f"/v1/tasks/{systems['id']}/spend", headers=_for(dev, "muxxy_dev")).status_code == 200


def test_every_task_write_refuses_a_muxxy_dev_reading_a_system_goals_task(api):  # noqa: F811
    """A route added without its change check fails here: every write naming a task of a goal the Muxxy dev only
    reads answers 403 with who can make the change. Each route only a service may call refuses any browser."""
    _, task = _goal_with_a_task(api, owners.SYSTEM, audience=owners.SYSADMIN)
    dev = _for(person("muxxy_dev"), "muxxy_dev")
    spec = api.app.openapi()
    parts = spec.get("components", {}).get("schemas", {})
    wrong, seen = [], 0
    for path, methods in sorted(spec["paths"].items()):
        if "{task_id}" not in path:
            continue
        for method, operation in sorted(methods.items()):
            if method.upper() in ("GET", "HEAD", "OPTIONS"):
                continue
            seen += 1
            content = (operation.get("requestBody") or {}).get("content", {}).get("application/json")
            body = BODIES.get(path) or (example(content["schema"], parts) if content else None)
            answer = api.request(method.upper(), url(path, {"{task_id}": task["id"]}), json=body, headers=dev)
            detail = str(answer.json().get("detail")) if answer.content else ""
            if path in SERVICE_ONLY:
                fine = answer.status_code == 403 and "only Muxxy's own services may do this" in detail
            else:
                fine = answer.status_code == 403 and READ_ONLY in detail and SYSADMIN_DOES_IT in detail
            if not fine:
                wrong.append(f"{method.upper()} {path}: {answer.status_code} {answer.text[:200]}")
    assert seen >= 20, "every write route of the task service is enumerated"
    assert wrong == [], "\n".join(wrong)
    assert api.get(f"/v1/tasks/{task['id']}", headers=_as(SERVICE_KEY)).json()["status"] == "ready"


def test_reviewer_findings_count_only_the_tasks_each_reader_reads_with_their_spend(api, events, monkeypatch):  # noqa: F811
    """GET /v1/reviewers counts each reviewer's rounds over the tasks the asker reads and whose spend they see
    (store.readable_figures): a user their own, a Muxxy dev their own and the system goals', never another dev's goal
    on Muxxy's own repo, whose spend stays its owner's, and a sysadmin those and the devs' goals. No one counts another
    user's tasks in a list."""
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: REPO)
    user, dev, other_dev, admin = person("user"), person("muxxy_dev"), person("muxxy_dev"), person("admin")
    reviewed = {
        "user": _goal_with_a_task(api, user)[1]["id"],
        "dev": _goal_with_a_task(api, dev)[1]["id"],
        "system": _goal_with_a_task(api, owners.SYSTEM, audience=owners.SYSADMIN)[1]["id"],
        "team": _goal_with_a_task(api, other_dev)[1]["id"],
        "admin": _goal_with_a_task(api, admin)[1]["id"],
    }
    mark = uuid.uuid4().hex[:6]
    now = datetime.now(UTC).isoformat()
    for whose, task_id in reviewed.items():
        verdict = {"round": 1, "verdict": "changes", "reviewer": f"{mark}-{whose}"}
        events.emit("pull_request_reviewed", verdict, task_id=task_id, time_utc=now)
    for position, event in enumerate(events.events, start=1):
        event[2]["position"] = position

    def counted(reader: str, role: str) -> set[str]:
        answer = api.get("/v1/reviewers", params={"days": 7}, headers=_for(reader, role))
        assert answer.status_code == 200, answer.text
        rows = answer.json()["reviewers"]
        return {r["reviewer"].removeprefix(f"{mark}-") for r in rows if r["reviewer"].startswith(mark) and r["rounds"]}

    assert counted(user, "user") == {"user"}
    assert counted(dev, "muxxy_dev") == {"dev", "system"}
    assert counted(admin, "admin") == {"admin", "system", "dev", "team"}


def test_the_writes_an_admin_may_make_to_a_muxxy_devs_task_are_the_ones_the_access_table_lists_as_approve(
    api,  # noqa: F811
    monkeypatch,
):
    """An admin approves a Muxxy dev's task on Muxxy's own repo: every write the access table lists as an approve
    (access_levels.APPROVES) passes its check, and every other write answers that they cannot change it. So the
    route that loads a task to approve it and the table name the same routes."""
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: REPO)
    _, task = _goal_with_a_task(api, person("muxxy_dev"))
    admin = _for(person("admin"), "admin")
    spec = api.app.openapi()
    parts = spec.get("components", {}).get("schemas", {})
    approves, refused = set(), set()
    for path, methods in sorted(spec["paths"].items()):
        if "{task_id}" not in path or path in SERVICE_ONLY:
            continue
        for method, operation in sorted(methods.items()):
            if method.upper() in ("GET", "HEAD", "OPTIONS"):
                continue
            content = (operation.get("requestBody") or {}).get("content", {}).get("application/json")
            body = BODIES.get(path) or (example(content["schema"], parts) if content else None)
            answer = api.request(method.upper(), url(path, {"{task_id}": task["id"]}), json=body, headers=admin)
            detail = str(answer.json().get("detail")) if answer.content else ""
            if answer.status_code == 403 and f"{READ_ONLY} change it" in detail:
                refused.add((method.upper(), path))
            else:
                approves.add((method.upper(), path))
    assert approves == set(access_levels.APPROVES)
    assert refused, "the other writes are enumerated"
