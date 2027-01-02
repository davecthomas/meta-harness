"""The activities: prepare builds the prompt, route picks the tier, run_harness runs one tier candidate.

route is the design's run service route activity (section 6.3). It sends the
task prompt to the ai-api-unified router in classify-only mode
(AiRouteClassifier, ai-api-unified 3.30.0), which picks a tier and returns
the tier's candidates. Each candidate is a harness profile and a model.

run_harness is the design's run service run activity, for one candidate. Its
Lease step starts the run's per-run sandbox: a Docker container of the
candidate's harness profile image, named after the run id
(meta_harness/run_service/sandbox.py). Its Start step sends POST /run to the harness server in
it, the Wait step follows GET /events until run_finished, and the Collect step
reads GET /usage, revokes the run grant and removes the container. pi runs in
the container, so the run keeps going when this worker dies, and the next
attempt finds the same container.

The workflow names the run id: the workflow id and the number of the
candidate it is trying. Every Temporal retry of run_harness for that
candidate sends the same POST /run, gets the run already in progress, and
reads its events from the last event id it heartbeated. It never starts pi a
second time.

Before POST /run, the activity asks the HTTP Gateway for a run grant: the
candidate's engine and model, the spend limit the workflow gave this run, and
an expiry. The harness server gets only the grant key. A worker that stops
mid-run leaves the grant live, because the run keeps going and the next
attempt re-attaches to it. That attempt asks for the grant again and gets a
new key for the same grant.

For a repo task, the Lease step first clones the task's repo into the run's
own workspace on this machine (meta_harness/code_hosts/github.py), and once a run
finishes, the publish activity commits pi's changes to a branch, pushes it
and opens the pull request. Code-host access stays on this machine: the
per-run sandbox holds no code-host token and no SSH key.

run_harness returns a result for every run that ended, finished or not, and
the workflow's Decide step reads its end reason. It raises only when it could
not follow the run to its end. When Temporal stops retrying it, the workflow
calls cleanup_run, which revokes the grant and removes the per-run sandbox.
"""

import asyncio
import contextlib
import hashlib
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from decimal import Decimal
from functools import partial
from pathlib import Path
from collections.abc import Awaitable, Callable, Collection, Mapping
from typing import Any, NoReturn

import httpx
from psycopg.types.json import Jsonb
from temporalio import activity
from temporalio.exceptions import ApplicationError

from meta_harness.events.types import HARNESS_EVENT_TYPES
from meta_harness import spend
from meta_harness import call_provenance, charter, db, display, outbound, outside, said
from meta_harness.said import capped
from meta_harness.outbound import findings as plain_lines
from meta_harness.outbound import rules as writing_rules
from meta_harness.run_service import (
    change_gate,
    disk_watch,
    earlier_rounds,
    owner_route,
    own_checks,
    base_failures,
    base_repair,
    checks_again,
    document_fix,
    events,
    harness_client,
    pr_summary,
    provenance,
    provenance_headers,
    repo_holder,
    merge_as,
    merge_credit,
    routing,
    run_files,
    run_grants,
    run_provenance,
    run_server,
    sandbox,
    security_review,
    summaries,
    writing,
)
from meta_harness import code_hosts
from meta_harness.config import skills as shipped_skills
from meta_harness.scheduler.client import SchedulerClient, Slot
from meta_harness.supervisor import failures
from meta_harness.run_service.base_activities import same_work
from meta_harness.run_service.prompt_activities import REVIEW_SKILL, loop_template
from meta_harness.planner.tracker import task_text
from meta_harness.tasks import kinds as task_kinds
from meta_harness.tasks.client import TaskApiError
from meta_harness.tasks import workflow_changes
from meta_harness import errors, prompts
from meta_harness import passes
from meta_harness import remote
from meta_harness import work
from meta_harness import clients
from meta_harness import issue_text
from meta_harness import overrides
from meta_harness.run_service.shared import (
    DOCUMENT_REVIEW_TITLE,
    DeliverRequest,
    INLINE_TEMPLATE,
    ChecksRequest,
    ChecksResult,
    FailedCheck,
    FollowUpsRequest,
    LoopPromptRequest,
    BaseHealth,
    BaseHealthRequest,
    BaseRepair,
    BaseRepairRequest,
    SecurityRequest,
    SecurityResult,
    SecurityVerdict,
    CommentRequest,
    MergeChecksRequest,
    MergeRequest,
    MergeResult,
    PostReviewRequest,
    ReviewPolicy,
    CleanupResult,
    HarnessRequest,
    HarnessResult,
    PreparedRun,
    PublishRequest,
    PublishResult,
    RouteRequest,
    RouteResult,
    RunTaskInput,
    StoppedCheck,
    ref_for,
)

REPO_TEMPLATE = "repo-task-v7"
# The coding prompt of the release before. A workflow that started under it keeps it in prepare's result, in its
# history, so a later first run of that workflow is still a coding run (workflows.adds_guidance).
REPO_TEMPLATES = ("repo-task-v6", REPO_TEMPLATE)
# A goal's planning task: the planner wrote what it asks; this wraps it with where the run is and what it may do.
PLAN_TEMPLATE = "plan-v1"
# A plan's adversarial review (planner/plan_review.py): a planning task whose pinned profile cannot draft issues.
PLAN_REVIEW_TEMPLATE = "plan-review-v1"
# A goal's document review (planner/document_review.py): a task of kind document_review.
DOCUMENT_REVIEW_TEMPLATE = "document-review-v1"
# The fix of a goal's document (planner/document_improve.py): a task of kind document_fix.
DOCUMENT_IMPROVE_TEMPLATE = "document-improve-v1"

# The grant outlives the run's own time limit by this much, so it never expires under a run still ending.
GRANT_GRACE_SECONDS = 300


@activity.defn
async def prepare(request: RunTaskInput) -> PreparedRun:
    """Uses the task text the caller gave, or builds the prompt from a versioned template file.

    A pinned task's pair is checked here, so a bad pin fails before any per-run sandbox starts.
    """
    info = activity.info()
    pinned, more = None, []
    if request.pin:
        try:
            # A pin may name several pairs: the first runs, and the next is tried when it cannot go on.
            all_pinned = routing.pinned_all(request.pin)
            if not all_pinned:
                raise ValueError("pin names no candidate")
        except (routing.CandidateError, ValueError) as err:
            raise ApplicationError(str(err), type="HarnessConfigError", non_retryable=True) from err
        owner = await _who_pays(request.task_id) or {}
        try:
            pinned, *more = routing.with_a_key(all_pinned, owner.get("providers"))
        except ValueError as err:
            raise ApplicationError(str(err), type="NoModelKey", non_retryable=True) from err
    if request.repo or request.ticket:
        prepared = replace(await _prepare_repo_task(request, pinned), pinned_more=more)
        return replace(prepared, on_muxxy=await asyncio.to_thread(change_gate.on_muxxy, prepared.repo))
    if request.task:
        activity.logger.info("prepare attempt %d: using the task text from the caller", info.attempt)
        return PreparedRun(template=INLINE_TEMPLATE, prompt=request.task.strip(), pinned=pinned, pinned_more=more)
    if not prompts.exists(request.template) or prompts.needs(request.template):
        raise ApplicationError(
            f"no prompt {request.template} that runs as it is: name one in config/prompts with no values to fill, "
            "or give the task's text",
            type="UnknownTemplate",
            non_retryable=True,
        )
    prompt = prompts.render(request.template).text
    activity.logger.info("prepare attempt %d: read the prompt %s", info.attempt, request.template)
    return PreparedRun(template=request.template, prompt=prompt, pinned=pinned, pinned_more=more)


async def _refused_files(task_id: str) -> list[str]:
    """The files the security reviews of the task refused, from what each found. Empty when none did, and when
    they cannot be read."""
    if not task_id:
        return []

    def read() -> list[str]:
        with db.session(autocommit=True) as conn:
            rows = conn.execute(
                "SELECT findings FROM tasks.security_review WHERE task_id = %s AND NOT passed", (task_id,)
            ).fetchall()
        return [str(f.get("path")) for (found,) in rows for f in found or [] if isinstance(f, dict) and f.get("path")]

    try:
        return await asyncio.to_thread(read)
    except Exception as err:  # noqa: BLE001 - a first run without them is the old first run
        activity.logger.warning(
            "the refused files of %s could not be read: %s", task_id, err, extra={"problem": "work"}
        )
        return []


async def _prepare_repo_task(request: RunTaskInput, pinned: Any) -> PreparedRun:
    """The repo-task prompt: the ticket's or the caller's task, the repo, the acceptance checks, and the repo's own
    checks, which the run leaves the whole suite to (own_checks.py)."""
    try:
        # A Task API task brings its own title and text, so no ticket is read.
        ticket = await code_hosts.of().read_ticket(request.ticket) if request.ticket and not request.title else None
        repo = request.repo or (ticket.repo if ticket else "")
        code_hosts.of().check_repo(repo)
    except code_hosts.CodeHostError as err:
        # A code host that did not answer is an outage, raised as the code host's error and named as the outside
        # system it is: raised as a wrong setting, its recorded cause read as a permanent configuration failure
        # and the task asked a person (failures.CAUSES). A refusal for good (no such repo, no access) is a setting.
        system = outside.classify(err)
        raise ApplicationError(
            outside.mark(str(err), system),
            type="CodeHostError" if system is not None else "HarnessConfigError",
            non_retryable=not err.retryable,
        ) from err
    if request.title:
        title, description, checks = request.title, request.task.strip() or request.title, request.checks
    elif ticket:
        title, description = ticket.title, ticket.body.strip() or prompts.render("ticket-no-description").text
        checks = ticket.checks or request.checks
    else:
        text = request.task.strip()
        if not text:
            raise ApplicationError("a repo task needs TASK or TICKET", type="HarnessConfigError", non_retryable=True)
        description, checks = text, request.checks
        title = _title_from(text)
    kind = request.task_kind
    if kind is None:
        kind = await _kind_before_kinds(request, pinned, title)
    if request.task_type == "plan" or kind in (task_kinds.PLAN_REVIEW, task_kinds.DOCUMENT_REVIEW):
        # A review reads a plan or a document and records findings, so it is not told to draft issues, and its
        # instructions are not shut out as data.
        name = {task_kinds.DOCUMENT_REVIEW: DOCUMENT_REVIEW_TEMPLATE, task_kinds.PLAN_REVIEW: PLAN_REVIEW_TEMPLATE}
        template = name.get(kind, PLAN_TEMPLATE)
        prompt = prompts.render(
            template, repo=repo, title=title, description=description, writing_rules=_closing()
        ).text
        said_kind = {DOCUMENT_REVIEW_TEMPLATE: "document review", PLAN_REVIEW_TEMPLATE: "plan review"}
        activity.logger.info("prepare: a %s task in %s", said_kind.get(template, "planning"), repo)
        return PreparedRun(
            template=template,
            prompt=prompt,
            pinned=pinned,
            repo=repo,
            title=title[:200],
            description=description,
        )
    if kind == task_kinds.DOCUMENT_FIX:
        # A document's fix: its instructions are the meta-harness's, and it edits the one file they name.
        prompt = prompts.render(
            DOCUMENT_IMPROVE_TEMPLATE,
            repo=repo,
            title=title,
            description=description,
            last_try=await asyncio.to_thread(
                earlier_rounds.read_last_try, events.client(), request.task_id, await _refused_files(request.task_id)
            ),
            writing_rules=_closing(),
        )
        activity.logger.info("prepare: a document fix in %s", repo)
        return PreparedRun(
            template=DOCUMENT_IMPROVE_TEMPLATE,
            prompt=prompt.text,
            pinned=pinned,
            repo=repo,
            ticket=ticket.ref if ticket else request.closes,
            title=title[:200],
            description=description,
            checks=list(checks),
        )
    own = await own_checks.names(repo)
    prompt = prompts.render(
        REPO_TEMPLATE,
        repo=repo,
        title=title,
        description=description,
        **own_checks.values(own_checks.TASK, repo, own, checks),
        paths=issue_text.paths_rule(description, "task"),
        last_try=await asyncio.to_thread(
            earlier_rounds.read_last_try, events.client(), request.task_id, await _refused_files(request.task_id)
        ),
        writing_rules=_closing(),
    )
    activity.logger.info(
        "prepare: a repo task in %s%s, %d acceptance checks, %d checks of the repo's own",
        repo,
        f" from ticket {ticket.ref}" if ticket else "",
        len(checks),
        len(own),
    )
    return PreparedRun(
        template=REPO_TEMPLATE,
        prompt=prompt.text,
        pinned=pinned,
        repo=repo,
        ticket=ticket.ref if ticket else request.closes,
        title=title[:200],
        description=description,
        checks=list(checks),
    )


async def _kind_before_kinds(request: RunTaskInput, pinned: Any, title: str) -> str:
    """The kind of a run whose workflow started before every task stored its kind, so its request carries none, by
    the tests used then (tests/test_compat.py LEGACY): a planning task pinned to a profile with no create_issue tool is
    a review, of the document when its title says so; a docs task whose fix's row names it is a document's fix
    (document_fix.path_of)."""
    if request.task_type == "plan":
        if pinned is None or "create_issue" in (pinned.profile.get("tools") or []):
            return ""
        return task_kinds.DOCUMENT_REVIEW if title.startswith(DOCUMENT_REVIEW_TITLE) else task_kinds.PLAN_REVIEW
    if request.task_type != "docs":
        return ""
    fixes = await asyncio.to_thread(document_fix.path_of, request.task_id, None, "", request.task_type)
    return task_kinds.DOCUMENT_FIX if fixes is not None else ""


