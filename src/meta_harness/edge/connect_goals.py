"""The tools a connected AI app calls at `/mcp`: the person's repos, their goals, and a new goal
(docs/specs/connect-apps.md).

Each tool calls the planner's own routes as the person, with their role, as the console does. The limits a chat
is held to live here, since the planner cannot tell a chat from the console, and the access token opens nothing but
these tools:

- A goal spends at most the person's saved budget. A chat may name less, never more, and never picks an amount.
- No goal starts where budgets only track spend, since no budget would stop it.
- A goal runs at Chill or Standard. The other levels merge with nobody asked.
- No goal is told to merge by itself.
- A person's apps make at most ten goals in 24 hours (planner/connections.py).
- The tools show only goals the person owns, whatever else their role reads.

A create that got no answer is never sent again: the goal may exist. What the planner says, a goal's title and a
refusal's words are answered as data. No tool's description holds text that came from anywhere but this file.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from meta_harness import display, remote
from meta_harness.edge.connect_mcp import Caller, caller_of
from meta_harness.edge.connect_oauth import Connections, PlannerAway

log = logging.getLogger("meta_harness.edge")

# The longest a tool waits. Firebase Hosting ends a request at 60 seconds.
WAIT_SECONDS = 40.0
# The goals a list holds at most, newest first.
LIST_MOST = 100
# A goal that is over: the tools list the open ones.
OVER = ("met", "canceled")

Start = Literal["issues", "document", "description", "watch_label", "pull_request"]
# What each start is made from, among the fields that say where a goal's work comes from: the ones it needs, and
# the ones it may also take. Any other is refused, so an app learns it was not used.
SOURCES = ("statement", "document", "issues", "label", "pull_request")
NEEDS: dict[str, tuple[str, ...]] = {
    "issues": ("statement",),
    "document": ("statement", "document"),
    "description": ("statement",),
    "watch_label": ("label",),
    "pull_request": ("pull_request",),
}
ALSO_TAKES: dict[str, tuple[str, ...]] = {"issues": ("issues", "label"), "pull_request": ("statement",)}
# What else a start does not take: a watch takes its name from its label, and a pull request names its own repo
# and files no issue.
TAKES_NO: dict[str, tuple[str, ...]] = {
    "watch_label": ("title", "stop_after"),
    "pull_request": ("repos", "tracker", "project"),
}
# The kind of goal New goal sends for each start (console/src/features/goals/NewGoal.tsx).
MODALITY = {
    "issues": "fix",
    "document": "feature",
    "description": "feature",
    "watch_label": "fix",
    "pull_request": "fix",
}
# The starts with no plan to approve: they are saved, and the person starts them in the console.
SAVED_NOT_STARTED = ("watch_label", "pull_request")
# The levels of autonomy a chat may choose, as the planner names them, and every level's name as people read it.
LEVELS = {"chill": "ask", "ask": "ask", "standard": "standard"}
LEVEL_NAMES = {"ask": "Chill", "standard": "Standard", "full": "Assertive", "yolo": "YOLO"}
MERGES_ITSELF = ("full", "yolo")

LIST_REPOS = "Lists the repos the person may name in a goal. It reads only, and costs nothing."
LIST_GOALS = (
    "Lists the person's own open goals, each with its status and a link to its page. It reads only, and costs nothing."
)
CREATE_GOAL = (
    "Creates a goal in Muxxy for the person. A goal spends real money, up to its budget, so call this only when "
    "the person asked for the goal. The budget is the person's saved one, or a lower amount they named: never "
    "choose an amount, and ask them when none is saved. A goal from issues, a document or a description starts "
    "at once and waits for the person to approve its plan. A watched label and a pull request are saved, and the "
    "person starts them in Muxxy. At most 10 goals in 24 hours. If the answer says the goal may have been made, "
    "call list_goals before you try again."
)

FIELDS = {
    "start": (
        "Where the goal's work comes from: issues that exist, a document, a description, a label to watch, or a "
        "pull request to review."
    ),
    "statement": (
        "What the goal should achieve, in the person's words. Needed for issues, document and description. For a "
        "pull request, what to check. Leave it out for watch_label."
    ),
    "document": (
        "For document, in one of three shapes. Its name and text: {name, text}. A file in a repo: {repo, path}. "
        "A tracker issue that holds it: {issue}."
    ),
    "issues": "For issues: the issues to work on, such as github:owner/repo#12 or a Jira key.",
    "label": "For issues: take every open issue with this label. For watch_label: the label to watch.",
    "pull_request": "For pull_request: the pull request's address on GitHub.",
    "repos": "The repos to work in, as owner/name. Left out: the person's saved repos, or Muxxy picks.",
    "tracker": "The issue tracker to use, such as github or jira. Left out: the person's default.",
    "project": "The tracker's project, such as a Jira project key. Left out: the person's default.",
    "title": "A short name for the goal. Left out: Muxxy writes one.",
    "max_usd": (
        "The most the goal may spend, in US dollars, as the person said it. Left out: their saved budget. Never "
        "more than the saved budget."
    ),
    "autonomy": "How much Muxxy does without asking: chill or standard. Left out: the person's saved level.",
    "stop_after": (
        "The stage to stop after, such as plan or build, or comment for a pull request. Left out: the goal runs "
        "to its build. Never merge."
    ),
}

NEEDS_FIELD = "A goal that starts from {start} needs {name}."
TAKES_NO_FIELD = "A goal that starts from {start} takes no {name}. Leave it out."
ONE_DOCUMENT = (
    "Send document in one of three shapes. Its name and text: {name, text}. A file in a repo: {repo, path}. A "
    "tracker issue that holds it: {issue}."
)
NOT_AN_AMOUNT = "A budget is an amount in US dollars of more than 0."
OVER_SAVED = (
    "{asked} is more than {saved}, the budget {who} saved for a goal. Name {saved} or less. To allow more, raise "
    "the saved budget in Settings: {settings}"
)
NO_BUDGET = (
    "No budget is saved for a new goal. Ask the person how much this goal may spend, in US dollars, and send that "
    "as max_usd. Do not choose an amount for them."
)
ONLY_TRACKS = (
    "This Muxxy only records what is spent and stops no goal at a budget, so an app cannot create a goal here. "
    "Create it in Muxxy: {new}"
)
NOT_A_LEVEL = (
    "An app creates a goal at Chill or Standard: send autonomy as chill or standard. The higher levels merge with "
    "nobody asked. The person can raise it on the goal's page."
)
NO_MERGE = (
    "An app cannot create a goal that merges by itself. Send a stop_after before merge, such as build, and the "
    "person merges the pull request themselves."
)
TEN_A_DAY = (
    "The apps connected for {who} have created 10 goals in 24 hours, which is the most they may. Create this one "
    "in Muxxy, or try again later: {new}"
)
MAY_EXIST = (
    "Muxxy did not answer in time, so the goal may have been made. Call list_goals to look before you try again, "
    "so it is not made twice."
)
TOO_SLOW = "Muxxy took too long to answer, and nothing was created. Try again in a minute."
NO_GOALS = "You have no open goals."
NO_REPOS = "There are no repos to name yet. Add one in Muxxy: {repos}"
MADE = "Created the goal {title}. Budget: {budget}. Autonomy: {level}."
STARTED = "It has started, and waits for the person to approve its plan: {link}"
NOT_STARTED = "{title} is saved and not started. Open {link} to start it."
LOWERED = (
    "It runs at Standard: your saved autonomy is {saved}, which merges with nobody asked. You can raise it on the "
    "goal's page."
)


class AsThePerson:
    """The planner, asked as the person an app is connected for, with their role, as the console's requests are."""

    def __init__(self, planner: remote.Remote, service_key: str) -> None:
        self._planner = planner
        self._signed = remote.bearer(service_key)

    async def ask(self, caller: Caller, method: str, path: str, **sent: Any) -> Any:
        """The planner's answer to one call.

        Raises:
            remote.Refused: The planner refused, with its words in `detail`.
            remote.Unreachable: It gave no answer.
        """
        headers = {**self._signed, "X-MH-Actor": caller.who, "X-MH-Role": caller.role}
        return await self._planner.call(method, path, headers=headers, **sent)


