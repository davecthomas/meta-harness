"""The tool a connected AI app calls at `/mcp` to merge a task's pull request: `merge_pull_request`
(docs/specs/connect-apps.md, part 4).

It presses the console's Merge (`POST /v1/tasks/{task_id}/merge`), and only where `GET /v1/needs` offers the person that
Merge now, so it decides nothing about a task. A change that waits for an approval is read and approved in Muxxy. Muxxy
cannot tell a person's yes from an app's own decision, so an app merges only for a person who saved Assertive or YOLO for
new goals, where Muxxy merges with nobody asked (connect_tools.py `AsThePerson.may_use`).
"""

from __future__ import annotations

from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field

from meta_harness import remote
from meta_harness.edge import connect_tools
from meta_harness.edge.connect_mcp import Caller
from meta_harness.edge.connect_plans import FIELDS
from meta_harness.edge.connect_tools import NO_SUCH_GOAL, AsThePerson, Said, refused

MERGE_PULL_REQUEST = (
    "Merges the pull request of one task of one of the person's Muxxy goals. A merge can deploy the code. Call this "
    "only after the person has seen the pull request and clearly said to merge it. It works only where get_progress "
    "shows that the task needs the person to merge it. The person's saved mode for new goals must be Assertive or YOLO."
)

TASK = "The task's ref, as get_progress gives it."
NO_SUCH_TASK = "This goal has no task with this ref. Call get_progress to see its tasks."
NOT_ALLOWED = (
    "Apps merge only for a person whose saved mode for new goals is Assertive or YOLO. Merge this one in Muxxy: {link} "
    "To let apps merge, pick Assertive in Settings, under New goal defaults: {settings}"
)
NO_MERGE_OFFERED = "Muxxy offers no Merge for this task now. Call get_progress to see where it stands: {link}"
UNSURE = "The merge got no answer, so it may have been asked for. Call get_progress before trying again."


def add(server: MCPServer, planner: AsThePerson, tasks: AsThePerson, console: str) -> None:
    """Adds `merge_pull_request` to the `/mcp` server.

    tasks: the Task API, asked as the person.
    console: the console's address, for the links an answer holds; "" for the address the request came to.
    """
    hints = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=True)

    @server.tool(description=MERGE_PULL_REQUEST, annotations=hints)
    async def merge_pull_request(
        ctx: Context,
        goal: Annotated[str, Field(description=FIELDS["goal"])],
        task: Annotated[str, Field(description=TASK, max_length=200)],
    ) -> CallToolResult:
        sent = False

        async def work(caller: Caller) -> Said:
            nonlocal sent
            if await planner.own_goal(caller, goal) is None:
                return refused(NO_SUCH_GOAL)
            read = await planner.ask(caller, "GET", f"/v1/goals/{goal}/issues")
            rows: list[dict[str, Any]] = [*(read.get("issues") or []), *(read.get("own_tasks") or [])]
            # The task id comes from the goal's own rows, so an app cannot name another goal's task.
            row = next((each for each in rows if each["ref"] == task and each.get("task_id")), None)
            if row is None:
                return refused(NO_SUCH_TASK)
            link = connect_tools.page(console, ctx, f"/tasks/{row['task_id']}")
            if not await planner.may_use(caller, "full"):
                settings = connect_tools.page(console, ctx, "/settings#new-goal-defaults")
                return refused(NOT_ALLOWED.format(link=link, settings=settings))
            needs = (await planner.ask(caller, "GET", "/v1/needs"))["needs"]
            if not any(need["action"] == "merge" and need.get("task_id") == row["task_id"] for need in needs):
                return refused(NO_MERGE_OFFERED.format(link=link))
            sent = True
            try:
                await tasks.ask(caller, "POST", f"/v1/tasks/{row['task_id']}/merge", once=True)
            except remote.Unreachable:
                return refused(UNSURE, "no answer")
            return Said(
                f"Muxxy is merging {row.get('pr_url')}. Call get_progress to see how it ends. {link}",
                {"pull_request": row.get("pr_url"), "link": link},
                ended=f"asked to merge {row['task_id']}",
            )

        def late() -> Said:
            return refused(UNSURE, "no answer") if sent else connect_tools.too_slow()

        return await connect_tools.run("merge_pull_request", ctx, work, late)