def _title_from(text: str, limit: int = 72) -> str:
    """A pull request title from task text: the first sentence of its first line (said.sentences, so "e.g." ends
    none), cut at a word under the limit."""
    line = text.strip().splitlines()[0]
    first = next(iter(said.sentences(line)), line).strip().rstrip(".")
    if len(first) <= limit:
        return first
    return first[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "..."


@activity.defn
async def route(request: RouteRequest) -> RouteResult:
    """Asks the ai-api-unified router for the task's tier and the tier's candidates.

    The classifier call, when a classifier is configured, is the only model call
    this activity makes. No candidate is built or called.
    """
    options = {
        key: value for key, value in (("route_floor", request.floor), ("route_ceiling", request.ceiling)) if value
    }
    # The task's goal's owner may have picked their own models for a kind of task, and can run only models of
    # a provider they have a key for (docs/technical-design.md, "Users").
    owner = await _who_pays(request.task_id) or {}
    router = routing.router(owner.get("models") or None)
    config = router.config
    try:
        if owner.get("profile_id"):
            # The owner's keys pay for the router's classifiers too: the gateway runs them on their profile.
            routed = await owner_route.classify(
                owner_route.document(config), request.prompt, owner["profile_id"], options or None
            )
            tier, method, confidence, thinking = routed.tier, routed.method, routed.confidence, routed.thinking
            pairs, classifier, usd, config_id = (
                routed.candidates,
                routed.classifier,
                routed.classifier_usd,
                routed.config_id,
            )
        else:
            decision = await router.aclassify_route(request.prompt, provider_options=options or None)
            tier, method, confidence = str(decision.tier), decision.method, decision.confidence
            thinking = decision.thinking.value if decision.thinking is not None else None
            pairs = [(c.engine, c.model) for c in decision.candidates]
            classifier, usd, config_id = decision.classifier, str(decision.classifier_usd), decision.config_id
        candidates = [routing.candidate(engine, model) for engine, model in pairs]
        candidates = routing.with_a_key(candidates, owner.get("providers"), tier)
        # Where a run still going at its turn checkpoint steps up to, read from the same tiers: no second route.
        up, up_candidates, up_thinking = routing.above(config, tier, owner.get("providers"))
    except owner_route.RouteError as err:
        if err.retryable:
            outside.gave_up("model_gateway", str(err))
        raise ApplicationError(str(err), type="GatewayRouteError", non_retryable=not err.retryable) from err
    except ValueError as err:
        # An unknown tier in a hint, or a candidate the worker's startup check would have refused.
        raise ApplicationError(str(err), type="HarnessConfigError", non_retryable=True) from err
    activity.logger.info(
        "route: tier %s (%s%s, by %s%s), %d candidates, classifier $%s",
        tier,
        method,
        f", confidence {confidence:.2f}" if confidence is not None else "",
        classifier or "no classifier",
        ", on the owner's keys" if owner.get("profile_id") else "",
        len(candidates),
        usd,
    )
    return RouteResult(
        tier=tier,
        method=method,
        confidence=confidence,
        # The tier's thinking level. Every turn of the tier's runs asks the HTTP Gateway for it.
        thinking=thinking,
        candidates=candidates,
        tiers=[t.name for t in config.tiers],
        on_exhausted=config.on_exhausted,
        classifier_usd=usd,
        config_id=config_id,
        classifier=classifier,
        above=up,
        above_candidates=up_candidates,
        above_thinking=up_thinking,
    )


# How often a run says it is alive while it clones the repo and starts its sandbox, before it has events to follow.
# Well inside the activity's heartbeat timeout, so a slow clone is not taken for a dead worker and started twice.
SETUP_HEARTBEAT_SECONDS = 3.0


async def _beating(progress: dict[str, Any], work: Awaitable[Any]) -> Any:
    """Awaits work, heartbeating as it starts and then meanwhile. The clone and the sandbox start can each take longer
    than the activity's heartbeat timeout, and so can several short waits in a row. A second attempt started over a live
    first one removes its clone."""

    async def beat() -> None:
        while True:
            await asyncio.sleep(SETUP_HEARTBEAT_SECONDS)
            activity.heartbeat(progress)

    activity.heartbeat(progress)
    beating = passes.once("activity heartbeat", beat())
    try:
        return await work
    finally:
        beating.cancel()


@activity.defn
async def run_harness(request: HarnessRequest) -> HarnessResult:
    """Starts or re-attaches to the run on the harness server and follows it to the end."""
    info = activity.info()
    run_id = request.run_id
    tag = f"[{run_id} attempt {info.attempt}]"
    progress = _progress_from(info.heartbeat_details)
    activity.logger.info(
        "run_harness attempt %d started for %s on %s, heartbeat timeout %ss",
        info.attempt,
        run_id,
        request.candidate.label,
        int(info.heartbeat_timeout.total_seconds()) if info.heartbeat_timeout else 0,
    )
    if not run_grants.gateway_key():
        raise ApplicationError(
            "set GATEWAY_API_KEY in the worker's environment", type="HarnessConfigError", non_retryable=True
        )

    ref = ref_for(info.workflow_id)
    image = str(request.candidate.profile["image"])
    # An earlier attempt saw why the run must stop: no server that lost the run may start it again.
    await _end_stopped(tag, request, ref, progress)
    if progress.get("finished"):
        return await _go_on_from_end(tag, request, ref, image, progress)
    if request.repo:
        # A conflict fix's clean merge is a commit the meta-harness makes, so it says where it came from.
        signed = provenance.Provenance(
            provenance.COMMIT, task=request.task_id, run=run_id, model=request.candidate.label
        )
        await _beating(
            progress,
            _clone(
                tag,
                request.repo,
                sandbox.workspace_for(ref, run_id),
                sandbox.git_dir_for(ref, run_id),
                request.branch,
                request.merge_base,
                provenance.commit_message(f"Merge origin/{request.merge_base}", signed) if request.merge_base else "",
                (sandbox.git_dir_for(ref, request.from_run), await _branch_of(ref, request.from_run))
                if request.from_run
                else None,
            ),
        )
        if request.task_id and not request.branch and not request.from_run:
            # The fix of a document Muxxy read from an epic, an issue or an upload adds it as a file: its first commit
            # holds the document as Muxxy read it, the task's seed, made here by the control plane
            # (run_service/document_fix.py).
            try:
                await _beating(
                    progress,
                    document_fix.add_first(
                        request.task_id,
                        run_id,
                        sandbox.workspace_for(ref, run_id),
                        sandbox.git_dir_for(ref, run_id),
                        request.task_kind,
                        request.only_path,
                        request.task_type,
                    ),
                )
            except code_hosts.CodeHostError as err:
                raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err
            except TaskApiError as err:
                # The task's seed could not be read: the activity's retry reads it again. A 404 too, which a tasks
                # service from before the seed's own read answers while a rollback runs it beside this worker: a
                # later try reaches the one the rollback puts back.
                raise ApplicationError(f"could not read task {request.task_id}: {err}", type="TaskApiError") from err
    for read in request.reads:
        # A repo the run reads besides its own, at its default branch, under the same access as the run's own.
        name = code_hosts.checkout_name(read)
        if name is None:
            # The Task API refuses such a name. One that got past it never becomes a path on this machine.
            raise ApplicationError(
                f"the task reads {read!r}, which is not a repo. Name it as owner/name, or as the path of a local "
                "bare repo, and retry the task",
                type="HarnessConfigError",
                non_retryable=True,
            )
        await _beating(
            progress,
            _clone(
                tag,
                read,
                sandbox.reads_dir_for(ref, run_id) / name,
                sandbox.reads_git_dir_for(ref, run_id) / name,
            ),
        )
    profile = request.candidate.profile
    # Disk per run and Database beside every run, read once, as the run takes its lease, and kept in its progress:
    # a sysadmin's save during the run changes neither, and a retried attempt keeps what the first one read.
    if "disk_limit_gb" not in progress or "sandbox_services" not in progress:
        from meta_harness.config import advanced

        progress["disk_limit_gb"] = await asyncio.to_thread(disk_watch.limit_gb)
        progress["sandbox_services"] = await asyncio.to_thread(advanced.value, "sandbox_services")
    services = sandbox.services_for(profile, bool(progress["sandbox_services"]))
    box = await _beating(
        progress,
        _lease(tag, run_id, ref, image, sandbox.Resources.from_profile(profile), services, task_id=request.task_id),
    )
    # Only a run an earlier attempt started on the server has its guidance. A box that attempt leased and then
    # failed to start a run on still needs it.
    # Each slow step heartbeats: seven runs re-attaching at once pushed these past the timeout (2026-12-10).
    told = ""
    if (box.created or not progress.get("started")) and request.repo and request.guidance:
        told = await _beating(progress, _guidance(tag, request, ref))
    try:
        grant_key = await _beating(progress, _issue_grant(tag, request, info.workflow_id))
        if not progress.get("started"):
            # A sandbox that was there already may hold the server that ran the run before.
            keep = _keep_start if box.created else partial(_keep_start, same_server=True)
            await _beating(progress, keep(tag, request, ref, int(progress["disk_limit_gb"])))
        async with harness_client.client(box) as client:
            reattached = await _start_or_reattach(client, tag, request, grant_key, progress, box.url, told)
            if reattached is False and (progress.get("started") or not box.created):
                await _go_again(tag, request, ref, progress)
            progress["started"] = True
            activity.heartbeat(progress)
            heartbeats = 1
            # Watches the services the run was given. When one stops, the run is stopped: its agent is not
            # told its database is gone, and went on paying for turns against nothing (2026-11-29).
            # A run's own watches, in the worker, which runs one copy and never bids to lead.
            # Each keeps what it saw before it asks for the stop: the run's last event can be read before the answer.
            on = await run_server.sandboxes(run_id)
            watching = passes.awaited(
                "service watch",
                _watch_services(client, tag, run_id, services, partial(_keep_cause, progress, SERVICE_LOST), on),
                everywhere=True,
            )
            disk = passes.awaited(
                "disk watch",
                disk_watch.watch(
                    client,
                    tag,
                    run_id,
                    ref,
                    int(progress["disk_limit_gb"]),
                    partial(_keep_cause, progress, disk_watch.DISK_LIMIT),
                    on,
                ),
                everywhere=True,
            )
            try:
                async for event in harness_client.events_after(client, progress["last_event_id"]):
                    progress["last_event_id"] = event["id"]
                    if event["run_id"] == run_id:
                        _record(progress, event)
                        if request.task_id:
                            _forward(request.task_id, event)
                        line = harness_client.describe(event)
                        if line:
                            print(f"{tag} #{event['id']} {line}", flush=True)
                        if event["type"] == "run_finished":
                            # With its place in the stream: the next attempt would wait after it for no event.
                            progress["finished"] = event
                    activity.heartbeat(progress)
                    heartbeats += 1
                    if progress.get("finished"):
                        break
            except asyncio.CancelledError:
                if await _on_cancel(client, tag):
                    await _end_stopped(tag, request, ref, progress)
                    await _keep_end(tag, run_id, progress)
                    await _close(tag, request, ref, progress)
                raise
            except (remote.Unreachable, remote.Refused) as err:
                # A run that Muxxy stopped ends for what the watch saw, whether or not its last event was read.
                if not progress.get("stopped_for"):
                    raise ApplicationError(
                        f"lost the harness server's event stream: {err}", type="HarnessUnavailable"
                    ) from err
            finally:
                watching.cancel()
                disk.cancel()
            for cause, watched in ((disk_watch.DISK_LIMIT, disk), (SERVICE_LOST, watching)):
                if watched.done() and not watched.cancelled() and watched.result():
                    _keep_cause(progress, cause, watched.result())
            await _end_stopped(tag, request, ref, progress)
            if not progress.get("finished"):
                raise ApplicationError("the event stream ended before run_finished", type="HarnessUnavailable")
            await _bring_files_back(tag, request, ref, progress)
            await _keep_end(tag, run_id, progress, progress["finished"])
            usage = await _beating(progress, _usage(client, info, progress["finished"]))
            record = await _beating(progress, summaries.fetch(client, run_id))
    except ApplicationError as err:
        # On its last try too: nothing after this one knows how many turns the run finished. It may be going still.
        if err.non_retryable or _last_try(info):
            await _keep_end(tag, run_id, progress, going=not err.non_retryable)
        # No later attempt will re-attach, so nothing needs the per-run sandbox or the grant.
        if err.non_retryable:
            await _close(tag, request, ref, progress)
        raise

    activity.logger.info("run_harness attempt %d: run %s ended, %d heartbeats sent", info.attempt, run_id, heartbeats)
    return await _result(tag, request, ref, progress, usage, record, reattached)


async def _go_on_from_end(
    tag: str, request: HarnessRequest, ref: str, image: str, progress: dict[str, Any]
) -> HarnessResult:
    """The result of a run whose last event an earlier attempt read, and which then could not read the rest. The event
    is in this one's progress, so no agent starts and no event is waited for. A harness server that is gone leaves what
    the event says of the run, without the server's record of it."""
    run_id, finished = request.run_id, progress["finished"]
    print(f"{tag} run {run_id} had ended at event {finished['id']}. Going on from there", flush=True)
    await _bring_files_back(tag, request, ref, progress)
    await _keep_end(tag, run_id, progress, finished)
    profile = request.candidate.profile
    services = sandbox.services_for(profile, bool(progress.get("sandbox_services")))
    resources = sandbox.Resources.from_profile(profile)
    record: dict[str, Any] | None = None
    try:
        box = await _beating(progress, _lease(tag, run_id, ref, image, resources, services, task_id=request.task_id))
    except ApplicationError:
        usage = finished["data"].get("usage")
        if not isinstance(usage, dict):
            raise
    else:
        async with harness_client.client(box) as client:
            usage = await _beating(progress, _usage(client, activity.info(), finished))
            record = await _beating(progress, summaries.fetch(client, run_id))
    return await _result(tag, request, ref, progress, usage, record, reattached=True)


async def _usage(client: remote.Remote, info: activity.Info, finished: dict[str, Any]) -> dict[str, Any]:
    """What the run used, from its harness server, or from its last event, which says the same, when the server does not
    know the run or does not answer on the last try."""
    try:
        return await client.get("/usage", params={"run_id": finished["run_id"]})
    except errors.OutsideError as err:
        told = finished["data"].get("usage")
        if isinstance(told, dict) and (isinstance(err, remote.Refused) or _last_try(info)):
            return told
        raise


async def _result(
    tag: str,
    request: HarnessRequest,
    ref: str,
    progress: dict[str, Any],
    usage: dict[str, Any],
    record: dict[str, Any] | None,
    reattached: bool,
) -> HarnessResult:
    """What a run that ended comes to, once its grant and its sandbox are gone. usage and record: what its harness server
    said of it."""
    info, run_id = activity.info(), request.run_id
    # The run has ended, so its grant key and its per-run sandbox have nothing left to do. Each wait heartbeats: past
    # the timeout, Temporal would start this finished run again.
    grant_spent = await _beating(progress, _revoke_grant(tag, request.grant_id))
    await _beating(progress, _release(tag, run_id, ref))
    data = progress["finished"]["data"]
    answer, source = summaries.choose(progress["answer"], record, progress["files_changed"])
    if source == "recorded":
        activity.logger.info("run_harness: run %s left no usable summary, so one is written from its record", run_id)
    elif source == "none":
        activity.logger.info("run_harness: run %s left no usable summary, and no record to write one from", run_id)
    activity.logger.info(
        "run_harness attempt %d: run %s ended %s (%s), returning the result to Temporal",
        info.attempt,
        run_id,
        data["status"],
        data["end_reason"],
    )
    return HarnessResult(
        attempt=info.attempt,
        run_id=run_id,
        status=data["status"],
        end_reason=data["end_reason"],
        reattached=reattached,
        turns=data["turns"],
        failed_calls=usage["failed_calls"],
        tokens_in=usage["input_tokens"],
        tokens_out=usage["output_tokens"],
        usd=usage["usd"],
        files_changed=progress["files_changed"],
        answer=answer,
        answer_source=source,
        spend_limit_usd=request.spend_limit_usd,
        grant_spent_usd=grant_spent,
        error=data.get("error"),
        review=data.get("review"),
        blocked=data.get("blocked"),
        needs_work=data.get("needs_work"),
        plan=[dict(step) for step in (record or {}).get("plan") or [] if isinstance(step, dict)],
    )


def _keep_cause(progress: dict[str, Any], cause: str, why: str) -> None:
    """Keeps why Muxxy stops the run (DISK_LIMIT or SERVICE_LOST) in its progress, and heartbeats it, so this attempt or
    the next ends the run for that. The first cause seen stays, but for a full disk, which replaces a lost service: its
    folders must go, and no other model starts."""
    kept = progress.get("stopped_for")
    if not kept or (cause == disk_watch.DISK_LIMIT and kept["cause"] != cause):
        progress["stopped_for"] = {"cause": cause, "why": why}
        activity.heartbeat(progress)


async def _end_stopped(tag: str, request: HarnessRequest, ref: str, progress: dict[str, Any]) -> None:
    """Ends a run that Muxxy stopped (_keep_cause) with that cause. Does nothing for any other run, nor for one whose
    last event says it had finished by itself before the stop reached it: its work is done and paid for.

    Raises:
        ApplicationError: The run was stopped. It is not tried again, and its grant and its sandbox are gone.
    """
    stopped, finished = progress.get("stopped_for"), progress.get("finished")
    if not stopped or (finished and finished["data"]["status"] == "FINISHED"):
        return
    await _end_for_cause(tag, request, ref, progress)


async def _end_for_cause(tag: str, request: HarnessRequest, ref: str, progress: dict[str, Any]) -> NoReturn:
    """Ends a run with the cause it was stopped for, whatever its last event says.

    Raises:
        ApplicationError: As _end_stopped. Or its files did not come back from its server, so the next try ends it.
    """
    run_id = request.run_id
    if progress["stopped_for"]["cause"] == disk_watch.DISK_LIMIT:
        # They are what filled the disk, so they go where they are.
        progress["files_back"] = True
    try:
        await _bring_files_back(tag, request, ref, progress)
    except ApplicationError as err:
        # Files that never can come do not hide why the run was stopped.
        if err.type != "CodeHostError":
            raise
    await _keep_end(tag, run_id, progress, progress.get("finished"))
    await _beating(progress, _revoke_grant(tag, request.grant_id))
    await _beating(progress, _release(tag, run_id, ref))
    # Read now: the disk watch can see a full disk while a canceled run is closed.
    cause, why = progress["stopped_for"]["cause"], progress["stopped_for"]["why"]
    if cause == disk_watch.DISK_LIMIT:
        raise _over_disk(tag, ref, run_id, why)
    _service_lost(request.task_id, run_id, why)
    # Not tried again as it is: the next candidate gets a sandbox and services of its own.
    raise ApplicationError(
        f"the run was stopped because {why}. Its task sandbox is removed, and the task's next model "
        "starts in a new one",
        type=SERVICE_LOST,
        non_retryable=True,
    )


def _over_disk(tag: str, ref: str, run_id: str, why: str) -> ApplicationError:
    """Deletes the folders of a run over its disk limit, so the disk is free again, and gives the error it ends with. Its
    folder on another server went with its sandbox (_release)."""
    freed = disk_watch.free(ref, run_id)
    print(f"{tag} {why}. Removed its container and {freed} bytes of its folders", flush=True)
    return ApplicationError(
        f"Muxxy stopped the run because {why}. It removed the run's task sandbox and folders and starts "
        "no other model. Make the task write less. A sysadmin can raise Disk per run",
        type=disk_watch.DISK_LIMIT,
        non_retryable=True,
    )


async def _bring_files_back(tag: str, request: HarnessRequest, ref: str, progress: dict[str, Any]) -> None:
    """Puts what a run on another server changed into its workspace here, before anything of the run goes: publish reads
    it here, and nothing brings it back once the sandbox is removed. Done once. A run on this server has its files here.

    Raises:
        ApplicationError: They did not come, so the run is not finished: HarnessUnavailable, tried again on the same
            sandbox. CodeHostError when they never can come, and DiskLimit, with the run ended, when they are too many.
    """
    if progress.get("files_back"):
        return
    try:
        here = (await run_server.sandboxes(request.run_id, must_know=True)).here
    except run_server.ServerUnknown as err:
        raise ApplicationError(str(err), type="HarnessUnavailable") from err
    if here:
        return
    try:
        came = await _beating(progress, _files_back(tag, request.run_id, ref, int(progress["disk_limit_gb"])))
    except run_files.OverLimit as err:
        _keep_cause(progress, disk_watch.DISK_LIMIT, str(err))
        await _end_for_cause(tag, request, ref, progress)
    except ApplicationError as err:
        progress["files_back"] = err.non_retryable
        raise
    if not came:
        raise ApplicationError("the server the run was on holds none of its files", type="HarnessUnavailable")
    progress["files_back"] = True
    activity.heartbeat(progress)


async def _files_back(tag: str, run_id: str, ref: str, gb: int) -> bool:
    """_bring_files_back's own call, and cleanup_run's. gb: the run's disk limit. False when the run's server holds no
    files of it.

    Raises:
        ApplicationError: They did not come.
        OverLimit: They hold more than the limit.
    """
    try:
        came = await (await run_server.sandboxes(run_id)).bring_back(run_id, ref, gb * disk_watch.GB)
    except code_hosts.CodeHostError as err:
        raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err
    except sandbox.SandboxError as err:
        raise ApplicationError(
            f"the run's files did not come back from its server: {err}", type="HarnessUnavailable"
        ) from err
    if came:
        print(f"{tag} the run's files came back into {sandbox.workspace_for(ref, run_id)}", flush=True)
    return came


# How fast a run's files come back from an added server, in bytes per second: what its 150 GB disk reads
# (costs/scale.py ADDED_DISK_GB), which is slower than the network and the main server's disk.
FILES_BACK_SPEED = 40_000_000
# The longest cleanup_run waits for them, whatever the limit. The rest of its time (workflows.CLEANUP_RUN_TIMEOUT) is for
# the grant and the sandbox.
FILES_BACK_MOST = 480.0


def files_back_seconds(gb: int) -> float:
    """How long cleanup_run waits for a run's files: a minute for the server to answer, and as long as files up to the
    run's disk limit, gb, take at FILES_BACK_SPEED. A shorter wait lost the work of a run whose workspace was large."""
    return min(60 + gb * disk_watch.GB / FILES_BACK_SPEED, FILES_BACK_MOST)


async def _files_back_for_cleanup(tag: str, run_id: str, ref: str) -> None:
    """_files_back for a run on another server that ended with no result. Files that never can come, and those that did
    not come on the last try, are logged as lost: the run's grant and sandbox still have to go.

    Which server the run is on has to be known, until the last try: then a run this process never met is taken to be
    here (run_server.of), so that its grant and sandbox go.

    Raises:
        ApplicationError: They did not come, or the run's server is not known, and cleanup_run is tried again.
    """
    seconds = 0.0
    try:
        if (await run_server.sandboxes(run_id, must_know=not _last_try(activity.info()))).here:
            return
        gb = await asyncio.to_thread(disk_watch.limit_gb)
        seconds = files_back_seconds(gb)
        await asyncio.wait_for(_files_back(tag, run_id, ref, gb), timeout=seconds)
    except (ApplicationError, run_files.OverLimit, run_server.ServerUnknown, TimeoutError) as err:
        why = str(err) or f"they did not come within {display.number(round(seconds))} seconds"
        if isinstance(err, run_files.OverLimit) or (isinstance(err, ApplicationError) and err.non_retryable):
            activity.logger.error(
                "%s what run %s changed cannot come back from its server, so it is lost: %s",
                tag,
                run_id,
                why,
                extra={"problem": "work"},
            )
        elif _last_try(activity.info()):
            activity.logger.error(
                "%s the server of run %s did not send what the run changed, so it is lost: %s",
                tag,
                run_id,
                why,
                extra={"problem": "outside"},
            )
        else:
            raise ApplicationError(why, type="HarnessUnavailable") from err


async def _close(tag: str, request: HarnessRequest, ref: str, progress: dict[str, Any]) -> None:
    """Closes a run that ends with no result: its grant and its sandbox go. On another server its files come back first.
    When they do not come now, the sandbox stays, and cleanup_run asks for them again before it removes it."""
    try:
        await _bring_files_back(tag, request, ref, progress)
    except ApplicationError as err:
        if not err.non_retryable:
            activity.logger.warning(
                "%s keeps the task sandbox of run %s for its cleanup, which asks for its files again: %s",
                tag,
                request.run_id,
                err,
                extra={"problem": "outside"},
            )
            await _beating(progress, _revoke_grant(tag, request.grant_id))
            return
    await _beating(progress, _revoke_grant(tag, request.grant_id))
    await _beating(progress, _release(tag, request.run_id, ref))


@activity.defn
async def publish(request: PublishRequest) -> PublishResult:
    """Commits pi's changes to the branch mh/<REF>, pushes it, and opens the pull request.

    Returns an empty pr_url when pi changed nothing.
    """
    await repo_holder.check(request.goal_id, request.task_id, request.repo, repo_holder.PUSHED)
    ref = ref_for(activity.info().workflow_id)
    workspace = sandbox.workspace_for(ref, request.run_id)
    signed = _signed(request)
    # The summary the description was written with, once a pull request is opened, to record its source.
    opened: list[pr_summary.Section] = []

    async def body(files: list[str]) -> str:
        """The description, written once a pull request is to be opened: the run's summary goes through the
        writing pass, or a fallback from the branch's files stands in for one the run did not leave, and the
        lines the meta-harness adds around it stay as they are. The whole description carries the provenance."""
        part = await _summary_section(request, files)
        opened.append(part)
        return await _sealed(_pr_body(request, part), signed=signed)

    async def headers(created: list[str]) -> list[str]:
        """The provenance header on the files the run created, when the task's goal, else the configuration,
        wants one."""
        if not provenance_headers.wanted(request.repo, await _goal_provenance(request.goal_id)):
            return []
        context = provenance_headers.Context(
            run_id=request.run_id,
            candidate=request.candidate,
            task_id=request.task_id,
            goal_id=request.goal_id,
            repo=request.repo,
        )
        return await asyncio.to_thread(provenance_headers.apply, workspace, created, context)

    async def approved(change: code_hosts.WorkflowChange) -> bool:
        """Whether a person approved exactly this change, or, at a level that asks nobody, a security review
        passed it. The change is kept to be read when not. On Muxxy's own repo the person is a sysadmin, and a review
        stands in for them on a Muxxy dev's change only while the sysadmin's YOLO does (leaves_it_to_review)."""
        if len(change.diff) > workflow_changes.MAX_DIFF_CHARS:
            raise code_hosts.CodeHostError(
                f"the change to {', '.join(change.files)} is too long for a person to approve "
                f"({display.number(len(change.diff))} characters, and the most is "
                f"{display.number(workflow_changes.MAX_DIFF_CHARS)}). Nothing was pushed. Split the issue, or make the "
                "change by hand",
                retryable=False,
            )

        def ask() -> bool:
            with db.session(autocommit=True) as conn:
                if who := workflow_changes.approver(conn, request.task_id, change.digest):
                    if change_gate.may_approve_workflow(conn, request.repo, who):
                        return True
                    workflow_changes.withdraw(conn, request.task_id, change.digest)
                workflow_changes.keep(conn, request.task_id, change.digest, request.run_id, change.files, change.diff)
                return False

        return await asyncio.to_thread(ask) or await review_passed(request.task_id, request.goal_id, change.digest)

    # The commit's subject is the pull request's title as posted: the same words, and nothing in it that
    # closes an issue or names a person by itself.
    titled = run_provenance.titled(request.title, request.provenance, request.repo, request.ticket)
    title = await _sealed(titled, outbound.TITLE)
    message = _commit_message(request, str(title))
    try:
        published = await code_hosts.of().publish(
            repo=request.repo,
            workspace=workspace,
            git_dir=sandbox.git_dir_for(ref, request.run_id),
            branch=request.branch or await _task_branch(request, ref),
            title=title,
            body=body,
            commit_message=message,
            pr_record=sandbox.task_dir_for(ref) / "pull-request.md",
            headers=headers,
            approved=approved if request.can_wait and request.task_id else None,
        )
    except code_hosts.ApprovalNeeded as err:
        return PublishResult(
            branch=err.branch,
            base=err.base,
            commit="",
            files=err.change.files,
            pr_url="",
            created=False,
            approval=err.change.digest,
        )
    except code_hosts.CodeHostError as err:
        raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err
    if published is not None and published.stamped:
        _record_provenance(request, published.stamped)
    if published is None:
        print(f"[{request.run_id} publish] pi changed nothing in {workspace}, so there is no pull request", flush=True)
        return PublishResult(branch="", base="", commit="", files=[], pr_url="", created=False)
    await asyncio.to_thread(change_gate.keep_push, request.task_id, request.repo, published.commit, published.before)
    await _record_creation(request, published)
    if published.created and opened:
        _record_summary(request, published.pr_url, opened[-1])
    elif not published.created and not request.fix_round:
        # A retry after an attempt that opened the pull request and then failed (adding its label, or recording
        # this event) finds it open: the summary is read back from the description that attempt posted.
        posted = await _posted_summary(request, published, sandbox.task_dir_for(ref) / "pull-request.md")
        if posted:
            _record_summary(request, published.pr_url, posted)
    if request.fix_round and not published.created:
        # The fix run was asked to say in its summary why it changed what it did; the review reads it here. A fix
        # run that left none usable gets the fallback, so the round still shows in the description.
        part = await _summary_section(request, published.files)
        heading = f"Fix round {request.fix_round} ({request.run_id})"
        try:
            description = await code_hosts.of().add_to_description(
                request.repo,
                published.pr_url,
                heading,
                await _sealed(part.text, signed=signed),
                sandbox.task_dir_for(ref) / "pull-request.md",
            )
        except code_hosts.CodeHostError as err:
            raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err
        # A retry adds nothing when an earlier attempt added the round's section, and its writing pass may have
        # rewritten the summary differently, so what is recorded is the section the description holds. Its source
        # is the one this request gives, which every attempt shares, not a guess from the text's first words.
        posted = pr_summary.posted_round(description or "", heading, part)
        _record_summary(request, published.pr_url, posted or part, published.commit)
    if request.fix_round and request.provenance and not published.created:
        # The description's Run section names the run that opened the pull request; each fix run pushed to it adds
        # its own provenance under a heading named for the run, so a retry of the activity adds it once.
        try:
            await code_hosts.of().add_to_description(
                request.repo,
                published.pr_url,
                _fix_provenance_heading(request),
                await _sealed("\n".join(_run_lines(request))),
                sandbox.task_dir_for(ref) / "pull-request.md",
            )
        except code_hosts.CodeHostError as err:
            raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err
    print(
        f"[{request.run_id} publish] {', '.join(published.files)} on branch {published.branch} at "
        f"{published.commit[:12]}, pull request {'opened' if published.created else 'already open'}: {published.pr_url}",
        flush=True,
    )
    return PublishResult(
        branch=published.branch,
        base=published.base,
        commit=published.commit,
        files=published.files,
        pr_url=published.pr_url,
        created=published.created,
        provenance=provenance.payload(signed),
    )


async def _goal_provenance(goal_id: str) -> bool | None:
    """The goal's provenance setting: True or False when it set one, None to leave it to the configuration. A
    planner that cannot be read leaves it to the configuration too, so a header never stops a publish."""
    if not goal_id:
        return None
    if not clients.has_key():
        activity.logger.warning(
            "publish: MH_SERVICE_KEY is not set, so goal %s's provenance setting is not read; the configuration "
            "decides",
            goal_id,
            # A setting only the sysadmin can make (docs/technical-design.md).
            extra={"problem": "setup", "fix_at": "environment:MH_SERVICE_KEY"},
        )
        return None
    try:
        goal = await asyncio.to_thread(lambda: clients.planner().get(goal_id))
    except Exception as err:  # noqa: BLE001 - the configuration decides when the planner does not answer
        activity.logger.error(
            "publish: could not read goal %s's provenance setting from the planner: %s",
            goal_id,
            err,
            extra={"problem": "outside"},
        )
        return None
    choice = goal.get("provenance")
    return choice if isinstance(choice, bool) else None


# The most file paths a provenance_added event lists; its count says how many there were.
PROVENANCE_LISTED = 200


def _record_provenance(request: PublishRequest, stamped: list[str]) -> None:
    """Records on the task which of the files its run created carry a provenance header, once per run."""
    print(f"[{request.run_id} publish] provenance header on {len(stamped)} new files", flush=True)
    if not request.task_id:
        return
    events.emit(
        "provenance_added",
        {"run_id": request.run_id, "count": len(stamped), "files": stamped[:PROVENANCE_LISTED]},
        task_id=request.task_id,
        run_id=request.run_id,
        event_id=events.stable_id(request.task_id, "provenance_added", request.run_id),
    )


def _signed_fields(request: PublishRequest) -> dict[str, Any]:
    """What a publish's description and commit name: its goal, task, run and model, and a fix run's round."""
    return {
        "goal": (request.provenance or {}).get("goal_id") or "",
        "task": request.task_id,
        "run": request.run_id,
        "model": request.candidate,
        "round": request.fix_round or None,
    }


def _signed(request: PublishRequest) -> provenance.Provenance:
    """The provenance of a pull request's description, or of the fix round's section a fix run adds to it."""
    return provenance.Provenance(provenance.PULL_REQUEST, **_signed_fields(request))


# What a post says in place of a text a stage of the outbound pipeline stopped: a credential redaction that
# failed. The writing pass leaves out no sentence of a text for GitHub, which engineers read (outbound.Context.audience).
WITHHELD = "Muxxy left this text out: a check before posting stopped it. The service's log says which check and why."


async def _paid_for(task_id: str, repo: str) -> work.Work:
    """Who the model calls over a post's texts are for: the keys of the task's goal's owner pay for them. With nobody
    named they were paid for with the deployment's keys, whoever the work was for. repo: the post's, which the calls
    name to the gateway."""
    from meta_harness import user_keys

    pays = await _who_pays(task_id)
    owner = str((pays or {}).get("owner") or "")
    if owner:
        user_keys.told(owner, (pays or {}).get("profile_id"), (pays or {}).get("job_profiles"))
    return work.current().paid_by(owner or None).about(repo).on(task_id=task_id)


async def _ready(kind: str, text: str, where: outbound.Context) -> outbound.Checked:
    """One text of a post of this kind after the outbound pipeline. One a stage stops (outbound.Blocked) is left out,
    and the post goes on with a sentence saying so: a withheld review summary once stopped the review loop, and 26
    tasks ended unresolved for it in a week (2026-12-04)."""
    try:
        return await outbound.prepare(text, where)
    except outbound.Blocked as err:
        activity.logger.warning("a %s text was left out of its post: %s", kind, err, extra={"problem": "work"})
        return await outbound.prepare(WITHHELD, outbound.Context(where.destination, where.kind, outbound.FIXED))


def _record_pass(
    kind: str,
    task_id: str,
    texts: list[str],
    checked: list[outbound.Checked],
    outcomes: list[writing.Outcome | None],
    **extra: Any,
) -> None:
    """Records on the task, as `writing_checked`, what the writing pass found and changed in a post's texts, once for
    the same texts however often the activity is retried. texts: as they were written. checked: as they are posted."""
    payload = writing.record(kind, outcomes, **extra)
    if not payload or not task_id:
        return
    if redacted := outbound.redactions(checked):
        payload["redacted"] = redacted
    key = hashlib.sha256("\x00".join(texts).encode()).hexdigest()[:16]
    events.emit(
        "writing_checked", payload, task_id=task_id, event_id=events.stable_id(task_id, "writing_checked", kind, key)
    )


async def _written(kind: str, texts: list[str], task_id: str, repo: str, **extra: Any) -> list[outbound.Checked]:
    """The texts of one post after the outbound pipeline, in order: redacted, and each one's rewrite where the
    writing pass kept it, which is recorded on the task (_record_pass)."""
    where = outbound.Context(
        outbound.GITHUB, outbound.COMMENT if kind == "comment" else outbound.BODY, outbound.GENERATED
    )
    with (await _paid_for(task_id, repo)).run(), spend.recorded_on("writing_checked"):
        checked = list(await asyncio.gather(*(_ready(kind, text, where) for text in texts)))
    _record_pass(kind, task_id, texts, checked, outbound.writing_outcomes(checked), **extra)
    return checked


async def _sealed(text: str, kind: str = outbound.BODY, signed: Any = None) -> outbound.Checked:
    """A text composed here from parts that went through `_written` and the fixed lines around them, ready to
    post: redacted and cut to fit as a whole, and ending with its provenance when given."""
    return await outbound.prepare(text, outbound.Context(outbound.GITHUB, kind, outbound.FIXED, provenance=signed))


async def _task_branch(request: PublishRequest, ref: str) -> str:
    """The branch of a task's first publish. A Jira task's name starts with its key, unless the task already
    has a branch under the name from before that: its pull request is found there."""
    old = f"mh/{ref}"
    name = run_provenance.branch_name(ref, request.provenance)
    if name == old:
        return old
    record = sandbox.task_dir_for(ref) / "pull-request.md"
    if code_hosts.is_local(request.repo):
        head = code_hosts.recorded_head(record)
        return head if head == old else name
    try:
        exists = bool(await code_hosts.of().branch_head(request.repo, old))
    except code_hosts.CodeHostError as err:
        if err.status not in (404, 422):
            raise
        exists = False
    return old if exists else name


def _commit_message(request: PublishRequest, title: str | None = None) -> str:
    """The commit's message: the title, the run, the issue it closes, and the provenance as git trailers: the
    run's issue from its record, then the version, goal, task, run, model and round. title: the pull request's
    title as the outbound pipeline prepared it; the request's own when not given."""
    message = f"{title or request.title}\n\nRun {request.run_id} on {display.model_name(request.candidate)}." + (
        f"\n\nCloses {request.ticket}" if request.ticket else ""
    )
    if key := run_provenance.jira_key(request.provenance):
        # The GitHub for Jira app links a commit to the issue its message names.
        message += f"\n\nIssue: {key}"
    signed = provenance.Provenance(provenance.COMMIT, **_signed_fields(request))
    return provenance.commit_message(message, signed, *run_provenance.trailers(request.provenance))


async def _summary_section(request: PublishRequest, files: list[str]) -> pr_summary.Section:
    """The run's summary for its pull request after the writing pass, or the fallback, which skips the pass."""
    part = pr_summary.section(request.summary, files, request.summary_source)
    if not part.from_run:
        return part
    [text] = await _written("pull_request", [part.text], request.task_id, request.repo, run_id=request.run_id)
    return replace(part, text=text)


async def _record_creation(request: PublishRequest, published: code_hosts.Published) -> None:
    """Store the host's original creation before publish succeeds, once per PR even if the reply is lost."""
    if not request.task_id or not published.created_at:
        return
    if not published.created:
        # A retry can find the PR open. Only its opening post counts, never the signed fix we added to another PR.
        opening = provenance.opening(published.description or "")
        if opening.get("task") != request.task_id or opening.get("run") != request.run_id:
            return
    await asyncio.to_thread(
        events.record_creation, events.append, request.task_id, published.pr_url, published.created_at
    )


async def _posted_summary(
    request: PublishRequest, published: code_hosts.Published, pr_record: Path
) -> pr_summary.Section | None:
    """The opening summary this run posted. Reuse the description the host returned with an existing pull request."""
    if not request.task_id:
        return None
    description = published.description
    if description is None:
        try:
            description = await code_hosts.of().description(request.repo, published.pr_url, pr_record)
        except code_hosts.CodeHostError as err:
            raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err
    return pr_summary.posted(description, provenance.summary_end(request.run_id))


def _record_summary(request: PublishRequest, pr_url: str, part: pr_summary.Section, commit: str = "") -> None:
    """Records on the task which summary went into its pull request's description and where it came from, so
    the console can say whose words they are. Once per run and round, however often the activity is retried.
    A fix round's also says whether its run changed anything (`changed`): commit, the branch's head after its push,
    against the head before the run (PublishRequest.head). A fix run that changed nothing has usually found that a
    check fails for a reason outside the change, and its answer says why: it is kept here like any round's. And what
    the round was asked to fix (`asked`, with its `checks` or its `review_round`), so the next fix run is told this
    round even when a round at the same head stored no new checks event (earlier_rounds.py).

    It appends at once rather than through the outbox, so the event is stored before Publish returns. An
    unreachable event service raises, so Temporal retries Publish, which finds the pull request and reads the
    summary back from it. A rejected event (422) is a bug a retry cannot fix."""
    if not request.task_id:
        return
    payload: dict[str, Any] = {
        "pr_url": pr_url,
        "fix_round": request.fix_round,
        "source": part.source,
        "heading": part.heading,
        "text": part.text,
    }
    if request.fix_round and request.head and commit:
        payload["changed"] = commit != request.head
    if request.fix_round and request.asked:
        payload["asked"] = request.asked
        if request.checks:
            payload["checks"] = list(request.checks)
        if request.review_round:
            payload["review_round"] = request.review_round
    try:
        events.append(
            "pull_request_summary",
            payload,
            task_id=request.task_id,
            run_id=request.run_id,
            event_id=events.stable_id(request.task_id, "pull_request_summary", request.run_id, request.fix_round),
            schema_version=events.summary_version(payload),
        )
    except httpx.HTTPStatusError as err:
        if err.response.status_code == 422:
            raise ApplicationError(
                f"the event service refused pull_request_summary: {err.response.text}", non_retryable=True
            ) from err
        raise


def _pr_body(request: PublishRequest, summary: pr_summary.Section) -> str:
    lines = [request.note, ""] if request.note else []
    if request.ticket:
        lines += [f"Closes {request.ticket}", ""]
    lines += [f"## {summary.heading}", "", summary.text, ""]
    lines += [
        "## Run",
        "",
        *_run_lines(request),
        "",
        (
            "Opened by Muxxy. A coding agent made these changes in a copy of this repo, in a task sandbox that holds "
            "no GitHub credentials. Muxxy committed and pushed them."
        ),
    ]
    return "\n".join(lines)


def _run_lines(request: PublishRequest) -> list[str]:
    """The run's lines in the description: the run, its model, the task's spend, and the run's provenance."""
    return [
        f"- Run: `{request.run_id}`",
        f"- Model: `{display.model_name(request.candidate)}`",
        f"- Model spend for the task so far: {display.money(request.spent_usd)}",
        *run_provenance.pr_lines(request.provenance),
    ]


def _fix_provenance_heading(request: PublishRequest) -> str:
    """The heading a fix run's provenance is added under in an open pull request's description, one per run."""
    return f"Run for fix round {request.fix_round} ({request.run_id})"


@activity.defn
async def cleanup_run(run_id: str, grant: str = "") -> CleanupResult:
    """Closes a run run_harness gave up on: revokes its grant and removes its per-run sandbox. grant: the name of the
    grant it spends on, when that is not its id (HarnessRequest.grant).

    Returns what the HTTP Gateway counted against the grant, so the workflow
    counts a failed or canceled run's spend too. run_harness has often revoked
    the grant already, so this reads the cost that revoke kept (_revoke_grant).
    None: no one learned it. A sandbox that cannot be removed keeps that cost:
    the result says why it was left (_release).

    What the run changed on another server comes back first, so work paused with
    its goal is kept. The last try goes on without it.
    """
    ref = ref_for(activity.info().workflow_id)
    tag = f"[{run_id} cleanup]"
    await _files_back_for_cleanup(tag, run_id, ref)
    await _keep_end(tag, run_id)
    spent = await _revoke_grant(tag, grant or run_id)
    return CleanupResult(grant_spent_usd=spent, sandbox_left=await _release(tag, run_id, ref))


async def _guidance(tag: str, request: HarnessRequest, ref: str) -> str:
    """The repository's guidance for the run's system prompt, read from its clone at the task's base commit, and
    recorded on the task as run_guidance. A clone that cannot be read gives none: the run can still do its task,
    as runs did before they had it."""
    from meta_harness.run_service import guidance

    workspace, git_dir = sandbox.workspace_for(ref, request.run_id), sandbox.git_dir_for(ref, request.run_id)
    try:
        found = await guidance.read(code_hosts.reader(workspace, git_dir), request.prompt)
    except Exception as err:  # noqa: BLE001 - the run goes on without it
        activity.logger.warning("%s could not read the repository's guidance: %s", tag, err, extra={"problem": "work"})
        return ""
    asked = await guidance.ask_to_write(tag, request, found)
    given = "\n\n".join(part for part in (found.text, asked) if part)
    if not found.files:
        print(f"{tag} the repository has no AGENTS.md or CLAUDE.md at {found.base[:12]}", flush=True)
        return given
    print(
        f"{tag} the run follows {', '.join(f['path'] for f in found.files)} at {found.base[:12]}"
        + (f", leaving out {', '.join(found.left_out)}" if found.left_out else "")
        + (f", cutting {', '.join(found.cut)}" if found.cut else ""),
        flush=True,
    )
    if request.task_id:
        try:
            await asyncio.to_thread(
                events.append,
                "run_guidance",
                found.record(request.run_id),
                task_id=request.task_id,
                run_id=request.run_id,
                event_id=events.stable_id(request.run_id, "run_guidance"),
            )
        except Exception as err:  # noqa: BLE001 - the run's guidance is still sent; only its record is missing
            activity.logger.warning("%s could not record the run's guidance: %s", tag, err, extra={"problem": "work"})
    return given


async def _clone(
    tag: str,
    repo: str,
    workspace: Path,
    git_dir: Path,
    branch: str = "",
    merge_base: str = "",
    merge_message: str = "",
    onto: tuple[Path, str] | None = None,
) -> None:
    """The repo task's clone, made on this machine before the per-run sandbox starts.

    The git directory goes beside the workspace, not inside it, so the
    sandbox gets it read-only and the host's publish never runs anything pi wrote.
    """
    existed = git_dir.is_dir()
    try:
        checked_out = await code_hosts.of().clone(repo, workspace, git_dir, branch, merge_base, merge_message, onto)
    except code_hosts.CodeHostError as err:
        named = outside.mark(str(err), outside.classify(err))
        raise ApplicationError(named, type="CodeHostError", non_retryable=not err.retryable) from err
    if not existed:
        print(f"{tag} cloned {repo} ({checked_out}) into {workspace}", flush=True)


async def _lease(
    tag: str,
    run_id: str,
    ref: str,
    image: str,
    resources: sandbox.Resources,
    services: tuple[str, ...] = (),
    task_id: str = "",
) -> sandbox.Sandbox:
    """The Lease step: the run's per-run sandbox, started now or found from an earlier attempt, with the
    services its harness profile asks for beside it. The scheduler is told first that the sandbox takes a slot, which
    it gives at once: a run that has to wait for one waited before this (workflows.py RunTask._take_slot).
    task_id: the run's task, "" for a sandbox of none.

    The scheduler says which server the sandbox goes on, and that is written down before anything goes there. Another
    one than before means that the run left its server, so it starts again from the files it has here. When the
    scheduler does not answer, the sandbox goes where the run was, or on the main server."""
    slot = await _ask_slot(run_id, task_id, resources)
    on: sandbox.Sandboxes | None = None
    try:
        if slot is not None and slot.placed:
            await run_server.keep(run_id, slot.server)
        on = await run_server.sandboxes(run_id)
        box = await on.ensure(run_id, ref, image, resources, services)
        if not on.here:
            await run_server.mark_started(run_id)
    except sandbox.ImageMissing as err:
        raise ApplicationError(str(err), type="ImageMissing", non_retryable=True) from err
    except run_files.OverLimit as err:
        raise _over_disk(tag, ref, run_id, str(err)) from err
    except sandbox.SandboxError as err:
        # Another server's trouble is its own: it holds no start on this one.
        if on is not None and on.here:
            outside.gave_up("sandbox_host", str(err))
        elif isinstance(err, sandbox.StartFailed) and (err.nothing_there or not await run_server.started(run_id)):
            await _start_failed(run_id, err)
        raise ApplicationError(str(err), type="SandboxUnavailable", non_retryable=True) from err
    # The sandbox runs and its harness server answered through the egress proxy, so an outage of the task machine
    # is over. Recorded here, the one place the control plane sees it: every task that waited on the machine is
    # taken up at the Task Manager's next pass, where an outage nothing ended let one back per window.
    if on.here:
        await outside.answered("sandbox_host")
    if box.created:
        print(
            f"{tag} per-run sandbox {box.name} started from {image} on its own network "
            f"{sandbox.network_name(run_id)}, out only through the egress proxy. "
            f"Workspace {sandbox.workspace_for(ref, run_id)} mounted at /workspace"
            + (f". Its database is {sandbox.database_name(run_id)}" if "postgres" in services else ""),
            flush=True,
        )
    else:
        print(f"{tag} per-run sandbox {box.name} is still running from an earlier attempt", flush=True)
    return box


# How long removing a run's sandbox may take before it is left for an operator: well inside cleanup_run's own limit
# (workflows.CLEANUP_RUN_TIMEOUT), so a Docker that hangs does not lose the cost cleanup_run read before it.
RELEASE_SECONDS = 30.0
# Why a run's sandbox was left, when removing it failed with an error that gave no message. The log line names the
# error's class; the task's reason does not (tests/test_said_rules.py).
RELEASE_FAILED = "removing it failed, and the error gave no reason"


# How long a run waits for the scheduler to record its slot, tries included. Past it the run goes on without.
SLOT_SECONDS = 10.0


async def _tell_scheduler[T](call: Callable[[SchedulerClient], T]) -> tuple[T | None, str]:
    """Makes one call to the scheduler about a run's slot. Returns its answer, then "" when it was made, else why not.
    It never raises: a sandbox that starts or ends does so whatever the scheduler answers. A run service with no
    service key has no scheduler to tell."""
    if not clients.has_key():
        return None, ""
    try:
        return await asyncio.wait_for(asyncio.to_thread(lambda: call(clients.scheduler())), timeout=SLOT_SECONDS), ""
    except TimeoutError:
        return None, f"the scheduler did not answer within {display.number(SLOT_SECONDS)} seconds"
    except Exception as err:  # noqa: BLE001 - the caller logs it, and the run goes on
        return None, str(err) or "the call failed, and the error gave no reason"


async def _ask_slot(run_id: str, task_id: str, resources: sandbox.Resources) -> Slot | None:
    """Tells the scheduler that the run's sandbox takes a slot, with its memory limit, and returns the slot, which says
    where the sandbox goes. A run that holds its slot already keeps it, from now on for as long as a run may take. None
    when the scheduler did not answer, and the sandbox starts all the same."""
    workflow_id = activity.info().workflow_id if activity.in_activity() else None
    slot, why = await _tell_scheduler(
        lambda scheduler: scheduler.ask_slot(run_id, task_id or None, workflow_id, resources.memory_bytes)
    )
    if why:
        activity.logger.warning(
            "could not record the sandbox slot of run %s: %s", run_id, why, extra={"problem": "outside"}
        )
    return slot


async def _start_failed(run_id: str, err: sandbox.StartFailed) -> None:
    """Tells the scheduler that the run's sandbox did not start on the server it was placed on, so this run gives its
    place there up and is placed on another as it is taken up again. When the scheduler cannot be told, the run tries
    the same server again."""
    _, untold = await _tell_scheduler(lambda scheduler: scheduler.start_failed(run_id, str(err), err.servers_fault))
    if untold:
        activity.logger.warning(
            "could not tell the scheduler that the sandbox of run %s did not start: %s",
            run_id,
            untold,
            extra={"problem": "outside"},
        )


async def _give_slot_back(run_id: str, gone: sandbox.Removed) -> None:
    """Records with the scheduler that the run's sandbox is gone, with its peak memory. When it cannot be told, the
    run's workflow gives the slot back once the run is over (slot_activities.give_up_run_slot), and the scheduler
    frees any slot held too long to be in use (scheduler/slots.py)."""
    _, why = await _tell_scheduler(
        lambda scheduler: scheduler.release_slot(run_id, gone.sandbox_peak, gone.database_peak)
    )
    if why:
        activity.logger.warning(
            "could not record that run %s gave its sandbox slot back: %s", run_id, why, extra={"problem": "outside"}
        )


async def _release(tag: str, run_id: str, ref: str) -> str:
    """Saves the harness server's log and removes the run's per-run sandbox. Returns "" once it is gone, else why
    it was left.

    A sandbox that cannot be removed is logged for an operator and never raised. Every caller has revoked the run's
    grant first, or gave it none, so the sandbox spends nothing more on models. Raising would throw away what the
    caller already holds: a finished run's result, the error a run ended on, or what the run spent.

    Its slot goes back to the scheduler once it is gone, with its peak memory, which is read while it is there and only
    when there is a scheduler to tell. One left running keeps its slot. Neither step changes what this returns."""
    on = await run_server.sandboxes(run_id)
    try:
        gone = await on.remove(run_id, ref, peaks=clients.has_key(), within=RELEASE_SECONDS)
    except Exception as err:  # noqa: BLE001 - logged, and the caller goes on with what it holds
        why = (
            f"removing it did not finish within {display.number(RELEASE_SECONDS)} seconds"
            if isinstance(err, TimeoutError)
            else str(err) or RELEASE_FAILED
        )
        activity.logger.error(
            "%s could not remove run %s's per-run sandbox, so it is left running: %s: %s",
            tag,
            run_id,
            type(err).__name__,
            why,
            extra={"problem": "outside"},
        )
        return why
    if gone.existed:
        print(
            f"{tag} per-run sandbox {sandbox.container_name(run_id)} and its network removed, "
            f"harness server log: {sandbox.log_path_for(ref, run_id)}",
            flush=True,
        )
    await _give_slot_back(run_id, gone)
    return ""


async def _payer(task_id: str) -> str | None:
    """The model profile of the user whose keys pay for this task's runs, or None when the deployment's keys
    pay (_who_pays)."""
    return (await _who_pays(task_id) or {}).get("profile_id")


async def _who_pays(task_id: str) -> dict | None:
    """What the planner answers about who a task's runs are for: `{owner, profile_id, models, reviews_pick,
    providers}`. None when nobody is asked: users' keys are turned off, the task is of no goal, or no planner key is
    set, as in a run service on its own. The deployment's keys and tiers then apply (docs/technical-design.md,
    "Users")."""
    from meta_harness import user_keys

    if not user_keys.enabled() or not task_id or not clients.has_key():
        return None
    try:
        answer = await asyncio.to_thread(lambda: clients.planner().payer(task_id))
    except TaskApiError as err:
        if err.status == 409:
            # The goal's owner has set no model key: another try meets the same answer.
            raise ApplicationError(err.detail, type="NoModelKey", non_retryable=True) from err
        raise ApplicationError(
            f"could not ask the planner whose keys pay for task {task_id}: {err}", type="PlannerUnavailable"
        ) from err
    return answer


async def _issue_grant(tag: str, request: HarnessRequest, workflow_id: str) -> str:
    """Asks the HTTP Gateway for the grant the run spends on and returns its key."""
    from meta_harness import user_keys

    profile, grant_id = request.candidate.profile, request.grant_id
    pays = await _who_pays(request.task_id) or {}
    payer, owner = pays.get("profile_id"), pays.get("owner")
    # Whether this call is the first to write the run down, here and in the store: a refusal then clears it.
    before = await _kept_cost(tag, grant_id)
    fresh_in_store = before is not None and not before[0]
    fresh_here = grant_id not in _COSTS_HERE
    # Written down before the grant exists, so a run whose cost is never learned is known to have had one.
    await _keep_cost(tag, grant_id, None)
    try:
        grant = await run_grants.issue(
            run_id=grant_id,
            engine=request.candidate.engine,
            model=request.candidate.model,
            spend_limit_usd=request.spend_limit_usd,
            ttl_seconds=int(profile["max_minutes"]) * 60 + GRANT_GRACE_SECONDS,
            workflow_id=workflow_id,
            tags={
                "profile": request.candidate.profile_name,
                **({user_keys.PROJECT_TAG: request.repo} if request.repo else {}),
            },
            profile_id=payer,
            caller_id=user_keys.caller_id(owner),
        )
    except run_grants.RunGrantError as err:
        # A missing provider key affects one user and should not count toward a gateway outage.
        if err.status == 424:
            await _forget_refused_grant(tag, grant_id, fresh_in_store, fresh_here)
            raise ApplicationError(str(err), type="NoModelKey", non_retryable=True) from err
        # A refusal is the request's fault and retrying repeats it. No answer, or a 503, may pass.
        if err.status in (400, 401, 409, 422):
            await _forget_refused_grant(tag, grant_id, fresh_in_store, fresh_here)
            raise ApplicationError(str(err), type="HarnessConfigError", non_retryable=True) from err
        outside.gave_up("model_gateway", str(err))
        raise ApplicationError(str(err), type="GatewayUnavailable") from err
    if grant["created"]:
        print(
            f"{tag} run grant issued for {grant_id}: {grant['engine']}:{grant['model']}, "
            f"spend limit ${grant['spend_limit_usd']}, expires {grant['expires_at']}",
            flush=True,
        )
    else:
        print(
            f"{tag} run grant for {grant_id} is still live (spent ${grant['spent_usd']} of "
            f"${grant['spend_limit_usd']}). The HTTP Gateway added a key to it",
            flush=True,
        )
    return str(grant["grant_key"])


async def _forget_refused_grant(tag: str, run_id: str, fresh_in_store: bool, fresh_here: bool) -> None:
    """Clears the mark _issue_grant wrote for a run whose grant the HTTP Gateway refused, once the gateway
    says it has no grant for the run. Without this the run would count its whole spend limit for a grant it
    never had. Only a mark this request wrote is cleared: a grant from an earlier attempt still counts. When
    the gateway cannot answer, the mark stays, and an unknown cost counts the limit."""
    try:
        revoked = await run_grants.revoke(run_id)
    except run_grants.RunGrantError as err:
        print(f"{tag} could not ask the HTTP Gateway whether run {run_id} has a grant: {err}", flush=True)
        return
    if revoked.get("revoked"):
        # An earlier grant under this run id was still live: what it spent counts.
        await _keep_cost(tag, run_id, Decimal(str(revoked["spent_usd"])))
        return
    if fresh_here and run_id in _COSTS_HERE and _COSTS_HERE[run_id] is None:
        del _COSTS_HERE[run_id]
    if not fresh_in_store:
        return

    def forget() -> None:
        with db.session(autocommit=True) as conn:
            conn.execute("DELETE FROM run_service.run_cost WHERE run_id = %s AND spent_usd IS NULL", (run_id,))

    try:
        await asyncio.to_thread(forget)
    except Exception as err:  # noqa: BLE001 - the mark stays, and the run counts its whole spend limit
        # The store is a database whose statements are fixed and tested, so what fails here is the database.
        activity.logger.error(
            "%s could not clear run %s's grant mark in the run service's store: %s",
            tag,
            run_id,
            err,
            extra={"problem": "outside"},
        )


async def _revoke_grant(tag: str, run_id: str) -> str | None:
    """Revokes the run's grant and returns what the HTTP Gateway counted against it, or None when that
    cannot be learned.

    The cost is kept in the run service's store (run_cost) from the first answer that says it: what the
    grant had spent just before the revoke, then the revoke's own answer. A revoked grant is gone and the
    gateway answers $0 for it, so a second revoke, or a revoke whose reply was lost and sent again, reads
    the cost kept. A kept cost never goes down. The worker process keeps a copy too (_COSTS_HERE), for when
    the store cannot be reached. A failure here does not fail the run: the grant expires on its own.

    $0 is said only when the store was read and holds no row for the run, this worker issued it no grant, and
    the gateway has none live: the run never had a grant. With the store unread, nothing proves that. The
    gateway answers the same for a grant revoked before, and this worker's copy is gone after a restart, so
    the cost is unknown, and the workflow counts the run's whole spend limit.
    """
    seen: list[Decimal] = []
    live = await run_grants.get(run_id)
    if live is not None:
        seen.append(Decimal(str(live["spent_usd"])))
        await _keep_cost(tag, run_id, seen[-1])
    try:
        revoked: dict[str, Any] | None = await run_grants.revoke(run_id)
    except run_grants.RunGrantError as err:
        print(f"{tag} could not revoke the run grant, so it stays live until it expires: {err}", flush=True)
        revoked = None
    if revoked is not None and revoked.get("revoked"):
        print(f"{tag} run grant revoked: the HTTP Gateway counted ${revoked['spent_usd']} against it", flush=True)
        seen.append(Decimal(str(revoked["spent_usd"])))
        await _keep_cost(tag, run_id, seen[-1])
    kept = await _kept_cost(tag, run_id)
    here = _COSTS_HERE.get(run_id)
    known = [
        *seen,
        *([kept[1]] if kept is not None and kept[1] is not None else []),
        *([here] if here is not None else []),
    ]
    if known:
        return str(max(known))
    if revoked is not None and kept is not None and not kept[0] and run_id not in _COSTS_HERE:
        # No grant was written down for the run and the gateway has none: the run never had one.
        return "0"
    # Reached when the HTTP Gateway or the store could not say what the run spent.
    activity.logger.error(
        "%s could not learn what run %s spent: the workflow counts its whole spend limit against its task and goal",
        tag,
        run_id,
        extra={"problem": "outside"},
    )
    return None


# What this worker process has kept, by run id, as run_cost has it: None for a grant whose cost is not yet known.
# When the store cannot be read, a later revoke in the same process still reads the cost from here. A run missing
# from here proves nothing: a restart empties it, the oldest entries go first, and another worker may have issued
# the grant.
_COSTS_HERE: dict[str, Decimal | None] = {}
_COSTS_HERE_MAX = 10_000


async def _keep_cost(tag: str, run_id: str, spent: Decimal | None) -> None:
    """Keeps what the run spent in run_cost, never lowering what is kept. None writes down only that the
    run has a grant. A store that cannot be written loses nothing the caller still holds, so it is logged."""
    before = _COSTS_HERE.get(run_id)
    _COSTS_HERE[run_id] = before if spent is None or (before is not None and before >= spent) else spent
    while len(_COSTS_HERE) > _COSTS_HERE_MAX:
        del _COSTS_HERE[next(iter(_COSTS_HERE))]
    try:
        await asyncio.to_thread(_write_cost, run_id, spent)
    except Exception as err:  # noqa: BLE001 - the caller goes on with the cost it has in hand
        # The store is a database whose statements are fixed and tested, so what fails here is the database.
        activity.logger.error(
            "%s could not keep run %s's cost in the run service's store: %s",
            tag,
            run_id,
            err,
            extra={"problem": "outside"},
        )


def _write_cost(run_id: str, spent: Decimal | None) -> None:
    with db.session(autocommit=True) as conn:
        if spent is None:
            conn.execute(
                "INSERT INTO run_service.run_cost (run_id) VALUES (%s) ON CONFLICT (run_id) DO NOTHING", (run_id,)
            )
            return
        conn.execute(
            "INSERT INTO run_service.run_cost (run_id, spent_usd, learned_at) VALUES (%s, %s, now()) "
            "ON CONFLICT (run_id) DO UPDATE SET spent_usd = GREATEST(run_cost.spent_usd, EXCLUDED.spent_usd), "
            "learned_at = now()",
            (run_id, spent),
        )


async def _go_again(tag: str, request: HarnessRequest, ref: str, progress: dict[str, Any]) -> None:
    """Notes that a harness server which did not know the run has started it anew: the one that knew it is gone. The turns
    counted so far are an earlier go's, and the new server numbers its events from 1."""
    if progress.get("started"):
        await _keep_end(tag, request.run_id, progress, going=True)
    progress.update(last_event_id=0, turns=0, answer=None)
    progress.pop("end_kept", None)
    progress.pop("files_back", None)
    await _beating(progress, _keep_start(tag, request, ref, int(progress["disk_limit_gb"])))


async def _keep_start(tag: str, request: HarnessRequest, ref: str, disk_gb: int, *, same_server: bool = False) -> None:
    """Keeps when the run started, what it started from and what it may use, in its run_cost row: the base commit of its
    clone, and its turns, minutes, dollars and disk. The run's record takes them when it is written, after the run
    (task_activities._insert_run), so a run its task's cancel ended has them too. The run goes on without them.

    It has its grant by now. The row says so too, and is made here when the store could not take it then. A run that
    is taken up again keeps what it started from first. It is going again, so how it had stopped is taken away, and its
    start moves on by as long as it stood still: from there to its stop is the time it worked.

    The turns kept are those of the harness server it runs on. A new server counts from none, so the turns kept so far
    go to those of the run's earlier goes. same_server: the server it had is still there, which tells every turn again
    from the first, so what is kept of them stays where it is."""
    from meta_harness.run_service import guidance

    profile, run_id = request.candidate.profile, request.run_id
    limits = {
        "turns": profile.get("max_turns"),
        "minutes": profile.get("max_minutes"),
        "usd": request.spend_limit_usd,
        "disk_gb": disk_gb,
    }
    base = None
    if request.repo:
        clone = code_hosts.reader(sandbox.workspace_for(ref, run_id), sandbox.git_dir_for(ref, run_id))
        try:
            base = await guidance.base_of(clone)
        except Exception as err:  # noqa: BLE001 - only the base is missing
            activity.logger.warning(
                "%s could not read run %s's base commit: %s", tag, run_id, err, extra={"problem": "work"}
            )

    def write() -> None:
        with db.session(autocommit=True) as conn:
            conn.execute(
                "INSERT INTO run_service.run_cost AS kept (run_id, started_at, base_sha, limits) "
                "VALUES (%s, now(), %s, %s) ON CONFLICT (run_id) DO UPDATE SET "
                "started_at = coalesce(kept.started_at + (now() - kept.stopped_at), kept.started_at, now()), "
                "stopped_at = NULL, "
                "earlier_turns = CASE WHEN %s OR kept.turns IS NULL THEN kept.earlier_turns "
                "ELSE coalesce(kept.earlier_turns, 0) + kept.turns END, "
                "turns = CASE WHEN %s THEN kept.turns END, "
                "base_sha = coalesce(kept.base_sha, EXCLUDED.base_sha), limits = coalesce(kept.limits, EXCLUDED.limits)",
                (run_id, base, Jsonb(limits), same_server, same_server),
            )

    try:
        await asyncio.to_thread(write)
    except Exception as err:  # noqa: BLE001 - only the record of its start is missing
        activity.logger.warning(
            "%s could not keep what run %s started from in the run service's store: %s",
            tag,
            run_id,
            err,
            extra={"problem": "outside"},
        )


# The longest the record of a run's end takes. Past it the run goes on without that.
KEEP_END_SECONDS = 5.0


async def _keep_end(
    tag: str,
    run_id: str,
    progress: dict[str, Any] | None = None,
    finished: dict[str, Any] | None = None,
    *,
    going: bool = False,
) -> None:
    """Keeps when the run stopped and the turns it finished, in its run_cost row, before its grant and its sandbox go.
    A stop that is kept already stays, and so does a higher count of turns: one server tells its turns from the first
    again to an attempt that comes back to it. A run with no row had no grant and is left without one. The run's record
    takes both from there (task_activities._insert_run).

    finished: the run's own last event, which says both. A run that was stopped has stopped now, and its turns are those
    run_harness saw finish. progress: what run_harness has of the run, which this heartbeats with, and which says that
    its end is kept, so it is written once. A cleanup has none and says no turns: when run_harness could not keep them
    either, nobody knows how many there were. going: nobody saw the run stop, so only its turns are kept."""
    known = progress or {}
    if known.get("end_kept"):
        return
    at, turns = None, known.get("turns")
    if finished is not None:
        at, turns = finished.get("time"), finished["data"].get("turns")

    def write() -> None:
        with db.session(autocommit=True) as conn:
            conn.execute(
                "UPDATE run_service.run_cost SET turns = GREATEST(turns, %s::integer), "
                "stopped_at = coalesce(stopped_at, %s::timestamptz, CASE WHEN %s THEN NULL ELSE now() END) "
                "WHERE run_id = %s",
                (turns, at, going, run_id),
            )

    writing = asyncio.wait_for(asyncio.to_thread(write), KEEP_END_SECONDS)
    try:
        await (writing if progress is None else _beating(progress, writing))
    except Exception as err:  # noqa: BLE001 - only the record of its end is missing
        activity.logger.warning(
            "%s could not keep when run %s stopped in the run service's store: %s",
            tag,
            run_id,
            str(err) or "no answer in time",
            extra={"problem": "outside"},
        )
        return
    if progress is not None:
        progress["end_kept"] = True


async def _kept_cost(tag: str, run_id: str) -> tuple[bool, Decimal | None] | None:
    """Whether run_cost has a row for the run, and the cost kept in it. None: the store cannot be read."""

    def read() -> tuple[bool, Decimal | None]:
        with db.session(autocommit=True) as conn:
            row = conn.execute("SELECT spent_usd FROM run_service.run_cost WHERE run_id = %s", (run_id,)).fetchone()
        return (row is not None, Decimal(row[0]) if row and row[0] is not None else None)

    try:
        return await asyncio.to_thread(read)
    except Exception as err:  # noqa: BLE001 - what the gateway answered still counts
        # The store is a database whose statements are fixed and tested, so what fails here is the database.
        activity.logger.error(
            "%s could not read run %s's cost from the run service's store: %s",
            tag,
            run_id,
            err,
            extra={"problem": "outside"},
        )
        return None


def run_body(request: HarnessRequest, grant_key: str, guidance: str = "") -> dict[str, Any]:
    """The POST /run body: the prompt, the harness profile's run limits and bash allowlist, the thinking level,
    the skills the profile names, the repository's guidance for the system prompt, and whether the run is offered
    the needs_work tool: only a coding task's run and a fix run of its review loop are, since the workflow reads that
    end only there."""
    profile = request.candidate.profile
    body: dict[str, Any] = {
        "run_id": request.run_id,
        # Each candidate is a new pi session: another model starts from the task, not from a transcript.
        # A session id names a directory, so it has no ":".
        "harness_session_id": request.run_id.replace(":", "."),
        "prompt": request.prompt,
        "profile": {
            key: profile[key] for key in ("name", "tools", "max_turns", "max_minutes", "bash_allow") if key in profile
        },
        # The grant decides the engine, the model and the spend limit. The harness server sees only the key.
        "grant_key": grant_key,
        # The candidate model's output limit from config/models.json.
        "max_output_tokens": routing.output_limit(request.candidate.model),
    }
    if request.thinking:
        body["thinking"] = request.thinking
    if request.step_up:
        # The turn checkpoint, from the Advanced settings as they read now. A run whose profile allows no more turns
        # than that has none: its own limit comes first.
        from meta_harness.config import advanced

        turns = int(advanced.value("step_up_turns"))
        if 0 < turns < int(profile.get("max_turns") or 0):
            body["step_up_turns"] = turns
    loaded = run_skills(profile)
    if loaded:
        # The skills the profile names, with their files: the harness server loads these and no others.
        body["skills"] = loaded
    if guidance:
        body["guidance"] = guidance
    if request.needs_work:
        body["needs_work"] = True
    return body


def run_skills(profile: dict[str, Any]) -> list[dict[str, Any]]:
    """The skills a profile's run loads, with their files, from the skills configuration. A profile that names
    none reads nothing; skills that cannot be read are left out, with a line saying so, since a run can still
    do its task without one."""
    names = [str(name) for name in profile.get("skills") or []]
    if not names:
        return []
    from meta_harness.config.skills import for_run

    try:
        return for_run(routing.skills(), names)
    except Exception as err:  # noqa: BLE001 - the run goes on without them
        print(f"[run] could not read the skills {', '.join(names)}: {err}", flush=True)
        return []


async def _start_or_reattach(
    client: remote.Remote,
    tag: str,
    request: HarnessRequest,
    grant_key: str,
    progress: dict[str, Any],
    harness_url: str,
    guidance: str = "",
) -> bool:
    """POST /run. Returns True when the run already existed, so this attempt re-attached to it."""
    body = run_body(request, grant_key, guidance)
    try:
        status, answer = await client.answered("POST", "/run", json=body)
    except remote.Unreachable as err:
        raise ApplicationError(f"no harness server at {harness_url}: {err}", type="HarnessUnavailable") from err
    except remote.Refused as err:
        if err.status in (400, 401, 409):
            raise ApplicationError(
                f"harness server refused the run ({err.status}): {err.detail}",
                type="HarnessConfigError",
                non_retryable=True,
            ) from err
        raise ApplicationError(
            f"harness server answered {err.status}: {err.detail}", type="HarnessUnavailable"
        ) from err
    if status == 202:
        print(f"{tag} POST /run started run {request.run_id} on {request.candidate.label}", flush=True)
        return False
    if status == 200:
        print(
            f"{tag} POST /run: run {request.run_id} already exists ({answer['status']}). "
            f"Re-attaching after event {progress['last_event_id']}, without starting pi again",
            flush=True,
        )
        return True
    raise ApplicationError(f"harness server answered {status}: {answer}", type="HarnessUnavailable")


async def _on_cancel(client: remote.Remote, tag: str) -> bool:
    """Stops pi when the workflow was canceled. Leaves the run going when only this worker is stopping.

    Returns True when the run was stopped, so its grant can be revoked.
    """
    details = activity.cancellation_details()
    if details and details.cancel_requested:
        print(f"{tag} cancellation received (cancel_requested), sending POST /cancel", flush=True)
        stopped = await client.post("/cancel")
        print(f"{tag} harness server stopped pi: run {(stopped or {}).get('status')}", flush=True)
        return True
    reason = "worker shutdown" if activity.is_worker_shutdown() else "unknown"
    print(
        f"{tag} cancellation received ({reason}). The run keeps going on the harness server, "
        "its grant stays live, and the next attempt re-attaches",
        flush=True,
    )
    return False


def _progress_from(heartbeat_details: object) -> dict[str, Any]:
    """What an earlier attempt saw, from its last heartbeat: the last event id, the turns finished up to it, the files
    and the answer. turns: None when that attempt was of code from before they were counted, so nobody knows them.
    finished: the run's last event, once it was read. stopped_for: why Muxxy stopped the run, once a watch saw it.
    files_back: whether a run on another server has no more files to bring back: they came, or never can."""
    progress: dict[str, Any] = {"last_event_id": 0, "turns": 0, "files_changed": [], "answer": None}
    if isinstance(heartbeat_details, (list, tuple)) and heartbeat_details and isinstance(heartbeat_details[-1], dict):
        seen = heartbeat_details[-1]
        progress.update({"turns": None} | seen if seen.get("last_event_id") else seen)
    return progress


def _last_try(info: activity.Info) -> bool:
    """Whether Temporal makes no other attempt at this activity once this one fails."""
    policy = info.retry_policy
    return policy is not None and 0 < policy.maximum_attempts <= info.attempt


# The failure a run ends with when a service it was given stopped under it (sandbox.lost_service).
SERVICE_LOST = "ServiceLost"


async def _watch_services(
    client: remote.Remote,
    tag: str,
    run_id: str,
    services: tuple[str, ...],
    saw: Callable[[str], None] | None = None,
    on: sandbox.Sandboxes | None = None,
) -> str:
    """Looks at the run's services until one has stopped, then stops the run and returns why. The harness
    server ends the run when asked, which ends the event stream the activity follows. saw: told why before the server is
    asked, as disk_watch.watch does. on: the sandboxes on the run's server; this one's when left out."""
    on = on or sandbox.at()
    while True:
        await asyncio.sleep(sandbox.SERVICE_WATCH_SECONDS)
        try:
            lost = await on.lost_service(run_id, services)
        except Exception as err:  # noqa: BLE001 - a look that fails is tried again; it never ends a run
            # lost_service only asks docker, so what fails it here is docker, or the agent of the run's server.
            activity.logger.warning(
                "could not look at the services of run %s: %s", run_id, err, extra={"problem": "outside"}
            )
            continue
        if not lost:
            continue
        print(f"{tag} stopping the run: {lost}", flush=True)
        if saw is not None:
            saw(lost)
        try:
            await client.post("/cancel")
        except errors.OutsideError as err:
            activity.logger.error(
                "could not stop run %s after it lost a service: %s", run_id, err, extra={"problem": "outside"}
            )
        return lost


def _service_lost(task_id: str, run_id: str, reason: str) -> None:
    """Records that a run was stopped for a lost service, so the task's page and the planner have it at once."""
    if not task_id:
        return
    events.emit(
        "run_service_lost",
        {"reason": reason},
        task_id=task_id,
        run_id=run_id,
        event_id=events.stable_id(run_id, "service-lost", 1),
    )


def _forward(task_id: str, event: dict[str, Any]) -> None:
    """Appends one harness server Run API event to the event service, with its model call's provenance checked, since
    a sandbox sent it. Its event id makes a re-read a no-op."""
    if event["type"] not in HARNESS_EVENT_TYPES:
        return
    events.emit(
        event["type"],
        call_provenance.checked(event["type"], event["data"] if isinstance(event.get("data"), dict) else {}),
        task_id=task_id,
        run_id=event["run_id"],
        seq=event["id"],
        event_id=events.stable_id(event["run_id"], "harness", event["id"]),
    )


def _record(progress: dict[str, Any], event: dict[str, Any]) -> None:
    data = event["data"]
    if event["type"] == "file_changed" and data["path"] not in progress["files_changed"]:
        progress["files_changed"].append(data["path"])
    if event["type"] == "turn_finished":
        progress["answer"] = _answer_after(progress.get("answer"), data)
        if progress.get("turns") is not None:
            progress["turns"] += 1


def _answer_after(current: str | None, data: dict[str, Any]) -> str | None:
    """The run's reviewer-facing summary after one more turn. Only a turn with no tool call can hold it: the
    text of a turn that goes on to call tools is narration ("now I will run the tests"), so it is never the
    summary and drops an earlier one. A long text arrives cut, as {"preview": ...}."""
    if data.get("tool_calls"):
        return None
    text = data.get("text")
    if isinstance(text, dict):
        text = text.get("preview")
    if isinstance(text, str) and text.strip():
        return text.strip()
    return current


# --- The review loop --------------------------------------------------------------------------------
#
# The RunTask workflow runs it once a task's pull request is open (docs/technical-design.md, Review loop):
# wait for the checks on the head commit, review it on another model, and fix what the review or the
# checks found, until a review is clean or the limits are reached.

CHECKS_POLL_SECONDS = 30
# A commit with no checks at all after this long belongs to a repo that runs none.
NO_CHECKS_SECONDS = 300
# How long a wait goes on for a queued workflow's jobs to show before it takes the checks listed as all there are.
SUITES_WAIT_SECONDS = 900
# How long a wait looks for the jobs it ran again to appear before it takes the old results as the answer, and for a
# newer run to show for a check the host says was replaced.
RERUN_SHOWS_SECONDS = 180
# How long a wait looks for the workflow runs its restart's reopen started before it takes it that the reopen started
# none for a check: its workflow does not run when a pull request is reopened (_reopened). As long as a re-run's jobs
# get to show: GitHub makes a reopened pull request's runs within seconds, so a run missing this long is most likely
# none, and the step after that guess is a re-run of the check, which costs minutes of checks and no model.
REOPEN_SHOWS_SECONDS = RERUN_SHOWS_SECONDS


@dataclass
class _Reopen:
    """A restart of a pull request's checks whose reopen the wait has yet to read (_reopened): the checks it was for,
    the workflow run a new one of each would take the place of, by name (checks_again.reopen_starts), when in seconds
    of the wait it was made, and what its rows name."""

    runs: list[code_hosts.CheckRun]
    replaced: dict[str, code_hosts.WorkflowRun]
    at: int
    situation: str
    most: int
    retries: int
    workflows: str
    number: int


class _Wait:
    """What one wait for a pull request's checks has done so far: the checks it ran again, so each is run again
    once, when the host first said a stopped check was replaced, and how long the checks usually take, read once."""

    def __init__(self) -> None:
        # The failed checks this wait re-ran or could not, the stopped checks it started again, and those it could not
        # start: each is judged by its next result.
        self.rerun: set[str] = set()
        self.started: set[str] = set()
        self.refused: set[str] = set()
        # By check, what its log said failed when this wait re-ran it (code_hosts failure_marks).
        self.marks: dict[str, set[str]] = {}
        # Set by _settle when it ran a check again: the wait then goes on for the new result (rerun_at).
        self.ran_again = False
        # Set once this wait closed and reopened the pull request (_restart), so it does that once at its head even
        # when its record could not be written.
        self.restarted = False
        # That restart, until the wait knows what its reopen started (_reopened).
        self.reopen: _Reopen | None = None
        # Set when the restart closed the pull request and GitHub would not reopen it: the wait ends (_left_closed).
        self.left_closed = False
        # In seconds of this wait: when the host first said a newer run replaced a check on a head that has not moved.
        self.replaced_at: int | None = None
        self.usual: dict[str, int] | None = None
        self.warned = False
        # How long this wait has waited, in seconds, as of its current read: when a restart was made (_Reopen.at).
        self.waited = 0


class UnknownChecksState(errors.Fault):
    """The wait for a pull request's checks came to a state its answer does not know (failures.of_checks). The wait
    answers no pass for it: Muxxy's code is wrong."""


# What to do about a state of the checks Muxxy does not know.
REPORT = "Report it: this is a bug in Muxxy."


async def _settle(
    request: ChecksRequest, runs: list[code_hosts.CheckRun], wait: _Wait, waited: int
) -> ChecksResult | None:
    """What a head's completed checks come to: each check that did not pass is asked of failures.of_check, whose
    answer says whose it is and what comes next, and failures.of_checks says what they come to together. A model is
    sent only a failure that is the work's. None while the wait goes on: a check was run again (wait.ran_again), or
    a newer run may still show for a check the host says was replaced."""
    from meta_harness.config.kinds import remedy_tries

    passed = sorted({r.name for r in runs if r.ended == code_hosts.PASSED})
    # The checks that did not pass and count, as every reader of a commit's checks counts them: a check whose newer
    # run is here too is that run's, and one whose newer run is not here reads as canceled (failures.unpassed).
    others = failures.unpassed(runs)
    failed = [r for r in others if r.ended == code_hosts.FAILED]
    stopped = [r for r in others if r.ended != code_hosts.FAILED]
    # A failure the base has too is not the change's: no fix run is spent on it, and the review goes on.
    whose = await base_failures.of_head(request.repo, request.base, request.head_sha, [r.name for r in failed])
    on_base = set(whose.inherited)
    # Only what of_check reads for a check the base does not fail is read.
    systems = await outside.health() if any(r.name not in on_base for r in others) else outside.Health()
    actions = checks_again.of_actions(systems)
    down, unsure = actions["actions_down"], systems.fails("github_actions")
    # What was started before Actions came back does not count: it was started into the outage or the trouble.
    back = systems.recovered_after("github_actions", None)
    head = await _head_now(request) if stopped else ""
    moved = bool(head) and head != request.head_sha
    if not moved and failures.replaced_without_newer(runs):
        # The host says a newer run took a check's place, the newer run is not here, and the pull request's head has
        # not moved: the newer run is on this commit, and shows here once it starts. Past RERUN_SHOWS_SECONDS the stop
        # is read as the cancel failures.unpassed reads it as.
        wait.replaced_at = waited if wait.replaced_at is None else wait.replaced_at
        if waited - wait.replaced_at < RERUN_SHOWS_SECONDS:
            return None
    most = remedy_tries(routing.task_policy(), "rerun_checks")
    # A check is run again only while GitHub Actions is up: during an outage a re-run starts nothing, or stops as the
    # first did, and uses up the try. A stop then waits for Actions, and so does a failed check, in a partial outage
    # too (failures.of_check): it is re-run once Actions is back.
    can = bool(most) and not down
    may_rerun = bool(most) and any(r.actions_run and r.name not in on_base | wait.rerun for r in failed)
    may_start = can and not moved and any(r.actions_run and r.name not in wait.started for r in stopped)
    # A check gets one re-run for a task, until a person retries it: one that failed again after its re-run fails for
    # a reason, and goes straight to the fix run on later commits too. On 2026-12-05 one task re-ran the same failing
    # checks on each of its 13 runs. A stopped check gets one start at each commit, apart from that re-run.
    reads = may_rerun or may_start
    read = await asyncio.to_thread(_earlier, request.task_id, request.head_sha, back) if reads else None
    earlier = read or checks_again.Earlier()
    # The failed checks a fix run that changed nothing asked to run once more at this commit (ChecksRequest.again),
    # which this wait and no earlier one at this commit has: each runs once more although its re-run for the task is
    # used, and what it does then decides. Asked twice, the second wait runs none.
    once = set(request.again) - earlier.again - wait.rerun
    # What each failed check's log says failed. One check runs many tests, so its name alone took a failure at a later
    # commit, after a fix run, for the one its re-run had already shown to be real: on 2026-12-18 a fix run was paid
    # to chase a test that fails by chance. A check gets one more re-run, once at a commit, when it fails in a way
    # none of its re-runs for the task did; one that fails as before goes to the fix run, as on 2026-12-05.
    # Read only where they may decide: a failed check this wait has not re-run, while Actions can run it again.
    judged = [r for r in failed if r.actions_run and r.name not in on_base | wait.rerun]
    marks = await _marks(request.repo, judged, wait) if most and not unsure and judged else {}
    # The failed checks that ended before Actions came back. Each runs again however often it did before, since that
    # failure, and its re-run's, may be the outage's. The new run ends after Actions came back, so this is once.
    outages = {r.name for r in failed if checks_again.ended_before(r, back)} - wait.rerun

    def new_failure(name: str) -> bool:
        seen = earlier.marks.get(name, set()) | wait.marks.get(name, set())
        return name in earlier.rerun and name not in wait.rerun and bool(marks.get(name, set()) - seen)

    async def ask(run: code_hosts.CheckRun) -> failures.CheckFailure:
        if run.ended == code_hosts.FAILED:
            left = bool(most and run.actions_run) and (
                run.name in once | outages or run.name not in earlier.rerun | wait.rerun or new_failure(run.name)
            )
            return checks_again.of_run(run, on_base=run.name in on_base, rerun_left=left, **actions)
        count = 1 if run.name in earlier.started | wait.started else 0
        startable = can and bool(run.actions_run) and run.name not in wait.refused
        # How long it usually takes is read only when of_check will weigh its limit against it.
        usual = await _usual(request.repo, wait, run) if run.limit_seconds and (count or not startable) else None
        # A newer commit holds the check once the head moved, whatever failures.unpassed read its stop as.
        return checks_again.of_run(
            run, newer_commit=moved, starts=count, startable=startable, usual_seconds=usual, **actions
        )

    answers = [(run, await ask(run)) for run in others]
    # Said only when a failed check waits for Actions, which re-runs it once Actions is back.
    held = any(run.ended == code_hosts.FAILED and found.step == failures.WAIT_FOR_ACTIONS for run, found in answers)
    if held and not wait.warned:
        wait.warned = True
        if down:
            activity.logger.warning(
                "wait_checks: GitHub Actions is down, so no failed check is re-run; it is tried again",
                extra={"problem": "outside"},
            )
        else:
            activity.logger.warning(
                "wait_checks: GitHub Actions has a partial outage, so no failed check is judged; it is tried again",
                extra={"problem": "outside"},
            )
    state, cause = failures.of_checks(found for _, found in answers)
    if state == "stopped" and cause == failures.CHECK_LIMIT_LOW and not moved:
        # A check stopped at a time limit that is too low after its start here. The base may have changed a workflow
        # file since that start, such as the task that raises the limit (planner/check_limits.py): then a restart
        # starts it with the base's files, once for those files, and the Task Manager sends the task back for them
        # (supervisor/rules.py check_limit_raised). A re-run would run the old ones, so nothing else starts it.
        low = [run for run, found in answers if found.cause == cause]
        if not earlier.read:
            earlier = await asyncio.to_thread(_earlier, request.task_id, request.head_sha, back)
        restarted = await _restart(request, low, earlier, wait, head, for_limit=True)
        if wait.left_closed:
            return _left_closed(passed, answers)
        if restarted:
            wait.started |= {r.name for r in restarted}
            wait.ran_again = True
            return None
    if state == failures.AGAIN:
        again = [run for run, found in answers if found.step in (failures.RERUN, failures.START_AGAIN)]
        # When the base has a workflow change the branch lacks, the pull request is closed and reopened in place of
        # the re-run of the checks a reopen starts: a re-run would run the workflow files its run started with. The
        # rest are re-run as before. Both happen inside this activity, so the run workflow runs the same steps either
        # way and its recorded histories replay as they ran. A check run once more after a fix run that changed nothing
        # is re-run, and its row says why (_run_again), so a later wait at this commit runs it no more.
        first = [r for r in again if r.name not in once]
        restarted = await _restart(request, first, earlier, wait, head if stopped else None) if first else []
        if wait.left_closed:
            return _left_closed(passed, answers)
        rest = [r for r in again if r not in restarted]
        made = {r.name for r in restarted} | (
            await _run_again(request, rest, most, earlier, once, marks, outages) if rest else set()
        )
        # A failed check re-run, or one the code host would not re-run, has used its re-run. A stopped check that
        # could not be started goes to its "stopped again" row.
        wait.rerun |= {r.name for r in again if r.ended == code_hosts.FAILED}
        for run in again:
            if run.ended == code_hosts.FAILED:
                wait.marks.setdefault(run.name, set()).update(marks.get(run.name, set()))
        wait.started |= {r.name for r in again if r.ended != code_hosts.FAILED and r.name in made}
        wait.refused |= {r.name for r in again if r.ended != code_hosts.FAILED and r.name not in made}
        if made:
            wait.ran_again = True
            return None
        answers = [(run, await ask(run)) for run in others]
        state, cause = failures.of_checks(found for _, found in answers)
    started = earlier.started | wait.started
    return await _answer(request, wait, answers, (state, cause), passed, head, started)


def _left_closed(passed: list[str], answers: list[tuple[code_hosts.CheckRun, failures.CheckFailure]]) -> ChecksResult:
    """The wait's answer once its restart closed the pull request and GitHub would not reopen it: no check started
    again, and the pull request is closed. The review loop ends on that cause (failures.PULL_LEFT_CLOSED), as on a
    check that stopped, and names no check, since none stopped for it. The Task Manager asks a person to reopen it,
    and nothing ends the task meanwhile (supervisor/pulls.py left_closed)."""
    inherited = sorted(run.name for run, found in answers if found.step == failures.BASE_REPAIR)
    return ChecksResult(state="stopped", passed=passed, inherited=inherited, cause=failures.PULL_LEFT_CLOSED)


async def _answer(
    request: ChecksRequest,
    wait: _Wait,
    answers: list[tuple[code_hosts.CheckRun, failures.CheckFailure]],
    decided: tuple[str, str],
    passed: list[str],
    head: str,
    started: set[str],
) -> ChecksResult:
    """The wait's answer for the state and cause failures.of_checks decided, with what the workflow needs of each
    check: a failure of the work's names its log, or its limit, usual time and step; a stop names why, and its limit,
    usual time and step when its time limit stopped it."""
    state, cause = decided
    inherited = sorted(run.name for run, found in answers if found.step == failures.BASE_REPAIR)
    if state == "failed":
        checks = await _work_failures(request.repo, wait, answers)
        return ChecksResult(state="failed", failed=checks, passed=passed, inherited=inherited)
    if state == "stopped":
        stopped = await _stops(
            request.repo, wait, [(run, found) for run, found in answers if found.cause == cause], started
        )
        system = failures.CAUSES[cause].system
        return ChecksResult(
            state="stopped", passed=passed, inherited=inherited, cause=cause, system=system, stopped=stopped
        )
    if state == "replaced":
        same = await same_work(request.repo, request.base, request.head_sha, head)
        return ChecksResult(state="replaced", passed=passed, inherited=inherited, head=head, same_diff=same)
    if state == "passed":
        return ChecksResult(state="passed", passed=passed, inherited=inherited)
    # Never a pass for a state this does not know: a check to run again, or a state added later.
    raise UnknownChecksState(f"The wait for a pull request's checks came to a state it does not know: {state}.", REPORT)


async def _work_failures(
    repo: str,
    wait: _Wait,
    answers: list[tuple[code_hosts.CheckRun, failures.CheckFailure]],
) -> list[FailedCheck]:
    """The checks failures.of_check gave to a fix run, as the fix run is told them: a failed one with its job's log,
    and one that stopped at its time limit twice, at twice its usual time or more, with that limit, its usual time and
    the step that was running. The waits for a pull request's checks and for a merge commit's both answer with these."""
    work = [run for run, found in answers if found.step == failures.FIX_RUN]
    checks = await _failed_checks(repo, [r for r in work if r.ended == code_hosts.FAILED])
    for run in work:
        if run.ended != code_hosts.FAILED:
            # Stopped at its time limit twice, at twice its usual time or more: the change makes it run too long.
            checks.append(
                FailedCheck(
                    run.name,
                    run.summary,
                    stop=run.stop,
                    limit_seconds=run.limit_seconds,
                    usual_seconds=await _usual(repo, wait, run),
                    step=await _stopped_step(repo, run),
                )
            )
    return checks


async def _stops(
    repo: str,
    wait: _Wait,
    answers: list[tuple[code_hosts.CheckRun, failures.CheckFailure]],
    started: Collection[str],
) -> list[StoppedCheck]:
    """The checks that stopped where no failure was the work's, as their owner is told them: why each stopped and the
    host's words. One its time limit stopped names the limit, how long it usually takes and the step it was in; during
    an outage the limit is not what stopped it. started: the checks Muxxy had started again at this commit. The waits
    for a pull request's checks and for a merge commit's both answer with these."""
    stopped = []
    for run, found in answers:
        limited = found.cause != failures.CHECKS_STOPPED_OUTSIDE
        usual = await _usual(repo, wait, run) if limited else None
        step = await _stopped_step(repo, run) if limited else ""
        stopped.append(
            StoppedCheck(run.name, run.stop, run.reason, run.limit_seconds, usual, step, started=run.name in started)
        )
    return stopped


async def _run_again(
    request: ChecksRequest,
    runs: list[code_hosts.CheckRun],
    most: int,
    earlier: checks_again.Earlier,
    once: Collection[str] = (),
    marks: Mapping[str, set[str]] | None = None,
    outages: Collection[str] = (),
) -> set[str]:
    """Runs checks again on a pull request's head (checks_again.run_again): a failed check's one re-run for the task,
    which a check that failed by chance passes, and a stopped check's start at this commit. Each is recorded under
    its own remedy. A workflow run past its attempts is not run again: `remedies.rerun_checks` re-runs for its
    failed checks, one more for each start it had at this commit, and when the ledger cannot be read one start.
    once: the failed checks run once more after a fix run that changed nothing (ChecksRequest.again), whose workflow
    run may be one attempt further, and whose record says why. Returns the checks run again; none when the code host
    refuses (what they said stands). marks: by failed check, what its log said failed, which its row keeps
    (checks_again.earlier). outages: the failed checks that ended before GitHub Actions came back, which run again
    whatever attempt their workflow run is at."""
    had: dict[int | None, int] = {}
    for run in runs:
        had[run.actions_run] = max(had.get(run.actions_run, 0), earlier.started_ever.get(run.name, 0))

    def bound(run: code_hosts.CheckRun) -> int | None:
        if run.name in outages:
            return None
        if run.ended == code_hosts.FAILED:
            return most + had.get(run.actions_run, 0) + int(run.name in once)
        return None if earlier.read else most + 1

    done = await checks_again.run_again(request.repo, runs, bound)
    for run_id, mine, err in done.refused:
        if any(r.ended == code_hosts.FAILED for r in mine):
            activity.logger.warning(
                "wait_checks: could not re-run workflow run %s: %s; its failure stands",
                run_id,
                err,
                extra={"problem": "outside"},
            )
        else:
            activity.logger.warning(
                "wait_checks: could not start workflow run %s again: %s; its stopped checks go to their owner",
                run_id,
                err,
                extra={"problem": "outside"},
            )
    failed = [r.name for r in done.ran if r.ended == code_hosts.FAILED]
    rerun = [name for name in failed if name not in once]
    unchanged = [name for name in failed if name in once]
    started = [r for r in done.ran if r.ended != code_hosts.FAILED]
    if rerun:
        await _record_rerun(
            request.task_id,
            request.head_sha,
            rerun,
            most,
            "checks_failed",
            "checks_rerun",
            retries=earlier.retries,
            marks=marks,
        )
    if unchanged:
        await _record_rerun(
            request.task_id,
            request.head_sha,
            unchanged,
            most,
            checks_again.UNCHANGED,
            "checks_once_more",
            retries=earlier.retries,
            marks=marks,
        )
    if started:
        await _record_start(
            request.task_id,
            request.head_sha,
            started,
            most,
            "checks_stopped",
            "checks_started",
            retries=earlier.retries,
        )
    return {r.name for r in done.ran}


async def _restart(
    request: ChecksRequest,
    runs: list[code_hosts.CheckRun],
    earlier: checks_again.Earlier,
    wait: _Wait,
    head: str | None,
    *,
    for_limit: bool = False,
) -> list[code_hosts.CheckRun]:
    """Starts a pull request's checks again by closing and reopening it (checks_again.restart), in place of the re-run
    of their failed jobs, when the base has a workflow change the branch lacks (checks_again.workflows_behind). A
    reopen starts only the workflows a pull request event runs (checks_again.reopen_starts), so the restart is for
    those checks of runs only. Returns the checks it is for; none when it did not restart. The caller re-runs the rest
    as before (_run_again), and holds these as re-run or started in this wait.

    Its row counts none of them in the ledger. The wait reads what the reopen started first (_reopened): a check with
    a newer run counts as its re-run or start there, and one with none is judged again by its old result, so it is
    re-run as before. The commit keeps the old runs beside the new ones: once GitHub has made the new runs, the code
    host's read of the checks leaves the old ones out (code_hosts.GitHub._standing). A pull request the restart closed
    and GitHub would not reopen ends the wait (wait.left_closed, _left_closed).

    Only with a pull request and its base named, with the task policy's remedies.restart_checks on, and at a head
    whose checks were not restarted before, by this wait, the Task Manager or a person: the new runs a restart starts
    read the base's files of that moment. Only while the pull request's head is still this commit, since a restart
    starts the checks of its head. head: the pull request's head as _settle read it ("" when the read failed), or
    None when it read none.

    for_limit: the runs stopped at a time limit that is too low after their start here. They are restarted at a head
    restarted before too, once for each set of the base's workflow commits (checks_again.workflow_key): a change
    to a workflow file since the last restart, such as a raised limit, is what can make them pass."""
    from meta_harness.config.kinds import remedy_tries

    most = remedy_tries(routing.task_policy(), checks_again.RESTART)
    if not most or not request.pr_url or not request.base or wait.restarted:
        return []
    # A ledger that could not be read cannot say whether a restart was made here before.
    if not earlier.read or (earlier.restarted and not for_limit):
        return []
    if (await _head_now(request) if head is None else head) != request.head_sha:
        return []
    read: dict[tuple[str, str], list[str]] = {}
    behind, err = await checks_again.workflows_behind(request.repo, request.base, request.head_sha, read)
    if err is not None:
        activity.logger.warning(
            "wait_checks: could not tell whether %s has workflow changes that %s lacks: %s. Muxxy runs its failed "
            "jobs again with the files they started with. If GitHub keeps failing, check its status page",
            request.base,
            request.pr_url,
            err,
            extra={"problem": "outside"},
        )
        return []
    workflows = checks_again.workflow_key(read.get((request.repo, request.base)) or [])
    if not behind or workflows in earlier.restarted_for:
        return []
    try:
        starts = await checks_again.reopen_starts(request.repo, request.head_sha, runs)
    except code_hosts.CodeHostError as err:
        activity.logger.warning(
            "wait_checks: could not read which workflows a reopen of %s starts again: %s. Muxxy runs its failed jobs "
            "again instead. If GitHub keeps failing, check its status page",
            request.pr_url,
            err,
            extra={"problem": "outside"},
        )
        return []
    if not starts:
        return []
    runs = [run for run, _ in starts]
    repo, number = code_hosts.pr_number(request.pr_url)
    failed = [r.name for r in runs if r.ended == code_hosts.FAILED]
    stopped = [r for r in runs if r.ended != code_hosts.FAILED]
    # The words name the checks and how they ended, and the base; the commit is in the ledger's finding (said.py).
    facts = {"failed": failed, **(said.started_facts(stopped) if stopped else {}), "number": number}
    because, did, next_step = said.remedy_words("checks_restarted", {**facts, "base": request.base})
    situation = "checks_failed" if failed else "checks_stopped"
    try:
        unrecorded = await checks_again.restart(
            repo,
            number,
            request.head_sha,
            task_id=request.task_id,
            situation=situation,
            because=because,
            did=did,
            next_step=next_step,
            most=most,
            asked=[r.name for r in runs],
            retries=earlier.retries,
            workflows=workflows,
        )
    except code_hosts.PullRequestLeftClosed:
        # The code host logged it with what to do. The checks cannot start on a closed pull request, so the wait ends
        # and a person reopens it: going on would read the closed pull request's old results as the answer.
        wait.left_closed = True
        return []
    except code_hosts.CodeHostError as err:
        activity.logger.warning(
            "wait_checks: could not close and reopen %s to start its checks again: %s. Muxxy runs its failed jobs "
            "again instead",
            request.pr_url,
            err,
            extra={"problem": "outside"},
        )
        return []
    wait.restarted = True
    replaced = {run.name: found for run, found in starts}
    wait.reopen = _Reopen(runs, replaced, wait.waited, situation, most, earlier.retries, workflows, number)
    if unrecorded is not None:
        # The ledger is a database write whose statement is fixed, so what fails it is the database.
        activity.logger.warning(
            "could not record the restart of the checks of %s: %s",
            request.pr_url,
            unrecorded,
            extra={"problem": "outside"},
        )
    return runs


async def _reopened(request: ChecksRequest, wait: _Wait, waited: int) -> bool:
    """Whether the wait knows what its restart's reopen started (wait.reopen), so its checks' results can be judged.
    Each read asks the code host for the commit's workflow runs (checks_again.reopen_started). Once every check the
    restart was for has a newer run, or REOPEN_SHOWS_SECONDS have passed, the second restart row is written
    (checks_again.reopened): a check with a newer run counts as its re-run or start. A check with none was started by
    nothing, so this wait no longer holds it as re-run or started: its old result is judged as before the restart, and
    the re-run of its failed jobs, which GitHub does run, is its re-run or start (_settle). A read that fails counts as
    no newer run, after a warning."""
    reopen = wait.reopen
    if reopen is None:
        return True
    try:
        shown = await checks_again.reopen_started(request.repo, request.head_sha, reopen.replaced)
    except code_hosts.CodeHostError as err:
        activity.logger.warning(
            "wait_checks: could not read which workflows the reopen of %s started: %s. If GitHub keeps failing, check "
            "its status page",
            request.pr_url,
            err,
            extra={"problem": "outside"},
        )
        shown = set()
    unstarted = [run.name for run in reopen.runs if run.name not in shown]
    if unstarted and waited - reopen.at < REOPEN_SHOWS_SECONDS:
        return False
    wait.reopen = None
    wait.rerun -= set(unstarted)
    wait.started -= set(unstarted)
    began = [run for run in reopen.runs if run.name in shown]
    # The words name the checks the reopen started nothing for, when there are some, else those it started.
    kind = "checks_reopen_unstarted" if unstarted else "checks_reopen_started"
    named = said.named(unstarted or [run.name for run in began])
    because, did, next_step = said.remedy_words(kind, {**named, "number": reopen.number})
    unrecorded = await checks_again.reopened(
        request.task_id,
        request.head_sha,
        situation=reopen.situation,
        because=because,
        did=did,
        next_step=next_step,
        most=reopen.most,
        rerun=[run.name for run in began if run.ended == code_hosts.FAILED],
        started=[run.name for run in began if run.ended != code_hosts.FAILED],
        unstarted=unstarted,
        retries=reopen.retries,
        workflows=reopen.workflows,
    )
    if unrecorded is not None:
        # The ledger is a database write whose statement is fixed, so what fails it is the database.
        activity.logger.warning(
            "could not record what the restart of the checks of %s started: %s",
            request.pr_url,
            unrecorded,
            extra={"problem": "outside"},
        )
    return True


async def _marks(repo: str, runs: list[code_hosts.CheckRun], wait: _Wait) -> dict[str, set[str]]:
    """What each failed check's job log says failed (code_hosts failure_marks), for as many checks as a fix run is
    given logs for, with a heartbeat after each read: a log read can take as long as its retries allow. A log that
    cannot be read names nothing: that check's re-run is judged by its name alone."""
    found: dict[str, set[str]] = {}
    jobs = [(run, run.actions_run) for run in runs if run.actions_run is not None]
    for run, run_id in jobs[: code_hosts.JOB_LOGS_MOST]:
        try:
            found[run.name] = set(await code_hosts.of().failure_marks(repo, run_id, run.name))
        except code_hosts.CodeHostError as err:
            activity.logger.warning(
                "the log of the failed check %s could not be read: %s", run.name, err, extra={"problem": "outside"}
            )
        activity.heartbeat(wait.waited)
    return found


def _earlier(task_id: str, sha: str, since: datetime | None = None) -> checks_again.Earlier:
    """What the task ran again before (checks_again.earlier). When the ledger cannot be read, nothing: a failed check
    is then re-run, as it was before the count, and the code host's count of a workflow run's attempts bounds a
    stopped check's start."""
    found = checks_again.earlier(task_id, sha, since)
    if found.error is not None:
        activity.logger.warning(
            "the checks re-run for %s could not be read: %s", task_id, found.error, extra={"problem": "work"}
        )
    return found


async def _record_start(
    task_id: str,
    sha: str,
    runs: list[code_hosts.CheckRun],
    most: int,
    situation: str,
    kind: str,
    retries: int | None = None,
) -> None:
    """One start of stopped checks in the ledger and on the task's timeline, in the words of a said.py kind true for a
    stop: which checks stopped and how, and that Muxxy started them again (checks_started, or base_checks_started for
    the default branch's). retries: the person's retries a pull request's start counts against
    (checks_again.earlier); None for the base's, which the code host's attempts count. A record that cannot be written
    is logged: the start stands."""
    names = [r.name for r in runs]
    said_ = ", ".join(names)
    because, did, next_step = said.remedy_words(kind, said.started_facts(runs))
    failed = await checks_again.record(
        task_id,
        sha,
        names,
        remedy=checks_again.START,
        situation=situation,
        because=because,
        did=did,
        next_step=next_step,
        most=most,
        # The checks started, the commit and the person's retries they count against (checks_again.earlier).
        finding={"checks": names, "commit": sha, "retries": retries} if retries is not None else None,
        # Each start at a commit is its own event, and a person's retry gives the checks a start again.
        retries=retries,
        apart=sorted(names),
    )
    if failed is not None:
        # The ledger is a database write whose statement is fixed, so what fails it is the database.
        activity.logger.warning("could not record the start of %s: %s", said_, failed, extra={"problem": "outside"})


async def _head_now(request: ChecksRequest) -> str:
    """The pull request's head now, which says a newer commit holds a stopped check. "" with no pull request named,
    and when it cannot be read: the head is then taken as unmoved."""
    if not request.pr_url or code_hosts.is_local(request.repo):
        return ""
    try:
        repo, number = code_hosts.pr_number(request.pr_url)
        return (await code_hosts.of().read_pull_request(repo, number)).head_sha or ""
    except code_hosts.CodeHostError as err:
        activity.logger.warning(
            "wait_checks: could not read the head of %s: %s", request.pr_url, err, extra={"problem": "outside"}
        )
        return ""


async def _usual(repo: str, wait: _Wait, run: code_hosts.CheckRun) -> int | None:
    """How long a check its time limit stopped usually takes (checks_again.usual_seconds), with the repo's checks read
    once a wait. None for another check, and when it cannot be read: a read that fails is logged and never fails the
    wait."""
    if not checks_again.at_limit(run):
        return None
    if wait.usual is None:
        wait.usual, err = await checks_again.usual_seconds(repo)
        if err is not None:
            activity.logger.warning(
                "wait_checks: could not read how long the checks of %s usually take: %s",
                repo,
                err,
                extra={"problem": "outside"},
            )
    return wait.usual.get(run.name)


async def _stopped_step(repo: str, run: code_hosts.CheckRun) -> str:
    """The step a check's job was running when the host stopped it at its time limit (checks_again.stopped_step). ""
    when it cannot be told: a read that fails is logged and never fails the wait."""
    step, err = await checks_again.stopped_step(repo, run)
    if err is not None:
        activity.logger.warning(
            "wait_checks: could not read the step %s stopped in: %s", run.name, err, extra={"problem": "outside"}
        )
    return step


async def _record_rerun(
    task_id: str,
    sha: str,
    names: list[str],
    most: int,
    situation: str,
    kind: str,
    retries: int | None = None,
    marks: Mapping[str, set[str]] | None = None,
) -> None:
    """One rerun of failed checks in the ledger and on the task's timeline, in the words of a said.py kind: which
    checks failed, and that Muxxy ran them again (checks_rerun, base_checks_rerun for the default branch's, and
    checks_once_more for one made once more because a fix run asked only for the checks changed nothing). A record
    that cannot be written is logged: the rerun stands. The once-more re-run (checks_again.UNCHANGED) has a finding
    that names its commit, which the wait counts it at (checks_again.earlier), and its event is apart from the re-run
    before it at the same commit."""
    said_ = ", ".join(names)
    unchanged = situation == checks_again.UNCHANGED
    # The checks re-run, and the person's retries they count against (checks_again.earlier).
    finding = {"checks": names, "retries": retries} if retries is not None else None
    # What each check's log said failed, so a later failure of it in another way gets a re-run (checks_again.earlier).
    kept = {name: sorted(marks[name]) for name in names if marks and marks.get(name)}
    if finding is not None and kept:
        finding = {**finding, checks_again.FAILURES: kept}
    if finding is not None and unchanged:
        finding = {**finding, "commit": sha, checks_again.ONCE_MORE: True}
    because, did, next_step = said.remedy_words(kind, said.named(names))
    failed = await checks_again.record(
        task_id,
        sha,
        names,
        remedy=checks_again.RERUN,
        situation=situation,
        because=because,
        did=did,
        next_step=next_step,
        most=most,
        finding=finding,
        # A person's retry gives the checks a re-run again, and one at the same commit is its own event.
        retries=retries,
        apart=(checks_again.ONCE_MORE,) if unchanged else (),
    )
    if failed is not None:
        # The ledger is a database write whose statement is fixed, so what fails it is the database.
        activity.logger.warning("could not record the re-run of %s: %s", said_, failed, extra={"problem": "outside"})


async def _suites_pending(request: ChecksRequest) -> bool:
    """Whether a workflow on the head commit has yet to start its jobs. A read that fails counts as none
    pending: the check runs listed decide, as they did before this was read."""
    try:
        return await code_hosts.of().pending_suites(request.repo, request.head_sha) > 0
    except code_hosts.CodeHostError as err:
        activity.logger.warning(
            "wait_checks: could not read the check suites of %s: %s",
            request.head_sha[:7],
            err,
            extra={"problem": "outside"},
        )
        return False


async def _required(request: ChecksRequest) -> list[str]:
    """The checks the pull request's base requires. A read that fails counts as none: the runs listed decide."""
    try:
        return await code_hosts.of().required_checks(request.repo, request.base)
    except code_hosts.CodeHostError as err:
        activity.logger.warning(
            "wait_checks: could not read the checks %s requires: %s", request.base, err, extra={"problem": "outside"}
        )
        return []


# How often a wait for checks looks whether its worker is stopping (_poll_pause).
STOP_LOOK_SECONDS = 1.0


async def _poll_pause() -> None:
    """The pause between two reads of a wait for checks. A stopping worker ends the wait at once: the wait has
    heartbeat what it waited, so its next attempt, on the new worker, takes it up there (workflows.RESUMES)."""
    waited = 0.0
    while True:
        if activity.is_worker_shutdown():
            raise ApplicationError("Worker is shutting down", type="WorkerShutdown")
        if waited >= CHECKS_POLL_SECONDS:
            return
        step = min(STOP_LOOK_SECONDS, CHECKS_POLL_SECONDS - waited)
        await asyncio.sleep(step)
        waited += step


@activity.defn
async def wait_checks(request: ChecksRequest) -> ChecksResult:
    """Waits until every check on the head commit has completed, and says how they ended: each check that did not
    pass goes to its owner (failures.of_check), and only a failure of the work's makes the answer failed."""
    details = activity.info().heartbeat_details
    waited = int(details[0]) if details else 0
    # A local bare repo has no code host, so it runs no checks.
    result = ChecksResult(state="none") if code_hosts.is_local(request.repo) else None
    wait = _Wait()
    restarted = False
    # When a check was last run again, in seconds of this wait; None while none was.
    rerun_at: int | None = None
    required = await _required(request) if result is None else []
    while result is None:
        wait.waited = waited
        if not await _reopened(request, wait, waited):
            # The restart's reopen has not shown a new run of each check it was for: until it does, or the wait for it
            # ends, no old result is judged.
            activity.heartbeat(waited)
            await _poll_pause()
            waited += CHECKS_POLL_SECONDS
            continue
        try:
            runs = await code_hosts.of().check_runs(request.repo, request.head_sha)
        except code_hosts.CodeHostError as err:
            raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err
        pending = [r.name for r in runs if r.status != "completed"]
        restarted = restarted or bool(pending)
        if rerun_at is not None and not restarted and not pending and waited - rerun_at < RERUN_SHOWS_SECONDS:
            # The jobs run again have not appeared yet: the old results are still the newest the host shows.
            activity.heartbeat(waited)
            await _poll_pause()
            waited += CHECKS_POLL_SECONDS
            continue
        settled = (runs and not pending) or (not runs and waited >= NO_CHECKS_SECONDS)
        if settled and waited < SUITES_WAIT_SECONDS and await _suites_pending(request):
            # A workflow is queued and none of its jobs is a check yet: what is listed is not all there will be.
            activity.heartbeat(waited)
            await _poll_pause()
            waited += CHECKS_POLL_SECONDS
            continue
        if settled and waited < SUITES_WAIT_SECONDS and code_hosts.checks_state(runs, required).missing:
            # A check the base requires has no run yet: GitHub may still start it. What else ran is not all there
            # is, as in a GitHub Actions outage when only another app's check reports. Past the wait the merge is
            # refused for it, and the Task Manager waits out the outage or starts the checks again.
            activity.heartbeat(waited)
            await _poll_pause()
            waited += CHECKS_POLL_SECONDS
            continue
        if runs and not pending:
            result = await _settle(request, runs, wait, waited)
            if result is not None:
                break
            if wait.ran_again:
                # A check was run again: this wait goes on for its new result.
                wait.ran_again = False
                rerun_at, restarted = waited, False
            activity.heartbeat(waited)
            await _poll_pause()
            waited += CHECKS_POLL_SECONDS
            continue
        if not runs and waited >= NO_CHECKS_SECONDS:
            result = ChecksResult(state="none")
            break
        activity.heartbeat(waited)
        await _poll_pause()
        waited += CHECKS_POLL_SECONDS
    if request.task_id:
        # The base's own failures ride beside the change's, as a merge commit's do (merge_checks).
        failed = [f.name for f in result.failed]
        stopped = [asdict(check) for check in result.stopped]
        payload = events.checks_payload(
            request.head_sha, result.state, failed, result.inherited, result.cause, stopped, result.head
        )
        events.emit(
            "pull_request_checks",
            payload,
            task_id=request.task_id,
            schema_version=events.CHECKS_VERSION,
            event_id=events.checks_id(
                request.task_id, request.head_sha, result.state, failed + [check.name for check in result.stopped]
            ),
        )
    activity.logger.info(
        "wait_checks: %s at %s: %s%s%s",
        request.repo,
        request.head_sha[:12],
        result.state,
        f" ({', '.join([f.name for f in result.failed] or [s.name for s in result.stopped])})"
        if result.failed or result.stopped
        else "",
        f", failing on the base too: {', '.join(result.inherited)}" if result.inherited else "",
    )
    return result


# How long a task waits for its merge commit's checks, deploys included, before it ends failed.
MERGE_CHECKS_SECONDS = 120 * 60


@activity.defn
async def wait_merge_checks(request: MergeChecksRequest) -> ChecksResult:
    """Waits until every check on a merge commit has completed, and says how they ended: each check that did not
    pass goes to its owner (failures.of_check), as on a pull request's head.

    A check that did not pass is judged by the same check on the newest commit of the base that contains the merge
    commit, when there is a newer one, whose run covers this merge too (_merge_runs). While the merge commit is the
    base's newest, the base's repair runs a check that failed or stopped there again first (_rerunning_merge). Then
    only a failure that is the work's goes to a fix run (_merge_answer). Gives up after MERGE_CHECKS_SECONDS with
    state pending, naming what still runs.
    """
    details = activity.info().heartbeat_details
    waited = int(details[0]) if details else 0
    result = ChecksResult(state="none") if code_hosts.is_local(request.repo) else None
    runs: list[code_hosts.CheckRun] = []
    repairs = result is None and bool(request.task_id) and await asyncio.to_thread(merge_wait_minutes) > 0
    if repairs:
        try:
            # Before its checks end: what they find is this task's to fix, so nothing else starts on it.
            await asyncio.to_thread(
                base_repair.watch, request.repo, request.base, request.merge_sha, request.task_id, ""
            )
        except Exception as err:  # noqa: BLE001 - the checks are waited on either way
            # The store is a database whose statements are fixed and tested, so what fails here is the database.
            activity.logger.warning(
                "wait_merge_checks: could not record the merge: %s", err, extra={"problem": "outside"}
            )
    while result is None:
        try:
            runs = await _merge_runs(request)
        except code_hosts.CodeHostError as err:
            raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err
        pending = [r.name for r in runs if r.status != "completed"]
        if runs and not pending:
            # As the base's repair counts them (failures.unpassed), so the two agree on what it runs again.
            unpassed = [r.name for r in failures.unpassed(runs)]
            # A job that failed by chance, or stopped, is run again before a fix run is paid for or a person asked.
            if unpassed and repairs and await _rerunning_merge(request):
                pending = unpassed
            else:
                result = await _merge_answer(request, runs, repairs)
                break
        if not runs and waited >= NO_CHECKS_SECONDS:
            result = ChecksResult(state="none")
            break
        if waited >= MERGE_CHECKS_SECONDS:
            result = ChecksResult(state="pending", failed=[FailedCheck(name, "still running") for name in pending])
            break
        activity.heartbeat(waited)
        await _poll_pause()
        waited += CHECKS_POLL_SECONDS
    if request.task_id:
        # The repo's deploy check as the task's goal's owner set it, else the registry's.

        with work.current().paid_by(((await _who_pays(request.task_id)) or {}).get("owner")).run():
            skipped = {run.name for run in runs if run.skipped}
            live = await asyncio.to_thread(_live, request.repo, result, skipped)
        # The base's own failures and stops, which this merge did not cause. A deploy among them means it is not live.
        if live.get("deploy_check") in [*result.inherited, *(check.name for check in result.stopped)]:
            live = {**live, "live": False}
        events.emit(
            "merge_checks",
            events.merge_checks_payload(
                request.merge_sha,
                result.state,
                [f.name for f in result.failed],
                request.round_no,
                live,
                result.inherited,
                result.cause,
                [asdict(check) for check in result.stopped],
            ),
            task_id=request.task_id,
            schema_version=events.MERGE_CHECKS_VERSION,
            event_id=events.stable_id(request.task_id, "merge_checks", request.merge_sha),
        )
    activity.logger.info("wait_merge_checks: %s at %s: %s", request.repo, request.merge_sha[:12], result.state)
    return result


async def _merge_answer(request: MergeChecksRequest, runs: list[code_hosts.CheckRun], repairs: bool) -> ChecksResult:
    """What a merge commit's completed checks come to: failures.of_check says whose each check that did not pass is,
    and failures.of_checks what they come to together, as for a pull request's head (_settle).

    What differs: a failure is the base's or another task's when _not_this_merges says so, and nothing here runs a
    check again. The base's repair does that, only on the base's newest commit (_rerunning_merge), so no check is
    startable here, and a check it started again counts its starts by its workflow run's attempts, as the repair
    does. A failure of the work's goes to a fix run, as before. A stop that is not the work's is the base's, as a
    failure the base has too is: it is left out of failed and listed in stopped with its cause, so a merge whose
    every other check passed has passed, and the base's repair asks a person about it (planner/base_fix.py). The run
    workflow takes the same steps for a passed answer as before, so this needs no patch.

    A failure an outage of GitHub Actions may have caused, a partial one too, is left to the base's repair the same
    way: it holds the check, runs it again on the base's newest commit once Actions is back, and what the check says
    then decides. So no fix run is paid for GitHub's own failure. With that repair off (repairs is False) nobody would
    run it again, so the failure stays the work's."""
    passed = sorted({r.name for r in runs if r.ended == code_hosts.PASSED})
    # As every reader of a commit's own checks counts them (failures.unpassed): a replaced check whose newer run is
    # here too is that run's, and one whose newer run is not here is a stop, which the base's repair has too.
    others = failures.unpassed(runs)
    failed = [r.name for r in others if r.ended == code_hosts.FAILED]
    stopped = [r for r in others if r.ended != code_hosts.FAILED]
    on_base = set(await _not_this_merges(request, failed)) if failed and repairs else set()
    systems = await outside.health() if others else outside.Health()
    actions = checks_again.of_actions(systems)
    back = systems.recovered_after(checks_again.ACTIONS, None)
    attempts, unread = await checks_again.attempts(request.repo, stopped)
    for run_id, _, err in unread:
        activity.logger.warning(
            "wait_merge_checks: could not read how often workflow run %s ran: %s; its checks count as run once",
            run_id,
            err,
            extra={"problem": "outside"},
        )
    starts = {r.name: checks_again.starts(r, attempts) for r in stopped}
    wait = _Wait()

    async def ask(run: code_hosts.CheckRun) -> failures.CheckFailure:
        if run.ended == code_hosts.FAILED:
            # One that ended before Actions came back is the outage's too, until it has run again.
            held = {**actions, "actions_partial": True} if checks_again.ended_before(run, back) else actions
            return checks_again.of_run(run, on_base=run.name in on_base, **(held if repairs else {}))
        usual = await _usual(request.repo, wait, run) if run.limit_seconds else None
        return checks_again.of_run(run, starts=starts[run.name], startable=False, usual_seconds=usual, **actions)

    answers = [(run, await ask(run)) for run in others]
    if any(run.ended == code_hosts.FAILED and found.step == failures.WAIT_FOR_ACTIONS for run, found in answers):
        await _repair_starts(request)
    state, _ = failures.of_checks(found for _, found in answers)
    # Each stop that goes to a person or waits for Actions; together they have the first cause of_checks names.
    left = [(run, found) for run, found in answers if found.cause]
    _, cause = failures.of_checks(found for _, found in left)
    stops = await _stops(request.repo, wait, left, {name for name, count in starts.items() if count})
    owned = {
        "passed": passed,
        "inherited": sorted(run.name for run, found in answers if found.step == failures.BASE_REPAIR),
        "cause": cause,
        "system": failures.CAUSES[cause].system if cause else "",
        "stopped": stops,
    }
    if state == "failed":
        return ChecksResult(state="failed", failed=await _work_failures(request.repo, wait, answers), **owned)
    if state in ("stopped", "replaced", "passed"):
        # A stop that is not the work's is the base's, and one a newer run replaced is nobody's: no fix run is spent.
        return ChecksResult(state="passed", **owned)
    # Never a pass for a state this does not know: a check to run again, or a state added later.
    raise UnknownChecksState(f"The wait for a merge commit's checks came to a state it does not know: {state}.", REPORT)


def _live(repo: str, result: ChecksResult, skipped: Collection[str] = ()) -> dict[str, Any]:
    """What a merge commit's checks say about the repo's deploy: the check that says a merge is live, and whether
    it passed. The check is the one the repo's settings name, else the one check whose name says it deploys
    (repos.found_deploy_check), among every check the merge ran. Nothing when there is none, or while that check has
    not ended (docs/technical-design.md). skipped: the checks that ended skipped. A skipped deploy deployed nothing,
    so it does not say whether the change is live."""
    from meta_harness.planner import repos

    try:
        named = repos.settings(repo).deploy_check
    except Exception as err:  # noqa: BLE001 - with no registry to read, the checks are said as they were before
        # The registry is read from the database, so what fails here is most often the database.
        activity.logger.warning(
            "the repo registry could not be read for %s's deploy check: %s", repo, err, extra={"problem": "outside"}
        )
        return {}
    # A repo whose settings name no deploy check: the merge's own check whose name says it deploys, when one does.
    ran = [*result.passed, *(check.name for check in result.failed), *result.inherited]
    named = named or repos.found_deploy_check([*ran, *(check.name for check in result.stopped)])
    if not named or result.state not in ("passed", "failed"):
        return {}
    failed = {check.name for check in result.failed}
    if named in skipped:
        return {"deploy_check": named}
    if result.state == "failed" and named not in failed:
        # Another check failed: whether the deploy ran is the checks' to say, one by one.
        return {"deploy_check": named}
    return {"deploy_check": named, "live": named not in failed}


async def _not_this_merges(request: MergeChecksRequest, failed: Collection[str]) -> list[str]:
    """The failed checks that are not this merge's to fix, so no fix run of this task is spent on them. Merges
    do not wait for one another, so a merge commit can show a failure it did not cause. Each failure has one
    owner, decided in this order:

    - It had already failed on the commit before the merge: the base's own repair has it (base_repair.py).
    - It failed on the merge commit itself: this task's. The task that merges next sees it as the first case.
    - It failed only on a newer commit that judged it (_merge_runs), as a deploy canceled here does. It is the
      task's that merged that commit, and this task's when no other task did.

    The base is looked at so that its repair starts. When it cannot be told, every failure is this merge's, as
    it was."""
    names = set(failed)
    try:
        # The commit before the merge is the base the change stood on (base_failures.py).
        before = await code_hosts.of().parent_of(request.repo, request.merge_sha)
        found = set(await base_failures.shared(request.repo, names, [before]))
        newest = await code_hosts.of().newest_containing(request.repo, request.base, request.merge_sha)
        if newest and newest != request.merge_sha:
            theirs = await asyncio.to_thread(base_repair.merged_by, request.repo, newest)
            if theirs and theirs != request.task_id:
                merge_runs = await code_hosts.of().check_runs(request.repo, request.merge_sha)
                found |= names - base_failures.failing(merge_runs)
        if found:
            await look_at_base(request.repo, request.base, request.task_id, "")
    except Exception as err:  # noqa: BLE001 - the failures then go to this task's fix run, as before
        # These steps ask the code host and the database; their failing is most often one of those.
        activity.logger.warning(
            "wait_merge_checks: whose failure it is could not be told: %s", err, extra={"problem": "outside"}
        )
        return []
    return sorted(found)


async def _repair_starts(request: MergeChecksRequest) -> None:
    """Looks at the base, so that its repair has the checks this merge leaves to it whichever goal's sweep comes next.
    A look that fails is made again by that sweep (planner/base_fix.py)."""
    try:
        await look_at_base(request.repo, request.base, request.task_id, "")
    except Exception as err:  # noqa: BLE001 - what the merge's checks come to does not wait on the look
        # These steps ask the code host and the database; their failing is most often one of those.
        activity.logger.warning(
            "wait_merge_checks: the base could not be looked at for its repair: %s", err, extra={"problem": "outside"}
        )


async def _rerunning_merge(request: MergeChecksRequest) -> bool:
    """Whether the merge commit's checks that failed or stopped are being run again, after starting that when it is
    due (base_repair.look). Only while it is the base's newest commit: an older one's deploy is never run again over
    a newer one's. When it cannot be told, what they said stands."""
    try:
        if await code_hosts.of().branch_head(request.repo, request.base) != request.merge_sha:
            return False
        found = await look_at_base(request.repo, request.base, request.task_id, "")
    except Exception as err:  # noqa: BLE001 - the failure then goes to a fix run, as it did before
        # These steps ask the code host and the database; their failing is most often one of those.
        activity.logger.warning(
            "wait_merge_checks: the base could not be looked at: %s", err, extra={"problem": "outside"}
        )
        return False
    return found.sha == request.merge_sha and found.state in (base_repair.RUNNING, base_repair.RERUNNING)


async def _merge_runs(request: MergeChecksRequest) -> list[code_hosts.CheckRun]:
    """The merge commit's checks, with each one that did not pass swapped for the same check on the base's newest
    commit that holds the merge, when there is a newer one.

    That commit's run covers this merge too, so it is the one that counts: a deploy that a later merge canceled,
    or that failed for a reason outside the code (a refused login, a provider's outage) and passed on the next
    commit, is not this merge's failure. A check that failed there too is. While the newer commit's run has not
    appeared, a check that stopped here waits for it: the base has moved past this commit, so the stop is nobody's
    (failures.newer_holds). A failed one waits only while that commit's checks are still running, and stands as
    failed once they are done without it.
    """
    runs = await code_hosts.of().check_runs(request.repo, request.merge_sha)
    unpassed = [r for r in runs if r.status == "completed" and r.ended != code_hosts.PASSED]
    if not unpassed:
        return runs
    newest = await code_hosts.of().newest_containing(request.repo, request.base, request.merge_sha)
    if not newest or newest == request.merge_sha:
        return runs
    later_runs = await code_hosts.of().check_runs(request.repo, newest)
    later = {r.name: r for r in later_runs}
    settled = bool(later_runs) and all(r.status == "completed" for r in later_runs)
    judged = []
    for run in runs:
        if run in unpassed and run.name in later:
            run = later[run.name]
        elif run in unpassed and (failures.newer_holds(run.ended, run.stop) or not settled):
            run = code_hosts.CheckRun(run.name, "queued", None, "")
        judged.append(run)
    return judged


def _committers(task_id: str) -> set[str]:
    """The models that committed to the task's current branch: the last finished run that wrote it (not a
    review or a fix), each run that handed it the work at a turn checkpoint (decision step_up) just before it, and
    the fix runs after it. A start over's earlier runs are left out: their commits are gone. None when they cannot be
    read: the author alone is then left out, as before."""
    if not task_id:
        return set()
    try:
        with db.session(autocommit=True) as conn:
            found = conn.execute(
                "SELECT candidate, route_tier, decision FROM run_service.run WHERE task_id = %s "
                "AND decision IN ('finished', 'step_up') AND route_tier IS DISTINCT FROM 'review' ORDER BY attempt_no",
                (task_id,),
            ).fetchall()
            wrote = [i for i, (_, tier, decision) in enumerate(found) if tier != "fix" and decision == "finished"]
            start = wrote[-1] if wrote else 0
            while start > 0 and found[start - 1][2] == "step_up":
                start -= 1
            rows = [(label,) for label, _, _ in found[start:]]
    except Exception as err:  # noqa: BLE001 - the author alone is left out, as before
        activity.logger.warning(
            "the models that committed to %s could not be read: %s", task_id, err, extra={"problem": "work"}
        )
        return set()
    models: set[str] = set()
    for (label,) in rows:
        try:
            models.add(routing.pinned(routing.replace_engine(str(label))).model)
        except routing.CandidateError:
            continue  # a pair no longer configured cannot be a reviewer either
    return models


@activity.defn
async def review_policy(author_model: str, fixer_model: str = "") -> ReviewPolicy:
    """The task policy's reviewer pairs, resolved against the active harness profiles, without any pair
    whose model wrote the pull request, so a different model always reviews. When the goal's owner pays with
    their own keys, a pair whose provider they have no key for is left out too: its run could not start. The model the
    goal's owner picked for reviews goes first, then the policy's order.
    fixer_model: the model that makes the review loop's fix runs, when it is not the one that wrote the pull
    request (a stronger model's, after fix_again). Its fixes land during the loop, after the reviewers are read."""
    policy = routing.task_policy()["review"]
    # The workflow's id is its task's, as goal_parallel_budget reads it.
    task_id = activity.info().workflow_id or ""
    owner = await _who_pays(task_id) or {}
    providers = owner.get("providers")
    # A planner from before the pick answers without it, as during a deploy: the policy's order then stands.
    pairs = overrides.pick_first(policy["reviewers"], owner.get("reviews_pick"))
    # Every model that committed to the task's branch wrote part of what is reviewed, and so does the loop's own fix
    # author: after fix_again, that is more than the first author.
    author = author_model.partition(":")[2]
    fixer = fixer_model.partition(":")[2]
    authors = {author, *([fixer] if fixer else []), *await asyncio.to_thread(_committers, task_id)}
    reviewers, unresolved, by_others = [], [], []
    for pair in pairs:
        try:
            candidate = routing.pinned(routing.replace_engine(pair))
        except routing.CandidateError as err:
            unresolved.append(f"{pair}: {err}")
            continue
        # By model, not engine: one model reached through two engines is still the author.
        if candidate.model == author:
            continue
        if providers is not None and routing.provider_of(candidate.engine) not in (None, *providers):
            continue
        reviewers.append(candidate)
        if candidate.model not in authors:
            by_others.append(candidate)
    return ReviewPolicy(
        # A model whose fix is on the branch reviews it only when no other model can: a review by a fix's
        # author is better than none.
        reviewers=by_others or reviewers,
        max_rounds=int(policy["max_rounds"]),
        unresolved=unresolved,
        merge_wait_minutes=merge_wait_minutes(),
        hold_minutes=int(policy.get("hold_minutes") or 0),
    )


@activity.defn
async def post_comment(request: CommentRequest) -> str:
    """Posts a comment on the task's pull request. A local repo has no pull request to comment on."""
    if code_hosts.is_local(request.repo):
        return ""
    try:
        repo, number = code_hosts.pr_number(request.pr_url)
        [body] = await _written("comment", [request.body], request.task_id, request.repo)
        signed = provenance.Provenance(provenance.COMMENT, task=request.task_id)
        return await code_hosts.of().comment(repo, number, body, provenance=signed)
    except code_hosts.CodeHostError as err:
        raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err


@activity.defn
async def base_health(request: BaseHealthRequest) -> BaseHealth:
    """How the base branch's newest commit's checks stand, so nothing merges onto a broken base.

    While a check there has failed, a pull request merged onto it would ship on top of a failure it did not
    cause, and its task would wait on, or try to fix, that failure. While checks there still run, no one
    knows yet. A local repo has no checks, and is healthy.
    """
    if code_hosts.is_local(request.repo):
        return BaseHealth(state="healthy")
    try:
        sha = await code_hosts.of().branch_head(request.repo, request.base)
        runs = await code_hosts.of().check_runs(request.repo, sha)
    except code_hosts.CodeHostError as err:
        raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err
    # Only a failure counts, as for whose a change's failure is: a stop is no failure of the base's code.
    failed = sorted(base_failures.failing(runs))
    if failed:
        return BaseHealth(state="failed", sha=sha, checks=failed)
    running = sorted({r.name for r in runs if r.status != "completed"})
    return BaseHealth(state="running" if running else "healthy", sha=sha, checks=running)


def merge_wait_minutes() -> int:
    """Repair the default branch, on the Advanced settings (`merge_wait_minutes`), read now. No merge waits for the
    base now. Above 0, a base whose checks fail is repaired. 0: nothing looks at the base."""
    from meta_harness.config import advanced

    return int(advanced.value("merge_wait_minutes"))


async def look_at_base(repo: str, base: str, task_id: str, goal_id: str) -> base_repair.Base:
    """base_repair.look for a task: a rerun or a start it makes goes on the task's timeline, each in words true for
    it."""
    found = await base_repair.look(repo, base, goal_id)
    if not found.reran and not found.started:
        return found
    most = await asyncio.to_thread(base_repair.most_reruns)
    if found.reran:
        await _record_rerun(task_id, found.sha, found.reran, most, "base_failed", "base_checks_rerun")
    if found.started:
        await _record_start(task_id, found.sha, found.started, most, "base_stopped", "base_checks_started")
    return found


@activity.defn
async def repair_base(request: BaseRepairRequest) -> BaseRepair:
    """Takes the next step to repair a base whose checks fail, and holds no merge for it.

    A pull request merges when main is better with it than without it (first principle 2): its own checks and
    review passed on the current base, and the base's own failure is separate work with its own fix
    (base_repair.py). So the answer is always healthy. A workflow waits only on an answer that is not, which an
    earlier version of this activity gave."""
    if code_hosts.is_local(request.repo) or await asyncio.to_thread(merge_wait_minutes) <= 0:
        return BaseRepair("healthy")
    try:
        await look_at_base(request.repo, request.base, request.task_id, request.goal_id)
    except Exception as err:  # noqa: BLE001 - the merge goes on; the next look repairs it
        # The look asks the code host and the database; its failing is most often one of those.
        activity.logger.warning(
            "repair_base: %s's checks could not be looked at: %s", request.repo, err, extra={"problem": "outside"}
        )
    return BaseRepair("healthy")


def _closing() -> str:
    """What closes every run prompt: the charter, which says what the run is for, then the writing rules."""
    return "\n\n".join(part for part in (charter.block(), writing_rules.block()) if part)


@activity.defn
async def loop_prompt(request: LoopPromptRequest) -> str:
    """A review, fix or already-done check's prompt (config/prompts, loop_template). A fix run is told what
    the pull request's earlier rounds asked for, a review's findings or failed checks, and what their fix runs said,
    the first fix run after a send-back too (earlier_rounds.py), and the repo's
    own checks, to which it leaves the rest (own_checks.py). It closes with the
    charter (charter.py), so the reviewer and the fix are held to the same bar, then the writing rules. A review's shows the pull
    request's description as it stands, since the reviewer judges what it explains (why a file outside the
    task's paths changed) and has no other way to read it. A review's holds the pull-request-review skill's shipped
    text, with review-core's first (REVIEW_SKILL), so every reviewer gets the one standard whatever its profile."""
    values: dict[str, prompts.Piece] = {
        "repo": request.repo,
        "title": request.title,
        "description": request.description,
        # A review and an already-done check are told the acceptance checks as before: a review reads what the
        # code host's checks ran from their results (_checks_rule).
        "checks": own_checks.listed(request.checks, ()),
        "base": request.base,
        "writing_rules": _closing(),
    }
    name = loop_template(request.kind)
    if name == loop_template("review"):
        values |= {
            "branch": request.branch,
            "paths": issue_text.paths_rule(request.description, request.kind),
            "previous": _previous(request),
            "checks_rule": _checks_rule(request) + await _uncovered(request),
            "pr_description": await _pr_description(request),
            "skill": shipped_skills.shipped_text(REVIEW_SKILL),
        }
    elif name == loop_template("already_done"):
        # A line of the answer that reads as the block's end would close it early: the answer is a model's words.
        answer = request.answer.replace("--- end of the run's answer ---", "")[:ANSWER_CHARS].strip()
        values["answer"] = answer or prompts.render("already-done-said-nothing").text
    else:
        on_base, own = await asyncio.gather(_failing_on_base(request), own_checks.names(request.repo))
        values |= {
            "branch": request.branch,
            "round_no": str(request.round_no),
            "requested": _requested(request, on_base),
            "paths": issue_text.paths_rule(request.description, request.kind),
            "earlier": await asyncio.to_thread(earlier_rounds.read, events.client(), request.task_id),
            **own_checks.values(own_checks.FIX, request.repo, own, request.checks),
        }
    return prompts.render(name, **values).text


# How much of the answer of a run that changed nothing its check is shown.
ANSWER_CHARS = 6000
# How much of a pull request's description a review prompt shows.
PR_DESCRIPTION_CHARS = 8000


async def _uncovered(request: LoopPromptRequest) -> str:
    """What a review is told of the changed lines no test runs, when the repo's checks reported them on the
    pull request. The report is the checks' output, so it is data. Nothing when there is no report or it
    cannot be read: the review goes on as it did before."""
    if not request.pr_url or request.pr_url.startswith("file://"):
        return ""
    try:
        repo, number = code_hosts.pr_number(request.pr_url)
        report = await code_hosts.of().uncovered_lines(repo, number)
    except (code_hosts.CodeHostError, ValueError) as err:
        # Most often the code host; a ValueError would be a pull request URL this code could not read.
        activity.logger.warning(
            "the changed lines' coverage of %s could not be read: %s", request.pr_url, err, extra={"problem": "outside"}
        )
        return ""
    if not report:
        return ""
    # No line of the report may look like a prompt marker, so it cannot close its block.
    report = task_text(report)
    return " " + prompts.render("review-uncovered", report=report).text


async def _pr_description(request: LoopPromptRequest) -> str:
    """The pull request's description as the code host has it now, so an operator's edit counts. Says so when
    it cannot be read: the reviewer then knows it has not seen it, and does not take it for empty."""
    if not request.pr_url:
        return prompts.render("pr-description-none").text
    if request.pr_url.startswith("file://"):
        # A local repo's pull request is the file publish wrote.
        record = Path(request.pr_url.removeprefix("file://"))
        body = record.read_text(encoding="utf-8").strip() if record.is_file() else ""
    else:
        try:
            repo, number = code_hosts.pr_number(request.pr_url)
            body = str((await code_hosts.of().pull_request(repo, number)).get("body") or "").strip()
        except code_hosts.CodeHostError as err:
            if not err.retryable:
                return prompts.render("pr-description-unread").text
            raise ApplicationError(str(err), type="CodeHostError") from err
    if not body:
        return prompts.render("pr-description-empty").text
    return (
        body
        if len(body) <= PR_DESCRIPTION_CHARS
        else body[:PR_DESCRIPTION_CHARS] + "\n" + prompts.render("pr-description-cut").text
    )


def _findings(findings: list[dict], ids: bool = False) -> list[str]:
    """Each finding as a numbered line, with its file and line when it names them. ids: lead each that has one
    with its id (round.number), for a reviewer to judge it by."""
    lines = []
    for n, finding in enumerate(findings, 1):
        where = finding.get("path") or ""
        if where and finding.get("line"):
            where += f" line {finding['line']}"
        named = f"[id {finding['id']}] " if ids and finding.get("id") else ""
        lines.append(f"{n}. {named}{where + ': ' if where else ''}{finding['body']}")
    return lines


async def _failed_checks(repo: str, runs: list[code_hosts.CheckRun]) -> list[FailedCheck]:
    """The checks that failed, each with its job's own log when the code host has one: a check a GitHub Actions
    job ran says almost nothing in its summary, and a fix run then starts from a name alone. A log that
    cannot be read leaves the summary, which is what the fix run had before."""
    failed = []
    for run in runs:
        if run.ended == code_hosts.PASSED:
            continue
        log = ""
        if (
            run.actions_run
            and run.ended == code_hosts.FAILED
            and sum(1 for f in failed if f.log) < code_hosts.JOB_LOGS_MOST
        ):
            try:
                log = await code_hosts.of().failed_job_log(repo, run.actions_run, run.name)
            except code_hosts.CodeHostError as err:
                activity.logger.warning(
                    "the log of the failed check %s could not be read: %s", run.name, err, extra={"problem": "outside"}
                )
        failed.append(FailedCheck(run.name, run.summary, log))
    return failed


# How long a fix run's prompt waits to learn which of its failed checks the base fails too. The prompt's activity
# has 30 seconds in all; past this, the fix run gets the prompt it got before.
BASE_LOOK_SECONDS = 15.0


async def _failing_on_base(request: LoopPromptRequest) -> dict[str, FailedCheck]:
    """The pull request's failed checks that fail on its base's newest commit too, by name, each with the base's
    own log. The task that repairs the base fixes those (base_repair.py, planner/base_fix.py). When each fix run
    fixed them too, every pull request open at the time changed the same lines, and they conflicted. wait_checks
    leaves out a failure the base shared when it ended (base_failures.py), so this finds one only when the base
    failed it after that, or could not be read then.

    Nothing for a conflict, for a merge's fix (whose base failures are left out already: _not_this_merges), for a
    local repo, for the task that repairs the base, and when the base cannot be read in BASE_LOOK_SECONDS: the fix
    run then gets the prompt it got before."""
    names = {check.name for check in request.failed_checks}
    if not names or request.merged_pr or request.conflict or not request.base or code_hosts.is_local(request.repo):
        return {}
    from meta_harness.run_service import base_checks

    async def look() -> dict[str, FailedCheck]:
        sha = await code_hosts.of().branch_head(request.repo, request.base)
        runs = await code_hosts.of().check_runs(request.repo, sha) if sha else []
        shared = names & base_failures.failing(runs)
        failing = [run for run in runs if run.name in shared]
        if not failing or await asyncio.to_thread(base_checks.repairs_base, request.task_id):
            return {}
        return {check.name: check for check in await _failed_checks(request.repo, failing)}

    try:
        return await asyncio.wait_for(look(), BASE_LOOK_SECONDS)
    except (code_hosts.CodeHostError, TimeoutError) as err:
        activity.logger.warning(
            "a fix run's prompt could not tell which failed checks %s's base fails too: %s",
            request.repo,
            str(err) or "it took too long",
            extra={"problem": "outside"},
        )
        return {}


def _failed_check_said(check: FailedCheck) -> str:
    """One failed check for a fix run's prompt: its job's log up to where it failed, else its summary, else that the
    code host kept no output. The log is what the repository's own code printed, so it is data. A check that
    stopped at its time limit twice, at twice its usual time or more, is told as that: the change makes it run too
    long, and the fix is in the change, never a higher limit."""
    if check.stop == code_hosts.TIME_LIMIT and check.limit_seconds and check.usual_seconds:
        # The fix run's prompt is English, so its times read in en-US whatever the display setting says.
        limit = display.duration(check.limit_seconds, before_noun=True, locale=display.DEFAULT_LOCALE)
        usual = display.duration(check.usual_seconds, words=True, locale=display.DEFAULT_LOCALE)
        if check.step:
            return prompts.render("fix-check-limit", name=check.name, limit=limit, usual=usual, step=check.step).text
        return prompts.render("fix-check-limit-no-step", name=check.name, limit=limit, usual=usual).text
    if check.log:
        return prompts.render("fix-check-log", name=check.name, log=check.log).text
    return prompts.render(
        "fix-check", name=check.name, summary=check.summary or prompts.render("fix-check-nothing-kept").text
    ).text


def _checks_rule(request: LoopPromptRequest) -> str:
    """What a review does about the acceptance checks. A review starts only once the code host's checks have
    passed at the reviewed commit, so running them all again spends turns to learn what is known."""
    from meta_harness.run_service import base_checks

    on_base = base_checks.said_to_review(request.base_failing)
    if not request.passed_checks:
        return prompts.render("review-checks-run").text + on_base
    return prompts.render("review-checks-passed", checks=", ".join(request.passed_checks)).text + on_base


def _previous(request: LoopPromptRequest) -> str:
    """What a review after the first judges first: the round before's findings, so the loop converges on them
    instead of starting over."""
    if not request.previous_findings:
        return prompts.render("review-first").text
    summary = request.previous_summary
    judged = [f["id"] for f in request.previous_findings if f.get("id")]
    return prompts.render(
        "review-later",
        round=str(request.round_no),
        summary=prompts.render("review-later-summary", summary=summary).text + "\n\n" if summary else "",
        findings="\n".join(_findings(request.previous_findings, ids=True)),
        judged="\n\n" + prompts.render("review-judged", ids=", ".join(judged)).text if judged else "",
    ).text


def _requested(request: LoopPromptRequest, on_base: dict[str, FailedCheck] | None = None) -> str:
    """What a fix run answers: a merge conflict, each failed check with its output, or each finding. on_base: the
    failed checks the base fails too, by name, with the base's own log (_failing_on_base)."""
    if request.merged_pr:
        parts = [prompts.render("fix-merged", pr=request.merged_pr, base=request.base).text]
        for check in request.failed_checks:
            parts.append(_failed_check_said(check))
        return "\n\n".join(parts)
    if request.conflict:
        return prompts.render("fix-conflict", base=request.base).text
    if request.failed_checks:
        parts = [prompts.render("fix-failed").text]
        for check in request.failed_checks:
            parts.append(_failed_check_said(check))
            if base := (on_base or {}).get(check.name):
                log = base.log or base.summary or prompts.render("fix-check-nothing-kept").text
                parts.append(prompts.render("fix-check-on-base", name=check.name, log=log).text)
        return "\n\n".join(parts)
    said = (
        prompts.render("fix-findings-summary", summary=request.summary).text
        if request.summary
        else prompts.render("fix-findings").text
    )
    return "\n".join([said, *_findings(request.findings)])


@activity.defn
async def post_review(request: PostReviewRequest) -> str:
    """Posts a review run's verdict and findings on the pull request, and records it. Returns the review's URL."""
    review = request.review
    findings = [dict(f) for f in review.get("findings") or []]
    follow = set(request.follow_ups)
    # A round whose findings are all follow-ups lets the pull request merge: that is its verdict.
    verdict = "clean" if findings and follow >= set(range(len(findings))) else review["verdict"]
    # The review's summary goes through the writing pass before it is posted, while each finding's plain lines are
    # checked and written where they must be (plain_lines.worded). The finding itself goes out as the reviewer wrote
    # it, under those lines. The fix run still gets the review as the run wrote it.
    wrote, evidence = str(review.get("summary") or ""), [str(f.get("body") or "") for f in findings]
    paid = await _paid_for(request.task_id, request.repo)
    with paid.run(), spend.recorded_on("writing_checked"):
        summary, worded = await asyncio.gather(
            _ready("review", wrote, outbound.Context(outbound.GITHUB, outbound.BODY, outbound.GENERATED)),
            plain_lines.worded(
                [plain_lines.Finding(f, text) for f, text in zip(findings, evidence, strict=True)],
                "change",
                f"task {request.task_id or request.repo}'s review, round {request.round_no}",
                paid,
            ),
        )
    placed = [bool(f.get("path") and f.get("line")) for f in findings]
    for n, (finding, one, text) in enumerate(zip(findings, worded, evidence, strict=True)):
        drawn = plain_lines.drawn(one.lines, text, purpose="What the change is for")
        if n in follow:
            drawn = "Follow-up, not blocking:" + ("\n\n" if one.lines else " ") + drawn
        # One GitHub shows on its line is a comment of its own; the rest are listed in the review's body.
        goes = outbound.Context(outbound.GITHUB, outbound.COMMENT if placed[n] else outbound.BODY, outbound.AS_WRITTEN)
        finding["body"] = await _ready("review", drawn, goes)
    _record_pass(
        "review",
        request.task_id,
        [wrote, *evidence],
        [summary, *(f["body"] for f in findings)],
        [*outbound.writing_outcomes([summary]), *(one.outcome for one in worded)],
        round=request.round_no,
    )
    body = "\n".join(
        [
            f"**Muxxy review, round {request.round_no}**: `{verdict}`, by `{display.model_name(request.reviewer)}`",
            "",
            summary,
        ]
        + (
            [
                "",
                f"{len(follow)} of the findings are follow-ups, so they do not block the merge: the default branch "
                "is better with this pull request than without it. Each is worth its own issue.",
            ]
            if follow
            else []
        )
        + (
            [""]
            + [
                outbound.listed(f"`{f['path']}`" if f.get("path") else "", f["body"])
                for f, inline in zip(findings, placed, strict=True)
                if not inline
            ]
            if findings
            else []
        )
    )
    comments = [
        {"path": f["path"], "line": f["line"], "side": "RIGHT", "body": f["body"]}
        for f, inline in zip(findings, placed, strict=True)
        if inline
    ]
    signed = provenance.Provenance(
        provenance.REVIEW, task=request.task_id, model=request.reviewer, round=request.round_no
    )
    # The body as composed here goes out through the pipeline as a whole.
    body = await _sealed(body)
    if code_hosts.is_local(request.repo):
        ref = ref_for(activity.info().workflow_id)
        path = sandbox.task_dir_for(ref) / f"review-{request.round_no}.md"
        listed = "\n".join(outbound.listed(f"`{c['path']}` line {c['line']}", c["body"]) for c in comments)
        path.write_text(provenance.stamp(f"{body}\n\n{listed}", signed) + "\n", encoding="utf-8")
        url = f"file://{path}"
    else:
        try:
            repo, number = code_hosts.pr_number(request.pr_url)
            url = await code_hosts.of().post_review(repo, number, request.head_sha, body, comments, provenance=signed)
        except code_hosts.CodeHostError as err:
            raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err
    if request.task_id:
        # Before the review itself, so a page that reads again when the review is recorded finds the lines too.
        for n, one in enumerate(worded, start=1):
            if one.by_writer:
                events.emit(
                    "finding_worded",
                    {
                        "round": request.round_no,
                        "finding": n,
                        "purpose": one.lines.purpose,
                        "problem": one.lines.problem,
                        "fix": one.lines.fix,
                    },
                    task_id=request.task_id,
                    event_id=events.stable_id(request.task_id, "finding_worded", request.round_no, n),
                )
        events.emit(
            "pull_request_reviewed",
            {
                "round": request.round_no,
                "verdict": verdict,
                "reviewer": request.reviewer,
                "head_sha": request.head_sha,
                "findings": len(findings) - len(follow),
                "review_url": url,
                # Which findings (from 1) are follow-ups, for the task's Reviews tab.
                "follow_ups": sorted(n + 1 for n in follow),
                # What the review's body says it came from, for the task's page.
                "provenance": provenance.payload(signed),
            },
            task_id=request.task_id,
            event_id=events.stable_id(request.task_id, "pull_request_reviewed", request.round_no),
        )
        for judged in resolved(review.get("previous"), request.round_no):
            events.emit(
                "finding_resolved",
                {**judged, "judged_in": request.round_no, "reviewer": request.reviewer},
                task_id=request.task_id,
                event_id=events.stable_id(request.task_id, "finding_resolved", judged["round"], judged["finding"]),
            )
    return url


def resolved(previous: Any, round_no: int) -> list[dict]:
    """The reviewer's judgments of earlier findings, each as round, finding and outcome. One whose id is not of
    the round.number form, or names this round or a later one, is left out: the ids came from a model."""
    found = []
    for item in previous if isinstance(previous, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("fixed"), bool):
            continue
        made, _, number = str(item.get("id") or "").partition(".")
        if not (made.isdigit() and number.isdigit()) or not 0 < int(made) < round_no or int(number) < 1:
            continue
        outcome = "fixed" if item["fixed"] else "not_fixed"
        found.append({"round": int(made), "finding": int(number), "outcome": outcome})
    return found


# How far from a changed line a finding still counts as on the change: a finding names the line it is about,
# which may sit just beside the lines a fix touched.
NEAR_CHANGE = 3
# How far from the round before's finding a finding counts as the same one raised again.
NEAR_PREVIOUS = 15


def follow_ups(
    findings: list[dict], previous: list[dict], changed: dict[str, list[tuple[int, int]]] | None
) -> list[int]:
    """Which findings (by index) are new findings on code the round before passed and nothing has changed
    since. Those do not hold the merge: a review that keeps finding something new in code it already read
    would never let a pull request through. A finding that names no place, that is on a line changed since,
    or that the round before raised too (the same file, near the same line), still holds it. With the change
    unreadable, every finding holds it."""
    if changed is None:
        return []
    found = []
    for n, finding in enumerate(findings):
        path, line = finding.get("path"), finding.get("line")
        if not path:
            continue
        again = any(
            p.get("path") == path
            and (not line or not p.get("line") or abs(int(p["line"]) - int(line)) <= NEAR_PREVIOUS)
            for p in previous
        )
        if again:
            continue
        ranges = changed.get(path)
        if ranges is not None and (not line or any(a - NEAR_CHANGE <= int(line) <= b + NEAR_CHANGE for a, b in ranges)):
            continue
        found.append(n)
    return found


@activity.defn
async def review_follow_ups(request: FollowUpsRequest) -> list[int]:
    """The findings of a review after the first that are follow-ups (follow_ups), read against what changed
    on the branch since the round before's head."""
    try:
        changed = await code_hosts.of().changed_lines(request.repo, request.since, request.head_sha)
    except code_hosts.CodeHostError as err:
        raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err
    return follow_ups(request.findings, request.previous, changed)


async def _branch_of(ref: str, run_id: str) -> str:
    """The branch a run's work was committed to."""
    try:
        return await code_hosts.branch_at(sandbox.workspace_for(ref, run_id), sandbox.git_dir_for(ref, run_id))
    except code_hosts.CodeHostError as err:
        raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err


async def leaves_it_to_review(goal_id: str, task_id: str = "") -> bool:
    """Whether what a person would approve is left to a security review: by the goal's level, Assertive and YOLO,
    or by the sysadmin's YOLO on the task's change (tasks/approvals.py). Read when it is needed, so a change of level
    applies at once. Never for a task of no goal with no such YOLO.

    task_id: the task whose change it is. A Muxxy dev's change to Muxxy's own repo is left to it by the sysadmin's
    YOLO alone, whatever its goal's level."""
    from meta_harness.planner.store import MERGES_ITSELF

    if await change_gate.yolo_covers(task_id):
        return True
    if not goal_id:
        return False
    if task_id and await change_gate.a_devs(task_id):
        return False
    planner = clients.planner(strict=True)
    try:
        goal = await asyncio.to_thread(lambda: planner.get(goal_id))
    except Exception as err:  # noqa: BLE001 - an unreachable planner is retried by the activity's policy
        raise ApplicationError(
            f"could not read goal {goal_id} from the planner: {err}", type="PlannerUnavailable"
        ) from err
    return goal.get("autonomy") in MERGES_ITSELF


@activity.defn
async def asks_nobody(goal_id: str, task_id: str = "") -> bool:
    """Whether a review's findings go to their fix run with no person asked: by the goal's level, read when it is
    needed (leaves_it_to_review), or by the sysadmin's YOLO on this task's change to Muxxy's own repo."""
    if await change_gate.yolo_covers(task_id):
        return True
    return await leaves_it_to_review(goal_id)


def _reviewed(task_id: str, subject: str) -> security_review.Verdict | None:
    with db.session(autocommit=True) as conn:
        return security_review.kept(conn, task_id, subject)


def _fix_taken(task_id: str, subject: str) -> bool:
    with db.session(autocommit=True) as conn:
        return security_review.take_fix(conn, task_id, subject)


async def _as_result(verdict: security_review.Verdict, task_id: str, subject: str) -> SecurityResult:
    """A kept verdict as the workflow reads it. One that did not pass takes the task's fix run when one is left."""
    fix = None if verdict.passed else await asyncio.to_thread(_fix_taken, task_id, subject)
    return SecurityResult(True, verdict.passed, verdict.summary, verdict.findings, subject=subject, fix=fix)


async def review_passed(task_id: str, goal_id: str, subject: str) -> bool:
    """Whether a security review passed exactly this subject, for a task whose goal's level leaves it to one
    now. The push and the merge ask this themselves, so nothing the workflow is told lets either through."""
    if not task_id or not await leaves_it_to_review(goal_id, task_id):
        return False
    verdict = await asyncio.to_thread(_reviewed, task_id, subject)
    return bool(verdict and verdict.passed)


async def _pull_change(repo: str, number: int, head_sha: str) -> tuple[str, str]:
    """The pull request's whole change at exactly this commit, as security_review.pull_change gives it. Its
    commit is read before and after its files, so the files are that commit's.

    Raises:
        ReviewError: It is at another commit, or its change cannot be read whole.
    """
    before = (await code_hosts.of().read_pull_request(repo, number)).head_sha
    files = await code_hosts.of().pull_request_files(repo, number)
    after = (await code_hosts.of().read_pull_request(repo, number)).head_sha
    if not before == after == head_sha:
        raise security_review.ReviewError("the pull request has another commit now")
    return security_review.pull_change(files, OPERATOR_MERGE_PATHS)


@activity.defn
async def security_prompt(request: SecurityRequest) -> SecurityResult:
    """What a security review of the change needs: the verdict it already has, or the prompt for a review run.
    Not asked when the goal's level leaves the change to a person, or when a pull request changes nothing that
    runs with the control plane's access."""
    if code_hosts.is_local(request.repo) or not await leaves_it_to_review(request.goal_id, request.task_id):
        return SecurityResult(asked=False)
    subject = request.subject
    try:
        if request.pr_url:
            repo, number = code_hosts.pr_number(request.pr_url)
            if not await operator_merge_paths(repo, number):
                return SecurityResult(asked=False)
            subject, change = await _pull_change(repo, number, request.head_sha)
        else:

            def read() -> str:
                with db.session(autocommit=True) as conn:
                    return workflow_changes.diff_of(conn, request.task_id, subject)

            change = await asyncio.to_thread(read)
        if verdict := await asyncio.to_thread(_reviewed, request.task_id, subject):
            return await _as_result(verdict, request.task_id, subject)
        text = security_review.prompt(request.repo, request.title, request.description, change, HELD_PATHS)
    except code_hosts.CodeHostError as err:
        if err.retryable:
            raise ApplicationError(str(err), type="CodeHostError") from err
        return SecurityResult(asked=True, why=str(err))
    except security_review.ReviewError as err:
        activity.logger.warning("security review of %s: %s", request.task_id, err, extra={"problem": "work"})
        return SecurityResult(asked=True, why=str(err))
    return SecurityResult(asked=True, subject=subject, prompt=text)


@activity.defn
async def keep_security_review(request: SecurityVerdict) -> SecurityResult:
    """Keeps a security review run's verdict and records it on the task's timeline. Returns the one that
    stands: the first for its subject."""
    verdict = security_review.judged(request.review, request.reviewer)

    def keep() -> security_review.Verdict:
        with db.session(autocommit=True) as conn:
            security_review.keep(conn, request.task_id, request.subject, verdict)
            return security_review.kept(conn, request.task_id, request.subject) or verdict

    stands = await asyncio.to_thread(keep)
    events.emit(
        "security_reviewed",
        {
            "subject": request.subject,
            "passed": stands.passed,
            "summary": stands.summary,
            "findings": len(stands.findings),
            "goal_id": request.goal_id,
            "reviewer": stands.reviewer,
            "run_id": request.run_id,
            "template": security_review.TEMPLATE,
        },
        task_id=request.task_id,
        # The version that names the prompt. Its id does too: a change read under two prompts is two events.
        schema_version=2,
        event_id=events.stable_id(request.task_id, "security_reviewed", request.subject, security_review.TEMPLATE),
    )
    return await _as_result(stands, request.task_id, request.subject)


@activity.defn
async def goal_auto_merge(goal_id: str) -> bool:
    """Whether the goal merges its clean pull requests, read when the merge is due, so a change applies at once."""
    planner = clients.planner(strict=True)
    try:
        goal = await asyncio.to_thread(lambda: planner.get(goal_id))
    except Exception as err:  # noqa: BLE001 - an unreachable planner is retried by the activity's policy
        raise ApplicationError(
            f"could not read goal {goal_id} from the planner: {err}", type="PlannerUnavailable"
        ) from err
    # A System health fix merges as soon as it is ready, as any goal's does.
    return bool(goal.get("auto_merge"))


@activity.defn
async def goal_merge_opens(goal_id: str) -> str:
    """When Muxxy merges this goal's clean pull request later: always "", since every goal that merges by itself
    merges at once. Kept registered for RunTask workflows that still call it (the merge-off-hours-said patch),
    so they replay."""
    return ""


# Paths whose changes run with the control plane's own authority once merged: CI workflows run with the repo's
# secrets, and a deploy applies its Terraform as the project's owner and its scripts as root on the VM. A pull
# request that changes one is never merged on its review alone. At Chill and Standard an operator asks for the
# merge, and the supervisor's merge does not count as one. At Assertive and YOLO a security review by another
# model has to pass the commit first (security_review.py).
# The files that define these controls are held as well, so a change cannot loosen the gate on its own merge.
# Each path is a prefix, with the control it holds.
HELD_PATHS: dict[str, str] = {
    ".github/": "CI workflows, which run with the repo's secrets",
    "deploy/": "the deploy, which applies Terraform as the project's owner and runs scripts as root on the VM",
    "src/meta_harness/versioning.py": "the version the deploy and the VM's boot script name",
    "src/meta_harness/run_service/activities.py": "this list, and the merge that reads it",
    "src/meta_harness/code_hosts/": "the push gate and every write to the code host",
    "src/meta_harness/run_service/security_review.py": "the security review a held change needs at Assertive",
    "src/meta_harness/run_service/repo_holder.py": "whose changes may reach Muxxy's own repo",
    "src/meta_harness/run_service/merge_as.py": "whose GitHub access merges a change a sysadmin approved",
    "src/meta_harness/run_service/merge_credit.py": "whom a merge to Muxxy's own repo credits",
    "src/meta_harness/planner/former_devs.py": "what ends when a person stops being a Muxxy dev",
    "src/meta_harness/logins.py": "which person a GitHub account is",
    "src/meta_harness/prompts.py": "where every prompt, the security review's among them, is read from",
    "src/meta_harness/tasks/workflow_changes.py": "a person's approval of a workflow change",
    "src/meta_harness/tasks/approvals.py": "a person's approval of a Muxxy dev's change to Muxxy's own repo",
    "src/meta_harness/tasks/approval_api.py": "who may approve such a change, and what they are shown",
    "src/meta_harness/tasks/pushes.py": "which commits on such a change are Muxxy's own",
    "src/meta_harness/run_service/change_gate.py": "the gate that holds such a change until a person approves it",
    "src/meta_harness/run_service/change_facts.py": "what the gate reads of a pull request",
    "src/meta_harness/run_service/sandbox.py": "the sandbox a run is kept in",
    "src/meta_harness/run_service/workflows.py": "when a task's change is reviewed, held, pushed and merged",
    "src/meta_harness/tasks/service.py": "who may retry, merge, approve or raise the spend limit of a task",
    "src/meta_harness/owners.py": "whose tasks and goals a request may read and change",
    "src/meta_harness/auth.py": "sign-in and the roles a person has",
    "src/meta_harness/access_levels.py": "what each role reads, approves and changes",
    "src/meta_harness/acting.py": "whose GitHub access a task's work uses",
    "src/meta_harness/planner/muxxy_devs.py": "who is a Muxxy dev, and whose words an issue holds",
    "src/meta_harness/planner/change_authors.py": "whose change a pull request is, and who approves it",
    "src/meta_harness/planner/trust.py": "how far a Muxxy dev is trusted",
    "src/meta_harness/planner/trust_api.py": "who may read and change a Muxxy dev's trust record",
    "src/meta_harness/planner/users.py": "who may sign in, and the role each person has",
    "src/meta_harness/supervisor/rules.py": "what the Task Manager does by itself and what it asks a person",
    "src/meta_harness/supervisor/remedies/raise_limit.py": "how far a task's spend limit is raised with nobody asked",
    "src/meta_harness/planner/store.py": "a goal's autonomy, its budget and whether it merges by itself",
    "images/": "the harness image every run starts from",
    "samples/temporal-run-task/Makefile": "the egress allow list, which production builds its proxy from",
    "samples/temporal-run-task/egress-proxy/": "the egress proxy production runs",
    "samples/temporal-run-task/stack.sh": "the egress allow list production starts its proxy with",
    "config/": "models, harness profiles, the task policy and the prompts production runs with",
    "src/meta_harness/config/kinds.py": "which settings only a sysadmin reads and changes",
    "src/meta_harness/config/trust.py": "the numbers that decide when a Muxxy dev is trusted",
}
OPERATOR_MERGE_PATHS = tuple(HELD_PATHS)
HELD_FOR_OPERATOR = "held for an operator"
# What a pull request that GitHub may not list whole is held as: a held file could be past the end of the list.
UNLISTED = "files GitHub does not list"


async def operator_merge_paths(repo: str, number: int) -> list[str]:
    """The paths a pull request changes that only an operator merges, renamed files' old paths included. A
    list cut short at GitHub's limit is held whole, since a held path could be among the files it leaves out."""
    files = await code_hosts.of().pull_request_files(repo, number)
    paths = {p for f in files for p in (f.get("path"), f.get("previous_path")) if p}
    held = sorted(p for p in paths if p.startswith(OPERATOR_MERGE_PATHS))
    return held + [UNLISTED] if len(files) >= security_review.MAX_FILES else held


async def _pull_passed(request: MergeRequest, repo: str, number: int) -> bool:
    """Whether a security review passed the pull request's whole change, read again here at the commit to be
    merged. GitHub merges only that commit."""
    if not request.task_id or not await leaves_it_to_review(request.goal_id, request.task_id):
        return False
    try:
        subject, _ = await _pull_change(repo, number, request.head_sha)
    except security_review.ReviewError as err:
        activity.logger.warning(
            "merge_pr: %s cannot be matched to a security review: %s", request.pr_url, err, extra={"problem": "work"}
        )
        return False
    return await review_passed(request.task_id, request.goal_id, subject)


# How long a merge waits for another merge on its repo before the activity tries again.
MERGE_LOCK_WAIT_SECONDS = 40


@contextlib.asynccontextmanager
async def merge_lock(repo: str):
    """Holds the repo's merge lock, a Postgres advisory lock on the connection, while the block runs.

    Raises:
        CodeHostError: Another merge held it for MERGE_LOCK_WAIT_SECONDS; retryable, so the activity waits again.
    """
    from meta_harness import db

    conn = await asyncio.to_thread(db.session, autocommit=True)
    key = f"merge:{repo.lower()}"
    try:
        for _ in range(MERGE_LOCK_WAIT_SECONDS):
            (taken,) = await asyncio.to_thread(
                lambda: conn.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (key,)).fetchone()
            )
            if taken:
                break
            if activity.in_activity():
                activity.heartbeat(f"waiting for another merge on {repo}")
            await asyncio.sleep(1)
        else:
            raise code_hosts.CodeHostError(
                f"another merge on {repo} held its merge lock for {MERGE_LOCK_WAIT_SECONDS}s"
            )
        yield
    finally:
        # Closing the connection releases the lock.
        await asyncio.to_thread(conn.close)