@dataclass
class Said:
    """What a tool answers: text for the app's model, the same facts as data, and how it ended, for the log."""

    text: str
    facts: dict[str, Any] | None = None
    refused: bool = False
    ended: str = ""


def _refused(text: str, ended: str = "refused") -> Said:
    return Said(text, refused=True, ended=ended)


@dataclass
class Progress:
    """How far a create got, for the answer when its time runs out."""

    # Whether the goal was sent to the planner, which may then have made it.
    sent: bool = False


@dataclass
class Asked:
    """What an app asked `create_goal` for."""

    start: str
    statement: str | None = None
    document: dict[str, str] | None = None
    issues: list[str] | None = None
    label: str | None = None
    pull_request: str | None = None
    repos: list[str] | None = None
    tracker: str | None = None
    project: str | None = None
    title: str | None = None
    max_usd: float | None = None
    autonomy: str | None = None
    stop_after: str | None = None
    # How it is going, set as the create runs.
    progress: Progress = field(default_factory=Progress)

    def named(self, name: str) -> bool:
        """Whether the app sent this field with something in it."""
        return getattr(self, name) not in (None, "", [], {})


def _plain(amount: Decimal) -> str:
    """An amount as the planner is sent it: 20, not 20.0."""
    return format(amount.normalize(), "f")


