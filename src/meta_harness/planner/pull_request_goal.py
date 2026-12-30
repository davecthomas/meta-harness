"""A pull request goal: one pull request Muxxy did not open, which its one task reviews, and fixes unless the goal stops
after comment (goal_types.PULL_REQUEST).

    GET /v1/repos/{owner}/{name}/pulls   the repo's open pull requests, each with whether it can be picked and why not

A person picks the pull request in New goal from this list, and the create route (service.make_goal) reads it again
before the goal is saved (`checked`). Muxxy pushes its fixes to the pull request's own branch and merges the default
branch into it, so the pull request must be open, merge into the default branch, and have a branch of its own that
Muxxy may push to: in the repo itself (a fork's is not), not the default branch, not protected, not the base of
another open pull request, and not one of Muxxy's own, whose task works on it already. An open goal holds one pull
request alone (`refuse_held`, and the goal_open_pull_request index for two saves at once).

The goal runs no planning: it starts with an empty plan its creator approved (goals.start_approved). Its sweep makes
its one task from the goal itself (`task_fields`, through sweep.new_task), once, and the goal is met once that task
closes, its pull request merged by Muxxy or by hand (`met`).

Every read goes through the code host (code_hosts/) as the person, with their own GitHub access when they connected
it, so the list shows what that access shows.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from meta_harness import spoken
import psycopg
from fastapi import Depends, FastAPI

from meta_harness import code_hosts, db, errors, local_repos, owners, work
from meta_harness.planner import goal_types, muxxy_devs, plans, store
from meta_harness.tasks import kinds

# What a pull request that cannot be picked says beside it, and the create route when one is sent anyway.
FROM_A_FORK = "It comes from a fork, so Muxxy cannot push to its branch."
MUXXYS = "Muxxy opened it, so its own task works on it."
NOT_INTO_DEFAULT = "It merges into {base}. Muxxy reviews only pull requests into the default branch."
HEAD_IS_DEFAULT = "Its branch is the default branch, and Muxxy never pushes fixes there."
STACKED = "Another open pull request merges into its branch, so a fix here would change that one too."
PROTECTED = "Its branch is protected, so Muxxy cannot push fixes to it."
# What a person who asks for a merge on Muxxy's own repo is told (refuse_merge_on_own): why not, then where the goal
# stops, for a new goal or one made already, then who merges it, for a sysadmin or anyone else.
NOT_BY_ITSELF = "Sorry, Muxxy can't merge this pull request by itself, because Muxxy didn't open it and it changes Muxxy's own code."
PICK_ANOTHER_STOP = "Stop after Review, comment, and fix instead."
KEEPS_ITS_STOP = "This goal still stops after Review, comment, and fix."
MERGE_IT_YOURSELF = "When it's ready, you can merge it yourself."
ASKS_A_SYSADMIN = "When it's ready, Muxxy asks a sysadmin to merge it."
# What the goal's statement is when the person wrote nothing: the console sends it, so the request always has one.
REVIEW_AND_FIX = "Review and fix pull request #{number}."
# The same, for a goal that stops after comment.
REVIEW_ONLY = "Review pull request #{number}."
# The longest goal title (service.GoalIn) and task title (tasks.service.TaskIn).
GOAL_TITLE_CHARS = 80
TASK_TITLE_CHARS = 300
# The plan's source, which the goal's empty approved plan names (plans.save_approved_empty).
PLAN_SOURCE = plans.PULL_REQUEST


def why_not(pull: code_hosts.OpenPull, bases: set[str]) -> str:
    """Why a pull request cannot be a goal's, or "" when it can, from what the list says of it: one from a fork, one
    Muxxy opened, one into another branch than the default, one whose branch is the default, and one another open pull
    request merges into (bases: the branches the repo's open pull requests merge into). Whether its branch is protected
    takes a read of its own, which only the create route makes (`checked`)."""
    if not pull.same_repo:
        return FROM_A_FORK
    if pull.muxxys:
        return MUXXYS
    if pull.default_branch and pull.base != pull.default_branch:
        return NOT_INTO_DEFAULT.format(base=pull.base)
    if pull.default_branch and pull.branch == pull.default_branch:
        return HEAD_IS_DEFAULT
    if pull.branch in bases:
        return STACKED
    return ""


def served(pull: code_hosts.OpenPull, bases: set[str]) -> dict[str, Any]:
    """One open pull request as the picker shows it: whether it can be picked, and why not."""
    reason = why_not(pull, bases)
    return {
        "number": pull.number,
        "url": pull.url,
        "title": pull.title,
        "author": pull.author,
        "branch": pull.branch,
        "draft": pull.draft,
        "updated_at": pull.updated_at,
        "offered": not reason,
        "why_not": reason,
    }


def goal_title(number: int, title: str) -> str:
    """The goal's title, from its pull request, so no model call writes one."""
    return _cut(f"Review #{number}: {title.strip()}", GOAL_TITLE_CHARS)


def _cut(text: str, most: int) -> str:
    return text if len(text) <= most else text[: most - 1].rstrip() + "…"


# What an address that names no pull request is told.
NOT_AN_ADDRESS = "{pull_request!r} is not a GitHub pull request's address: pick the pull request from the list"


def with_statement(data: Any) -> Any:
    """A new goal's request with a pull request goal's statement, when it names a pull request and leaves the
    statement out: the words New goal sends for its stop, so a caller that is not New goal need not know them. Any
    other request as it came.

    Raises:
        ValueError: The address names no GitHub pull request, so there is no number to write."""
    if not isinstance(data, dict) or "statement" in data or not isinstance(data.get("pull_request"), str):
        return data
    try:
        _, number = code_hosts.pr_number(data["pull_request"])
    except code_hosts.CodeHostError as err:
        raise ValueError(NOT_AN_ADDRESS.format(pull_request=data["pull_request"])) from err
    words = REVIEW_ONLY if data.get("stops_after") == goal_types.COMMENT else REVIEW_AND_FIX
    return {**data, "statement": words.format(number=number)}


def asked_repo(pull_request: str, repos: list[str]) -> str:
    """The repo a request's pull request is in, once the request names no other: a pull request goal works in that
    repo alone. Raises YoursToFix for a URL that names no GitHub pull request, or another repo beside it."""
    try:
        repo, _ = code_hosts.pr_number(pull_request)
    except code_hosts.CodeHostError as err:
        raise errors.YoursToFix(NOT_AN_ADDRESS.format(pull_request=pull_request)) from err
    others = [name for name in repos if name.lower() != repo.lower()]
    if others:
        raise errors.YoursToFix(
            f"a pull request goal works only in the pull request's repo, {repo}: leave out {', '.join(others)}"
        )
    return repo


# Why a pull request goal takes no issue, label or document, when it is made or later.
NO_ISSUES = "a pull request goal works on its pull request alone: leave out the label, the issues and the document"


def refuse_other_sources(label: str | None, refs: list[str], spec: Any, watch: Any) -> None:
    """Refuses a pull request goal that also names issues, a label, a document or a watch: its one pull request is
    all it works on."""
    if label or refs or spec is not None or watch is not None:
        raise errors.YoursToFix(NO_ISSUES)


async def checked(pull_request: str) -> tuple[str, int, str]:
    """Reads the pull request as the person and returns its address as GitHub spells it, its number and its title,
    once it can be a goal's (why_not, and a branch that is not protected). Raises YoursToFix saying why not, or the
    code host's error when it could not be read."""
    repo, number = code_hosts.pr_number(pull_request)
    if local_repos.is_local(repo):
        raise errors.YoursToFix(f"{repo} is a folder on this machine, so it has no pull request to pick")
    host = code_hosts.of()
    try:
        listed = await host.open_pull_requests(repo)
        found = next((pull for pull in listed if pull.number == number), None)
        protected = found is not None and found.same_repo and await host.branch_protected(repo, found.branch)
    except code_hosts.CodeHostError as err:
        if err.status == 404:
            raise errors.NotThere(f"{repo} has no pull request #{number} that you can read") from err
        raise errors.OutsideError(
            f"pull request #{number} of {repo} could not be read from GitHub ({err}). Try again in a minute"
        ) from err
    if found is None:
        raise errors.YoursToFix(
            f"pull request #{number} is not among the open pull requests of {repo}: pick an open one from the list"
        )
    reason = why_not(found, {pull.base for pull in listed}) or (PROTECTED if protected else "")
    if reason:
        raise errors.YoursToFix(f"pull request #{number} cannot be reviewed here. {reason}")
    return found.url, number, found.title


def refuse_merge_on_own(repos: list[str], stop: str, made: bool = False) -> None:
    """Refuses a pull request goal on Muxxy's own repo that would merge: a change there waits for the people who may
    approve it (change_gate.py), and a pull request Muxxy did not open names none of them. It may review, and review
    and fix, and a person merges it. The refusal says who that is: a sysadmin who asks, and else the sysadmin
    whom Muxxy asks. A Muxxy dev, trusted or not, cannot merge it, since its commits came from outside Muxxy
    (change_gate.need_of).

    made: whether the goal is made already and is being changed, so it keeps the stop it has."""
    if stop != goal_types.MERGE or not muxxy_devs.on_muxxy(repos):
        return
    stops = KEEPS_ITS_STOP if made else PICK_ANOTHER_STOP
    merges = MERGE_IT_YOURSELF if owners.asking() is None or owners.asking_admin() else ASKS_A_SYSADMIN
    raise errors.YoursToFix(f"{NOT_BY_ITSELF} {stops} {merges}")


def refuse_merging(goal: dict[str, Any]) -> None:
    """Refuses to turn merging on for a goal made already (store.update), by the repo its pull request is in: the
    goal's own list of repos can change in the same save."""
    pull = goal.get("pull_request")
    repos = [code_hosts.pr_number(str(pull))[0]] if pull else list(goal.get("repos") or [])
    refuse_merge_on_own(repos, goal_types.MERGE, made=True)


# The unique index that holds a pull request to one open goal (planner migration 0132).
HELD_INDEX = "goal_open_pull_request"


def refuse_held(conn: psycopg.Connection, pull_request: str, but: str = "") -> None:
    """Refuses a pull request an open goal other than `but` already holds, naming that goal when the person may read
    it: two tasks pushing fixes to one branch would undo each other's work. Run in the transaction that saves or
    reopens the goal: it locks the pull request until that transaction ends, so a second save waits, then sees the
    first. The look reads as the deployment, since the row rules hide other people's goals from the person who asks."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"pull-request:{pull_request}",))
    with db.session(work.Work.for_deployment("the goals that hold a pull request"), autocommit=True) as read:
        row = read.execute(
            "SELECT id, audience, owner, created_by FROM planner.goal "
            "WHERE pull_request = %s AND status = ANY(%s) AND id <> %s",
            (pull_request, list(store.OPEN_GOAL_STATUSES), but),
        ).fetchone()
    if row is None:
        return
    raise held(dict(zip(("id", "audience", "owner", "created_by"), row, strict=True)))


def held(goal: dict[str, Any] | None) -> errors.YoursToFix:
    """The refusal of a pull request another open goal holds: that goal, named when the person may read it, or None
    when only the index saw it (two saves at once)."""
    named = owners.named_goal(goal) if goal is not None else ""
    holder = f"goal {named}" if named else "another goal"
    return errors.YoursToFix(f"{holder} is already working on this pull request: open that goal, or pick another one")


def refuse_reopen(conn: psycopg.Connection, goal: dict[str, Any], fields: dict[str, Any]) -> None:
    """Refuses to reopen a pull request goal whose pull request another open goal took since it ended."""
    status = fields.get("status")
    if not goal.get("pull_request") or status not in store.OPEN_GOAL_STATUSES:
        return
    if goal.get("status") in store.OPEN_GOAL_STATUSES:
        return
    refuse_held(conn, str(goal["pull_request"]), but=str(goal["id"]))


def task_ref(goal_id: str) -> str:
    """The external ref of the goal's one task: the goal's own, since the task has no issue."""
    return f"pull-request:{goal_id}"


def task_kind(goal: dict[str, Any]) -> str:
    """The kind of the goal's one task: PULL_REQUEST_REVIEW for a goal that stops after comment, which only reviews
    (goal_types.reviews_only), else PULL_REQUEST, which reviews and fixes."""
    return kinds.PULL_REQUEST_REVIEW if goal_types.reviews_only(goal) else kinds.PULL_REQUEST


def task_fields(goal: dict[str, Any]) -> dict[str, Any]:
    """The goal's one task, as the Task API takes it, besides the goal, its priority and its kind (sweep.new_task,
    `task_kind`): a task on the goal's pull request, its text the goal's statement, with no acceptance checks or
    paths. Its type is feature, which says nothing of the merge's kind (run_service workflows.version_kind)."""
    repo, number = code_hosts.pr_number(str(goal["pull_request"]))
    title = str(goal.get("title") or "").removeprefix(f"Review #{number}: ")
    reviews = task_kind(goal) == kinds.PULL_REQUEST_REVIEW
    return {
        "repo": repo,
        "task_type": "feature",
        "title": _cut(f"{'Review' if reviews else 'Review and fix'} #{number}: {title}", TASK_TITLE_CHARS),
        "description": str(goal.get("statement") or (REVIEW_ONLY if reviews else REVIEW_AND_FIX).format(number=number)),
        "acceptance_checks": [],
        "pr_url": goal["pull_request"],
    }