def _base_brought_in(request: Any, head: str, stands: bool, moved: list[str]) -> None:
    """Records that the base was brought into a reviewed pull request before it merged, and whether its review
    stands: none of its changes moved, or the base changed lines beside them in `moved`, so it is reviewed again.
    The task's steps show it, so a review round that follows a clean one says why it ran."""
    facts: dict[str, Any] = {"base": request.base, "pr_url": request.pr_url, "files": moved}
    with contextlib.suppress(code_hosts.CodeHostError, ValueError):
        facts["number"] = code_hosts.pr_number(request.pr_url)[1]
    kind = "base_in_review_stands" if stands else "base_in_review_again"
    changed = ", ".join(moved) or "files Muxxy could not read"
    raw = f"merged the latest {request.base} into the pull request at {head[:12]}; " + (
        "the pull request's own changes are the same"
        if stands
        else f"{request.base} changed lines next to the pull request's changes in {changed}"
    )
    events.emit(
        "base_brought_in",
        {
            "pr_url": request.pr_url,
            "base": request.base,
            "head_sha": head,
            "review_stands": stands,
            "moved": moved,
            "said": said.served(raw, kind, facts),
        },
        task_id=request.task_id,
        event_id=events.stable_id(request.task_id, "base_brought_in", head),
    )