def misfit(asked: Asked) -> str | None:
    """Why what was sent does not fit its start, or None when it does. Checked before anything is read or paid
    for."""
    takes = (*NEEDS[asked.start], *ALSO_TAKES.get(asked.start, ()))
    for name in NEEDS[asked.start]:
        if not asked.named(name):
            return NEEDS_FIELD.format(start=asked.start, name=name)
    for name in (*(each for each in SOURCES if each not in takes), *TAKES_NO.get(asked.start, ())):
        if asked.named(name):
            return TAKES_NO_FIELD.format(start=asked.start, name=name)
    if asked.document is not None and spec_of(asked.document) is None:
        return ONE_DOCUMENT
    if (asked.stop_after or "").strip().lower() == "merge":
        return NO_MERGE
    if asked.autonomy is not None and asked.autonomy.strip().lower() not in LEVELS:
        return NOT_A_LEVEL
    if asked.max_usd is not None and budget_of(asked.max_usd) is None:
        return NOT_AN_AMOUNT
    return None


def spec_of(document: dict[str, str]) -> dict[str, str] | None:
    """The document as New goal sends one of each kind (planner/specs.py), or None for any other shape."""
    sent = {name: value for name, value in document.items() if value}
    if set(sent) == {"name", "text"}:
        return {"name": sent["name"], "text": sent["text"], "source": "upload"}
    if set(sent) == {"repo", "path"}:
        return {"source": "file", "repo": sent["repo"], "path": sent["path"]}
    if set(sent) == {"issue"}:
        return {"ref": sent["issue"], "source": "issue"}
    return None


def budget_of(amount: Any) -> Decimal | None:
    """An amount as a budget, or None for what is not one: nothing, a word, or not more than 0."""
    try:
        found = Decimal(str(amount))
    except InvalidOperation:
        return None
    return found if found.is_finite() and found > 0 else None


def goal_of(asked: Asked, saved: dict[str, Any], max_usd: Decimal, autonomy: str) -> dict[str, Any]:
    """The goal the planner is sent, with the fields New goal sends for this start and no others."""
    goal: dict[str, Any] = {"modality": MODALITY[asked.start], "start": asked.start not in SAVED_NOT_STARTED}
    goal |= {"max_usd": _plain(max_usd), "autonomy": autonomy}
    if asked.start == "pull_request":
        # Left out, the planner's own default could come to merge: a chat's goal says where it stops.
        goal |= {"pull_request": asked.pull_request, "repos": [], "stops_after": asked.stop_after or "build"}
    else:
        # A watch's repos are a limit on where it looks, so the saved ones are not put in their place.
        repos = asked.repos or ([] if asked.start == "watch_label" else list(saved.get("repos") or []))
        goal |= {"repos": repos, "refs": list(asked.issues or [])}
    if asked.start == "watch_label":
        goal["watch"] = {"repos": goal["repos"]}
    if asked.document is not None:
        goal["spec"] = spec_of(asked.document)
    for name, sent in (("statement", asked.statement), ("label", asked.label), ("title", asked.title)):
        if sent and sent.strip():
            goal[name] = sent.strip()
    if asked.tracker:
        goal["tracker"] = asked.tracker
    if asked.project:
        goal["tracker_settings"] = {"project": asked.project}
    if asked.stop_after and asked.start != "pull_request":
        goal["stops_after"] = asked.stop_after.strip().lower()
    return goal