def its_task(goal: dict[str, Any], tasks: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The goal's one task among its tasks, in any status: the one of either adopted kind on its pull request."""
    return next(
        (task for task in tasks if kinds.adopted(task) and task.get("external_ref") == task_ref(str(goal["id"]))),
        None,
    )


def met(goal: dict[str, Any], tasks: list[dict[str, Any]]) -> bool:
    """Whether the goal is done: its task closed, so its pull request merged, by Muxxy or by hand, or for a goal that
    stops after comment its review was posted. A task canceled because its pull request closed without merging is
    not, and the goal waits for its owner."""
    task = its_task(goal, tasks)
    return task is not None and task.get("status") == "closed"


def register(
    app: FastAPI,
    operator: Callable[..., str],
    readable: Callable[[list[str], str], Awaitable[list[str]]],
) -> None:
    """Adds the route. readable(names, who) gives each repo's name if the caller may read it, or answers 404, and
    names whose access the call uses."""

    @app.get(
        "/v1/repos/{owner}/{name}/pulls",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the open pull requests of a repo and says which ones a goal can work on.",
                (
                    "which pull requests are open in {repo}",
                    "list the open pull requests in {repo}",
                    "show open pull requests for {repo}",
                ),
                takes={"repo": spoken.Input.repo()},
            )
        ),
    )
    async def open_pulls(owner: str, name: str, who: str = Depends(operator)) -> dict:
        """The repo's open pull requests, the most recently changed first, each with whether a pull request goal can
        work on it and why not. A local repo has none."""
        [repo] = await readable([f"{owner}/{name}"], who)
        try:
            found = await code_hosts.of().open_pull_requests(repo)
        except code_hosts.CodeHostError as err:
            raise errors.OutsideError(
                f"the open pull requests of {repo} could not be read from GitHub ({err}). Try again in a minute"
            ) from err
        bases = {pull.base for pull in found}
        return {"repo": repo, "pulls": [served(pull, bases) for pull in found]}