@activity.defn
async def merge_pr(request: MergeRequest) -> MergeResult:
    """Merges the pull request at the reviewed head commit, so nothing pushed after the review merges unreviewed.

    One merge at a time per repo: a task holds the repo's merge lock from checking that its branch holds the
    base's newest commit to merging, so no other pull request merges between the two."""
    same = False
    moved: list[str] = []
    checks: code_hosts.ChecksState | None = None
    need = code_hosts.ReviewNeed()
    merged_by = provenance.Provenance(provenance.COMMIT, task=request.task_id)
    gate: change_gate.Decision | None = None
    made: merge_as.Merge | None = None
    try:
        async with merge_lock(request.repo):
            await repo_holder.check(request.goal_id, request.task_id, request.repo, repo_holder.MERGED)
            if not code_hosts.is_local(request.repo):
                # A change to Muxxy's own repo merges as the gate says, whatever this request says of who asked.
                gate = await change_gate.decide(request.task_id, request.pr_url)
                if gate is not None and not gate.merges:
                    await asyncio.to_thread(change_gate.tell_wait, gate, request.task_id)
                    return MergeResult(
                        state="blocked",
                        head_sha=gate.change.head,
                        detail=change_gate.refused(gate),
                        held=failures.HELD_APPROVAL,
                        approval=gate.said,
                    )
            merged_by = await merge_credit.signed(request.repo, request.task_id, gate.standing if gate else None)
            # A document's fix merges by itself only when it changes the document alone, at every level.
            only = (
                None
                if request.by_operator or (gate is not None and gate.approved)
                else await asyncio.to_thread(
                    document_fix.path_of, request.task_id, request.task_kind, request.only_path, request.task_type
                )
            )
            if code_hosts.is_local(request.repo):
                kept = (
                    await document_fix.held_local(only, request.repo, request.base, request.head_sha)
                    if only is not None
                    else ""
                )
                if kept:
                    return MergeResult(state="blocked", detail=kept, held=failures.HELD_IMPROVE)
                state, sha, head, detail = await code_hosts.merge_local(request.repo, request.base, request.head_sha)
            else:
                repo, number = code_hosts.pr_number(request.pr_url)
                if gate is None:
                    held = [] if request.by_operator else await operator_merge_paths(repo, number)
                else:
                    held = [] if gate.clears_protected(request.by_operator) else list(gate.change.shown.protected)
                if held and not await _pull_passed(request, repo, number):
                    shown = ", ".join(held[:5]) + (f" and {len(held) - 5} more" if len(held) > 5 else "")
                    return MergeResult(
                        state="blocked",
                        detail=(
                            f"{HELD_FOR_OPERATOR}: it changes {shown}, which run with Muxxy's own access once "
                            "merged. A pull request that changes them never merges on a review alone. Read the "
                            "change, then use Merge on the task's page."
                        ),
                        held=failures.HELD_OPERATOR,
                    )
                kept = await document_fix.held(only, repo, number) if only is not None else ""
                if kept:
                    return MergeResult(state="blocked", detail=kept, held=failures.HELD_IMPROVE)
                if gate is not None and gate.change.head != request.head_sha and gate.change.state != "merged":
                    # The gate read another commit than the one asked for, so nothing merges until both agree.
                    pushed = f"{gate.change.head[:12]} was pushed after {request.head_sha[:12]}"
                    state, sha, head, detail = "head_changed", "", gate.change.head, pushed
                elif not request.by_operator and (
                    (need := await _review_need(repo, number)).required or (need.unread and need.bypass)
                ):
                    # An unread state is GitHub's to settle at the merge, unless this access may merge past the rule.
                    # Muxxy never merges past a reviewer's approval its repo's rules want, even with access that may: a
                    # person who may presses Merge themselves (supervisor/rules.py _review_holds).
                    state, sha, head, detail = (
                        "blocked",
                        "",
                        request.head_sha,
                        "a reviewer has not approved it on GitHub",
                    )
                else:
                    made = await merge_as.merge(request, gate, repo, number, merged_by)
                    state, sha, head, detail = made.answer
                if state == "head_changed" and head:
                    found = await code_hosts.of().moved_files(repo, request.base, request.head_sha, head)
                    same = found == []
                    if detail.startswith(code_hosts.BROUGHT):
                        await change_gate.keep_base(request.task_id, repo, head)
                        moved = found if found is not None else []
                        if request.task_id:
                            _base_brought_in(request, head, same, moved)
                if state == "blocked":
                    checks = await _refused_checks(repo, request.head_sha, request.base)
                    if not need.required:
                        # GitHub refused it: whether for a reviewer is read again, now that it said no.
                        need = await _review_need(repo, number)
    except code_hosts.CodeHostError as err:
        raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err
    if state == "merged" and gate is not None:
        await change_gate.merged(gate, request.task_id, request.head_sha)
    if state == "merged" and request.task_id:
        events.emit(
            "pull_request_merged",
            {
                "pr_url": request.pr_url,
                "repo": request.repo,
                "head_sha": request.head_sha,
                "merge_sha": sha,
                # A local repo's merge only moves its base, so only a code host's merge commit carries trailers.
                **({} if code_hosts.is_local(request.repo) else {"provenance": provenance.payload(merged_by)}),
            },
            task_id=request.task_id,
            # One per pull request: a task reopened after its pull request merged merges a second one. The goal
            # sweep makes the same id for a merge it finds (planner/sweep.py _emit_end).
            event_id=events.stable_id(request.task_id, "pull_request_merged", request.pr_url),
            schema_version=2,
        )
        merge_as.tell(made, request)
    activity.logger.info("merge_pr: %s at %s: %s %s", request.pr_url, request.head_sha[:12], state, detail)
    return MergeResult(
        state=state,
        merge_sha=sha,
        head_sha=head,
        detail=capped(detail),
        same_diff=same,
        moved=moved,
        checks=checks.state if checks else "",
        missing=list(checks.missing) if checks else [],
        stopped=list(checks.stopped) if checks and checks.state == "stopped" else [],
        review=("changes" if need.changes else "required") if state == "blocked" and need.required else "",
        reviewers=list(need.reviewers),
        code_owner=need.code_owner,
    )