def add(server: MCPServer, planner: AsThePerson, connections: Connections | None, console: str) -> None:
    """Adds the tools to the `/mcp` server.

    connections: where a goal's place among the day's ten is taken; None with no sign-in, where nothing is counted.
    console: the console's address, for the links an answer holds; "" for the address the request came to.
    """

    def page(context: Context, path: str) -> str:
        """A console page's address."""
        base = console or str(getattr(context.request_context.request, "base_url", "")).rstrip("/")
        return f"{base}{path}"

    async def run(
        name: str, context: Context, work: Callable[[Caller], Awaitable[Said]], late: Callable[[], Said]
    ) -> CallToolResult:
        """Runs one tool for whoever called it, within the time a tool has, and writes down how it ended.

        late: what to answer when the time ran out.
        """
        caller = caller_of(context)
        try:
            async with asyncio.timeout(WAIT_SECONDS):
                said = await work(caller)
        except TimeoutError:
            said = late()
        except remote.Refused as err:
            # The planner's own refusal, passed on as written.
            said = _refused(err.detail or str(err))
        except (remote.Unreachable, PlannerAway) as err:
            said = _refused(str(err), "no answer")
        log.info("%s's app ran %s: %s", caller.who, name, said.ended)
        return CallToolResult(
            content=[TextContent(text=said.text)], structured_content=said.facts, is_error=said.refused
        )

    def too_slow() -> Said:
        return _refused(TOO_SLOW, "too slow")

    @server.tool(description=LIST_REPOS, annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    async def list_repos(ctx: Context) -> CallToolResult:
        async def work(caller: Caller) -> Said:
            found = await planner.ask(caller, "GET", "/v1/repos", params={"pushable": "1"})
            repos = [{"name": str(each["name"]), "tracker": each.get("tracker")} for each in found.get("repos") or []]
            text = "\n".join(each["name"] for each in repos) or NO_REPOS.format(repos=page(ctx, "/repos"))
            return Said(text, {"repos": repos}, ended=f"listed {len(repos)}")

        return await run("list_repos", ctx, work, too_slow)

    @server.tool(description=LIST_GOALS, annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    async def list_goals(ctx: Context) -> CallToolResult:
        async def work(caller: Caller) -> Said:
            found = await planner.ask(caller, "GET", "/v1/goals", params={"mine": "true", "limit": str(LIST_MOST)})
            # The person's own: their role may read their team's goals too, and an app is shown none of those.
            own = [
                each
                for each in found.get("goals") or []
                if str(each.get("owner") or "").lower() == caller.who.lower() and each.get("status") not in OVER
            ]
            goals = [
                {
                    "id": str(each["id"]),
                    "title": str(each.get("title") or each.get("statement") or each["id"]),
                    "status": str(each.get("status") or ""),
                    "link": page(ctx, f"/goals/{each['id']}"),
                }
                for each in own
            ]
            text = "\n".join(f"{each['title']} ({each['status']}): {each['link']}" for each in goals) or NO_GOALS
            return Said(text, {"goals": goals}, ended=f"listed {len(goals)}")

        return await run("list_goals", ctx, work, too_slow)

    async def create(caller: Caller, asked: Asked, ctx: Context) -> Said:
        wrong = misfit(asked)
        if wrong:
            return _refused(wrong)
        settings, defaults = await asyncio.gather(
            planner.ask(caller, "GET", "/v1/me/settings"), planner.ask(caller, "GET", "/v1/me/defaults")
        )
        saved = settings.get("planner") or {}
        new_goal = page(ctx, "/goals/new")
        if defaults.get("budget_policy") != "block":
            # Only a budget that stops work holds a goal made from a chat. Anything else is read as none.
            return _refused(ONLY_TRACKS.format(new=new_goal))
        saved_budget = budget_of(saved.get("max_usd")) if saved.get("max_usd") is not None else None
        named = budget_of(asked.max_usd) if asked.max_usd is not None else None
        if named is None and saved_budget is None:
            return _refused(NO_BUDGET)
        if named is not None and saved_budget is not None and named > saved_budget:
            over = OVER_SAVED.format(
                asked=display.money(named),
                saved=display.money(saved_budget),
                who=caller.who,
                settings=page(ctx, "/settings"),
            )
            return _refused(over)
        max_usd = named if named is not None else saved_budget
        assert max_usd is not None
        held = str(saved.get("autonomy") or ("full" if saved.get("auto_merge") else "standard"))
        lowered = asked.autonomy is None and held in MERGES_ITSELF
        autonomy = LEVELS[asked.autonomy.strip().lower()] if asked.autonomy else ("standard" if lowered else held)
        if autonomy not in LEVELS.values():
            autonomy = "standard"
        goal = goal_of(asked, saved, max_usd, autonomy)

        if connections is not None and not await connections.take_goal(caller.connection):
            return _refused(TEN_A_DAY.format(who=caller.who, new=new_goal))
        # From here the goal may exist whatever comes back, so nothing sends it a second time.
        asked.progress.sent = True
        try:
            made = await planner.ask(caller, "POST", "/v1/goals", json=goal)
        except remote.Refused as err:
            if err.status >= 500:
                # The planner failed part way: it may have saved the goal first.
                return _refused(MAY_EXIST, "no answer")
            asked.progress.sent = False
            if connections is not None:
                # The planner's refusal is what the app is told, whether or not the place came back.
                with contextlib.suppress(PlannerAway):
                    await connections.give_back_goal(caller.connection)
            raise
        except remote.Unreachable:
            return _refused(MAY_EXIST, "no answer")

        link = page(ctx, f"/goals/{made['id']}")
        title = str(made.get("title") or asked.title or asked.statement or made["id"])
        started = bool(goal["start"])
        facts = {
            "id": str(made["id"]),
            "title": title,
            "status": str(made.get("status") or ""),
            "link": link,
            "max_usd": goal["max_usd"],
            "autonomy": autonomy,
            "started": started,
            "said": [str(each) for each in made.get("said") or []],
        }
        lines = [
            MADE.format(title=title, budget=display.money(max_usd), level=LEVEL_NAMES[autonomy]),
            STARTED.format(link=link) if started else NOT_STARTED.format(title=title, link=link),
            *([LOWERED.format(saved=LEVEL_NAMES[held])] if lowered else []),
            *facts["said"],
        ]
        return Said("\n".join(lines), facts, ended=f"made goal {made['id']}")

    @server.tool(
        description=CREATE_GOAL,
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
        ),
    )
    async def create_goal(
        ctx: Context,
        start: Annotated[Start, Field(description=FIELDS["start"])],
        statement: Annotated[str | None, Field(description=FIELDS["statement"], max_length=4000)] = None,
        document: Annotated[dict[str, str] | None, Field(description=FIELDS["document"])] = None,
        issues: Annotated[list[str] | None, Field(description=FIELDS["issues"], max_length=500)] = None,
        label: Annotated[str | None, Field(description=FIELDS["label"], max_length=100)] = None,
        pull_request: Annotated[str | None, Field(description=FIELDS["pull_request"], max_length=300)] = None,
        repos: Annotated[list[str] | None, Field(description=FIELDS["repos"], max_length=50)] = None,
        tracker: Annotated[str | None, Field(description=FIELDS["tracker"], max_length=40)] = None,
        project: Annotated[str | None, Field(description=FIELDS["project"], max_length=100)] = None,
        title: Annotated[str | None, Field(description=FIELDS["title"], max_length=80)] = None,
        max_usd: Annotated[float | None, Field(description=FIELDS["max_usd"])] = None,
        autonomy: Annotated[str | None, Field(description=FIELDS["autonomy"], max_length=20)] = None,
        stop_after: Annotated[str | None, Field(description=FIELDS["stop_after"], max_length=20)] = None,
    ) -> CallToolResult:
        asked = Asked(
            start,
            statement,
            document,
            issues,
            label,
            pull_request,
            repos,
            tracker,
            project,
            title,
            max_usd,
            autonomy,
            stop_after,
        )

        def late() -> Said:
            return _refused(MAY_EXIST, "no answer") if asked.progress.sent else too_slow()

        return await run("create_goal", ctx, lambda caller: create(caller, asked, ctx), late)