async def _review_need(repo: str, number: int) -> code_hosts.ReviewNeed:
    """What GitHub says the pull request still needs from a reviewer: before Muxxy's own merge, which waits for it,
    and after a refusal, which is then said as that wait (failures.REVIEW_KINDS), not as a rule not met. Nothing needed
    when GitHub does not say: the merge goes on, and a refusal is said as it was."""
    try:
        return await code_hosts.of().review_needed(repo, number)
    except code_hosts.CodeHostError as err:
        activity.logger.info("merge_pr: could not read whether %s#%s needs a review: %s", repo, number, err)
        return code_hosts.ReviewNeed()


async def _refused_checks(repo: str, head_sha: str, base: str) -> code_hosts.ChecksState | None:
    """How the head's checks stood against what the base requires, for a merge GitHub refused: a required check
    that never started (a GitHub Actions outage) is said apart from a rule only a person meets, and so is a check
    that stopped before it finished (stopped), which the Task Manager starts again. Failed checks that all fail on
    the base too are inherited: the merge waits for the base's repair (base_failures.state_of). None when they
    cannot be read: the refusal is then said as it was."""
    try:
        checks = await code_hosts.of().head_checks(repo, head_sha, base)
        state, _ = await base_failures.state_of(repo, base, head_sha, checks)
        return replace(checks, state=state)
    except code_hosts.CodeHostError as err:
        activity.logger.warning(
            "merge_pr: the checks at %s could not be read after the refusal: %s",
            head_sha[:12],
            err,
            extra={"problem": "outside"},
        )
        return None


# How deliver_message's answer starts when the run's harness server did not take the message: no sandbox for the run
# is running, or its server has no token or no run yet. The activity cannot tell a sandbox still to start from one
# already gone. The workflow knows which, so it offers the message again while the run goes on (RunTask._deliver).
NOT_TAKEN = "the run's harness server did not take it"
# The harness server's answers before it can take a message: 401 until the worker hands it its token, 409 while it
# has no run in progress.
NOT_READY = (401, 409)


@activity.defn
async def deliver_message(request: DeliverRequest) -> str:
    """Hands an operator's message, or stop, to the harness server of the run in progress. Says what happened: a
    server that did not take it is said with NOT_TAKEN, which the workflow reads."""
    from meta_harness.run_service import harness_client

    box = await (await run_server.sandboxes(request.run_id)).find(request.run_id)
    if box is None:
        return f"{NOT_TAKEN}: no task sandbox for {request.run_id} is running"
    message = request.message
    async with harness_client.client(box) as http:
        try:
            if message.when == "stop":
                await http.post("/stop")
            else:
                await http.post("/messages", json={"text": message.text, "when": message.when})
        except remote.Refused as err:
            if err.status in NOT_READY:
                return f"{NOT_TAKEN}: it answered {err.status}: {err.detail}"
            return f"the harness server answered {err.status}: {err.detail}"
    return "delivered"
