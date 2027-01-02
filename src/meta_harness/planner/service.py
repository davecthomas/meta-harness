"""The planner service and its part of the REST API: goals.

    GET, POST  /v1/goals                      list goals, or those closest in meaning to a search (goal_search.py), or create one
    GET, PATCH /v1/goals/{id}                 a goal with its issues, or change any field an operator set on it
    GET        /v1/goals/{id}/issues          each issue with its task status, pull request, PR state and checks
    POST       /v1/goals/{id}/pause, /resume, /cancel   resume also starts a goal saved without starting
                                              cancel also ends the goal's tasks that have not started
    POST       /v1/goals/{id}/stop            a sysadmin stops another user's goal, for a reason (goal_moves.stop)
    POST       /v1/goals/{id}/resume-budget   raise the budget of a goal over it or stopped by it (budget_api.py)
    POST       /v1/goals/{id}/complete, /reopen  set a goal met by hand, or make a met or canceled goal active again
    POST       /v1/goals/{id}/sweep           take in the goal's labeled issues now
    GET        /v1/goals/{id}/removed         the issues taken out of the goal, to add back (membership.py)
    POST       /v1/goals/{id}/issues/run-anyway, /split   answer an issue the sweep held (sizing_api.py)
    GET        /v1/goals/{id}/change          what saving a change to the goal would do, from the page's values (goal_edits.py)
    POST       /v1/goals/{id}/change          save a whole change and plan the goal once (goal_save.py)
    GET        /v1/goals/{id}/spec            the specification the goal was created with (specs.py)
    GET        /v1/goals/types                every goal type: its step 1 card, its stages and where its work comes from (goal_types.py)
    GET, POST  /v1/goals/{id}/unstick         take each stuck task's recommended step, or say what it would do (unstick_api.py)
    POST       /v1/goals/{id}/issues/fix-draft, /fix-accept  draft and write what an issue lacks (fix_issue.py)
    GET, PUT   /v1/config/{kind}              configuration, with versions and rollback (meta_harness.config.api)
    GET, POST  /v1/admin/users                the console's users: invite, set a role, deprovision (users.py)
    GET, POST, PUT  /v1/sysadmin/health       the Health page: each problem, its dismissal and kind (health_api.py)
    GET        /v1/sysadmin/self-healing      the goal that fixes System health's issues, and what its card sets (self_healing.py)
    GET        /v1/costs                      costs over time, by source, goal, model and more (costs/api.py)
    GET, PUT   /v1/me/settings                the signed-in user's own settings
    GET, POST  /v1/me/notices                 the signed-in user's notices due, and marking one seen (notices.py)
    GET        /v1/activity                   one year's activity on Muxxy's pull requests, by repo, for the Activity tab
    GET        /v1/activity/merged            the pull requests Muxxy has merged, per bucket and repo, for the Activity tab
    GET        /v1/overview/activity          linked changes in the last 24 hours
    GET        /v1/overview/report            on-demand report for older clients (overview.py)
    GET        /v1/overview/spend-today       what every task spent today (UTC), and the five that cost the most
    POST       /v1/overview/ask               answer the operator's question about the work from the same record
    GET        /health

Operators call it with an operator key (MH_OPERATOR_KEYS); control-plane
services with a service key (MH_SERVICE_KEYS). The planner sweeps every
active goal, and every goal stopped by its budget, every MH_PLANNER_SWEEP_SECONDS, and a goal at once when it first
starts (on creation, or on its first resume when it was saved with start false)
or is reopened. A sweep moves a goal to met once its issues are closed and its
tasks are done, and reports the merge or close of a `ready` or
`review_unresolved` task's pull request to the task service. A goal no sweep
covers, met, canceled, paused or stalled, is followed up hourly instead: its
issues' labels refreshed and its canceled tasks' pull requests watched for
their end (sweep.follow_up_goal), and so are the canceled tasks of no goal
(sweep.follow_up_goalless). The look of a met or canceled goal also files the
follow-ups of its merged pull requests that are not filed yet, once a day when
the goal ended more than a week ago.
"""

from meta_harness import errors
import asyncio
import dataclasses
import functools
import logging
import json
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator, Callable
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal, cast

import psycopg
from fastapi import Depends, FastAPI, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError, model_validator

from meta_harness import inbound
from meta_harness import clients, kept, passes
from meta_harness.events import announced
from meta_harness import said, sorting
from meta_harness import console_links, fallback, outbound
from meta_harness import charter, prompts
from meta_harness import said as plain_words
from meta_harness.outbound import findings
from meta_harness.outbound import rules as writing_rules
from meta_harness import access_levels, acting, auth, db, github_user, outside, overrides, owners, retrying, user_keys
from meta_harness.costs import api as costs_api
from meta_harness.costs import autoscale as vm_size_plan
from meta_harness.events import following
from meta_harness.config import advanced
from meta_harness.config import api as config_api
from meta_harness.config import catalog
from meta_harness.config import programs as config_programs
from meta_harness.config import kinds
from meta_harness.config import store as config_store
from meta_harness.config.kinds import ConfigError, most_sandboxes
from meta_harness.github_app import GitHubApps
from meta_harness import code_hosts
from meta_harness.run_service import base_failures
from meta_harness.run_service.provenance import COMMENT, Provenance, payload
from meta_harness import environment
from meta_harness.planner import (
    label_watch,
    later_work,
    link_changes,
    branch_checks,
    model_swaps,
    person_hold_api,
    lanes,
    person_steps,
    aside,
    goals,
    pull_request_goal,
    conditions,
    outside_api,
    restart_checks_api,
    acts_as_api,
    actions,
    activity,
    aside_api,
    assignees,
    auto_split,
    split_rule,
    close_removed,
    goal_changes,
    goal_changes_apply,
    goal_edits,
    goal_save,
    goal_cleanup,
    goal_types,
    document_flow,
    document_lives,
    document_improve,
    document_review,
    stage_deps,
    stages,
    stuck,
    base_fix,
    check_limits,
    first_changes,
    follow_ups,
    former_devs,
    budget_api,
    github_api,
    health_api,
    health_dispatch_api,
    health_switch_api,
    cancel_issues,
    cancel_tasks_api,
    cost_facts,
    drafting,
    epics,
    completing,
    goal_costs,
    intake,
    issue_repo,
    issue_standing,
    goal_moves,
    goal_activity,
    goal_standing,
    board,
    merge_checks,
    naming,
    narratives,
    plan_issue_again,
    plan_pass,
    plan_review,
    review_run,
    reach,
    repo_access,
    repo_pick,
    lessons,
    lessons_api,
    membership,
    security_alerts,
    repo_health,
    needs,
    next_steps,
    follow_on,
    overview,
    overview_activity,
    activity_changes,
    muxxy_health,
    plan_api,
    planning,
    plans,
    progress,
    ready,
    refresh,
    ready_api,
    recent_repos,
    stuck_follow_ups,
    repos,
    running_time,
    settings,
    sizing,
    suggestions,
    updates,
    goal_search,
    talk_catalog,
    sizing_api,
    spec_draft,
    spec_files,
    specs,
    start_after,
    start_items,
    store,
    sweep,
    take_back,
    themes,
    unstick_api,
    self_healing,
    sysadmin,
    wakes,
    watch,
    invite_email,
    issue_finder,
    public_pages,
    speech_api,
    talk,
    talk_api,
    talk_tools,
    task_attempts,
    user_keys_api,
    yolo,
    planning_spend,
    users,
    trust_api,
    splits,
    shipped,
    filings,
)
from meta_harness.planner import gateway_version_api, muxxy_devs
from meta_harness.planner import connections_api, milestones, notices
from meta_harness.planner import refs as ref_rule
from meta_harness.planner import pickup_api, plan_waits
from meta_harness.planner.watch import WatchIn
from meta_harness.planner.sweep import (
    FOLLOW_UP_SECONDS,
    LATE_FOLLOW_UPS_SECONDS,
    Events,
    SweepResult,
    cancel_goal_tasks,
    follow_up_goal,
    follow_up_goalless,
    followed_up_goals,
    refresh_states,
    sweep_goal,
    swept_goals,
    goal_tracker,
    still_as_read,
)
from meta_harness.planner.tracker import Tracker, TrackerError, parse_ref
from meta_harness.trackers import accounts as tracker_accounts
from meta_harness.trackers import jira as jira_tracker
from meta_harness.trackers import registry as tracker_registry
from meta_harness.trackers.base import ASSIGNEE, Source, read_each
from meta_harness.supervisor import failures, ledger, pulls
from meta_harness.supervisor.loop import PassResult, Supervisor, TemporalWorkflows, Workflows
from meta_harness.supervisor.rules import OPEN_STATUSES
from meta_harness.health import assess as health_assess
from meta_harness.health import checks as health_checks
from meta_harness.health import filing as health_filing
from meta_harness.health import goals as health_goals
from meta_harness.health import rules as health_rules
from meta_harness.health import scheduled
from meta_harness.health import service as health_service
from meta_harness.health import summary as health_summary
from meta_harness import work
from meta_harness.health import store as health_store
from meta_harness.health import settings as health_settings
from meta_harness.tasks import kinds as task_kinds
from meta_harness.tasks.client import TaskApiError, TaskClient
from meta_harness import spend, spoken

# What a person can say to read the goal list. Each status has the words the console shows for it (status.ts).
GOAL_LIST_SPOKEN = spoken.Spoken(
    "Lists the goals you can see, with where each stands, or the ones closest in meaning to your words. Filter by "
    "status, by System health goals or by only yours.",
    (
        "how are my goals doing",
        "how are the System health goals doing",
        "list my goals",
        "show the goals that are out of budget",
        "find goals about {q}",
        "search my goals for {q}",
    ),
    takes={
        "q": spoken.Input.words(),
        "status": spoken.Input.choice(
            spoken.Choice(("reviewing",), "reviewing"),
            spoken.Choice(("planning",), "planning"),
            spoken.Choice(("active",), "active"),
            spoken.Choice(("paused",), "paused"),
            spoken.Choice(("met", "done"), "met"),
            spoken.Choice(("stalled",), "stalled"),
            spoken.Choice(("out of budget",), "budget_exhausted"),
            spoken.Choice(("canceled",), "canceled"),
        ),
        "system_health": spoken.Input.switch(),
        "mine": spoken.Input.switch(),
    },
)

# What a person can say to make a goal: each input New goal asks for that a person can say. The levels have the
# words the console shows for them.
AUTONOMY_WORDS = (
    spoken.Choice(("chill", "ask"), "ask"),
    spoken.Choice(("standard",), "standard"),
    spoken.Choice(("assertive", "full"), "full"),
    spoken.Choice(("yolo",), "yolo"),
)
GOAL_CREATE_SPOKEN = spoken.Spoken(
    "Creates a goal from a description, with its repos, issues, label, level and budget. With only a description, "
    "Muxxy picks the repos. Muxxy asks before it saves.",
    (
        "create a goal to {statement}",
        "start a new goal",
        "make a goal from the issues {refs}",
        "watch the label {label} with a new goal",
        "create a goal from the spec {spec}",
    ),
    takes={
        "statement": spoken.Input.words(),
        "title": spoken.Input.words(),
        "repos": spoken.Input.repos(),
        "spec.repo": spoken.Input.repo(),
        "spec.path": spoken.Input.spec(),
        "spec.ref": spoken.Input.issues(),
        "label": spoken.Input.words(),
        "watch": spoken.Input.switch(),
        "refs": spoken.Input.issues(),
        "tracker": spoken.Input.choice(*(spoken.Choice((scheme,), scheme) for scheme in tracker_registry.SUPPORTED)),
        "autonomy": spoken.Input.choice(*AUTONOMY_WORDS),
        "max_usd": spoken.Input.amount(),
    },
)
GOAL_CHANGE_SPOKEN = spoken.Spoken(
    "Changes only what you name on a goal: its title, description, label, repos, level or budget.",
    (
        "rename the goal {goal} to {title}",
        "change the description of {goal}",
        "set the budget of {goal} to {max_usd}",
        "change the level of {goal}",
    ),
    takes={
        "goal_id": spoken.Input.goal(),
        "title": spoken.Input.words(),
        "statement": spoken.Input.words(),
        "label": spoken.Input.words(),
        "repos": spoken.Input.repos(),
        "autonomy": spoken.Input.choice(*AUTONOMY_WORDS),
        "max_usd": spoken.Input.amount(),
    },
)
GOAL_CANCEL_SPOKEN = spoken.Spoken(
    "Cancels the goal and ends the work it has not finished.",
    ("cancel {goal}", "cancel the goal {goal}", "end the goal {goal}"),
    takes={"goal_id": spoken.Input.goal(), "close_issues": spoken.Input.switch()},
)
GOAL_ADD_ISSUES_SPOKEN = spoken.Spoken(
    "Adds the issues you name to the goal. Say a key such as VL-1531 and the goal's tracker is assumed.",
    ("add the issue {refs} to {goal}", "put these issues in {goal}", "add issues to the goal {goal}"),
    takes={"goal_id": spoken.Input.goal(), "refs": spoken.Input.issues()},
)


def goal_read(says: str, *phrases: str, at_once: bool = False) -> spoken.Spoken:
    """The words of a route that is about one goal and takes nothing else."""
    return spoken.Spoken(says, phrases, takes={"goal_id": spoken.Input.goal()}, at_once=at_once)


GOAL_SPOKEN = goal_read(
    "Shows one goal: where it stands, its tasks and what happened on it.",
    "how is {goal} doing",
    "show me the goal {goal}",
    "what is the state of {goal}",
)
PAUSE_SPOKEN = goal_read(
    "Pauses the goal, so no new task starts until it is resumed.",
    "pause {goal}",
    "hold {goal}",
    "pause the goal {goal}",
    at_once=True,
)
RESUME_SPOKEN = goal_read(
    "Makes the goal active again, so its tasks start.",
    "resume {goal}",
    "start {goal} again",
    "carry on with {goal}",
    at_once=True,
)
REOPEN_SPOKEN = goal_read(
    "Reopens the goal, which makes new tasks for its open issues.",
    "reopen {goal}",
    "open {goal} again",
    "bring back the goal {goal}",
)
COMPLETE_SPOKEN = goal_read(
    "Marks the goal met, since every part of it is already done.",
    "finish {goal}",
    "mark {goal} as met",
    "{goal} is done",
)
SWEEP_SPOKEN = goal_read(
    "Reads the goal's issues from its tracker now, without waiting for its next regular read.",
    "check for new issues on {goal}",
    "look for new issues in {goal}",
    "read the issues of {goal} now",
    at_once=True,
)
UPDATE_ASK_SPOKEN = goal_read(
    "Has the planner write an update on the goal now.",
    "ask for an update on {goal}",
    "update me on {goal}",
    "write a new update for {goal}",
    at_once=True,
)
STOP_SPOKEN = spoken.Spoken(
    "Pauses another user's goal and tells its owner your reason.",
    ("stop the goal {goal} for its owner", "stop {goal} and tell why", "stop the goal {goal} because {reason}"),
    takes={"goal_id": spoken.Input.goal(), "reason": spoken.Input.words()},
    admin=True,
)
UPDATES_SPOKEN = goal_read(
    "Lists the planner's updates on the goal, newest first.",
    "what are the updates on {goal}",
    "read me the updates for {goal}",
    "what has the planner said about {goal}",
)
ISSUES_SPOKEN = goal_read(
    "Lists the goal's issues, each with its task, pull request and checks.",
    "which issues are in {goal}",
    "list the issues of {goal}",
    "how are the issues of {goal} doing",
)
CANCEL_EFFECTS_SPOKEN = goal_read(
    "Says what canceling the goal would do to each of its tasks.",
    "what would canceling {goal} do",
    "what happens to the tasks if I cancel {goal}",
    "which tasks would stop if {goal} is canceled",
)
SPEND_SPOKEN = goal_read(
    "Shows where the goal's money went, task by task, against its budget.",
    "how much has {goal} spent",
    "what did {goal} cost",
    "where did the money of {goal} go",
)
REMOVED_SPOKEN = goal_read(
    "Lists the issues taken out of the goal, which you can add back.",
    "which issues were removed from {goal}",
    "what left the goal {goal}",
    "show the removed issues of {goal}",
)

log = logging.getLogger("meta_harness.planner")

# The goals a timed sweep covers, whose record of their issues' states it keeps current.
SWEPT_STATUSES = ("active", "budget_exhausted")
# The name a goal's sweep, follow-up and plan's turn keep what they could not do under (swept).
SWEEP = "sweep"
# The name the watch of a reviewing or planning goal keeps what it could not do under (watch_one), which the rest of
# the goal's turn leaves in place.
WATCH = "watch"
# How long a read of the tracker for a goal no sweep covers stands, before its page reads it again.
STATE_CHECK_SECONDS = 60.0


class GoalIn(BaseModel):
    # The goal's short name, for lists. Left out: the planner's model writes one from the statement.
    title: str | None = Field(default=None, min_length=1, max_length=80)
    statement: str = Field(min_length=1, max_length=4000)
    # Empty only for a console user's goal planned from its text: Muxxy picks the repos as it saves it (create).
    repos: list[str] = Field(default_factory=list)
    # The label that queues an issue for the goal. None: the goal takes only the refs given.
    label: str | None = Field(default=None, min_length=1, max_length=100)
    # Issues the goal holds from the start, by ref (github:owner/repo#n), besides its label's.
    refs: list[str] = Field(default_factory=list, max_length=500)
    # Left out: what the rest of the request names decides it (goal_types.asked_modality).
    modality: str | None = None
    auto_merge: bool = False
    # How much is done without asking: ask, standard or full (store.AUTONOMY). Left out: full when auto_merge
    # is on, else standard.
    autonomy: Literal["ask", "standard", "full", "yolo"] | None = None
    # Whether a second model reviews the goal's plans before the operator approves them (plan_review.py). Left
    # out: the creator's saved choice from New goal, else off.
    adversarial_review: bool | None = None
    max_usd: Decimal | None = Field(default=None, gt=0)
    # What the budget does when it is reached, and how far past it a block goal may go, in percent (budget.py).
    # None: Default overage for a new goal, on the Advanced settings.
    budget_mode: Literal["block", "warn"] = "block"
    budget_overage_percent: int | None = Field(default=None, ge=0, le=1000)
    # The most of its tasks in flight at once. None: no limit of its own.
    max_parallel: int | None = Field(default=None, ge=1)
    priority: int = 0
    # True: a plan whose new task lacks acceptance checks, paths or a testable outcome cannot be approved
    # (draft_sizes.py).
    strict_issues: bool = False
    # Whether the files its runs create take a provenance header. None: config/provenance.json decides.
    provenance: bool | None = None
    # The issue tracker the goal uses, one for all its issues. Left out: the default tracker.
    tracker: str | None = Field(default=None, min_length=1, max_length=40)
    # What the tracker asks of a goal besides its repos (GET /v1/trackers, goal_settings): for Jira, its project.
    tracker_settings: dict[str, str] = Field(default_factory=dict)
    # False: save the goal paused and never started; resume starts it.
    start: bool = True
    # Goals this goal waits for, by id. Sent with start, the goal is saved paused and starts by itself once every
    # one is met or canceled (start_after.py). Sent with start false, it is refused: Save holds no wait.
    start_after: list[str] = Field(default_factory=list, max_length=20)
    # A specification to plan the goal from, for work that has no issues yet (specs.py): its planning task
    # breaks it down into tasks, which are created under one epic unless create_epic is off.
    spec: specs.SpecIn | None = None
    # Whether approving its plan makes an epic, with the plan's tasks under it (epics.py). Left out: only for a
    # goal with a specification. A goal that names a parent makes none.
    create_epic: bool | None = None
    # The stage the goal stops after (goal_types): one its type offers. Left out: its type's last stage.
    stops_after: goal_types.Stop | None = None
    # Sent alone by a New goal page loaded before stops_after, its form half filled: True asks for a stop after plan
    # (goal_types.asked_stop). Only the request carries it: the goal stores its stop alone.
    plan_only: bool | None = None
    # The goal this one continues, by id (follow_on.py): its page links back, and its planning reads that goal's
    # record. Set by Add follow-on goal on a goal's Next steps.
    follows: str | None = Field(default=None, min_length=1, max_length=100)
    # Watch the label: each open issue with it joins the goal as it appears, until the watch stops (watch.py).
    # Such a goal may name no repo; its title and statement come from its label, and other words are refused.
    # A preset sets the rest, the budget and the level aside (self_healing.py).
    watch: WatchIn | None = None
    # A pull request Muxxy did not open, by its URL: the goal's one task reviews and fixes it (pull_request_goal.py).
    # Such a goal names no other repo, label, issue or document, and its stop says whether Muxxy merges it.
    pull_request: str | None = Field(default=None, min_length=1, max_length=300)

    @model_validator(mode="before")
    @classmethod
    def _watch_switch(cls, data: Any) -> Any:
        """A spoken request turns a watch on or off with true or false: true is a watch with no limits."""
        if not isinstance(data, dict):
            return data
        if isinstance(data.get("watch"), bool):
            return {**data, "watch": {} if data["watch"] is True else None}
        return data

    @model_validator(mode="before")
    @classmethod
    def _preset_statement(cls, data: Any) -> Any:
        """A preset's statement is the server's, so its request may leave it out (self_healing.with_statement). So
        may a watching goal's and a pull request goal's, whose words come from the label and the pull request: a
        connected app sends neither (docs/specs/connect-apps.md). Any other goal still needs its statement."""
        return pull_request_goal.with_statement(watch.with_statement(self_healing.with_statement(data)))


class CancelIn(BaseModel):
    # True: also close, as not planned, the open issues the goal's plans created in its tracker.
    close_issues: bool = False


class StopIn(BaseModel):
    # Why a sysadmin stops another user's goal, in their own words: its owner reads it (goal_moves.stop).
    reason: str = Field(default="", max_length=goal_moves.MAX_STOP_REASON)


class NextIn(BaseModel):
    """The stop a goal that stopped after a stage goes on to (goal_types.later_stops), as its owner picked it. None
    for its next stage, as a page from before the pick sends it."""

    stop: goal_types.Stop | None = None


class LineCommentIn(BaseModel):
    path: str = Field(min_length=1)
    line: int = Field(ge=1)
    start_line: int | None = Field(default=None, ge=1)
    body: str = Field(min_length=1, max_length=8000)


class RefsIn(BaseModel):
    refs: list[str] = Field(min_length=1, max_length=500)


def with_tracker(refs: list[str], scheme: str) -> list[str]:
    """Refs as the planner holds them: a key said without its tracker, such as VL-1531, gets the goal's tracker in
    front. A ref that names a tracker stays as it is, so planner/refs.py still refuses another tracker's."""
    return [ref if ":" in ref else f"{scheme}:{ref}" for ref in refs]


class TitleIn(BaseModel):
    statement: str = Field(min_length=1, max_length=4000)


class DraftIn(BaseModel):
    # The label to draft from, or several in `labels`: the draft reads the open issues of every one.
    label: str | None = Field(default=None, min_length=1)
    labels: list[str] = Field(default_factory=list, max_length=20)
    # The repos to read the label's issues from. Empty: every registered repo.
    repos: list[str] = Field(default_factory=list)
    # The issues to draft from, as refs. Empty: every open issue with the label.
    refs: list[str] = Field(default_factory=list)
    # Which tracker's issues, and what that tracker asks of a goal. Left out: the default tracker's.
    tracker: str | None = Field(default=None, min_length=1, max_length=40)
    tracker_settings: dict[str, str] = Field(default_factory=dict)


class GoalPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=80)
    # The goal's description. Its tasks already made keep the issues they came from; the next planning reads it.
    statement: str | None = Field(default=None, min_length=1, max_length=4000)
    # The label and repos the sweep lists issues by. Tasks the goal already made keep their issues; the next
    # sweep takes in issues by the new ones; an issue with no task yet in a repo dropped from repos is let go.
    # A label sent as null: the goal takes only the issues an operator picked for it by ref.
    label: str | None = Field(default=None, min_length=1, max_length=100)
    repos: list[str] | None = Field(default=None, min_length=1)
    auto_merge: bool | None = None
    # How much is done without asking: ask, standard or full (store.AUTONOMY). full turns auto_merge on.
    autonomy: Literal["ask", "standard", "full", "yolo"] | None = None
    priority: int | None = None
    # Sent as null: the goal has no budget. Nothing stops it for what it spends in all; each task keeps its limit.
    max_usd: Decimal | None = Field(default=None, gt=0)
    budget_mode: Literal["block", "warn"] | None = None
    budget_overage_percent: int | None = Field(default=None, ge=0, le=1000)
    # Sent as null: the goal goes back to the system's limit.
    max_parallel: int | None = Field(default=None, ge=1)
    # Applies to the next plan's new tasks (draft_sizes.py).
    strict_issues: bool | None = None
    # Whether the files its runs create from now on take a provenance header. Sent as null:
    # config/provenance.json decides again.
    provenance: bool | None = None
    # Whether a second model reviews the goal's plans (plan_review.py). Sent as null: left as it is.
    adversarial_review: bool | None = None


def system_max_parallel() -> int | None:
    """The most sandboxes at once, as the scheduler reads it (config/store.py max_parallel): the task policy's, or
    what the servers hold with auto-scaling on. None when the policy cannot be read."""
    try:
        return config_store.max_parallel()
    except Exception:  # noqa: BLE001 - the scheduler refuses a bad policy at its own startup
        return None


def add_shipped_configuration(pool, events: Events) -> None:
    """At startup: what the shipped files add to the configuration reaches the active versions."""
    with pool.connection() as conn:
        for saved in [
            *config_store.sync_locked(conn),
            *config_store.add_shipped(conn),
            *advanced.add_moved(conn),
            *config_store.raise_shipped_size_limits(conn),
            *config_store.add_shipped_to_profiles(conn),
            *config_store.replace_engines(conn),
            *config_store.rename_skills(conn),
        ]:
            print(f"[planner] configuration {saved['kind']} v{saved['version']}: {saved['note']}", flush=True)
            config_store.announce(events, saved, config_store.SHIPPED_BY)


def supervisor_seconds() -> float:
    """How often the supervisor looks at every open task, from MH_SUPERVISOR_SECONDS: 60 when it is not set,
    0 to turn the supervisor off. A bad value falls back to 60, and says so (fallback.py)."""
    return fallback.seconds("MH_SUPERVISOR_SECONDS", 60.0)


def supervisor_late(last_pass: dict | None, every_seconds: float, now: datetime | None = None) -> bool:
    """Whether the supervisor is not keeping up: it is on, and it has not finished a pass, or its last one ended
    longer ago than five of its periods (five minutes at least). It is for whoever asks how the supervisor is doing,
    such as Talk with Muxxy. No event says that a pass did not run, so no page shows it."""
    if not every_seconds:
        return False
    at = (last_pass or {}).get("at")
    try:
        finished = datetime.fromisoformat(str(at)) if at else None
    except ValueError:
        finished = None
    if finished is None:
        return True
    return ((now or datetime.now(UTC)) - finished).total_seconds() > max(300.0, every_seconds * 5)


def _changed_settings(before: Any, after: Any, at: str = "") -> dict[str, dict[str, Any]]:
    """Each setting that differs, by its dotted path, with its old and new value. A user's settings hold no
    secret, so the values are recorded as they are."""
    if isinstance(before, dict) and isinstance(after, dict):
        found: dict[str, dict[str, Any]] = {}
        for key in sorted(set(before) | set(after)):
            found |= _changed_settings(before.get(key), after.get(key), f"{at}.{key}" if at else key)
        return found
    return {} if before == after else {at: {"from": before, "to": after}}


def _stopped_said(check: dict[str, Any]) -> str:
    """How a check as check_details gives it stopped, as a sentence beside its name (said.stopped_line_of). "" for one
    still running and for one that passed or failed. A completed check whose ending the code host did not name did not
    finish, as failures.of_check reads it. A merge commit's run that a newer one stands in for (`replaced`) carries the
    same fields, with no status of its own: it completed."""
    if check.get("status", "completed") != "completed" or check.get("ended") in (code_hosts.PASSED, code_hosts.FAILED):
        return ""
    return said.stopped_line_of(check)


def _deploy_state(run: code_hosts.CheckRun) -> str:
    """How a repo's deploy job stands on its default branch, as the Repos page says it: running until it completes,
    then passed when it ran and succeeded. Failed when one of its own steps failed, or when it ended neutral and so
    deployed nothing, as before a stop was told apart. Any other ending is a stop before it finished, which is no
    failure of the change it deploys: a stop the code host named, or an ending it did not name (failures.of_check reads
    that as a stop too)."""
    if run.status != "completed":
        return "running"
    if run.succeeded:
        return "passed"
    if run.ended in (code_hosts.PASSED, code_hosts.FAILED):
        return "failed"
    return "stopped"


def _config_saved(kind: str, document: dict[str, Any]) -> None:
    """What the planner does after each configuration save or rollback: drops the tracker moves the save gave a
    pick-up status, and reads the Advanced settings and the repos' own settings again when the save touched them, so
    a fixed value leaves what needs the operator at once."""
    filings.pickup_saved(kind, document)
    advanced.saved(kind)
    repos.saved(kind)


def starts_with(pool: Any, scheme: str, spec: Any, site: dict | None, who: str) -> dict[str, str]:
    """What a new goal of this user's starts with for a tracker: the tracker's own default, under what the
    user chose for themselves (their Jira project). A choice the tracker no longer takes is left out: a
    project the sysadmin stopped listing falls back to the default."""
    defaults = spec.goal_defaults(site)
    with pool.connection() as conn:
        mine = settings.read(conn, who).planner.tracker_settings.get(scheme) or {}
    # Their own account is not among these: New goal starts with it only where the tracker can assign it, and
    # a goal that names no assignee uses its owner's (assignees.person_for).
    asked = {setting.name for setting in spec.goal_settings} - {ASSIGNEE}
    chosen = {name: value for name, value in mine.items() if name in asked and value}
    if chosen and spec.check_goal({**defaults, **chosen}, site):
        return defaults
    return {**defaults, **chosen}


def create_app(
    events: Events,
    tracker: Tracker,
    tasks: TaskClient,
    database_url: str | None = None,
    operator_keys: dict[str, str] | None = None,
    service_keys: dict[str, str] | None = None,
    sweep_seconds: float | None = None,
    drafter=None,
    host: code_hosts.CodeHost | None = None,
    titler=None,
    workflows: Workflows | None = None,
    apps: GitHubApps | None = None,
    sizer: sizing.Sizer | None = None,
    update_writer: updates.Writer | None = None,
    fix_assessor: suggestions.Assessor | None = None,
    namer: naming.Namer | None = None,
    overview_writer: overview.Writer | None = None,
    overview_asker: overview.Asker | None = None,
    # A test's stand-in for GitHub, for an operator's own connection (github_api.py).
    github_transport: Any = None,
    gateway_transport: Any = None,
    provider_transport: Any = None,
    # What writes a narrative from its prompt: a test's stand-in for the model call.
    narrative_writer: Any = None,
    # What writes a goal's next steps from its prompt: a test's stand-in for the model call.
    next_steps_writer: Any = None,
    spec_drafter: Any = None,
    # Bid to lead the planner's own work (passes.lead), as a served planner does: a deploy starts its next copy
    # beside it. A test's app does its own work at once.
    lead: bool = False,
) -> FastAPI:
    operators = operator_keys if operator_keys is not None else auth.keys_from_env("MH_OPERATOR_KEYS")
    services = service_keys if service_keys is not None else auth.keys_from_env("MH_SERVICE_KEYS")
    if not operators and not services:
        raise RuntimeError("set MH_OPERATOR_KEYS or MH_SERVICE_KEYS: the planner refuses to run without keys")
    interval = sweep_seconds if sweep_seconds is not None else fallback.seconds("MH_PLANNER_SWEEP_SECONDS", 60.0)

    # One sweep per goal at a time: the timed sweep, a new goal's first sweep and a requested one never overlap.
    locks: dict[str, asyncio.Lock] = {}

    @asynccontextmanager
    async def goal_lock(goal_id: str) -> AsyncIterator[None]:
        """Holds the goal for work that changes it: a sweep, a follow-up, a cancel. One at a time in this copy, and
        only in the copy that leads (passes.leading): during a deploy the copy that replaces this one serves beside
        it, and a lock held in one process would not stop the other."""
        await passes.leading()
        async with locks.setdefault(goal_id, asyncio.Lock()):
            yield

    # One step of the planner's own work per goal at a time: the timer's turn, the events' turns beside it and beside
    # each other, and a request that starts a goal's plan or its review may all reach one goal in the same moment.
    turns: dict[str, asyncio.Lock] = {}

    @asynccontextmanager
    async def goal_turn(goal_id: str) -> AsyncIterator[None]:
        """Holds the goal for one step of the planner's work on it: a step of the sweep pass (each), or the first
        step a request does itself (plan_asked, review_asked, an answer to a document's question). Whoever waited
        reads the goal again and acts on what the step before left, so two never both start its planning run, release
        it or move it. A request used to race the turn its own change woke: both found the goal had nothing to plan,
        both paused it, and the second failed. Held outside the goal's lock, never inside: a step takes that lock itself for its sweep, its watch and
        its cancel.

        It holds the goal in this copy and waits for no lead itself. Both who take it are in the copy that leads
        already: the pass runs only there, and a request that changes something waits for the lead before its route
        runs (inbound.changes_wait_for_the_lead)."""
        async with turns.setdefault(goal_id, asyncio.Lock()):
            yield

    # Each issue is sized before it becomes a task: one model call, the first time a sweep sees it.
    size = sizer or sizing.size_issue

    async def sweep_one(goal: dict) -> SweepResult:
        async with goal_lock(goal["id"]):
            result = await sweep_goal(goal, tracker, tasks, events, host, size)
            # A waiting plan follows the goal's issues: one that closed in its tracker before any task took it
            # leaves the plan, and the plan's verdict is worked out again (planning.follow).
            if plan_pass.planning(goal):
                try:
                    await asyncio.to_thread(planning.follow, goal["id"], plan_review.PLANNER, events)
                except Exception as err:  # noqa: BLE001 - logged; the next sweep looks again
                    log.error(
                        "goal %s: its waiting plan could not follow its issues: %s: %s",
                        goal["id"],
                        type(err).__name__,
                        err,
                        extra={"problem": "defect"},
                    )
            # A merged pull request's follow-up findings become issues, one for each theme, for a later goal to take
            # in.
            try:
                result.follow_ups = await follow_ups.file(goal, tracker, events, result.errors)
            except Exception as err:  # noqa: BLE001 - logged; the next sweep looks again
                # follow_ups handles a tracker's and the event service's failures itself: what reaches here is unexpected.
                log.error(
                    "goal %s: its follow-ups could not be filed: %s: %s",
                    goal["id"],
                    type(err).__name__,
                    err,
                    extra={"problem": "defect"},
                )
            # A base branch one of the goal's tasks found failing gets its one fix task, or is asked about.
            try:
                await base_fix.look(goal, tracker, events, result.errors, tasks)
            except Exception as err:  # noqa: BLE001 - logged; the next sweep looks again
                # base_fix handles the code host's and a tracker's failures itself: what reaches here is unexpected.
                log.error(
                    "goal %s: its failing base could not be looked at: %s: %s",
                    goal["id"],
                    type(err).__name__,
                    err,
                    extra={"problem": "defect"},
                )
            # The issue of a task that failed for being too large for one run is split by the planner itself, within
            # its tries; the next sweep takes the parts in. One the sweep split as it took it in is among these already.
            try:
                result.split += await auto_split.run(goal, tracker, events, tasks)
            except Exception as err:  # noqa: BLE001 - logged; the issue's card offers Split
                # auto_split handles the task service's and a tracker's failures itself: what reaches here is unexpected.
                log.error(
                    "goal %s: the planner could not split its held issues: %s: %s",
                    goal["id"],
                    type(err).__name__,
                    err,
                    extra={"problem": "defect"},
                )
            # A stopped task that needs another change merged first waits on the issue that makes it: one the goal has,
            # or one filed here, once.
            try:
                await first_changes.look(goal, tracker, events, tasks)
            except Exception as err:  # noqa: BLE001 - logged; the next sweep looks again
                # first_changes handles the task service's, a tracker's and the model's failures itself.
                log.error(
                    "goal %s: the changes its stopped tasks need first could not be looked for: %s: %s",
                    goal["id"],
                    type(err).__name__,
                    err,
                    extra={"problem": "defect"},
                )
            # No plan, no start: an issue that joined after the plan was approved waits for a plan. A watching
            # goal plans it by an intake, at every level, and stays active (intake.py). Any other goal that asks
            # nobody plans again now, as the planner presses Plan again for a yolo goal (yolo.py); any other
            # asks its owner.
            if result.unplanned and goal_types.takes_in(goal):
                fresh, latest = await asyncio.to_thread(with_latest, goal["id"])
                if intake.due(fresh, latest):
                    try:
                        await intake.start(fresh, tasks, events, issues_to_plan)
                    except (planning.PlanError, TrackerError) as err:
                        result.errors.append(f"the goal's new issues could not be planned: {err}")
            elif result.unplanned and aside.asks_nobody(goal) and goal["status"] == "active":
                try:
                    await app.state.press_plan(goal["id"], "replan", plan_review.PLANNER)
                except (errors.NotNow, planning.PlanError, TrackerError, TaskApiError) as err:
                    result.errors.append(f"the goal could not be planned again for its new issues: {err}")
            # The goal's tasks have ended and its plan names later work: the planner plans that now, at every
            # autonomy level, in place of ending the goal (later_work.py).
            if result.later_due:
                try:
                    await later_work.start(
                        await asyncio.to_thread(load, goal["id"]),
                        plan_again=plan_again,
                        tasks=tasks,
                        events=events,
                        issues_of=issues_to_plan,
                    )
                except (errors.NotNow, planning.PlanError, TrackerError, TaskApiError, store.GoalError) as err:
                    result.errors.append(f"the goal's later work could not be planned: {err}")
            # Last, once everything above had its chance to move each issue: which ones nothing moves.
            try:
                if failed := await stuck.look(goal["id"], tasks, events, app.state.plan_issue_again):
                    result.errors.append(failed)
            except Exception as err:  # noqa: BLE001 - logged; the next sweep looks again
                # look handles the task service's, a tracker's and a run's failures itself: what reaches here is unexpected.
                log.error(
                    "goal %s: its stuck issues could not be looked for: %s: %s",
                    goal["id"],
                    type(err).__name__,
                    err,
                    extra={"problem": "defect"},
                )
            return result

    name = titler or drafting.title_goal
    # The GitHub Apps, to list the repos they are installed on: the tracker's, else the environment's.
    github = tracker.adapter("github") if hasattr(tracker, "adapter") else tracker
    apps = apps or getattr(github, "apps", None) or GitHubApps()

    async def title_one(goal: dict) -> None:
        """Give a goal with no title one its model writes. A failure leaves it untitled, and the console shows
        the start of its statement instead."""
        try:
            with work.current().on(goal["id"]).run(), spend.recorded_on("goal_titled"):
                titled = await name(goal["statement"])
        except Exception as err:  # noqa: BLE001 - a title is a convenience: log it and go on
            log.warning("could not title goal %s: %s", goal["id"], err, extra={"problem": "outside"})
            return

        def save() -> bool:
            with app.state.pool.connection() as conn:
                return store.set_title(conn, goal["id"], titled.title)

        if not await asyncio.to_thread(save):
            return
        events.emit(
            "goal_titled",
            {
                "goal_id": goal["id"],
                "title": titled.title,
                "model": titled.model,
                "usd_cost": titled.usd_cost,
                "request_id": titled.request_id,
            },
            actor="planner",
            tags={"goal_id": goal["id"]},
        )

    async def title_untitled() -> None:
        """At startup: title each goal that has none yet, one at a time, on its owner's keys."""

        def untitled() -> list[dict]:
            with app.state.pool.connection() as conn:
                return store.untitled(conn)

        for goal in await asyncio.to_thread(untitled):
            with work.current().paid_by(owners.owner_of(goal)).about(work.goal_repo(goal)).run():
                await title_one(goal)

    async def issues_to_plan(goal: dict) -> list:
        """The issues a goal's planning task plans over (issues_found), without those that wait for a status. Every
        planning run but a goal's first is given these as it starts (Plan again, a saved change, a revision, later
        work), so this first reads the goal's document where it lives (read_document): each run plans the document as
        it is now. The first run reads it in plan_one.

        Raises:
            TrackerError: The goal's tracker could not be read.
        """
        await read_document(goal, plan_review.PLANNER)
        return (await issues_found(goal))[0]

    async def issues_found(goal: dict) -> tuple[list, list]:
        """The issues a goal already has, for its planning task to plan over: its label's open issues, those
        assigned to the meta-harness when it asked for them, and those picked for it by ref. Each once, and none
        that another open goal holds. Empty for a goal that plans its issues from its description. And beside
        them, the ones left out of planning for their status (ready.py).

        Raises:
            TrackerError: The goal's tracker could not be read.
        """
        source = goal_tracker(tracker, goal)
        found: dict[str, Any] = {}
        # A watching goal plans only its intake's issues, read one by one (intake.py): its label's issues reach
        # it through the label watch, and one that joined after the intake started waits for the next.
        taken = await asyncio.to_thread(intake_refs, goal) if goal_types.takes_in(goal) else None
        for repo in goal["repos"] if taken is None else []:
            listed = await source.list_open(repo, goal["label"]) if goal["label"] else []
            for issue in await epics.without([*listed, *await source.list_assigned(repo)]):
                found.setdefault(issue.ref, issue)

        def held() -> tuple[list[dict], dict[str, str], set[str]]:
            with app.state.pool.connection() as conn:
                return (
                    store.links(conn, goal["id"]),
                    store.holders(conn, list(found)),
                    store.dropped_refs(conn, goal["id"]),
                )

        links, holders, removed = await asyncio.to_thread(held)
        for link in links:
            if taken is not None and link["ref"] in taken:
                # In the repo the label watch gave it, which the intake's run works in.
                issue = await source.read(link["ref"])
                found[link["ref"]] = dataclasses.replace(issue, repo=link["repo"] or issue.repo)
            elif taken is None and link["ref"] not in found and link["state"] == "open":
                found[link["ref"]] = await source.read(link["ref"])
            # An issue Muxxy gave a repo is planned in it when its tracker names none, as the sweep runs it there.
            issue = found.get(link["ref"]) if taken is None else None
            if issue is not None and not issue.repo and (repo := issue_repo.given(link, goal["repos"])):
                found[link["ref"]] = dataclasses.replace(issue, repo=repo)
        # One whose task is already under way is not the plan's to decide: a goal planned again plans the rest.
        # Nor is one removed from the goal, by an operator or by a plan before this one.
        # A goal from before every goal was planned has tasks no plan decided on: its first plan decides on all
        # its issues.
        tasked = {link["ref"] for link in links if link["task_id"]} if goal.get("plan_approved_at") else set()
        under_way = removed | tasked | {link["ref"] for link in links if link.get("split_into") is not None}
        # Nor a fix issue of the goal's document: the improve stage ran it, and a tracker that closes an issue only
        # when told may still show it open. Once a plan is approved, the rule above leaves out every issue with a task.
        if not goal.get("plan_approved_at"):
            under_way |= await asyncio.to_thread(fixes_of, goal["id"], links)
        # Nor one an earlier plan left for a person: its step stands until a person does it, removes the issue or
        # changes the goal's repos (issue_repo.lift_person_holds).
        under_way |= {link["ref"] for link in links if link.get("held_kind") == person_steps.HOLD}
        # Nor one a plan found in none of the goal's repos: a plan over the same repos would find the same.
        under_way |= {link["ref"] for link in links if issue_repo.elsewhere(link, goal["repos"])}
        # An outsider's issue an operator has read: picked by ref, or run anyway.
        approved = {link["ref"]: link for link in links if link.get("picked") or link.get("run_anyway")}
        # And it still says what it said then: one its author changed since waits to be read again.
        # Who wrote each issue decides whether a person reads it first (muxxy_devs.outsider): the Muxxy devs are read
        # once for a goal on Muxxy's own repo.
        devs = await asyncio.to_thread(muxxy_devs.devs) if muxxy_devs.works_on_muxxy(goal) else None
        outsiders = {ref for ref, issue in found.items() if await muxxy_devs.outsider(issue, goal, devs, source)}
        read = {
            ref
            for ref, link in approved.items()
            if ref in found and await still_as_read(found[ref], link, ref in outsiders)
        }
        mine = {link["ref"]: link for link in links}
        parts = {ref for link in links for ref in link.get("split_into") or []}
        open_issues = [
            i
            for i in found.values()
            if i.state == "open" and i.ref not in under_way and holders.get(i.ref, goal["id"]) == goal["id"]
        ]
        waiting = [i for i in open_issues if ready.waits(i, mine.get(i.ref), i.ref in parts)]
        left_out = {i.ref for i in waiting}
        planned = [
            # Anyone may open an issue, and the planning agent reads these as its instructions' material. So an
            # issue from someone with no write access reaches it by its title alone until an operator has read it,
            # as it reaches no task before then.
            i if i.ref in read or i.ref not in outsiders else dataclasses.replace(i, body=planning.withheld())
            for i in open_issues
            if i.ref not in left_out
        ]
        return planned, waiting

    def fixes_of(goal_id: str, links: list[dict]) -> set[str]:
        """The goal's issues whose task fixes its document (task_kinds.DOCUMENT_FIX), however it ended: no plan plans
        over one, since the improve stage ran it from its own prompt.

        Raises:
            PlanError: The Task API would not list the goal's tasks.
        """
        tasked = {link["task_id"]: link["ref"] for link in links if link.get("task_id")}
        if not tasked:
            return set()
        try:
            found = {task["id"]: task for task in membership.current(tasks.list(None, goal_id, None))}
        except TaskApiError as err:
            raise planning.PlanError(f"the goal's tasks could not be read: {err}") from err
        return {
            ref for task_id, ref in tasked.items() if task_kinds.of(found.get(task_id) or {}) == task_kinds.DOCUMENT_FIX
        }

    def with_latest(goal_id: str) -> tuple[dict, dict | None]:
        """The goal and its newest plan, which tells a stranded intake from one with a plan of its own."""
        with app.state.pool.connection() as conn:
            return store.get(conn, goal_id), plans.latest(conn, goal_id)

    def intake_refs(goal: dict) -> list[str]:
        """The issues a watching goal's intake plans (intake.refs)."""
        with app.state.pool.connection() as conn:
            return intake.refs(conn, goal, intake.most())

    def plans_from_text(goal: dict) -> bool:
        """Whether the goal plans from text, with no open issue (specs.from_text)."""
        with app.state.pool.connection() as conn:
            return specs.from_text(conn, goal)

    async def must_be_complete(goal: dict) -> bool:
        """Whether the goal's project asks for a status, so each issue Muxxy creates there must be complete."""
        return bool((await ready.pickup(goal_tracker(tracker, goal))).status)

    # Why each goal's first planning run last could not start, so the same failure is logged once.
    start_failures: dict[str, str] = {}

    async def read_document(goal: dict, who: str) -> None:
        """Reads a goal's document where it lives and saves that text as its specification, so its plan reads the
        document as it is now (document_lives.read). A document that cannot be read leaves the saved copy, which the
        plan reads. The first read since its fix merged, at a new version, leaves the findings that fix applied
        revised, so the plan lists none of them (document_improve.was_read, told of the read)."""
        try:
            await document_lives.read(goal, goal_tracker(tracker, goal), who, events)
        except document_lives.Unreadable as err:
            log.warning(
                "goal %s: its document could not be read where it lives, so its plan reads the saved copy: %s",
                goal["id"],
                err,
                extra={"problem": "outside"},
            )

    async def plan_one(goal: dict, who: str) -> bool:
        """Start a planning goal's first planning run, over the issues the goal already has. It starts nothing
        for a goal that has a plan or a planning task (plan_pass.first_run_missing): a plan is made again only
        by Plan again, or by a bounded step of the planner's own. A failure is logged when it changes, and the
        planner tries again on its next pass. While issues wait for a status and the goal's owner has chosen
        nothing for them, it waits for that choice: they are asked once, before the run is paid for. A yolo goal
        asks nobody, and plans the rest. While its project has no pick-up status, nothing is ready and the goal
        waits for a sysadmin to choose one, whatever its autonomy. A goal that plans over issues that exist, and
        has none open yet, is not planned: a planning run would spend on nothing. It goes back to not started, and
        False comes back. A watching goal with none stays as it is, since the label watch brings its issues
        (watch.py). It runs in the goal's turn (goal_turn): a request's own call goes through plan_asked. It plans
        the goal as it is now, read again here: whoever held the goal before may have picked its repos, and a model
        is not paid to pick them twice."""
        goal, answer = await first_run(goal["id"])
        if answer is not None:
            return answer
        try:
            if not goal.get("repos"):
                # Muxxy found no repo for it already: its owner is asked to choose (actions.no_repo_found). A
                # sysadmin goal's repos are Muxxy's own, which its watch gives it, so no pick may change them.
                if goal.get("repo_reasons") is not None or owners.for_sysadmin(goal):
                    return True
                # A goal with no repos cannot be planned: a model picks them from the owner's writable repos.
                with work.Work.for_goal(goal).run():
                    picked = await repo_pick.pick(goal)
                try:
                    goal, _ = await asyncio.to_thread(
                        change_with, goal["id"], who, repos=list(picked), repo_reasons=picked
                    )
                except store.GoalError as err:
                    # The goal as it stands cannot take these repos. Its owner chooses them and is told why when
                    # that choice is refused too. The model is not asked again.
                    log.info(
                        "goal %s: Muxxy could not save the repos it picked: %s. It asks the goal's owner to choose them",
                        goal["id"],
                        err,
                    )
                    await asyncio.to_thread(change_with, goal["id"], who, repo_reasons={})
                    return True
                if not picked:
                    return True
            issues, waiting = await issues_found(goal)
            undecided = await asyncio.to_thread(ready.record, goal, waiting, events)
            if any(ready.unchosen(issue) for issue in waiting):
                # Needs you asks a sysadmin to choose the project's pick-up status (ready.pickup), and the goal
                # says why (actions.CHOOSE_PICKUP).
                await ready.pickup(goal_tracker(tracker, goal))
                return True
            if undecided and goal.get("autonomy") != yolo.YOLO:
                return True
            from_text = await asyncio.to_thread(plans_from_text, goal)
            if not issues and not from_text and goal_types.takes_in(goal):
                # A watching goal waits for its issues as it is: no planning run starts until one comes.
                return True
            if not issues and not from_text and not goal.get("plan_approved_at"):
                await asyncio.to_thread(move_with, goal["id"], who, "paused", {"planning"})
                log.info("goal %s: no open issue to plan over yet, so no planning task started", goal["id"])
                return False
            # The plan reads the document as it is now where it lives (document_lives.py).
            await read_document(goal, who)
            # The goal's first run, which the person who made or started the goal asked for.
            await planning.start(goal, tasks, events, who, issues=issues, unasked=False)
            start_failures.pop(goal["id"], None)
        except (planning.PlanError, TrackerError) as err:
            if start_failures.get(goal["id"]) != str(err):
                log.error(
                    "goal %s: its planning task could not start: %s. The planner tries again on its next pass",
                    goal["id"],
                    err,
                    extra={"problem": "outside"},
                )
                start_failures[goal["id"]] = str(err)
            wakes.tries_again(goal["id"])
        return True

    async def first_run(goal_id: str) -> tuple[dict, bool | None]:
        """The goal as it is now, and what plan_one answers when it has no first planning run to start: False for a
        goal that is paused, which another step of its turn put back with nothing to plan, and True for any other.
        None for a goal whose first run is still to start."""

        def read() -> tuple[dict, bool | None]:
            fresh = load(goal_id)
            if plan_pass.first_run_missing(fresh):
                return fresh, None
            return fresh, fresh["status"] != "paused"

        return await asyncio.to_thread(read)

    async def plan_asked(goal: dict, who: str) -> bool:
        """plan_one for a request that just moved the goal to planning, as the goal's turn. The move's event wakes
        the sweep pass for the goal, and the turn that comes waits here, then finds the run started or the goal put
        back. A goal with no first run to start is answered at once, with no wait for a turn that may be collecting
        its plan."""
        _, answer = await first_run(goal["id"])
        if answer is not None:
            return answer
        async with goal_turn(goal["id"]):
            return await plan_one(goal, who)

    async def suggest(goal: dict) -> None:
        """A planning goal's suggested fix: started for its latest plan when that has gaps a change to the plan
        would settle, and collected once its planning task ends. A failure is logged and leaves the plan as it
        is: the operator can still approve it or ask for a new one."""
        try:
            await suggestions.collect(goal, tasks, events)

            def latest() -> dict | None:
                with db.session(autocommit=True) as conn:
                    return plans.latest(conn, goal["id"])

            plan = await asyncio.to_thread(latest)
            # A goal whose plans are reviewed gets no fix for its own gaps: the review covers them, and more.
            if plan and not goal.get("plan_task_id") and not goal.get("adversarial_review"):
                await suggestions.maybe_start(goal, plan, tasks, events, issues_to_plan, fix_assessor)
        except (suggestions.AssessError, suggestions.SuggestionError, TrackerError) as err:
            # Most often the model call or the task service failed; a planning spend refusal also lands here.
            log.error(
                "goal %s: the planner could not suggest a fix for its plan: %s",
                goal["id"],
                err,
                extra={"problem": "outside"},
            )

    # What each goal's plan review last could not do, so the same failure is logged once.
    review_failures: dict[str, str] = {}

    async def review(goal: dict) -> None:
        """A planning goal's adversarial review (plan_review.py): an ended review is read into the plan's
        record and the planner sent back for what blocks, and a settled plan that is due a review gets one.
        A failure is logged when it changes and leaves the plan as it is, still the operator's to approve."""

        def latest() -> dict | None:
            with db.session(autocommit=True) as conn:
                return plans.latest(conn, goal["id"])

        fresh, plan = goal, None
        try:
            await plan_review.collect(goal, tasks, events, issues_to_plan)
            fresh = await asyncio.to_thread(load, goal["id"])
            plan = await asyncio.to_thread(latest)
            await plan_review.maybe_start(fresh, plan, tasks, events)
            review_failures.pop(goal["id"], None)
        except (plan_review.ReviewError, TrackerError) as err:
            if review_failures.get(goal["id"]) != str(err):
                # Most often planning_spend refused the goal's review; a reviewer missing from the setup also lands here.
                log.error("goal %s: %s", goal["id"], err, extra={"problem": "work"})
                review_failures[goal["id"]] = str(err)
            if isinstance(err, plan_review.ReviewError) and plan is not None:
                # Kept on the plan, so its page says it was not reviewed and why, and offers the review again.
                await asyncio.to_thread(plan_review.not_started, fresh, plan, str(err), events)

    async def update_goals(only: list[dict] | None = None) -> None:
        """The planner's update for each goal whose state has changed since its last. One that cannot be
        written is logged when its reason changes and tried again at the next pass: an update never stops a
        sweep, and the goal's page keeps the one before it."""
        for goal in only if only is not None else await listed(updates.goals, "updates"):
            try:
                with work.current().paid_by(owners.owner_of(goal)).about(work.goal_repo(goal)).on(goal["id"]).run():
                    await updates.write(goal, tasks, events, update_writer)
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - logged; the next pass tries again
                said = str(err)
                if app.state.update_errors.get(goal["id"]) != said:
                    # Most often UpdateError, a model call that failed; the rest of write reads other services.
                    log.error(
                        "goal %s: the planner's update could not be written, and is tried again: %s: %s",
                        goal["id"],
                        type(err).__name__,
                        err,
                        extra={"problem": "outside"},
                    )
                app.state.update_errors[goal["id"]] = said
            else:
                app.state.update_errors.pop(goal["id"], None)

    def in_planning(goal: dict) -> bool:
        """Whether the goal, as it is now, has a plan in the making: it is planning, or it works with an open intake
        (intake.py)."""
        return goal["status"] in ("planning", "active", "stalled", "budget_exhausted") and plan_pass.planning(goal)

    def planning_goals() -> list[dict]:
        """The goals with a plan in the making (in_planning)."""
        with app.state.pool.connection() as conn:
            listed = store.list_goals(conn, ["planning", "active", "stalled", "budget_exhausted"])
            return [g for g in listed if in_planning(g)]

    def paused_drafting() -> list[dict]:
        """The paused goals with a planning run drafting, and the goals that only planned with a plan newer than
        the one they approved (goal_changes_apply.newer_plan)."""
        with app.state.pool.connection() as conn:
            return [
                g
                for g in store.list_goals(conn, ["paused"])
                if g.get("plan_task_id") or goal_changes_apply.newer_plan(conn, g)
            ]

    def has_newer_plan(goal: dict) -> bool:
        with app.state.pool.connection() as conn:
            return goal_changes_apply.newer_plan(conn, goal)

    async def collect_paused(goal: dict) -> None:
        """Saves a paused goal's plan once its run has ended. A goal that only planned and has a newer plan goes
        back to planning first, so its owner can approve that plan: a change once left such a goal paused with
        a plan nobody could approve."""
        if await asyncio.to_thread(has_newer_plan, goal):
            goal = await plan_again(goal["id"], "planner")
        await planning.collect(
            goal, tasks, events, sizer=size, issues_of=issues_to_plan, complete_of=must_be_complete, look=look_at_waits
        )

    async def look_at_waits(goal_id: str) -> dict | None:
        """Works out where the issues the goal's plan waits on stand (plan_waits.py). A look that failed leaves the
        plan as it was, for the next pass to look again."""
        return await passes.part("look at what a plan waits on", lambda: waited.look(goal_id))

    async def plan_turn(goal: dict) -> None:
        """A planning goal's turn in the planner's pass: the one thing it waits on (plan_pass.waits_on) is
        done, when it is the planner's to do. A goal with no plan gets its first planning run, once its owner
        has chosen among issues that are not ready. Any other goal has each step in turn, and each step does
        nothing for a goal that does not wait on it: an ended planning task becomes the plan, an ended review
        is read, the issues the plan waits on are looked at (plan_waits.py), a review that is due starts, and a yolo
        goal takes its plan's recommended step (planner/yolo.py). No step is skipped because an earlier one returned: a plan the page's read saved
        used to miss its review that way. An intake whose run is starting has nothing of its own to collect,
        review or approve yet (plan_pass.STARTING). A goal in `planning` whose fix issue's tracker is owed what its task
        says has its watch first, which no sweep does while it plans (watch_one): it hears what the goal's turns in
        review could not tell it."""
        if goal["status"] == "planning":
            await watch_one(goal, owed_only=True)
        waits = await asyncio.to_thread(plan_pass.now, goal)
        if waits in plan_pass.STARTS_FIRST_RUN:
            # Its issues' statuses, or the goal's autonomy, may have changed since its owner was asked.
            await plan_one(goal, owners.owner_of(goal) or "planner")
            return
        if waits == plan_pass.STARTING:
            return
        await planning.collect(
            goal, tasks, events, sizer=size, issues_of=issues_to_plan, complete_of=must_be_complete, look=look_at_waits
        )
        if await cancel_empty(goal):
            return
        if await back_to_work(goal):
            return
        await look_at_waits(goal["id"])
        if goal.get("autonomy") == yolo.YOLO:
            # Before its plan is approved, which would leave its tasks waiting on issues that no goal does.
            await passes.part("adding what a plan waits on", lambda: waited.add_itself(goal["id"]))
        await suggest(goal)
        await review(goal)
        if goal.get("autonomy") == yolo.YOLO:
            fresh = await asyncio.to_thread(load, goal["id"])
            seen = await asyncio.to_thread(app.state.plan_shown, fresh)
            await yolo.step(
                fresh,
                seen["plan"],
                seen["asks"],
                app.state.press_plan,
                events,
                lambda plan: app.state.plan_has_sound(fresh["id"], plan),
            )

    async def back_to_work(goal: dict) -> bool:
        """Sends a goal back to work when the run that planned its later work found nothing left to build
        (later_work.nothing_left). Nobody is asked to approve a plan with no task: the goal's sweep then ends
        it, as it ends any goal whose work is done. Returns whether the goal went back."""

        def read() -> tuple[dict, dict | None]:
            with app.state.pool.connection() as conn:
                return store.get(conn, goal["id"]), plans.latest(conn, goal["id"])

        fresh, latest = await asyncio.to_thread(read)
        if not later_work.nothing_left(fresh, latest):
            return False
        try:
            await activate(goal["id"], plan_review.PLANNER)
        except errors.NotNow:
            # Its status changed since the read: a person moved it, and the move is theirs.
            return False
        log.info("goal %s: its later work is built, so it goes back to work to end", goal["id"])
        return True

    async def cancel_empty(goal: dict) -> bool:
        """Cancels a System health goal whose plan would do nothing, so no need asks for Plan again. Its problem
        keeps the plan's reason and goes back to filed at the health sweep (health/verifying.follow_tasks). Returns
        whether the goal was canceled."""
        fresh = await asyncio.to_thread(load, goal["id"])
        why = await asyncio.to_thread(plan_pass.empty_health_plan, fresh)
        if why is None:
            return False
        async with goal_lock(goal["id"]):
            await asyncio.to_thread(change, goal["id"], "planner", status="canceled")
        log.info("goal %s: canceled, its plan would do nothing: %s", goal["id"], why)
        return True

    # What each goal's document review last could not do, so the same failure is logged once.
    document_failures: dict[str, str] = {}

    async def watch_one(goal: dict, owed_only: bool = False) -> None:
        """The sweep's watch of a goal no sweep covers whose tasks still run (sweep.watch_goal): its open pull requests
        are read and their ends recorded, and its trackers told what changed. Under the goal's lock, as a sweep and a
        follow-up write the same progress, so a tracker never gets one comment twice. What it could not do is kept for
        the goal's page under its own name (swept, WATCH), and logged once while it stays the same. Its failure never
        stops the rest of the goal's turn. owed_only: only while the tracker of one of its fix issues is owed what its
        task says (document_improve.tracker_owed), as the database has it; else what it could not do before is done."""
        if not passes.leads():
            # Only the copy that leads holds a goal's lock, and its next pass watches the goal: a request this copy
            # serves during a deploy never waits for the lead.
            return

        async def watched() -> None:
            async with goal_lock(goal["id"]):
                told = goal_tracker(tracker, goal)
                if owed_only and not await asyncio.to_thread(document_improve.tracker_owed, goal["id"], told, tasks):
                    result = SweepResult(goal["id"])
                else:
                    result = await sweep.watch_goal(goal, tracker, tasks, events, host)
            swept(goal["id"], result.errors, source=WATCH)

        await passes.part("watch of a goal's pull requests and trackers", watched)

    def reviewing_goals() -> list[dict]:
        """The goals whose document is in review."""
        with app.state.pool.connection() as conn:
            return store.list_goals(conn, [goal_types.REVIEWING])

    def watched_goals() -> set[str]:
        """The goals watch_one watches: each reviewing goal at its turn, and each planning goal while its fix issue's
        tracker is owed."""
        with app.state.pool.connection() as conn:
            return {goal["id"] for goal in store.list_goals(conn, [goal_types.REVIEWING, "planning"])}

    async def watched_only() -> None:
        """Drop the watch's errors of each goal it no longer watches (watched_goals): one paused, canceled or gone on
        to work. A watch that failed before then would stay on the goal's page, and GET /v1/supervisor would count the
        goal as failing, with nothing left to do about it."""
        goal_ids = await asyncio.to_thread(watched_goals)
        for goal_id, record in list(app.state.sweeps.items()):
            if goal_id not in goal_ids and (record.get("by_source") or {}).get(WATCH):
                swept(goal_id, [], source=WATCH)

    async def review_turn(goal: dict) -> None:
        """A reviewing goal's turn. First its watch (watch_one), as a sweep watches an active goal's tasks: the pull
        request of its document's fix is read and its end recorded, so a merge is seen in this turn, and its fix
        issue's tracker is told what changed, whatever the rest of the turn does. Then the turn of the stage of its
        document it works (stages.Stage.turn), and of the next one when the goal moved there in this turn, as a fix
        that merged moves it back to review."""
        await watch_one(goal)
        stage = stages.of(goal)
        for _ in stages.STAGES:
            if stage is None or not await stage.turn(goal, flow):
                break
            goal = await asyncio.to_thread(load, goal["id"])
            stage = stages.of(goal)

    async def review_now(goal: dict) -> None:
        """A goal that just moved to reviewing has its turn at once, so its review starts before the answer goes
        back. Its failure is recorded under its name, and the planner's next pass tries again. It runs in the goal's
        turn (goal_turn): a request's own call goes through review_asked."""
        await passes.part("review of a goal's document", lambda: review_turn(goal))

    def in_review(goal: dict) -> bool:
        """Whether the goal's document, as the goal is now, is in review."""
        return goal["status"] == goal_types.REVIEWING

    async def review_asked(goal: dict) -> None:
        """review_now for a request that just moved the goal to its review, or answered a question of it, as the goal's
        turn: the turn the request's event wakes waits here, and a goal that turn already took out of review is left as
        it is."""
        async with goal_turn(goal["id"]):
            fresh = await asyncio.to_thread(load, goal["id"])
            if in_review(fresh):
                await review_now(fresh)

    async def reviews_turn(only: set[str] | None = None) -> None:
        """Every reviewing goal's turn (review_turn), one goal's failure never stopping the next goal's. It runs
        before the plans' turn, so a goal whose review passed is planned in the same pass. only: these goals alone."""
        await each(
            await listed(reviewing_goals, "reviews", only),
            review_turn,
            "turn of its document's review",
            in_review,
            woken=only is not None,
        )

    async def plans_turn(only: set[str] | None = None) -> None:
        """Every planning goal's turn (plan_turn), one goal's failure never stopping the next goal's. Then the watch's
        errors of goals it no longer watches go (watched_only). only: the turn of these goals alone."""
        woken = only is not None
        await each(await listed(planning_goals, "plans", only), plan_turn, "turn of its plan", in_planning, woken)
        await each(
            await listed(paused_drafting, "paused plans", only),
            collect_paused,
            "collecting of its revised plan",
            lambda goal: goal["status"] == "paused",
            woken,
        )
        if only is None:
            await passes.part("dropping the watch's errors of goals it no longer watches", watched_only)

    async def follow_up_one(goal: dict, late: bool = False) -> SweepResult:
        async with goal_lock(goal["id"]):
            return await follow_up_goal(goal, tracker, tasks, events, host, late)

    def swept(goal_id: str, errors: list[str], source: str = SWEEP) -> None:
        """Keep what a goal's latest turn could not do, for its page and GET /v1/supervisor, and log it when it
        changes: every minute's sweep failing the same way is one line, not one a minute. Each source keeps its
        own list: the sweep's, which a follow-up or a plan's turn replaces for a goal no sweep covers, and the
        label watch's (label_watch.SOURCE). The minute sweep used to wipe a read error of the label's within a
        minute, and a good read with nothing to take in left an old one in place."""
        before = app.state.sweeps.get(goal_id) or {}
        by_source = {**(before.get("by_source") or {}), source: errors}
        app.state.sweeps[goal_id] = {
            # When the goal's own turn last ran: said.awaited counts the next sweep from it, so a look leaves it.
            "at": datetime.now(UTC).isoformat() if source == SWEEP else before.get("at"),
            # Every source's errors, each once: what the goal's page and the Overview show.
            "errors": list(dict.fromkeys(error for one_source in by_source.values() for error in one_source)),
            "by_source": by_source,
        }
        own_health.goals(app.state.sweeps)
        if errors:
            wakes.tries_again(goal_id)
        if errors and errors != (before.get("by_source") or {}).get(source):
            # A sweep's errors are most often a tracker's, the task service's or the code host's failures.
            log.warning(
                "goal %s: its sweep could not finish: %s",
                goal_id,
                "; ".join(errors)[:1000],
                extra={"problem": "outside"},
            )

    def read_only(goal_ids: set[str]) -> None:
        """Drop the label watch's errors of each goal it no longer reads (its watch stopped, it is paused or it
        ended), so a read that failed before then does not stay on the goal's page."""
        for goal_id, record in list(app.state.sweeps.items()):
            if goal_id not in goal_ids and (record.get("by_source") or {}).get(label_watch.SOURCE):
                swept(goal_id, [], source=label_watch.SOURCE)

    async def each(goals: list[dict], one, what: str, still: Callable[[dict], bool], woken: bool = False) -> None:
        """Run one for each goal, one goal's failure never stopping the next goal's turn. A sweep used to be
        wrapped as a whole pass with its exceptions dropped, so one goal that raised left every goal after
        it unswept, with nothing to say so.

        Each goal is held for its step (goal_turn) and read again once it is held. The timer's turn lists every goal
        and takes most of a minute to reach the last, each goal's own turn runs beside it, and a request may be working
        on the same goal: the step acts on the goal as whoever held it before left it. still: whether the goal, as
        it is now, is still one of the step's, by the rule its lister chose it with, which may read the database. One
        that is not is left alone: whoever moved it recorded the change, and that wakes the goal's next turn.

        woken: the step is an event's turn's. A goal that waits for the timer by the time it is held is left to it
        (wakes.waits_for_timer). The turn that held the goal before may be the one whose step just failed, and doing
        that step again here would pay for it twice."""

        def now(goal_id: str) -> dict | None:
            if woken and wakes.waits_for_timer(goal_id):
                return None
            fresh = load(goal_id)
            return fresh if still(fresh) else None

        for goal in goals:
            try:
                async with goal_turn(goal["id"]):
                    fresh = await asyncio.to_thread(now, goal["id"])
                    if fresh is None:
                        continue
                    # The goal's owner's keys pay for the model calls its work makes (user_keys.py), and its work on
                    # GitHub is done as the operator it acts as, for this goal's turn only. The identity a sweep set
                    # used to stay for whatever came next in the loop: the next goal's planning, or the daily read
                    # of security alerts, then read and wrote GitHub with another user's token.
                    with work.Work.for_goal(fresh).run():
                        result = await one(fresh)
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - recorded on the goal; the next goal still gets its turn
                # A goal's turn records other systems' failures in its result: what raises here is unexpected.
                log.error(
                    "planner: the %s failed on goal %s: %s: %s",
                    what,
                    goal["id"],
                    type(err).__name__,
                    err,
                    extra={"problem": "defect"},
                )
                swept(goal["id"], [f"the {what} failed: {err}"])
                continue
            swept(goal["id"], list(getattr(result, "errors", None) or []))

    async def listed(lister, what: str, only: set[str] | None = None) -> list[dict]:
        """The goals the lister gives, for a step of the turn. only: those of them with one of these ids."""
        try:
            return [goal for goal in await asyncio.to_thread(lister) if only is None or goal["id"] in only]
        except Exception as err:  # noqa: BLE001 - logged; the next pass lists again
            log.error(
                "planner: could not list the goals for the %s: %s: %s",
                what,
                type(err).__name__,
                err,
                extra={"problem": "outside"},
            )
            return []

    def health_sweep() -> None:
        """System health's pass: outside systems' health read once, so an outage behind a problem says so as the
        list of needs reads it (actions.waits_out). Never raises."""
        try:
            systems = outside.health_now()
        except Exception as err:  # noqa: BLE001 - a problem is then judged with no outage behind it
            log.warning(
                "system health: outside systems' health could not be read: %s", err, extra={"problem": "outside"}
            )
            systems = None
        try:
            settings = health_settings.current()
            lines, suggestions = settings.lines, settings.suggestions
        except Exception as err:  # noqa: BLE001 - checked at startup; a later bad save keeps the shipped lines
            log.warning(
                "system health: its settings could not be read, so the shipped lines hold: %s",
                err,
                extra={"problem": "setup", "fix_at": "config:system_health"},
            )
            lines, suggestions = health_rules.Lines(), True
        # What the App lacks on Muxxy's own repo is logged before a Muxxy dev's task meets it.
        health_checks.own_repo(muxxy_devs.own_repo(), app_grants)
        health_store.sweep(
            events,
            lambda problem: actions.waits_out(problem, systems),
            lines,
            suggestions,
            # The causes Muxxy can check: a problem with one applies while the check fails (health/checks.py).
            health_checks.checker(app_grants, held_settings),
        )

    def app_grants() -> dict[str, dict[str, str]] | None:
        """What each GitHub App's installation grants now, read at most once in five minutes. None with no App
        set up, or when the read failed, so a problem about a permission keeps its last answer."""
        if apps is None:
            return None
        found = apps
        return health_checks.app_grants(lambda: asyncio.run(found.granted()))

    def held_settings() -> set[str] | None:
        """The settings the services still run on a default for, from each one's newest report. None when the
        reports cannot be read, so a problem about one keeps its last answer."""
        try:
            reports = needs.settings_reports(events)
        except Exception as err:  # noqa: BLE001 - the last answer stands, and the next sweep reads again
            log.warning(
                "system health: the services' settings reports could not be read: %s", err, extra={"problem": "outside"}
            )
            return None
        return {str(entry.get("setting") or "") for report in reports for entry in report.get("defaulted") or []}

    def sysadmin_emails() -> list[str]:
        """The admins who may sign in, the longest-standing first: whose tracker account System health's issues
        go to while no assignee is picked (health/settings.py match_assignee)."""
        with app.state.pool.connection() as conn:
            found = [u for u in users.list_users(conn) if u["role"] == "admin" and u["status"] != "deprovisioned"]
        return [u["email"] for u in sorted(found, key=lambda u: str(u.get("invited_at") or ""))]

    async def follow_up() -> None:
        """The follow-up of every goal no sweep covers, and of the tasks of no goal: once an hour. Once a day it
        also files the review follow-ups still not filed of the goals that ended more than a week ago."""
        late = await passes.due("late follow-ups", LATE_FOLLOW_UPS_SECONDS)
        look = functools.partial(follow_up_one, late=late)
        await each(await listed(followed_up_goals, "follow-up"), look, "follow-up", sweep.is_followed_up)
        # The canceled tasks of no goal, which no goal's sweep lists.
        # Tasks of no goal: the deployment's own work, which its keys pay for.
        await passes.part("follow-up of tasks of no goal", lambda: follow_up_goalless(tasks, events, host))

    async def woken_sweep(woken: passes.Woken) -> None:
        """An event's turn of the planner's sweep: the steps of the timer's turn that move a goal, in its order, for
        the goal the events named. The other goals they reach (wakes.goals_of), and the waiting goals whose wait is
        over, are handed on to turns of their own (passes.hand_on). So a goal's work is done in its own line of turns:
        it never waits while another goal's turn waits for a tracker or a model, and a goal is swept once for the
        events of however many goals that reach it. The turn of events that name no goal, such as a check of a repo's
        base branch that no task asked for, only hands on. A goal with no step to do is not handed on (with_work).
        goal_met names the goal that ended and none that waits for it, so every waiting goal is looked at, which reads
        only the database. A goal with a step to do again waits for the timer (wakes.waits_for_timer)."""

        def due() -> list[dict]:
            return [goal for goal in waiting_goals_due() if not wakes.waits_for_timer(goal["id"])]

        def reached() -> set[str]:
            with app.state.pool.connection() as conn:
                return {goal_id for goal_id in wakes.goals_of(conn, woken) if not wakes.waits_for_timer(goal_id)}

        def with_work(reached_goals: set[str]) -> set[str]:
            """Those of these goals a step of the turn would take, as they are now. An event about a repo reaches
            every goal that ever worked in it, and a turn for a goal that ended would read the database for nothing."""
            listers = (swept_goals, reviewing_goals, planning_goals, paused_drafting)
            return {goal["id"] for lister in listers for goal in lister() if goal["id"] in reached_goals}

        waiting = await listed(due, "release of waiting goals")
        goals = await asyncio.to_thread(reached)
        others = {goal["id"] for goal in waiting} - woken.goals
        if beyond := goals - woken.goals:
            others |= await asyncio.to_thread(with_work, beyond)
        if others and passes.hand_on(others):
            goals &= woken.goals
            waiting = [goal for goal in waiting if goal["id"] in woken.goals]
        await passes.part(
            "release of waiting goals",
            lambda: each(waiting, release_one, "start of waiting goals", wait_over, woken=True),
        )
        if not goals:
            return
        await each(await listed(swept_goals, "sweep", goals), sweep_one, "sweep", sweep.is_swept, woken=True)
        await reviews_turn(goals)
        await plans_turn(goals)

    # An event that names nothing asks for the whole turn, as the timer does, and an event's turn runs beside the
    # timer's (beside_timer). Two whole turns at once would each write the goals' updates and file what System health
    # found, so the second waits for the first, as it did when turns never overlapped.
    whole_turn = asyncio.Lock()

    async def sweep_turn(woken: passes.Woken) -> None:
        """One turn of the planner's sweep, which `passes.every` repeats: every goal and the planner's other work on
        the timer (every_goal), and the goals an event reaches between and beside them (woken_sweep)."""
        if not woken.everything:
            await woken_sweep(woken)
            return
        async with whole_turn:
            wakes.timer_turn()
            try:
                await every_goal()
            finally:
                wakes.timer_turn_ended()

    async def live_health() -> None:
        """Keep existing filing and tracker work separate from both goals and the comparison clock."""
        await asyncio.to_thread(health_sweep)
        await health_settings.match_assignee(tracker, sysadmin_emails)
        await health_filing.sweep(tracker, events)

    async def every_goal() -> None:
        """The whole turn of the planner's sweep: every goal, and the planner's other work."""
        # A waiting goal whose wait is over starts first, so its first sweep and plan are this turn's.
        await passes.part("release of waiting goals", release_waiting)
        await each(await listed(swept_goals, "sweep"), sweep_one, "sweep", sweep.is_swept)
        # A goal no sweep covers, a met one most of all, keeps its issues' labels and its canceled tasks'
        # pull request ends true for costs by label and by outcome, less often. One that ended also files the
        # follow-ups its sweep could not. When each last ran is kept in the database, so a deploy's restart runs
        # neither again before its time (passes.when_due).
        await passes.when_due("follow-up", FOLLOW_UP_SECONDS, follow_up)
        # Each registered repo's open security alerts become issues, once a day. The deployment's own work: the
        # GitHub App, never a user's token.
        await passes.when_due(
            security_alerts.CHECK.name, security_alerts.CHECK.seconds, lambda: security_alerts.check(tracker, events)
        )
        # Each issue filed above that did not reach its pick-up status is tried again, so a workflow fixed or a
        # pick-up status chosen since moves it, and Needs you drops it once it moved or closed (filings.recheck).
        await passes.when_due("pick-up recheck", filings.RECHECK_SECONDS, lambda: filings.recheck(tracker, events))

        await reviews_turn()
        await plans_turn()
        await update_goals()
        # Tasks with no short name yet get one. A failure leaves them showing their titles.
        await passes.part("naming of tasks", lambda: naming.name_unnamed(tasks, events, namer))

    async def claim_waited(goal: dict, who: str) -> tuple[list[str], list[tuple[str, str]]]:
        """Takes the issues a waiting goal waited for and records issue_added for each. Returns what was left
        out, as sentences, and as the pairs still to claim. The goal's own fields are cleared by the move that
        starts it."""

        def claim() -> tuple[list[str], list[str], list[tuple[str, str]]]:
            with app.state.pool.connection() as conn:
                return start_after.claim(conn, goal)

        added, said, left = await asyncio.to_thread(claim)
        for ref in added:
            events.emit("issue_added", {"ref": ref, "goal_id": goal["id"]}, actor=who, tags={"goal_id": goal["id"]})
        return said, left

    async def keep_wait(goal: dict, who: str, left: list[tuple[str, str]]) -> None:
        """A start that did not go through leaves the goal waiting as it was, with the issues still to claim. A
        wait that is over (start_after.over) is not put back: the goal had something to plan by that rule and
        its start still found nothing, so the release pass would start it into nothing on every turn. It stays
        paused with no wait, as any goal started with nothing to plan does."""
        kept = {**goal, "start_after_refs": left}

        def ended() -> bool:
            with app.state.pool.connection() as conn:
                return start_after.over(conn, kept)

        if await asyncio.to_thread(ended):
            log.info("goal %s: its wait is over and its start found nothing to plan, so it stays paused", goal["id"])
            return
        await asyncio.to_thread(
            change, goal["id"], who, start_after=list(goal.get("start_after") or []), start_after_refs=left
        )

    async def release_one(goal: dict) -> None:
        """Starts a waiting goal whose wait is over, as Muxxy's own work: the same move as its Start."""
        _, left = await claim_waited(goal, start_after.ACTOR)
        moved, _ = await asyncio.to_thread(
            move_with,
            goal["id"],
            start_after.ACTOR,
            "planning" if store.started(goal) == "planning" else "active",
            {"paused"},
            start_after=[],
            start_after_refs=[],
        )
        if moved["status"] == "planning":
            if not await plan_one(moved, start_after.ACTOR):
                await keep_wait(goal, start_after.ACTOR, left)
        elif moved["status"] == goal_types.REVIEWING:
            await review_now(moved)
        else:
            await sweep_one(moved)

    def waiting_goals_due() -> list[dict]:
        with app.state.pool.connection() as conn:
            return start_after.due(conn)

    def wait_over(goal: dict) -> bool:
        """Whether the goal, as it is now, still waits and its wait is over, by the rule start_after.due lists them
        with. One whose wait was put back since, or that waits again for a goal a person reopened, is not started."""
        if not start_after.waits(goal):
            return False
        with app.state.pool.connection() as conn:
            return start_after.over(conn, goal)

    async def release_waiting(due: Callable[[], list[dict]] = waiting_goals_due) -> None:
        """Every waiting goal whose wait is over starts, one goal's failure never stopping the next goal's. due: what
        lists them."""
        await each(await listed(due, "release of waiting goals"), release_one, "start of waiting goals", wait_over)

    supervisor = Supervisor(tasks, events, workflows or TemporalWorkflows(), host)
    supervise_seconds = supervisor_seconds()
    # What every console was last told of how Muxxy itself is doing.
    own_health = muxxy_health.Told(events)

    async def supervise_turn(woken: passes.Woken) -> None:
        """Every MH_SUPERVISOR_SECONDS: look at every open task, and move the ones no one has. What a turn found
        is kept for GET /v1/supervisor, and a turn that fails is said there and recorded by `passes`, never
        dropped: the supervisor is what notices the rest, so its own trouble has to show. An event's turn decides
        only the tasks the event reaches (supervisor/loop.py `reached`), so what the timer's found stays as it is."""
        if not woken.by_timer:
            supervisor_errors(await supervisor.pass_once(woken=woken))
            return
        started = datetime.now(UTC)
        try:
            found = await supervisor.pass_once(woken=woken)
        except Exception as err:
            last = getattr(app.state, "supervised", None) or {}
            app.state.supervised = {**last, "failed_at": started.isoformat(), "error": f"the pass failed: {err}"}
            own_health.task_manager(app.state.supervised)
            raise
        app.state.supervised = {"at": started.isoformat(), "error": None, **asdict(found)}
        own_health.task_manager(app.state.supervised)
        supervisor_errors(found)

    def supervisor_errors(found: PassResult) -> None:
        for error in found.errors:
            # Most often a remedy's call to the task service or the code host failed.
            log.warning("supervisor: %s", error, extra={"problem": "outside"})

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.pool = db.pool(database_url)
        started: list[asyncio.Task | None] = []
        if interval > 0:
            # Where each issue that did not reach its pick-up status is recorded: the retry list (filings.move).
            filings.install(events)
            # This copy's own state, kept fresh in every copy: what it hears of the event log, which drops its kept
            # answers and wakes its passes.
            started.append(following.start("planner", clients.events("planner")))
            # Whether each tracker's sign-in can do what Muxxy needs there, which this copy's configuration page shows:
            # checked as it starts, every hour, and as the trackers are saved (trackers/accounts.py). The hour stays:
            # a tracker sends Muxxy nothing when a token loses a right.
            started.append(
                passes.every(
                    "tracker sign-in check",
                    tracker_accounts.CHECK_SECONDS,
                    lambda woken: tracker_accounts.check(tracker, events),
                    everywhere=True,
                    on=(passes.On("config_changed", tracker_accounts.of_trackers),),
                )
            )
        # What this release's files add to the configuration is saved before this copy serves, so its first request
        # reads it: in every copy, as a deploy starts each one. The copy it replaces reads it for those seconds, as
        # the worker does until it restarts.
        if config_store.from_database():
            await asyncio.to_thread(add_shipped_configuration, app.state.pool, events)

        async def take_over() -> None:
            """What a planner that stopped left, taken over before this one changes anything: its stranded intakes,
            and its approvals, let go or carried on. The one that stopped has ended all its work by now
            (passes.resign), so nothing found here is still running."""
            # When this planner began its own work, by the database's clock: an intake opened before then may be
            # stranded. Only now: until then the planner it replaces was still doing its own.
            await asyncio.to_thread(intake.begin)
            await asyncio.to_thread(end_orphaned_approvals)
            await resume_approvals()
            # No pass runs these checks, so System health stops expecting them. Only now: a planner of an earlier
            # release runs them until it stops, and a run puts a check back (scheduled.Check.start).
            for check in (announced.CHECK, *scheduled.EVENTS_CHECKS):
                await asyncio.to_thread(check.retire)

        async def own_work() -> None:
            """The planner's own passes, in the copy that leads. Each pass is named, and a turn that fails is recorded
            and logged under its name while the next still runs (meta_harness/passes.py). Off wherever the sweeps are
            (tests)."""
            if interval <= 0:
                return
            started.append(
                passes.every(
                    "live health",
                    interval,
                    live_health,
                    why="The current policy checks tracker progress and timed dismissals on its usual schedule.",
                )
            )
            started.extend(health_service.start(tasks, events, apps))
            started.append(
                passes.every(
                    "model catalog",
                    catalog.pace,
                    lambda: catalog.turn(events, gateway_transport),
                    why="The gateway sends no event for a new catalog or a sunset date passing.",
                )
            )
            started.append(
                passes.every(
                    "sweep",
                    interval,
                    sweep_turn,
                    on=(
                        "task_status_changed",
                        "issue_closed",
                        "issue_dropped",
                        "issue_added",
                        "issue_released",
                        "issue_reopened",
                        "base_check_ran",
                        "goal_met",
                        passes.On("goal_changed", wakes.status_changed),
                    ),
                    # The timer's turn goes over every goal, a few seconds each, and a turn may wait most of a minute
                    # on a model: a goal that changed has its turn at once, beside the timer's turn and beside the turns
                    # of other goals, and each step holds the goal it works on (each).
                    beside_timer=True,
                    per_goal=True,
                )
            )
            started.append(passes.once("titling of goals", title_untitled()))
            # What a former Muxxy dev left on Muxxy's own repo, should the press that took the role away not end it all.
            started.append(
                passes.on(
                    former_devs.NAME,
                    lambda woken: app.state.end_former_devs(),
                    on=("user_role_changed", "user_deprovisioned"),
                )
            )
            # Always started: its pace is read before each wait, and at 0 a turn looks at no goal (label_watch.pace).
            started.append(
                passes.every(
                    "label watch",
                    label_watch.pace,
                    lambda woken: label_watch.turn(app.state.label_watch),
                    on=("config_changed", "goal_watch_set"),
                )
            )
            if costs_api.harvest_seconds() > 0:
                started.append(
                    passes.every(
                        "cost harvest",
                        costs_api.harvest_seconds(),
                        app.state.harvest_costs,
                        why="It reads Google Cloud's billing and the HTTP Gateway's cost file, which send no events.",
                    )
                )
            # Which outside systems are down, and what needs the operator, read on a pace: each change no other
            # event says is told to every page (outside.watch, needs.watch).
            started.append(
                passes.every(
                    "outside watch",
                    outside.WATCH_SECONDS,
                    outside.watch,
                    why="It reads GitHub's status page, which sends no events.",
                )
            )
            started.append(
                passes.every(
                    "needs watch",
                    needs.WATCH_SECONDS,
                    lambda: asyncio.to_thread(needs.watch, tasks, events),
                    why="It finds what changes with time.",
                )
            )
            started.append(activity_changes.start(events))
            started.append(muxxy_health.start(own_health))
            sized = passes.once("the VM's size", asyncio.to_thread(costs_api.record_size, events))
            started.append(sized)
            # The servers for task sandboxes: how many the work needs, and the ask for them. What wakes it: a saved
            # setting, a server that is ready, stops or is gone, how many task sandboxes the work wants and whether a
            # server to be removed holds a run, and the turn of a button of Scale and cost, which may open an ask.
            started.append(
                passes.on(
                    vm_size_plan.NAME,
                    lambda woken: vm_size_plan.turn(events, sized),
                    on=("config_changed", "server_state_changed", "sandboxes_changed", "vm_size_planned"),
                    wait=vm_size_plan.until_due,
                )
            )
            if supervise_seconds > 0:
                started.append(
                    passes.every(
                        "supervisor",
                        supervise_seconds,
                        supervise_turn,
                        on=(
                            "task_status_changed",
                            "task_stop_changed",
                            "pull_request_merged",
                            "pull_request_closed",
                            "issue_closed",
                            "issue_added",
                            "issue_dropped",
                            "issue_split",
                            "issue_split_undone",
                            "base_check_ran",
                            "config_changed",
                            "user_key_set",
                            "github_connected",
                            "user_role_changed",
                            passes.On("kill_switch_changed", wakes.switch_changed),
                            passes.On("outside_observed", outside.changed),
                            passes.On("goal_changed", wakes.moves_tasks),
                        ),
                    )
                )
            # GitHub sends no event when a release is published, so a merge that waits for its version is looked at again.
            started.append(
                passes.on(
                    "shipped version",
                    lambda woken: shipped.record(events, tasks, code_hosts.of()),
                    on=("merge_checks",),
                    wait=lambda: shipped.look_again(events),
                )
            )
            started.append(
                passes.every(
                    "repo lessons",
                    lessons.EVERY_SECONDS,
                    lambda: lessons.turn(events, tasks, code_hosts.of()),
                    why="It learns once a day from each repo's work.",
                )
            )
            # Each person's first merged pull request and first goal met, from the events since the last turn.
            started.append(
                passes.on(
                    "milestones",
                    lambda woken: asyncio.to_thread(milestones.turn, events, tasks),
                    on=("pull_request_merged", "goal_met"),
                )
            )
            started.append(passes.once("check of System health's lists", health_settings.check_lists(tracker)))

        if lead:
            # A deploy starts this copy beside the one it replaces, and both serve for those seconds. The planner's
            # own work, whose effects are shared, runs only in the copy that leads (passes.lead), and so does a
            # request that changes something (inbound.changes_wait_for_the_lead); this one serves reads at once.
            passes.lead("planner", take_over)
            started.append(passes.once("the planner's own work", own_work()))
        else:
            await take_over()
            await own_work()
        try:
            yield
        finally:
            # This copy's work ends before its lead goes, so the next copy never does the same work beside it.
            await passes.ended(*started)
            filings.install(None)
            # Before the database goes: a running approval keeps its claim, and the next planner carries it on.
            app.state.stop_approvals()
            await passes.resign()
            app.state.pool.close()

    async def resume_approvals() -> None:
        """Carries on the approvals a stopped planner left, as the people who approved them."""
        try:
            resumed = await app.state.resume_approvals()
        except Exception as err:  # noqa: BLE001 - the claims age out, and approving again carries on
            log.error(
                "could not carry on the approvals a stopped planner left: %s. Approve each plan again in %s "
                "minutes to finish it: the tasks already created are kept",
                err,
                plans.APPROVAL_CLAIM_MINUTES,
                extra={"problem": "outside"},
            )
            return
        for goal_id in resumed:
            log.info("goal %s: carrying on the approval a stopped planner left", goal_id)

    def end_orphaned_approvals() -> None:
        """An approval a stopped planner was running holds its plan until it ages out: it is let go here, and
        the goal's page reads it again."""
        try:
            with app.state.pool.connection() as conn:
                ended = plans.end_orphaned_approvals(conn)
        except Exception as err:  # noqa: BLE001 - the claims still age out; the planner starts all the same
            log.error(
                "could not let go of approvals left by a stopped planner: %s. They free in %s minutes",
                err,
                plans.APPROVAL_CLAIM_MINUTES,
                extra={"problem": "outside"},
            )
            return
        for goal_id in ended:
            log.warning(
                "goal %s: an approval left by a stopped planner was let go; approving again finishes it",
                goal_id,
                extra={"problem": "work"},
            )
            events.emit(
                "plan_approval_stopped",
                {"goal_id": goal_id, "reason": "the planner restarted"},
                actor="planner",
                tags={"goal_id": goal_id},
            )

    # Every route is held to the access table (auth.held_to_table) before it waits for the lead, so a refused change
    # waits for nothing.
    app = FastAPI(
        title="meta-harness planner",
        lifespan=lifespan,
        dependencies=[Depends(auth.held_to_table), Depends(inbound.changes_wait_for_the_lead)],
    )
    said.install_scrubber(app)

    @app.exception_handler(user_keys.NoKeys)
    async def no_keys(request: Request, err: user_keys.NoKeys) -> JSONResponse:
        """A model call for someone with no model key: what to do, in place of a bare server error."""
        return JSONResponse(status_code=409, content={"detail": str(err)})

    app.state.supervised = None
    # What each goal's latest sweep, follow-up, plan's turn and label watch look could not do (swept):
    # {goal_id: {at, errors, by_source}}.
    app.state.sweeps = {}
    # The pass that starts waiting goals, for a test or a caller that runs it by hand.
    app.state.release_waiting = release_waiting
    app.state.goal_costs = goal_costs.Cache(tasks, events)
    # Why each goal's latest update could not be written, for its page; empty when it was.
    app.state.update_errors = {}
    # The goals whose update is being written because a page found it out of date, and those writes.
    app.state.updates_writing = set()
    app.state.update_tasks = set()
    app.state.each = each
    # A planning goal's turn in the pass, the goals that have one and the test of one goal, for the pass and for its
    # tests.
    app.state.plan_turn = plan_turn
    app.state.planning_goals = planning_goals
    app.state.in_planning = in_planning
    # Every plan's turn in the pass, the paused goals' plans included.
    app.state.plans_turn = plans_turn
    # Every reviewing goal's turn in the pass, before the plans' (document_review.turn).
    app.state.reviews_turn = reviews_turn
    # The pass's updates of the goals it is given, or of every goal that has them.
    app.state.update_goals = update_goals
    # Holds a goal for work that changes it, one at a time (goal_lock).
    app.state.goal_lock = goal_lock
    # Ends what former Muxxy devs left on Muxxy's own repo, for the pass, the press that takes the role away and tests.
    app.state.end_former_devs = lambda who="planner": former_devs.turn(tasks, events, goal_lock, who)

    def role_ended(email: str, who: str) -> None:
        """A sysadmin set the person back to user, or ended their account: what they left on Muxxy's own repo ends."""
        log.info("%s holds no role on Muxxy's own repo now: their work there ends", email)
        passes.once(former_devs.NAME, app.state.end_former_devs(who))

    app.state.supervisor = supervisor
    app.state.title_untitled = title_untitled

    calling = inbound.identify(services, operators, always_a_user=True)

    async def operator_async(who: inbound.Caller = Depends(calling)) -> str:
        """Who is acting: the operator key's label, or for a service key (the console) the operator it names. A
        console user the edge names is held to their own goals from here on (meta_harness/inbound.py)."""
        return who.actor

    operator = cast(Callable[..., str], operator_async)

    def load(goal_id: str, wanted: str = access_levels.READ, /) -> dict:
        """The goal, for whoever is asking to do what they want with it (store.Load): read it, or change it or
        anything of it, or approve a change of it. Every route that changes a goal, its plan, issues or tasks loads
        it with change first (store.get_to_change)."""
        with app.state.pool.connection() as conn:
            return store.held(conn, goal_id, wanted)

    def holding(refs: list[str]) -> dict[str, str]:
        """The open goal that holds each of the refs, for a route to read with asyncio.to_thread. One that another
        person's goal holds is left out: that goal has no name here."""
        with app.state.pool.connection() as conn:
            return {ref: goal for ref, goal in store.holders(conn, refs).items() if goal}

    def change(goal_id: str, who: str, **fields: Any) -> dict:
        goal, _ = change_with(goal_id, who, **fields)
        return goal

    def change_with(goal_id: str, who: str, event_extra: dict | None = None, **fields: Any) -> tuple[dict, dict]:
        """Change a goal and record goal_changed, and issue_dropped for each issue with no task that a change of
        repos let go. Returns (goal, the fields that changed with their old values). event_extra is added to
        the goal_changed payload."""
        dropped: list[str] = []
        with app.state.pool.connection() as conn, conn.transaction():
            # A reopen or a new label can turn a watch on where another goal watches the label (watch.py), and a
            # reopen can reach for a pull request another goal took since (pull_request_goal.py).
            watch.refuse_change(conn, goal_id, fields, who)
            if "status" in fields:
                pull_request_goal.refuse_reopen(conn, store.get(conn, goal_id), fields)
            goal, changed = store.update(conn, goal_id, dropped=dropped, **fields)
        goal_moves.record_change(events, goal, changed, who, **(event_extra or {}))
        membership.left(events, goal_id, dropped, who)
        return goal, changed

    # The label watch's way into this service: for its pass, for the looks at one goal, and for a test that
    # runs a turn. One object, so a goal is looked at by one look at a time whoever starts it.
    app.state.label_watch = label_watch.Hooks(tracker, events, change_with, sweep_one, swept, read_only)

    # What each plan waits on outside it, with the rule Add issues asks (planner/refs.py).
    waited = plan_waits.Waits(
        tracker,
        events,
        lambda goal, given: ref_rule.answers(
            given,
            goal["repos"],
            tracker,
            bound_tracker,
            goal.get("tracker") or "github",
            goal.get("tracker_settings"),
        ),
    )

    def look_at_once(goal: dict) -> None:
        """Look at a watching goal's label now, behind the request, so its issues join without waiting for the
        watch's next turn."""
        passes.once(label_watch.ONE_GOAL, label_watch.look(app.state.label_watch, goal))

    def move(goal_id: str, who: str, status: str, origins: set[str]) -> dict:
        """Change a goal's status, but only from one of origins: resume is not reopen."""
        goal, _ = move_with(goal_id, who, status, origins)
        return goal

    def move_with(goal_id: str, who: str, status: str, origins: set[str], **also: Any) -> tuple[dict, dict]:
        """move, returning the fields that changed with their old values, as change_with does. A move to active
        is a start: a goal with no approved plan goes to planning instead (store.started). `also` changes in
        the same update."""
        goal = load(goal_id, access_levels.CHANGE)
        current = goal["status"]
        if current not in origins:
            raise errors.NotNow(
                f"the goal is {current}, so it cannot become {status}. Reload the page to see what it can do now"
            )
        if status == "active":
            status = store.started(goal)
        return change_with(goal_id, who, status=status, **also)

    drafting.check_settings()
    repo_pick.check_settings()
    sizing.check_settings()
    completing.check_settings()
    health_filing.check_settings()
    health_assess.check_settings()
    costs_api.check_settings()
    planning.check_settings()
    review_run.check_settings()
    document_review.check_settings()
    document_improve.check_settings()
    goal_types.check_settings()
    spend.check_settings()
    health_summary.check_settings()
    talk.check_settings()
    lessons.check_settings()
    github_user.check_settings()
    overview.check_settings()
    narratives.check_settings()
    goal_search.check_settings()
    talk_catalog.check_settings()
    writing_rules.check_settings()
    findings.check_settings()
    charter.check_settings()
    prompts.check_settings()
    health_settings.check_settings()
    themes.check_settings()
    advanced.check_settings()
    repos.check_settings()
    console_links.check_settings()
    jira_tracker.check_allowed_hosts()
    draft = drafter or drafting.draft_goal

    goal_repos = functools.partial(repo_access.goal_repos, transport=github_transport)
    pushable = functools.partial(reach.repos_of, transport=github_transport)

    async def readable(names: list[str], who: str) -> list[str]:
        """The repos asked for, spelled as the registry or GitHub spells them, or every registered repo when
        none is asked for. Each must be in the registry or readable with the caller's own GitHub connection;
        404 otherwise. The rest of the request then reads GitHub as the caller when they have connected it."""
        connected = await asyncio.to_thread(acting.connected, who)
        work.current().acting(who if connected else "").begin()
        # A console user reads a repo with their own GitHub access, as their goals work with it. The registry
        # alone opens none to them: it once did, and a user with no connection read every registered repo's
        # issues and files through the GitHub App. An operator's key, and a deployment with no GitHub sign-in
        # set up, read the registry as before.
        if reach.own_access():
            theirs = await pushable(who, write=False)
            if not names:
                return [r.name for r in repos.registry().values() if r.name.lower() in theirs]

            def spelled(name: str) -> str:
                listed = repos.get(name)
                return (listed.name if listed else name).lower()

            unknown = [n for n in names if spelled(n) not in theirs]
            if unknown:
                raise errors.NotThere(repo_access.unreached(unknown, who).replace("push to", "read", 1))
            return [theirs[spelled(n)] for n in names]
        if not names:
            return [r.name for r in repos.registry().values()]
        theirs = await pushable(who, write=False) if any(repos.get(n) is None for n in names) else {}
        unknown = [n for n in names if repos.get(n) is None and n.lower() not in theirs]
        if unknown:
            raise errors.NotThere(repo_access.unreached(unknown, who).replace("push to", "read", 1))
        return [repos.get(n).name if repos.get(n) else theirs[n.lower()] for n in names]

    def checked_refs(
        refs: list[str], goal_repos: list[str], scheme: str | None = None, settings: dict | None = None
    ) -> list[tuple[str, str]]:
        """Each ref with its repo's registry name, by the rule Find issues also asks (planner/refs.py). 422 with
        every reason when one is refused. scheme: the goal's tracker. settings: what the goal told its tracker."""
        answered = ref_rule.answers(refs, goal_repos, tracker, bound_tracker, scheme, settings).values()
        if wrong := [answer.why() for answer in answered if answer.refused]:
            raise errors.YoursToFix("; ".join(wrong))
        return [(answer.ref, answer.repo) for answer in answered]

    def add(goal: dict, who: str, refs: list[str], said: list[str]) -> list[str]:
        """Hold refs for the goal, and record each one held as issue_added. One an open goal holds is left out,
        and said gets a sentence for it and for each one moved from a goal that has ended. A pull request goal holds
        none: it works on its pull request alone."""
        if refs and goal_types.adopts(goal):
            raise errors.YoursToFix(pull_request_goal.NO_ISSUES)
        pairs = checked_refs(refs, goal["repos"], goal.get("tracker") or "github", goal.get("tracker_settings"))
        with app.state.pool.connection() as conn:
            return take_back.hold(conn, goal["id"], who, pairs, events, said)

    def goal_settings(given: str | None) -> dict:
        """A tracker's goal settings from a query string's JSON. 422 for anything but an object."""
        if not given:
            return {}
        try:
            parsed = json.loads(given)
        except ValueError:
            parsed = None
        if not isinstance(parsed, dict):
            raise errors.YoursToFix('settings is a JSON object, such as {"project": "PROJ"}')
        return parsed

    def tracker_named(scheme: str | None):
        """The tracker by name, the default when none is named; the one tracker given, for a planner built
        with a single one. 422, saying which are set up, for one that is not."""
        if not hasattr(tracker, "named"):
            return tracker
        chosen = scheme or tracker_registry.default()
        if tracker_registry.settings(chosen) is None:
            set_up = ", ".join(sorted(tracker_registry.document().get("trackers") or {})) or "none"
            raise errors.YoursToFix(
                f"the tracker {chosen!r} is not set up (set up: {set_up}). Set it up under Configuration, "
                "Issue trackers, or choose one of those."
            )
        try:
            return tracker.named(chosen)
        except TrackerError as err:
            raise errors.YoursToFix(str(err)) from err

    def bound_tracker(scheme: str | None, names: list[str], settings: dict | None):
        """The tracker by name for a goal, or a goal to be: its repos and what it tells the tracker. 422 when
        what it tells cannot be used, saying why."""
        chosen = tracker_named(scheme)
        if not hasattr(chosen, "bound"):
            return chosen
        spec = tracker_registry.spec(getattr(chosen, "scheme", ""))
        if spec and (reasons := spec.check_goal(dict(settings or {}))):
            raise errors.YoursToFix("; ".join(reasons))
        return chosen.bound(Source(tuple(names), dict(settings or {})))

    async def open_issues(
        names: list[str], label: str | None, scheme: str | None = None, settings: dict | None = None
    ) -> dict[str, list]:
        source = bound_tracker(scheme, names, settings)
        found = await asyncio.gather(*(source.list_open(name, label) for name in names))
        # Not the epics Muxxy made: none of them is work for a goal to pick.
        return dict(zip(names, [await epics.without(issues) for issues in found], strict=True))

    # The configuration API, for every kind, until the run service has an HTTP API of its own.
    def in_use(kind: str, document: dict[str, Any]) -> list[str]:
        """What an open goal names stays in the configuration, and the refusal names the goals: a repo in the
        registry, in the trackers what the goal told its tracker, such as its Jira project, and in System health
        the tracker and project the Self-healing system goal watches."""
        if kind == "system_health":
            return self_healing.tracker_kept(document)
        if kind == "trackers":
            with app.state.pool.connection() as conn:
                goals = store.list_goals(conn, list(store.OPEN_GOAL_STATUSES))
            reasons = []
            for goal in goals:
                scheme = goal.get("tracker") or "github"
                spec, site = tracker_registry.SUPPORTED.get(scheme), (document.get("trackers") or {}).get(scheme)
                if spec is None or not isinstance(site, dict):
                    continue  # A tracker that is not set up is refused by the document's own check.
                name = f"open goal {goal['id']} ({goal.get('title') or goal['statement'][:60]})"
                reasons += [
                    f"{scheme}: {why}: {name} uses it"
                    for why in spec.check_goal(goal.get("tracker_settings") or {}, site)
                ]
            return reasons
        if kind != "repos":
            return []
        kept = {name.lower() for name in (document.get("repos") or {})}
        with app.state.pool.connection() as conn:
            goals = store.list_goals(conn, list(store.OPEN_GOAL_STATUSES))
        reasons = []
        for goal in goals:
            for repo in goal["repos"]:
                if repo.lower() not in kept:
                    reasons.append(
                        f"open goal {goal['id']} ({goal.get('title') or goal['statement'][:60]}) works in {repo}: "
                        "keep the repo until that goal ends"
                    )
        return reasons

    app.include_router(pickup_api.router(operator, bound_tracker))
    app.include_router(
        config_api.router(
            lambda: app.state.pool,
            operator,
            events,
            in_use,
            _config_saved,
            key_sets=user_keys_api.key_sets,
            on_replaced=functools.partial(model_swaps.after, events),
        )
    )

    @app.get(
        "/health",
        openapi_extra=spoken.route(
            spoken.Unspoken("Service probes call it to see that the planner is up.", never=spoken.Never.PROGRAM)
        ),
    )
    def health() -> dict[str, Any]:
        with app.state.pool.connection() as conn:
            conn.execute("SELECT 1")
        # Whether this copy leads: a deploy waits for the new copy to lead once the old one stops (services.sh).
        return {"status": "ok", "leads": passes.leads()}

    @app.get(
        "/v1/repos",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the repos Muxxy works on.",
                (
                    "which repos do you work on",
                    "list the repos",
                    "show me the repos",
                ),
            )
        ),
    )
    async def registered_repos(
        pushable_too: bool = Query(False, alias="pushable"), who: str = Depends(operator)
    ) -> dict:
        """The repo registry. With pushable=1, also every repo the caller can push to with their own GitHub
        connection (`registered` false): the repos a goal they create may name."""
        listed = [{"name": r.name, "tracker": r.tracker, "registered": True} for r in repos.registry().values()]
        if not pushable_too:
            return {"repos": await asyncio.to_thread(recent_repos.ordered, listed)}
        known = {r["name"].lower() for r in listed}
        theirs = [
            {"name": name, "tracker": "github", "registered": False}
            for lowered, name in (await pushable(who)).items()
            if lowered not in known
        ]
        return {"repos": await asyncio.to_thread(recent_repos.ordered, listed + theirs)}

    def task_to_change(task: dict) -> None:
        """Refuses whoever is asking a change of a task of a goal they may only read (store.get_to_change). A task of
        no goal is the deployment's own, which only an admin or a service reads at all."""
        if task.get("goal_id"):
            load(str(task["goal_id"]), access_levels.CHANGE)

    async def task_pull(task_id: str) -> tuple[dict, str, int]:
        """A task with its pull request's repo and number. 404 when the task has none."""
        task = await asyncio.to_thread(tasks.get, task_id)
        if not task.get("pr_url"):
            raise restart_checks_api.NoPullRequest()
        try:
            repo, number = code_hosts.pr_number(task["pr_url"])
        except code_hosts.CodeHostError as err:
            raise errors.NotThere(str(err)) from err
        # The rest of this request reads and writes the pull request as the goal's operator, when it has one.
        work.current().acting(await asyncio.to_thread(acting.of_task_row, task)).begin()
        return task, repo, number

    async def retry_as(task_id: str, who: str) -> None:
        """Sends the task back to the queue as that person's Retry (restart_checks_api, for a pull request Muxxy
        left closed)."""
        await asyncio.to_thread(tasks.retry, task_id, actor=who)

    async def pull_to_change(task_id: str) -> tuple[dict, str, int]:
        """task_pull, for whoever is asking to change the task's pull request: comment on it, or start its checks
        again."""
        found = await task_pull(task_id)
        await asyncio.to_thread(task_to_change, found[0])
        return found

    restart_checks_api.register(app, operator, pull_to_change, events, retry=retry_as)

    @app.get(
        "/v1/pulls/{task_id}/attempts",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It compares a task's attempts side by side. Muxxy says how each run ended.", answered_by="run"
            )
        ),
    )
    async def attempt_compare(task_id: str, who: str = Depends(operator)) -> dict:
        """A task's attempts side by side: each one's candidate, how it ended, its cost, and its changes from its own
        workspace. waiting says the task waits for an operator to pick one, and pickable which ones it waits on."""
        task = await asyncio.to_thread(tasks.get, task_id)
        with inbound.reading("the task's attempts", "Reload the page to try again"):
            found = await asyncio.to_thread(task_attempts.recorded, events, task_id)
        for entry in found:
            entry |= {"files": [], "patch": ""}
            if entry["decision"] == "finished" and entry["run_id"]:
                try:
                    entry |= await code_hosts.workspace_diff(task_id, entry["run_id"])
                except Exception as err:  # noqa: BLE001 - one unreadable workspace says why and shows the rest
                    entry["patch"] = f"could not read the workspace: {err}"
        waiting = (
            task["status"] == "running" and not task.get("pr_url") and task.get("reason_kind") == "attempts_to_pick"
        )
        # The attempts the task waits on, when it names them: a sent-back task also lists its earlier ones.
        named = (task.get("reason_facts") or {}).get("attempts")
        for entry in found:
            entry["pickable"] = (
                waiting
                and entry["decision"] == "finished"
                and (not isinstance(named, list) or not named or entry["attempt"] in named)
            )
        return {"task_id": task_id, "waiting": waiting, "attempts": found}

    @app.get(
        "/v1/pulls/{task_id}/diff",
        openapi_extra=spoken.route(
            spoken.Unspoken("It returns the patch of each file a pull request changes.", never=spoken.Never.TOO_LONG)
        ),
    )
    async def pull_diff(task_id: str, who: str = Depends(operator)) -> dict:
        """The files the task's pull request changes against its base, with their patches, and its head commit.
        Served here with run service code, as the configuration API is, until the run service has an HTTP API."""
        _, repo, number = await task_pull(task_id)
        pull = await code_hosts.of().read_pull_request(repo, number)
        files = await code_hosts.of().pull_request_files(repo, number)
        return {"repo": repo, "number": number, "head_sha": pull.head_sha, "state": pull.state, "files": files}

    # Whose a pull request's failed checks are, kept (kept.py) as briefly as a running check's read. A repo's checks on
    # its default branch's newest commit are kept in branch_checks.py, where the planning prompt reads them too.
    checks = kept.Answers()
    # The same kept reads, under a name pull_checks can use: that function assigns `checks` to the list it returns.
    workflow_reads = checks

    async def whose_failures(repo: str, base: str, head: str, failed: list[str]) -> base_failures.Whose:
        """Whose the failed checks on a pull request's head are, as the run's own wait judges them
        (run_service/base_failures.py). Kept as briefly as a running check's read: the Checks tab reads every few
        seconds while a check runs, and the base's failures change far less often."""

        async def read() -> tuple[base_failures.Whose, bool]:
            return await base_failures.of_head(repo, base, head, failed), True

        return await checks.answer_async(
            ("whose", repo, base, head, *sorted(failed)),
            branch_checks.kept_for(),
            read,
            kinds=("repo",),
            seconds=branch_checks.RUNNING_CHECKS_SECONDS,
        )

    async def last_deploy(repo: str, deploy: str) -> dict | None:
        """The deploy job's run on the default branch's newest commit, whoever merged it: how it ended, when, its
        log, and the commit. None when that commit has no run of it, or skipped it, as a commit with nothing to
        deploy does. A run that stopped before it finished says so (_deploy_state), as the Checks tab says it."""
        _, found, commit = await branch_checks.head(repo)
        run = next((check for check in found if check["name"] == deploy), None)
        if run is None or run.get("skipped"):
            return None
        return {
            "check": deploy,
            "state": _deploy_state(code_hosts.CheckRun.of_details(run)),
            "at": run.get("completed_at") or run.get("started_at") or "",
            "url": run.get("url") or "",
            "sha": commit.get("sha", ""),
            "title": commit.get("title", ""),
        }

    @app.get(
        "/v1/pulls/{task_id}/checks",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It asks the code host for each check as it runs. Muxxy says how the checks of each commit ended.",
                answered_by="checks",
            )
        ),
    )
    async def pull_checks(task_id: str, sha: str | None = Query(None), who: str = Depends(operator)) -> dict:
        """The code host's checks on the commit the task waits on, for an operator to watch: its pull request's
        head, or its merge commit once merged (`of`). Each check has its state, how it ended (`ended`: passed, failed
        or stopped, with `stop`, `reason` and `limit_seconds` for a stop), times and log, `usual_seconds`, how long it
        took where it last ran on the default branch or before a merge, and `said`, the sentence for how a stopped
        one stopped (said.stopped_line), so the console reads no conclusion and keeps no words for a stop. `flows`
        names the workflow each check is a job of and which job waits on which, from the workflow files at the
        commit (code_hosts/check_flow.py). It is empty when those files cannot be read.

        `state` is how they stand together, from the one sum of a commit's checks (code_hosts.checks_state): pending
        until each has ended, then failed, stopped or passed. A failure of the change says failed at once, while other
        checks still run, as it did before stops were told apart. `failed` names the checks that failed and `stopped`
        those that stopped before they finished, each as it ends. On a pull request's head, a failed check the base
        fails too is the base's (first principle 2): it is listed in `inherited`, apart from `failed`, and the head
        stands as the task's own wait and the Task Manager judge it (base_failures.state_with): passed when every
        failure is the base's, stopped when a check stopped beside them. A merge commit's checks stand as the code
        host reports them. `usual_seconds` is how long the wait usually is: the slowest of these checks'. 404 for a
        task with no pull request, 502 when the code host cannot be read.

        `sha` asks for an earlier commit: one the task's own `pull_request_checks` events name, or its merge commit.
        Any other is refused. `newest` is the commit with no `sha`, so a page can say a commit is not the newest."""
        _, repo, number = await task_pull(task_id)
        pull = await code_hosts.of().read_pull_request(repo, number)
        newest = pull.merge_sha or pull.head_sha
        if sha and sha != newest:
            from meta_harness.events import pages

            recorded = await asyncio.to_thread(
                pages.every, events.read, task_id=task_id, event_type="pull_request_checks"
            )
            named = {str(e["payload"].get("head_sha") or "") for e in recorded}
            if sha not in named | {pull.head_sha, pull.merge_sha}:
                raise inbound.Refused([f"{sha[:12]} is not a commit this task's checks ran on."])
        else:
            sha = newest

        async def details() -> list[dict]:
            return await code_hosts.of().check_details(repo, sha) if sha else []

        # The workflow files say which job waits on which. They are kept with the other reads of a repo, and a
        # failed read of them leaves the checks listed with no diagram rather than failing the page.
        from meta_harness.code_hosts import check_flow

        async def workflows() -> list[dict]:
            if not sha:
                return []
            try:
                # The kept answer is the parsed jobs, not the file text. The tab reads this every few seconds
                # while a check runs, and parsing the files on each read would hold the planner until it ended.
                return await workflow_reads.answer_async(
                    ("workflows", repo, sha),
                    branch_checks.kept_for(),
                    lambda: check_flow.workflow_jobs(repo, sha),
                    kinds=("repo",),
                    seconds=branch_checks.USUAL_CHECKS_SECONDS,
                )
            except code_hosts.CodeHostError as err:
                log.warning(
                    "%s: the workflows at %s could not be read, so its checks are not drawn in order: %s",
                    repo,
                    sha[:7],
                    err,
                    extra={"problem": "outside"},
                )
                return []

        # The commit's checks and how long the default branch's usually take are read side by side: neither needs
        # the other, and one after the other kept the page waiting on both. When one fails the other stops, and a
        # failed read of the checks is the failure shown. The workflows are read with them.
        checks, usual, jobs = await passes.together(details(), branch_checks.usual_seconds(repo), workflows())
        # A merged task's run that a newer merge canceled or replaced counts by the newer run, as the task's
        # own wait counts it.
        if sha == pull.merge_sha and checks:
            checks = await merge_checks.judged(repo, pull.merge_sha, checks)
        for check in checks:
            # One this commit skipped is waited on by nobody.
            check["usual_seconds"] = None if check.get("skipped") else usual.get(check["name"])
            check["said"] = _stopped_said(check)
            if check.get("replaced"):
                check["replaced"]["said"] = _stopped_said(check["replaced"])
        runs = [code_hosts.CheckRun.of_details(check) for check in checks]
        summed = code_hosts.checks_state(runs)
        # The sum names no check while one runs, so the checks that ended and count are named from the read it takes
        # (failures.unpassed), in the code host's order: a failure shows before the last check ends.
        unpassed = failures.unpassed(runs)
        failed = list(dict.fromkeys(run.name for run in unpassed if run.ended == code_hosts.FAILED))
        stopped = list(dict.fromkeys(run.name for run in unpassed if run.ended != code_hosts.FAILED))
        inherited: list[str] = []
        state = summed.state
        if failed and sha != pull.merge_sha:
            whose = await whose_failures(repo, pull.base, sha, failed)
            inherited = [name for name in failed if name in whose.inherited]
            failed = [name for name in failed if name not in whose.inherited]
            state = base_failures.state_with(summed, whose)
        if failed:
            state = "failed"
        # Workflows GitHub has queued and not started have no checks yet, so every check listed can have ended
        # while more are to come: on 2026-12-01 a page said "2 of 2 passed" before the main checks had started.
        waiting = False
        if sha and not failed and all(run.status == "completed" for run in runs):
            try:
                waiting = await code_hosts.of().pending_suites(repo, sha) > 0
            except code_hosts.CodeHostError as err:
                log.warning(
                    "%s: whether more checks are coming could not be read: %s", repo, err, extra={"problem": "outside"}
                )
        if waiting:
            state = "pending"
        elif state == pulls.INHERITED:
            # Every failure is the base's, and none stopped beside them: the change's own checks passed.
            state = "passed"
        return {
            "repo": repo,
            "number": number,
            "sha": sha,
            "of": "merge" if sha == pull.merge_sha else "pull_request",
            # The commit the task waits on now, which this answer is not about when `sha` named an earlier one.
            "newest": newest,
            "state": state,
            "passed": sum(1 for run in runs if run.status == "completed" and run.ended == code_hosts.PASSED),
            "failed": failed,
            # The checks that stopped before they finished, which are no failure of the change.
            "stopped": stopped,
            # The failed checks that fail on the base too, which are not the change's to fix.
            "inherited": inherited,
            "total": len(checks),
            # GitHub has workflows for this commit that have not started, so more checks are coming.
            "waiting_to_start": waiting,
            # Of the checks on this commit only: the default branch runs some a pull request does not (a deploy).
            "usual_seconds": max((c["usual_seconds"] for c in checks if c["usual_seconds"] is not None), default=None),
            "checks": checks,
            # Which job of which workflow each check is, and which job waits on which (check_flow). Empty when
            # the workflows could not be read: the checks are still listed.
            "flows": check_flow.match(jobs, [c["name"] for c in checks]),
        }

    @app.post(
        "/v1/pulls/{task_id}/comments",
        status_code=201,
        openapi_extra=spoken.route(
            spoken.Unspoken("It posts a comment on lines of a pull request, and the Task page's Changes tab does that.")
        ),
    )
    async def pull_comment(task_id: str, body: LineCommentIn, who: str = Depends(operator)) -> dict:
        """A review comment on lines of the pull request, posted as the GitHub App, its text naming the operator."""
        _, repo, number = await pull_to_change(task_id)
        try:
            pull = await code_hosts.of().read_pull_request(repo, number)
            signed = Provenance(COMMENT, task=task_id, by=who)
            url = await code_hosts.of().comment_on_lines(
                repo,
                number,
                pull.head_sha,
                body.path,
                body.line,
                # The operator's own words: redacted and cut to fit, never rewritten.
                await outbound.prepare(
                    f"**{who}** wrote:\n\n{body.body}",
                    outbound.Context(outbound.GITHUB, outbound.COMMENT, outbound.PERSON),
                ),
                body.start_line,
                provenance=signed,
            )
        except code_hosts.CodeHostError as err:
            raise (errors.YoursToFix if err.status == 422 else errors.OutsideError)(str(err)) from err
        comment = {"path": body.path, "line": body.line, "start_line": body.start_line, "body": body.body, "url": url}
        events.emit("pull_request_commented", {**comment, "provenance": payload(signed)}, task_id=task_id, actor=who)
        return comment

    @app.get(
        "/v1/search",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Finds goals and tasks whose text holds the words you say.",
                (
                    "search for {q}",
                    "find goals and tasks with the words {q}",
                    "look up {q}",
                ),
                takes={"q": spoken.Input.words()},
            )
        ),
    )
    def search(q: str = Query(min_length=1, max_length=200), who: str = Depends(operator)) -> dict:
        """Goals and tasks whose text holds q, for the console's command palette. Issues come in as their tasks:
        a task's title is its issue's. The planner reads its own goals and asks the Task API for tasks."""
        with app.state.pool.connection() as conn:
            goals = store.search_goals(conn, q)
        try:
            found = tasks.search(q)
        except (TaskApiError, AttributeError):
            found = []
        return {
            # Each with where it stands, so a goal that stopped after its plan reads Planned (goal_types).
            "goals": [
                {
                    "id": g["id"],
                    "title": g.get("title") or g["statement"][:80],
                    "status": g["status"],
                    "started_at": g["started_at"],
                    **goal_types.stage_and_ending(g),
                }
                for g in goals
            ],
            "tasks": [
                {
                    "id": t["id"],
                    "title": t["title"],
                    "status": t["status"],
                    "shown": t.get("shown") or t["status"],
                    "ref": t.get("external_ref"),
                }
                for t in found
            ],
        }

    def saved_review(who: str) -> bool:
        """The adversarial plan review choice the user last made on New goal."""
        with app.state.pool.connection() as conn:
            return settings.read(conn, who).planner.plan_review

    @app.get(
        "/v1/me/settings",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Reads your own settings.",
                (
                    "show my settings",
                    "what are my settings",
                    "read my settings",
                ),
            )
        ),
    )
    def my_settings(who: str = Depends(operator)) -> dict:
        """The signed-in user's own settings, or the defaults when they have saved none. Their picks of a model are
        served as `overrides` reads them, so the menus on Settings show the model that runs."""
        with app.state.pool.connection() as conn:
            found = settings.read(conn, who).model_dump(mode="json")
        found["overrides"]["models"] = coding_models(found["overrides"]["models"])
        found["overrides"]["job_models"] = job_models(found["overrides"]["job_models"])
        return found

    def coding_models(saved: dict[str, list[str]]) -> dict[str, list[str]]:
        """A user's coding models as they are saved and served: one model for each kind of task they picked one
        for, as `overrides.picks` reads what they saved. With none saved, the tiers are not read."""
        if not saved:
            return {}
        return overrides.as_saved(overrides.picks(config_store.current_document("tiers"), {"models": saved}))

    def job_models(saved: dict[Any, list[str]]) -> dict[Any, list[str]]:
        """The same for the models a user picked for planning and for reviews (`overrides.job_picks`)."""
        if not saved:
            return {}
        planning_document, policy = (config_store.current_document(kind) for kind in ("planning", "task_policy"))
        return overrides.as_saved(overrides.job_picks(planning_document, policy, {"job_models": saved}))

    @app.put(
        "/v1/me/settings",
        openapi_extra=spoken.route(
            spoken.Unspoken("It saves the whole Settings form at once, and the Settings page does that.")
        ),
    )
    async def save_my_settings(body: settings.UserSettings, who: str = Depends(operator)) -> dict:
        """Save the signed-in user's own settings. Each user writes only their own row. A default repo is one a
        goal of theirs could name: in the registry, or one they can push to with their own connection."""
        body.planner.repos = await goal_repos(body.planner.repos, who, together=False)
        # A repo's settings are kept by its name in lower case, as the registry reads names.
        body.overrides.repos = {name.strip().lower(): value for name, value in body.overrides.repos.items()}
        # Their picks of a model are saved as they are read: one model for each kind of work, which for a pick the
        # sysadmin's lists stopped naming is the newest version of it they do name, and nothing for a tier that is
        # gone. So no pick can stop a save.
        body.overrides.models = coding_models(body.overrides.models)
        body.overrides.job_models = job_models(body.overrides.job_models)
        mine = body.overrides.model_dump(mode="json")
        defaults = sysadmin_defaults()

        def write() -> tuple[dict, dict]:
            with app.state.pool.connection() as conn:
                before = settings.read(conn, who).model_dump(mode="json")
                # Judged against what they had saved, so a limit the sysadmin's ceiling has since dropped below
                # stops no save of anything else.
                reasons = overrides.check(mine, *defaults, before["overrides"])
                if reasons:
                    raise errors.YoursToFix(". ".join(reasons))
                return before, settings.write(conn, who, body).model_dump(mode="json")

        before, saved = await asyncio.to_thread(write)
        overrides.forget(who)
        # Each change is on the record, so a setting that changed with nobody meaning it to can be traced: a
        # user's autonomy went from YOLO back to Standard on 2026-11-29, and nothing said what wrote it.
        changes = _changed_settings(before, saved)
        if changes:
            events.emit("user_settings_changed", {"changes": changes}, actor=who)
        return saved

    def sysadmin_defaults() -> tuple[dict, Any]:
        """The sysadmin's planning configuration and the most one task may spend: what a user's own values are
        held to."""
        return config_store.current_document("planning"), config_store.task_spend_ceiling()

    @app.get(
        "/v1/me/defaults",
        openapi_extra=spoken.route(
            spoken.Unspoken("It gives Settings and New goal the default of each field.", never=spoken.Never.FORM)
        ),
    )
    def my_defaults(who: str = Depends(operator)) -> dict:
        """The sysadmin's defaults for what a user may override, for the Settings page to show beside each
        field: the planner's voice, the spend limit of a task of each size, the planning spend limits, and the
        most one task may spend; the models this user may pick from, with Muxxy's choice for each kind of task, for
        planning and for reviews; and a new goal's default overage, which New goal starts from."""
        from meta_harness.planner import voice as planner_voice

        planning_document, ceiling = sysadmin_defaults()
        policy = config_store.current_document("task_policy")
        tiers_document = config_store.current_document("tiers")
        # The providers this user's keys can run: what they may pick from.
        providers = user_keys_api.providers_of(who)
        return {
            "voice": planner_voice.of(planning_document),
            # Task spend limit by size, which the Advanced settings hold.
            "budgets": {size: str(v) for size, v in advanced.value("max_usd_by_size").items()},
            "planning": {
                **({"max_usd": str(planning_document["max_usd"])} if "max_usd" in planning_document else {}),
                # The limit in force: a configuration that names none still has one (planning_spend.limit).
                "max_unasked_usd": f"{planning_spend.limit(planning_document):.2f}",
            },
            # A new goal's allowed overage when it sets none: Default overage for a new goal, on the Advanced settings.
            "default_overage_percent": advanced.value("default_overage_percent"),
            # How many tasks one issue may become (split_rule.py), shown with the rule beside it.
            "max_split_parts": split_rule.max_parts(),
            "max_new_tasks": later_work.most(),
            "max_task_usd": f"{ceiling:.2f}",
            # Whether a budget stops work (`block`) or spend is only recorded (`track`): a connected app starts no
            # goal under track, since no budget would hold it (edge/connect_goals.py).
            "budget_policy": config_store.budget_policy(fresh=True),
            # The levels of autonomy the sysadmin offers, least to most: the only ones a goal may take.
            "autonomy_modes": kinds.autonomy_modes(policy),
            # What the menus under Models for your work on Settings show: each kind of task with its description and
            # Muxxy's choice, and the models this user's keys can run. `job_models` is the same for planning and for
            # reviews, a row each.
            "coding": overrides.coding(tiers_document, providers),
            "job_models": overrides.job_choices(planning_document, policy, providers),
            # Each kind of task with its harness pairs, and every pair: a Settings page opened before the menus
            # reads these two.
            "tiers": [
                {"name": name, "models": models} for name, models in overrides.tier_models(tiers_document).items()
            ],
            "models": overrides.allowed_models(tiers_document),
            # The registry's checks and deploy check for each repo it lists.
            "repos": {
                name: {"default_checks": repo.default_checks, "deploy_check": repo.deploy_check}
                for name, repo in repos.registry().items()
            },
        }

    @app.get(
        "/v1/repos/{owner}/{name}/checks",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It fills the list a sysadmin picks a repo's deploy check from, on the Repos page.",
                never=spoken.Never.FORM,
            )
        ),
    )
    async def repo_checks(owner: str, name: str, who: str = Depends(operator)) -> dict:
        """The names of the checks on the newest commit of the repo's default branch: what a setting that names
        one of them (a repo's deploy check) is picked from. 502, saying why, when the code host cannot be read."""
        # Only a repo the caller may read: this once answered for any repo the GitHub App is installed on.
        repo = (await readable([f"{owner}/{name}"], who))[0]
        with inbound.reading(f"{repo}'s checks", "Type the check's name instead"):
            names = await code_hosts.of().check_names(repo)
        return {"repo": repo, "checks": names}

    @app.get(
        "/v1/repos/available",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the repos Muxxy's GitHub apps can reach that are not registered yet.",
                (
                    "which repos can I add",
                    "what repos are available",
                    "list repos I could register",
                ),
            )
        ),
    )
    async def available_repos(who: str = Depends(operator)) -> dict:
        """The repos the deployment's GitHub Apps are installed on and the registry does not list yet, and where
        to install an app on more."""
        try:
            installed = await apps.installed()
        except Exception as err:  # noqa: BLE001 - say why; the page still lists the registry
            raise errors.OutsideError(
                f"could not list the GitHub Apps' repos: {err}. Reload the page to try again"
            ) from err
        registered = {name.lower() for name in repos.registry()}
        return {
            "repos": await asyncio.to_thread(
                recent_repos.ordered,
                sorted(
                    (
                        {"name": r["name"], "private": r["private"]}
                        for r in installed
                        if r["name"].lower() not in registered
                    ),
                    key=lambda r: r["name"].lower(),
                ),
            ),
            "install_urls": sorted({r["install_url"] for r in installed}),
        }

    @app.get(
        "/v1/trackers",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the trackers Muxxy supports and whether each one is set up and signed in.",
                (
                    "which trackers are set up",
                    "list the trackers",
                    "show me the trackers",
                ),
            )
        ),
    )
    def list_trackers(who: str = Depends(operator)) -> dict:
        """Every tracker the meta-harness supports, as its adapter describes it: its settings, for the console's
        form; whether it is set up and signed in; and where its issues are read, for a link to one. `default` is
        the tracker a new goal uses when it names none."""
        document = tracker_registry.document()
        set_up = document.get("trackers") or {}
        found = []
        own = tracker_registry.OWN
        for scheme, spec in [*tracker_registry.SUPPORTED.items(), (own.scheme, own)]:
            adapter = tracker.adapter(scheme) if hasattr(tracker, "adapter") else None
            missing = [name for name in spec.credentials if not environment.by_name(name)]
            found.append(
                {
                    "scheme": scheme,
                    "title": spec.title,
                    "description": spec.description,
                    "settings": [asdict(setting) for setting in spec.settings],
                    # What a goal that uses it says besides its repos, for the New goal form.
                    "goal_settings": [asdict(setting) for setting in spec.goal_settings],
                    # What a new goal starts with for them, from the tracker's settings: Jira's default project.
                    # The signed-in user's own choice comes first: their Jira project.
                    "goal_defaults": starts_with(app.state.pool, scheme, spec, set_up.get(scheme), who)
                    if scheme in set_up
                    else {},
                    "credentials": spec.credentials,
                    # The meta-harness's own tracker has nothing to set up: it is the choice of no tracker.
                    "configured": scheme in set_up or spec is own,
                    "built_in": spec is own,
                    # Signed in: every secret its sign-in needs is in the planner's environment.
                    "signed_in": not missing,
                    "missing_credentials": missing,
                    # Who it signs in as and what that account can't do there, from the last check (trackers/accounts.py).
                    "login": tracker_accounts.kept(scheme),
                    "writes_progress": spec.writes_progress,
                    # The start of an issue's address, when the tracker's issues have one place: the console
                    # adds the issue's key. Null for a tracker whose address depends on the repo.
                    "issue_url_prefix": getattr(adapter, "issue_url_prefix", lambda: None)(),
                    # The keys of the projects it lists, so the console links a bare key such as VL-12 only
                    # when its project is one of them.
                    "project_keys": sorted(((set_up.get(scheme) or {}).get("projects") or {})),
                }
            )
        return {"default": tracker_registry.default(), "trackers": found}

    @app.get(
        "/v1/trackers/{scheme}/choices/{setting}",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It fills the pick lists for a tracker's settings, on New goal and the Trackers page.",
                never=spoken.Never.FORM,
            )
        ),
    )
    async def tracker_choices(scheme: str, setting: str, request: Request, who: str = Depends(operator)) -> dict:
        """What the console offers for one of a tracker's settings, as value and label, so a name is picked and
        not typed. The query says what the setting belongs to, which the adapter reads: Jira's `projects` (every
        project of the site) and `project` (the listed ones, for a goal) take none; its `issue_type` and
        `statuses` take `project`, and list that project's own. Empty for a setting with nothing to list. 422
        when the tracker is not set up, 502 when it cannot be read, each saying why. For `assignee`, `suggested`
        is the one person with the asker's email, for them to confirm, and `mine` who they are in this tracker
        (assignees.account_of); each is "" when there is none."""
        adapter = tracker_named(scheme)
        if not hasattr(adapter, "choices"):
            return {"choices": []}
        found = await adapter.choices(setting, dict(request.query_params))
        if setting != ASSIGNEE:
            return {"choices": found}
        mine = await asyncio.to_thread(assignees.account_of, who, scheme)
        return {"choices": found, "suggested": assignees.suggested(found, who), "mine": mine}

    @app.get(
        "/v1/labels",
        openapi_extra=spoken.route(
            spoken.Unspoken("It fills the label pick list on New goal.", never=spoken.Never.FORM)
        ),
    )
    async def labels(
        repo: str | None = None,
        tracker: str | None = None,
        settings: str | None = None,
        who: str = Depends(operator),
    ) -> dict:
        """Every label on the open issues of the registered repos, or of one, with its issue counts and how many an
        open goal holds, but System health's, which only the Self-healing system card takes (self_healing.offered).
        tracker: which tracker's issues, the default's when left out; settings: what that tracker asks of a goal,
        as JSON (for Jira, {"project": "PROJ"})."""
        names = await readable([repo] if repo else [], who)
        source = bound_tracker(tracker, names, goal_settings(settings))
        if open_labels := getattr(source, "open_labels", None):
            # A tracker that keeps its project's labels (Jira): no issue is read in full for them.
            found = await open_labels()

            def counted() -> list[dict]:
                made = epics.among([ref for ref, _ in found])
                kept = [(ref, labels) for ref, labels in found if ref not in made]
                return drafting.count_project_labels(kept, holding([ref for ref, _ in kept]))

            return {"repos": names, "labels": self_healing.offered(await asyncio.to_thread(counted))}
        issues = await open_issues(names, None, tracker, goal_settings(settings))
        held = await asyncio.to_thread(holding, [i.ref for found in issues.values() for i in found])
        return {"repos": names, "labels": self_healing.offered(drafting.count_labels(issues, held))}

    @app.get(
        "/v1/repos/{owner}/{name}/issues",
        openapi_extra=spoken.route(spoken.Unspoken("It fills the issue picker on New goal.", never=spoken.Never.FORM)),
    )
    async def repo_issues(
        owner: str,
        name: str,
        label: str | None = Query(default=None, min_length=1),
        q: str | None = None,
        cursor: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=500),
        tracker: str | None = None,
        settings: str | None = None,
        who: str = Depends(operator),
    ):
        """A registered repo's open issues, with the label if given and the text q in their titles if given,
        newest first, a page at a time from cursor. Each names the open goal that holds it, if any. tracker:
        which tracker's issues; the default's when left out."""
        [repo] = await readable([f"{owner}/{name}"], who)
        issues = (await open_issues([repo], label, tracker, goal_settings(settings)))[repo]
        if q:
            issues = [i for i in issues if q.lower() in i.title.lower()]
        issues = sorted(issues, key=lambda i: i.number, reverse=True)
        total = len(issues)
        issues = issues[cursor : cursor + limit]
        held = await asyncio.to_thread(holding, [i.ref for i in issues])
        return {
            "repo": repo,
            "label": label,
            "total": total,
            "next_cursor": cursor + limit if cursor + limit < total else None,
            "issues": [
                {
                    "ref": i.ref,
                    "number": i.number,
                    "title": i.title,
                    "labels": i.labels,
                    "updated_at": i.updated_at,
                    "held_by": held.get(i.ref),
                }
                for i in issues
            ],
        }

    @app.post(
        "/v1/goals/scope-need",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It checks a workflow-file need for a goal being made, and the New goal page asks it as the form fills in."
            )
        ),
    )
    async def new_goal_needs(body: DraftIn, who: str = Depends(operator)) -> dict:
        """What the New goal page asks before the goal starts: the GitHub permission need, when an issue's Paths
        name a workflow file and the connection the goal will act as lacks the scope. Nothing is saved."""
        labels = list(dict.fromkeys([name.strip() for name in [*body.labels, body.label or ""] if name.strip()]))
        if not labels and not body.refs:
            return {"needs": []}
        missing = await asyncio.to_thread(needs.missing_scopes, {"acts_as": who, "owner": who, "repos": body.repos})
        if github_user.WORKFLOW_SCOPE not in missing:
            return {"needs": []}
        names = await readable(body.repos, who)
        # Each ref is checked before any read, as a draft's are, and the refs it gives are the ones kept.
        scheme = getattr(tracker_named(body.tracker), "scheme", "") or None
        picked = [r for r, _ in checked_refs(body.refs, names, scheme, body.tracker_settings)] if body.refs else []
        by_ref: dict[str, Any] = {}
        for name in labels:
            for found in (await open_issues(names, name, body.tracker, body.tracker_settings)).values():
                by_ref.update({i.ref: i for i in found})
        if picked:
            if not labels:
                source = bound_tracker(body.tracker, names, body.tracker_settings)
                for ref in picked:
                    by_ref[ref] = await source.read(ref)
            by_ref = {ref: i for ref, i in by_ref.items() if ref in set(picked)}
        return {"needs": actions.for_new_goal({ref: list(i.paths) for ref, i in by_ref.items()}, missing, who)}

    @app.post(
        "/v1/goals/title",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "The New goal page writes the title as the description is typed, and the person edits it there."
            )
        ),
    )
    async def title_from(body: TitleIn, who: str = Depends(operator)) -> dict:
        """The title a goal with this description would get, saved nowhere: the New goal page shows it as the
        page's title before the goal is saved, as the title the goal is then created with."""
        try:
            with spend.recorded_on("goal_titled"):
                titled = await name(body.statement)
        except Exception as err:  # noqa: BLE001 - the model is the caller's 502
            raise errors.OutsideError(
                f"no title could be written ({err}). Type one with the pencil, or save without"
            ) from err
        # What the title cost is recorded, as a saved goal's is: of no goal yet, so it counts as planning.
        events.emit(
            "goal_titled",
            {
                "goal_id": "",
                "title": titled.title,
                "model": titled.model,
                "usd_cost": titled.usd_cost,
                "request_id": titled.request_id,
            },
            actor=who,
        )
        return {"title": titled.title}

    @app.post(
        "/v1/goals/draft",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "The New goal page drafts a goal from a label's issues and shows it for the person to edit."
            )
        ),
    )
    async def draft_goal(body: DraftIn, who: str = Depends(operator)) -> dict:
        """A goal drafted by a model from the open issues of one label or of several. Nothing is saved: the
        operator edits it first. A goal takes one label, so a draft from several comes back with `label` null
        and the issues it read in `refs`, for the goal to hold as picked issues."""
        labels = list(dict.fromkeys([name.strip() for name in [*body.labels, body.label or ""] if name.strip()]))
        if not labels and not body.refs:
            raise errors.YoursToFix(
                "name the label to draft from, in label or labels, or the issues picked by hand, in refs"
            )
        names = await readable(body.repos, who)
        # Each ref is one of the goal's repos' or of the sysadmin's Jira projects, checked before any read.
        scheme = getattr(tracker_named(body.tracker), "scheme", "") or None
        picked = [r for r, _ in checked_refs(body.refs, names, scheme, body.tracker_settings)] if body.refs else []
        by_ref: dict[str, Any] = {}
        for name in labels:
            for found in (await open_issues(names, name, body.tracker, body.tracker_settings)).values():
                by_ref.update({i.ref: i for i in found if i.ref not in by_ref})
        # Issues picked by hand, with no label: each is read from its tracker.
        if not labels:
            source = bound_tracker(body.tracker, names, body.tracker_settings)
            for ref in picked:
                by_ref[ref] = await source.read(ref)
        issues = list(by_ref.values())
        # What the model is told the label is, and what the draft is recorded under.
        said = ", ".join(labels) or "the issues picked by hand"
        if picked:
            # The refs as checked, spelled as the registry spells their repo: a ref typed in other case is kept.
            wanted = set(picked)
            issues = [i for i in issues if i.ref in wanted]
        with spend.recorded_on("goal_drafted"):
            drafted = await draft(said, issues)
        events.emit(
            "goal_drafted",
            {
                "label": said,
                "repos": names,
                "issues": len(issues),
                "model": drafted.model,
                "usd_cost": drafted.usd_cost,
                "request_id": drafted.request_id,
            },
            actor=who,
        )
        return {
            **{key: value for key, value in asdict(drafted).items() if key != "request_id"},
            "label": labels[0] if len(labels) == 1 else None,
            "labels": labels,
            "repos": names,
            "refs": [i.ref for i in issues],
        }

    async def loaded_spec(body: GoalIn, scheme: str | None, names: list[str]) -> tuple[str, str, specs.Lives] | None:
        """The goal's specification as (name, text, where it lives), or None when it has none. One given as an
        issue is read from the goal's tracker, and that issue becomes the goal's parent where the tracker has
        parents, so the plan's tasks are created under it and no second epic is made. 422 says what is wrong and
        what to send."""
        spec = body.spec
        if spec is None:
            return None
        specs.check(spec)
        if specs.by_path(spec):
            # Read here, with the caller's access, so the text is the file's and never what the caller sent.
            repo = specs.repo_named(spec.repo, names)
            if repo is None:
                raise errors.YoursToFix(
                    f"{spec.repo} is not one of the goal's repos: name a repo of the goal, or load the specification "
                    "as a file"
                )
            file = await spec_files.read_file(repo, str(spec.path))
            return (spec.name or file.name).strip(), file.text, specs.Lives(specs.FILE, repo=repo, path=file.path)
        if spec.text is not None:
            if not spec.name:
                raise errors.YoursToFix("a specification sent as text needs a name: its file name will do")
            return spec.name.strip(), spec.text, specs.file_lives(spec, names)
        # The issue is one of the goal's own: of its Jira project, or of a repo it names. Any other was read
        # with the deployment's account and saved as the goal's specification, whoever could see it.
        checked_refs([str(spec.ref)], names, scheme, body.tracker_settings)
        reader = ref_rule.reader(tracker, bound_tracker, scheme, names, body.tracker_settings)
        try:
            issue = await reader.read(spec.ref)
        except (TrackerError, ValueError) as err:
            raise errors.YoursToFix(
                f"the specification {spec.ref} could not be read: {err}. Name an issue of the goal's tracker "
                "by its ref, such as jira:PROJ-12, or load the specification as a file"
            ) from err
        if not (issue.body or "").strip():
            raise errors.YoursToFix(
                f"{spec.ref} has no description to plan from: write the specification there, or load it as a file"
            )
        # The issue is where the plan's tasks go, unless the goal names another parent, when its tracker takes one.
        under = {"parent": issue.ref, **body.tracker_settings}
        registered = tracker_registry.spec(scheme or "")
        if registered and not registered.check_goal(dict(under)):
            body.tracker_settings = under
        name = f"{spec.name or splits.short(issue.ref) + ': ' + issue.title}"[:200]
        return name, issue.body[: specs.MAX_CHARS], specs.Lives(specs.ISSUE, ref=issue.ref)

    def goal_source(body: GoalIn, assigned: bool) -> list[str]:
        """What the goal is created from, as the page names it. A spec or a prompt stands in for the label, which
        the plan's issues share. The prompt's text is never kept."""
        found: list[str] = []
        if body.pull_request is not None:
            found.append("pull request")
        elif body.spec is not None:
            found.append(splits.short(body.spec.ref) if body.spec.ref else (body.spec.name or "").strip())
        elif goal_types.plans_from_text(body.modality, has_spec=False):
            # Planned from what the person describes, whose text is never kept.
            found.append("prompt")
        elif body.label:
            found.append(body.label)
        if body.refs:
            found.append("picked issues")
        if assigned:
            found.append("assigned issues")
        return list(dict.fromkeys(f for f in found if f))

    def mode_allowed(mode: str | None) -> None:
        """Refuses a level of autonomy the sysadmin does not offer (the task policy's autonomy_modes)."""
        offered = kinds.autonomy_modes(config_store.current_document("task_policy"))
        if mode is not None and mode not in offered:
            raise errors.YoursToFix(
                f"{mode} is not a level this deployment offers. Pick one of {', '.join(offered)}, or have a "
                "sysadmin allow it under Configuration, Task policy"
            )

    async def repos_may_be_left_out(body: GoalIn) -> None:
        """Refuses a goal with no repos unless a console user with their own GitHub access plans it from its
        description or from a specification sent as text: then Muxxy picks the repos as it saves the goal. A
        label is refused too: it takes the issues that carry it in the goal's repos, which the pick never sees.
        So the checks the route runs before the pick read no repo name."""
        own_access = owners.asking() is not None and github_user.settings() is not None
        from_text = goal_types.plans_from_text(body.modality, body.spec is not None and body.spec.text is not None)
        by_ref = body.spec is not None and body.spec.ref is not None
        if not (own_access and (from_text or body.refs)) or by_ref or body.label:
            raise errors.YoursToFix(
                "Pick its repos: a goal that takes issues by label or by key, or plans from a specification issue, "
                "needs them."
            )

    async def picked_for(body: GoalIn, who: str) -> dict[str, str]:
        """The repos Muxxy picks for a goal not saved yet, with their reasons. Refuses with why when the pick
        fails or finds none, so no goal is saved without a repo."""
        goal = {"title": body.title, "statement": body.statement, "owner": who}
        text = body.spec.text if body.spec is not None else None
        try:
            picked = await repo_pick.pick(goal, spec_text=text or "", request=work.current())
        except planning.PlanError as err:
            raise errors.YoursToFix(str(err)) from err
        if not picked:
            raise errors.YoursToFix(
                "Muxxy found no repo this goal needs among the repos you can push to. Pick your repos."
            )
        return picked

    @app.post("/v1/goals", status_code=201, openapi_extra=spoken.route(GOAL_CREATE_SPOKEN))
    async def create(body: GoalIn, who: str = Depends(operator)) -> dict:
        if any(":" not in ref for ref in body.refs):
            scheme = getattr(tracker_named(body.tracker), "scheme", "") or body.tracker or tracker_registry.default()
            body.refs = with_tracker(body.refs, scheme)
        return await make_goal(body, who)

    async def make_goal(body: GoalIn, who: str, record: start_items.Record | None = None) -> dict:
        """Makes a goal from what a person asked for, and starts it. record: for a goal started from another goal's
        items, keeps those items in the transaction that saves it. Such a goal takes every issue it was given: one
        an open goal holds refuses it, where any other goal is saved without that issue."""
        # The Self-healing system card sets the rest of its goal, and is the one way to a goal with System health's
        # label (self_healing.py).
        healing = self_healing.preset(body)
        own_repo: list[str] = []
        if healing:
            own_repo = await asyncio.to_thread(self_healing.fill, body)
        else:
            self_healing.refuse_label(body.label)
        # The level the goal ends at, however it was named: auto_merge alone means full.
        mode_allowed(body.autonomy or ("full" if body.auto_merge else None))

        def check_wait() -> None:
            with app.state.pool.connection() as conn:
                start_after.check(conn, body.start_after, body.start)

        await asyncio.to_thread(check_wait)
        if body.follows:
            # A goal the person cannot read is, to them, no goal: this refuses it as a missing one.
            await asyncio.to_thread(load, body.follows)
        # A pull request goal works in its pull request's repo alone, and takes nothing else in.
        pulled = body.pull_request is not None
        if pulled:
            pull_request_goal.refuse_other_sources(body.label, body.refs, body.spec, body.watch)
            body.repos = [pull_request_goal.asked_repo(str(body.pull_request), body.repos)]
        # Settled before the first check that asks whether the goal plans from its text. Assigned issues count only
        # when the request asks for them: the person's own default for them is not read yet.
        asked_tracker = tracker_registry.spec(body.tracker or tracker_registry.default())
        asks_assigned = bool(asked_tracker and asked_tracker.takes_assigned(body.tracker_settings))
        body.modality = goal_types.asked_modality(
            body.modality,
            names_work=bool(body.label or body.refs or body.spec or body.watch or asks_assigned or pulled),
        )
        # A watching goal's repos are the ones its issues are in, which it gains as they come.
        picks_repos = not body.repos and body.watch is None
        if picks_repos:
            await repos_may_be_left_out(body)
        names = await goal_repos(body.repos, who)
        if pulled:
            # Read as the person, who must be able to read the repo, before anything is saved or paid for.
            await readable(names, who)
            body.pull_request, number, pull_title = await pull_request_goal.checked(str(body.pull_request))
            body.title = body.title or pull_request_goal.goal_title(number, pull_title)
            # It files and takes in no issue, so it keeps no tracker: the creator's defaults could take issues in.
            body.tracker, body.tracker_settings = None, {}
        # A console user's own keys pay for their goal's model calls: with none set, the goal could not run.
        if owners.asking() is not None and await asyncio.to_thread(user_keys_api.standing, who) == user_keys_api.NONE:
            raise errors.NotNow(
                f"add a model key first: your keys pay for the goal's model calls. {user_keys_api.ADD_A_KEY}"
            )
        # A goal with a specification is planned from it, whatever else it takes in. Every goal is planned before
        # its work starts (goals.make); this one plans its issues from its own words.
        from_text = goal_types.plans_from_text(body.modality, body.spec is not None)
        # The stage the request asks the goal to stop after, or None for its type's last.
        stop = goal_types.asked_stop(body.stops_after, body.plan_only)
        if body.watch is not None:
            # The Self-healing system is a preset of a watch, and stops where a watch does.
            watch.refuse_new(body.label, body.max_usd, from_text, stop or goal_types.WATCH.last)
        if body.watch is not None and not healing:
            # Its words come from its label: other words the person sent are refused, never dropped.
            watch.refuse_text(str(body.label), body.title, body.statement)
        # A goal that plans its own issues needs neither: its plan's issues get a label of the goal's own. Nor
        # does one that takes the issues assigned to the meta-harness in its tracker.
        chosen_tracker = body.tracker or tracker_registry.default()
        spec = tracker_registry.spec(chosen_tracker)
        if spec:
            # What the goal does not say starts as its creator's own choice, else the tracker's default: their
            # Jira project, else the site's default project.
            defaults = await asyncio.to_thread(
                starts_with, app.state.pool, chosen_tracker, spec, tracker_registry.settings(chosen_tracker), who
            )
            body.tracker_settings = {**defaults, **body.tracker_settings}
        assigned = bool(spec and spec.takes_assigned(body.tracker_settings))
        if chosen_tracker == tracker_registry.OWN.scheme and not from_text and not pulled:
            raise errors.YoursToFix(
                "a goal with no issue tracker has no issues to start from, so it has to be planned from its "
                "description. Choose to plan it from the description, or choose a tracker for the goal"
            )
        if not body.label and not body.refs and not from_text and not assigned and not pulled:
            raise errors.YoursToFix(
                "a goal needs issues to work on: give it a label, or pick the issues yourself. Where its "
                "tracker supports it, the goal can also take the issues assigned to Muxxy"
            )
        watched: dict | None = None
        if body.watch is not None:
            # The preset's repo is Muxxy's own as the registry spells it, which its goal works in as the GitHub App.
            watched = watch.new(own_repo if healing else await goal_repos(body.watch.repos, who))
        # One tracker for all the goal's issues: the one it names, else the default, fixed from here on.
        scheme = getattr(tracker_named(body.tracker), "scheme", "") or None
        # What the tracker asks of a goal is checked before the goal exists: a Jira goal names its project, and a
        # project with statuses has its pick-up status chosen, or nothing in it would ever be ready (ready.chosen).
        # A pull request goal files and takes in no issue, so its tracker's pick-up status does not matter.
        if not pulled:
            await ready.chosen(bound_tracker(scheme, names, body.tracker_settings))
        loaded = await loaded_spec(body, scheme, names)
        # Refs of a goal whose repos Muxxy picks are checked once it has picked them, below.
        pairs = [] if picks_repos else checked_refs(body.refs, names, scheme, body.tracker_settings)
        if watched is not None and not healing:
            body.title, body.statement = watch.title(str(body.label)), watch.statement(str(body.label))
        fields = {
            **body.model_dump(
                exclude={
                    "refs",
                    "autonomy",
                    "spec",
                    "adversarial_review",
                    "follows",
                    "watch",
                    "stops_after",
                    "plan_only",
                }
            ),
            "watch": watched,
            # full is auto_merge on, whichever of the two the caller sent.
            "auto_merge": body.auto_merge if body.autonomy is None else body.autonomy in store.MERGES_ITSELF,
            "tracker": scheme,
            "tracker_settings": body.tracker_settings or None,
            "source": goal_source(body, assigned),
            # Left out: Default overage for a new goal, read now.
            "budget_overage_percent": (
                advanced.value("default_overage_percent")
                if body.budget_overage_percent is None
                else body.budget_overage_percent
            ),
        }
        new = store.NewGoal(**{**fields, "repos": names})
        if pulled:
            # It merges by its stop, not its autonomy (goal_types.merging): left out, its type's last stop, merge.
            kind = goal_types.PULL_REQUEST
            pull_request_goal.refuse_merge_on_own(names, stop or kind.last)
            new = dataclasses.replace(
                new, auto_merge=goal_types.merging(kind, stop or kind.last), tracker=None, tracker_settings=None
            )
        if healing:
            # Owned by the system and seen only by a sysadmin, as System health's own goals are; its creator is
            # the sysadmin who started it.
            new = dataclasses.replace(new, owner=owners.SYSTEM, audience=owners.SYSADMIN)
        # Its type, from the fields that make it, the stop it asks for, and its first stage.
        new = dataclasses.replace(new, **goal_types.for_new(new, has_spec=loaded is not None, stop=stop))
        store.check_new(new)
        # The paid pick runs last, once every check that costs nothing has passed: a refused request pays for no
        # model call. A goal whose repos Muxxy picks names no repo before it (repos_may_be_left_out).
        reasons: dict[str, str] | None = None
        if picks_repos:
            reasons = await picked_for(body, who)
            new = dataclasses.replace(new, repos=list(reasons))
            pairs = checked_refs(body.refs, list(reasons), scheme, body.tracker_settings)
        # An issue an open goal holds is left out, so the rest of the goal is saved; said says so.
        said: list[str] | None = [] if record is None else None

        def save() -> tuple[dict, list[str], tuple[int, dict] | None]:
            """Saves the goal in one transaction: the goal, its level, its issues and its spec are saved together
            or not at all, so a save refused for any of them leaves no goal behind (the pool's connections commit
            each statement). Run with asyncio.to_thread: a watching goal's save may wait on its label's lock, and
            that wait holds up no other request. Returns the goal, the issues another goal held, and for a
            watching goal its plan's version and the fields its start changed."""
            with app.state.pool.connection() as conn, conn.transaction():
                if pulled:
                    pull_request_goal.refuse_held(conn, str(body.pull_request))
                if watched is not None:
                    if healing:
                        # One Self-healing system goal at a time: a second press names the one that watches.
                        self_healing.refuse_second(conn)
                    # First, so the label stays locked until the goal is saved: a second goal for it waits, then
                    # sees this.
                    taken = {"label": body.label, "tracker": scheme, "tracker_settings": body.tracker_settings}
                    watch.refuse_taken(conn, {**taken, "watch": watched}, who)
                try:
                    goal, held = goals.make(conn, who, new, pairs, autonomy=body.autonomy, said=said)
                except psycopg.errors.UniqueViolation as err:
                    # Another save took the pull request between the look and this one's insert.
                    if err.diag.constraint_name != pull_request_goal.HELD_INDEX:
                        raise
                    raise pull_request_goal.held(None) from err
                if record is not None:
                    record(conn, goal["id"])
                if reasons:
                    goal, _ = store.update(conn, goal["id"], repo_reasons=reasons)
                if loaded is not None:
                    spec_name, spec_text, lives = loaded
                    specs.save(conn, goal["id"], spec_name, spec_text, who, lives)
                if from_text and not goal["label"]:
                    goal, _ = store.update(conn, goal["id"], label=planning.goal_label(goal))
                if watched is None and not pulled:
                    return goal, held, None
                # Active at once, with an empty plan its creator approved: no planning run until an issue comes, or
                # ever, for a pull request goal, whose one task its sweep makes.
                source = pull_request_goal.PLAN_SOURCE if pulled else plans.WATCHING
                goal, version, moved = goals.start_approved(conn, goal, who, source)
                return goal, held, (version, moved)

        goal, held, started = await asyncio.to_thread(save)
        # A goal acts as the operator who created it, once they have connected GitHub: its work on GitHub then
        # uses their access. With no connection it uses the GitHub App, as before, and so does the Self-healing
        # system goal, which is the system's.
        if not healing and await asyncio.to_thread(acting.connected, who):
            await asyncio.to_thread(acting.set_for, goal["id"], who)
            goal["acts_as"] = who
        reviewed = body.adversarial_review
        if reviewed is None:
            reviewed = await asyncio.to_thread(saved_review, who)
        if reviewed:
            await asyncio.to_thread(plan_review.set_enabled, goal["id"], True)
            goal["adversarial_review"] = True
        if body.follows:
            # Before its planning task starts, which reads the record of the goal it continues.
            await asyncio.to_thread(follow_on.record_link, goal["id"], body.follows)
        goals.announce(events, goal, held, who)
        if started is not None:
            goals.announce_approved(events, goal, *started, who)
            if pulled:
                # Its sweep makes its one task now, so its review starts without waiting for the next sweep.
                passes.once("sweep of one goal", sweep_one(goal))
            else:
                # The open issues that already have its label join now.
                look_at_once(goal)
        # The issues picked by hand go to their pick-up status first, so the goal takes them in as any issue that
        # is ready. One that did not move waits, and said says why.
        unmoved = await ready.move_picked(goal_tracker(tracker, goal), held) if held else []
        if goal["status"] == "planning":
            # Before the answer goes back, so the goal it shows already names its planning task.
            await plan_asked(goal, who)
            goal = await asyncio.to_thread(load, goal["id"])
        elif goal["status"] == goal_types.REVIEWING:
            # A goal from a document reviews it first (goal_types.SPEC), and its review starts now.
            await review_asked(goal)
            goal = await asyncio.to_thread(load, goal["id"])
        if not goal["title"]:
            passes.once("titling of a goal", title_one(goal))
        # What happened to the issues another goal had, and to each picked one that did not move, for the console
        # to say once the goal is saved.
        return {**goal_types.as_served(goal), "said": [*(said or []), *unmoved]}

    @app.get("/v1/goals", openapi_extra=spoken.route(GOAL_LIST_SPOKEN))
    @inbound.lists_every_goal
    async def list_goals(
        status: str | None = None,
        limit: int = Query(100, ge=1, le=1000),
        offset: int = Query(0, ge=0),
        mine: bool = False,
        sort: Literal["title", "user", "status", "cost", "budget", "source", "label", "repos", "created", "started"]
        | None = None,
        descending: bool = False,
        system_health: bool | None = None,
        of_type: str = Query("", alias="type"),
        q: str = Query("", max_length=goal_search.SEARCH_CHARS),
        who: str = Depends(operator),
    ) -> dict:
        """One page of the goals the asker may see, newest first: their own, and for a sysadmin every user's, the
        one list that reads so (inbound.lists_every_goal). mine: only the goals the asker may change (Only mine on
        the Goals page, and every other list of goals in the console). sort: one of store.GOAL_SORT_NAMES, ordering
        every goal the filters match before the page is cut. system_health: true answers only System health goals, for
        whoever reads them (access_levels.SYSTEM_GOAL); false leaves them out. type: the name of a goal type
        (goal_types.TYPES), for its goals only. q: a text to search by meaning. Of every goal the filters match, the
        goal_search.MOST closest to it come back, the closest first, each with its `similarity`, and the order and the
        page do not apply."""
        if system_health and not owners.reads_area(access_levels.SYSTEM_GOAL):
            raise inbound.NotAllowed(
                "Only a sysadmin or a Muxxy dev can see System health goals.", "List your own goals instead."
            )
        statuses = status.split(",") if status else None
        held = {"mine": mine, "system_health": system_health, "of_type": of_type}
        # Every read of the database runs on the threads a plain `def` route runs on, so a list is served as one is,
        # and a search holds no thread while the model answers.
        if not (words := q.strip()):
            return await run_in_threadpool(
                goals_page, statuses, limit, offset, sort=sort, descending=descending, **held
            )
        model = await run_in_threadpool(goal_search.embedding_model)
        everyone, _ = await run_in_threadpool(matching, statuses, None, **held)
        found = await goal_search.closest(words, everyone, model, gateway_transport)
        shown = await run_in_threadpool(rows, [goal for _, goal in found])
        near = [{**goal, "similarity": similarity} for goal, (similarity, _) in zip(shown, found, strict=True)]
        return {"goals": near, "total": len(near), "offset": 0, "limit": goal_search.MOST}

    def matching(
        statuses: list[str] | None, limit: int | None, offset: int = 0, *, of_type: str = "", **asked: Any
    ) -> tuple[list[dict], int]:
        """One page of the goals whoever asks may see, as stored, and how many match in all (store.page_goals, which says
        what each of `asked` does). of_type: the name of a goal type, for its goals only."""
        keep = goal_types.only(of_type)
        with app.state.pool.connection() as conn:
            return store.page_goals(conn, statuses, limit, offset, keep=keep, **asked)

    def goals_page(
        statuses: list[str] | None = None,
        limit: int = 100,
        offset: int = 0,
        *,
        sort: str | None = None,
        descending: bool = False,
        **held: Any,
    ) -> dict:
        """One page of the goals whoever asks may see, open and ended unless `statuses` names some, each as every list
        shows it: `{goals, total, offset, limit}`. The goal list's route answers with it. It takes no request, so a
        conversation can read it too: the newest goal from a document is `goals_page(limit=1, sort="started",
        descending=True, of_type="spec")`. held: the other filters (`matching`)."""
        if sort in store.WORKED_OUT_SORTS:
            everyone, total = matching(statuses, None, **held)
            goals = worked_out_page(everyone, sort, descending, limit, offset)
        else:
            goals, total = matching(statuses, limit, offset, sort=sort, descending=descending, **held)
        return {"goals": rows(goals), "total": total, "offset": offset, "limit": limit}

    def worked_out_page(everyone: list[dict], sort: str, descending: bool, limit: int, offset: int) -> list[dict]:
        """The page of these goals (newest first) ordered by a value `rows` works out: the owner's name, the cost
        or the share of the budget used. The values are the ones the page's rows show. A goal with none, and a goal
        whose spend its reader may not see, goes last in either direction."""
        by_id = {goal["id"]: goal for goal in everyone}
        hidden = owners.give(everyone)
        costs, _ = app.state.goal_costs.get()

        def cost(goal_id: str) -> Decimal | None:
            return None if goal_id in hidden else goal_costs.of(goal_id, costs)

        def used(goal_id: str) -> Decimal | None:
            spent, budget = cost(goal_id), by_id[goal_id].get("max_usd")
            return spent / Decimal(budget) if spent is not None and budget and Decimal(budget) > 0 else None

        if sort == "user":
            owner_names(everyone)
        value: dict[str, Callable[[str], Any]] = {
            "user": lambda goal_id: by_id[goal_id]["owner_name"],
            "cost": cost,
            "budget": used,
        }
        ordered = sorting.by_value([goal["id"] for goal in everyone], value[sort], descending)
        return [by_id[goal_id] for goal_id in ordered[offset : offset + limit]]

    def rows(goals: list[dict]) -> list[dict]:
        """Each goal as every page shows it, from its stored row. The goal list and a goal's own read both serve
        this and nothing else builds it, so a page that reads one goal can put its row into every list that
        holds the goal."""
        # What whoever asks may do with each goal: change, approve or read (owners.py), from one read for the whole
        # list. First, as the standings' needs and the moves read it.
        hidden = owners.give(goals)
        owner_names(goals)
        standings(goals)
        # What each goal has cost, the same total as its Spend section; unknown, with why, when unreadable.
        goal_costs.give(goals, *app.state.goal_costs.get())
        # What a person may do to each goal, and how it stands against its budget (goal_moves.py).
        goal_moves.give(goals)
        # Whether the page shows the goal's plan (plan_pass.planning).
        plan_pass.give(goals)
        # The stage each goal is in and how it ended, when it stopped after one, in place of its type columns
        # (goal_types.give). Last, as the type columns go.
        goal_types.give(goals)
        # A goal whose spend stays its owner's shows anyone else none of it (access_levels.py), once its row holds
        # everything above.
        owners.hide_spend(goals, hidden)
        return goals

    def owner_names(goals: list[dict]) -> None:
        """Give each goal its owner's name, `owner_name`, which a sysadmin's Goals page shows in its User column with
        the owner's email (`owner`), as every page names a goal's owner (costs_api.owner_names)."""
        with app.state.pool.connection() as conn:
            names = costs_api.owner_names(conn, goals)
        for goal in goals:
            goal["owner_name"] = names[goal["id"]]

    def standings(goals: list[dict]) -> None:
        """Give each goal its `standing` (goal_standing.of_goal): whether it moves, is held, or waits on a person, from
        its current tasks and its needs. One read of the open tasks serves every goal asked for, and one goal asked
        for alone reads its own tasks only. A Task API that does not answer leaves the standing out: the goal is
        still shown."""
        wanted = [goal for goal in goals if goal["status"] not in ("met", "canceled")]
        for goal in goals:
            goal["standing"] = goal_standing.of(goal["status"], [], list) if goal not in wanted else None
            goal["active_at"] = goal.get("updated_at")
        if not wanted:
            return
        try:
            found = membership.current(
                cost_facts.every_task(tasks, wanted[0]["id"] if len(wanted) == 1 else None, list(OPEN_STATUSES))
            )
        except Exception as err:  # noqa: BLE001 - a goal's page does not fail for want of its standing
            log.warning("could not read the tasks for the goals' standings: %s", err, extra={"problem": "outside"})
            for goal in wanted:
                goal["active_at"] = goal_activity.of(goal, [])
            return
        by_goal: dict[str, list[dict]] = {}
        for task in found:
            by_goal.setdefault(task.get("goal_id") or "", []).append(task)
        watch_interval = functools.cache(label_watch.every_seconds)
        for goal in wanted:
            of_goal = by_goal.get(goal["id"], [])
            goal["active_at"] = goal_activity.of(goal, of_goal)
            failed = bool(app.state.sweeps.get(goal["id"], {}).get("errors"))
            goal["standing"] = goal_standing.of_goal(goal, of_goal, sweep_failed=failed, watch_interval=watch_interval)

    # For each goal no sweep covers: when its issues' states were last read from the tracker, and whether
    # every one could be read.
    checked: dict[str, tuple[float, str, bool]] = {}

    async def current_states(goal: dict) -> dict:
        """For a goal no sweep covers, read its open issues' states from the tracker, at most once every
        STATE_CHECK_SECONDS, so its page never shows the state its last sweep saw as today's. Returns when
        the states were last read and whether every one could be; nothing for a swept goal, whose sweep
        keeps them."""
        if goal["status"] in SWEPT_STATUSES:
            return {"states_checked_at": None, "states_complete": True}
        now = asyncio.get_running_loop().time()
        last = checked.get(goal["id"])
        if last is None or now - last[0] >= STATE_CHECK_SECONDS:
            errors = await refresh_states(goal, tracker, events)
            for error in errors:
                log.warning(
                    "goal %s: could not read an issue's state: %s", goal["id"], error, extra={"problem": "outside"}
                )
            last = (now, datetime.now(UTC).isoformat(), not errors)
            checked[goal["id"]] = last
        return {"states_checked_at": last[1], "states_complete": last[2]}

    @app.get("/v1/goals/{goal_id}", openapi_extra=spoken.route(GOAL_SPOKEN))
    async def read(goal_id: str, who: str = Depends(operator)) -> dict:
        return await served(goal_id)

    async def served(goal_id: str) -> dict:
        """The goal as its own read serves it: its row as every list shows it (`rows`), and what only its page
        shows. GET /v1/goals/{id} answers this, and so does each send that changes the goal, so the console puts
        the answer into every list that holds the goal with no second read. Nothing else builds it."""
        goal = await asyncio.to_thread(load, goal_id)
        goal.update(await current_states(goal))

        def links() -> list[dict]:
            with app.state.pool.connection() as conn:
                held = store.links(conn, goal_id)
                runs = plans.planned_by(conn, goal_id, held)
            # The planning run that planned each issue, which its task's page links. None when none is recorded.
            return [{**link, "planning_run": runs.get(link["ref"])} for link in held]

        goal["issues"] = await asyncio.to_thread(links)
        goal["changes"] = await asyncio.to_thread(goal_changes.changes_of, goal_id)

        def waits() -> list[dict]:
            with app.state.pool.connection() as conn:
                return start_after.standing(conn, goal)

        # The goals it waits for, each with its title and status, and the issues it takes when they end.
        goal["waits_for"] = await asyncio.to_thread(waits)
        goal["start_after_pending"] = [ref for ref, _ in goal.get("start_after_refs") or []]

        def spec() -> dict | None:
            with app.state.pool.connection() as conn:
                return specs.summary(conn, goal_id)

        # The specification the goal was created with, by name and length: GET /v1/goals/{id}/spec has its text.
        goal["spec"] = await asyncio.to_thread(spec)
        # When the planner last swept the goal, and what that sweep could not do: empty when it did all of it.
        goal["sweep"] = app.state.sweeps.get(goal_id)
        # What the page says of the tasks and issues it waits for, with the time of the next sweep.
        goal["awaited"] = said.awaited(
            (goal["sweep"] or {}).get("at"),
            interval,
            planning=plan_pass.planning(goal),
            stop=goal_types.stop_of(goal),
            approves_itself=goal.get("autonomy") == yolo.YOLO,
            stage=stages.awaited(goal),
        )
        # What the stages of its document show: the newest fix of it, for a type that improves one (stages.shown).
        goal.update(await asyncio.to_thread(stages.shown, goal))
        # How long the goal has run, worked out from its records so every open page agrees (running_time.py).
        await asyncio.to_thread(running_time.give, goal, events.read)  # pyright: ignore[reportAttributeAccessIssue]
        # The row every list shows for the goal: how it stands, what it has cost, what a person may do to it. It is
        # given here (goal_types.give), after the last question of its type.
        await asyncio.to_thread(rows, [goal])
        # What a watching goal holds, and when it last took issues in, and which.
        goal["took_in"] = await asyncio.to_thread(took_in, goal)
        if owners.for_sysadmin(goal):
            # The problem a sysadmin goal fixes, shown above its board so its reason is in view.
            def problem() -> dict | None:
                with app.state.pool.connection() as conn:
                    return health_goals.problem_for(conn, goal)

            goal["health_problem"] = await asyncio.to_thread(problem)
        return goal

    # What the stages of a goal's document need from the planner: their turns and their routes (document_flow.py).
    flow = stage_deps.Deps(
        tasks,
        events,
        lambda goal: goal_tracker(tracker, goal),
        load,
        plan_asked,
        served,
        goal_turn,
        review_asked,
        document_failures,
    )

    @app.get("/v1/goals/{goal_id}/updates", openapi_extra=spoken.route(UPDATES_SPOKEN))
    async def goal_updates(goal_id: str, who: str = Depends(operator)) -> dict:
        """The planner's updates on the goal, newest first, whether it writes them, why the latest could
        not be written when it could not, and where a planning goal's plan stands now."""
        goal = await asyncio.to_thread(load, goal_id)
        # An update is a model's words about the goal as it stood when written. Once the goal has moved (a plan
        # approved, a goal canceled, a task merged), those words are about a goal that is gone: the page is told
        # so at once, and the planner writes the new one now, not at its next pass.
        # A goal that only planned gets one update after its approval, which says Build this plan starts it.
        planned = goal_moves.planned_only(goal)

        async def current() -> bool:
            """Whether the goal has moved since its latest update; False when that cannot be told."""
            if not updates.settings()["enabled"] or (goal["status"] in ("met", "canceled", "paused") and not planned):
                return False
            try:
                return await updates.stale(goal, tasks, events)
            except Exception as err:  # noqa: BLE001 - the page still shows the last update, as written
                # updates.stale reads the event, task and tracker services, which are most often what failed.
                log.error(
                    "goal %s: could not tell whether its update is current: %s",
                    goal_id,
                    err,
                    extra={"problem": "outside"},
                )
                return False

        def stored() -> tuple[bool, list[dict], dict | None]:
            """Whether the goal has had its share of updates, its updates as written, and where its plan stands."""
            return updates.at_cap(goal_id), updates.latest(goal_id), updates.plan_standing(goal)

        def needed() -> list[dict]:
            """What the goal needs now, from the one list every page reads."""
            return needs.by_id(goal_id, tasks)[1] if goal["status"] not in ("met", "canceled") else []

        # The page waits for each of these, and none needs another's answer: read one after another, the update's
        # check and the needs each waited on the Task API and the event service in turn.
        moved, (capped, written, standing), needed_now = await asyncio.gather(
            current(), asyncio.to_thread(stored), asyncio.to_thread(needed)
        )
        # A goal that has had all the updates the configuration allows gets no more: trying again on every read
        # of the page only logged the same refusal every 15 seconds (2026-12-02). A raised limit lets it write.
        # Only the copy that leads writes: while a deploy runs two, the other's facts may be gone by then. A reader
        # who may not change the goal, such as a sysadmin reading another user's, writes nothing: the model is paid by
        # whoever asks.
        writes = passes.leads() and owners.may_change(goal)
        if moved and writes and goal_id not in app.state.updates_writing and not capped:
            app.state.updates_writing.add(goal_id)

            async def rewrite() -> None:
                try:
                    await updates.write(goal, tasks, events, update_writer, asked=True)
                    app.state.update_errors.pop(goal_id, None)
                except updates.UpdateLimitReached as err:
                    log.warning(
                        "goal %s: its update was not written after the goal moved: %s",
                        goal_id,
                        err,
                        extra={"problem": "setup", "fix_at": "config:planning"},
                    )
                    app.state.update_errors[goal_id] = str(err)
                except updates.UpdateError as err:
                    log.error(
                        "goal %s: its update could not be written after the goal moved: %s",
                        goal_id,
                        err,
                        extra={"problem": "outside"},
                    )
                    app.state.update_errors[goal_id] = str(err)
                finally:
                    app.state.updates_writing.discard(goal_id)

            task = passes.once("rewrite of a goal's update", rewrite())
            app.state.update_tasks.add(task)
            task.add_done_callback(app.state.update_tasks.discard)
        most = int(updates.settings()["max_per_goal"])
        says = plain_words.updates_served(
            {
                "then": (written[0].get("plan_version") if written else None),
                "now": (standing or {}).get("version"),
                "most": most,
            }
        )
        if planned:
            # The panel's note under an update from before the approval names the step that is left.
            says["paused"] = says["planned"]
        elif goal_types.ending(goal) is not None:
            # A goal that stopped after a stage of its document is not paused: the note says it stopped there.
            says["paused"] = says["stopped"]
        answer = {
            # True: the goal has moved since the latest update, which is shown as the one before, not as now.
            "stale": moved,
            "updates": written,
            # Where the plan stands now: an update written about a version since replaced asks nothing.
            "plan": standing,
            # The goal has had every update the configuration allows: no more is written, and the panel says so
            # in place of saying one is on its way.
            "capped": bool(written) and int(written[0].get("number") or 0) >= most,
            # A paused goal gets no update: the panel says its latest one is from before the pause. One that only
            # planned gets one after its approval, unless it has had its share of updates.
            "paused": goal["status"] == "paused" and bool(written) and (not planned or capped),
            # The panel's own sentences about its updates, as the server says them (said.py UPDATES).
            "says": says,
            # What the goal needs now, from the one list every page reads: the panel's rows and buttons.
            "needs": needed_now,
            "enabled": bool(updates.settings()["enabled"]),
            "error": app.state.update_errors.get(goal_id),
        }
        return owners.spend_shown(goal, answer)

    @app.post("/v1/goals/{goal_id}/updates", openapi_extra=spoken.route(UPDATE_ASK_SPOKEN))
    async def ask_for_update(goal_id: str, who: str = Depends(operator)) -> dict:
        """Has the planner write an update now, whether or not anything has changed since its last. The goal's owner
        pays for it, so it is a change of the goal."""
        goal = await asyncio.to_thread(load, goal_id, access_levels.CHANGE)
        if not updates.settings()["enabled"]:
            raise errors.NotNow(
                "the planner's updates are off: turn them on in Configuration, Planning, then ask again"
            )
        try:
            written = await updates.write(goal, tasks, events, update_writer, asked=True)
        except updates.UpdateError as err:
            log.error(
                "goal %s: the update an operator asked for could not be written: %s",
                goal_id,
                err,
                extra={"problem": "outside"},
            )
            raise errors.OutsideError(f"the update could not be written: {err}. Ask again") from err
        app.state.update_errors.pop(goal_id, None)
        return {"update": written}

    @app.get("/v1/goals/{goal_id}/issues", openapi_extra=spoken.route(ISSUES_SPOKEN))
    async def goal_issues(goal_id: str, who: str = Depends(operator)) -> dict:
        """Each of the goal's issues with its task's status, pull request URL, pull request state and checks,
        the goal's status, `moved` (the issues another goal took from it, newest first, each with the goal that has it
        now), and for a goal no sweep covers, when its issues' states were read from the tracker.

        The task's facts come from the Task API and the events recorded on it, never from the task
        service's tables.
        """
        goal = await asyncio.to_thread(load, goal_id)
        states = await current_states(goal)
        shown, own = await asyncio.to_thread(issues_view, goal_id, goal)
        await read_missing_titles(goal, shown)
        moved = await asyncio.to_thread(moved_issues, goal_id)
        answer = {
            "goal_id": goal_id,
            "goal_status": goal["status"],
            **states,
            "issues": shown,
            "own_tasks": own,
            "moved": moved,
        }
        return owners.spend_shown(goal, answer)

    def moved_issues(goal_id: str) -> list[dict]:
        """The issues other goals took from this goal, newest first, with the goal that has each now."""
        with app.state.pool.connection() as conn:
            return store.moved_from(conn, goal_id)

    @app.get("/v1/goals/{goal_id}/cancel-effects", openapi_extra=spoken.route(CANCEL_EFFECTS_SPOKEN))
    def goal_cancel_effects(goal_id: str, who: str = Depends(operator)) -> dict:
        """What canceling the goal would do to each of its tasks, by the rule the cancel applies: the ids of
        those canceled, those stopped, and those left with a pull request open (goal_moves.cancel_effect)."""
        goal = load(goal_id)
        with inbound.reading("the goal's tasks", "Open the dialog again to retry"):
            found = tasks.list(None, goal_id, None)
        return owners.spend_shown(goal, {"goal_id": goal_id, **goal_moves.cancel_effect(found)})

    async def read_missing_titles(goal: dict, shown: list[dict]) -> None:
        """Give a row with no task and no title the issue's title, read from its tracker and kept on the link,
        so a goal that started shows it before a sweep has read the issue. A failed read leaves the row as it was.
        The page waits for these, so they are read together (read_each), not one after another."""
        untitled = [row for row in shown if not (row["title"] or row["task_id"])]
        if not untitled:
            return
        read = await read_each(goal_tracker(tracker, goal).read, [row["ref"] for row in untitled])
        for row in untitled:
            issue = read[row["ref"]]
            if isinstance(issue, str):
                # A title is a convenience: the page loads without it.
                log.warning(
                    "goal %s: could not read the title of %s: %s",
                    goal["id"],
                    row["ref"],
                    issue,
                    extra={"problem": "outside"},
                )
                continue
            row["title"] = issue.title[:300]
            await asyncio.to_thread(keep_link_title, row["ref"], row["title"])

    def keep_link_title(ref: str, title: str) -> None:
        """Keeps an issue's title on its link (store.set_link_title), for a route to run with asyncio.to_thread."""
        with app.state.pool.connection() as conn:
            store.set_link_title(conn, ref, title)

    def took_in(goal: dict) -> dict | None:
        """What a watching goal took in, with how many issues it holds, counted as its board counts them
        (store.links)."""

        def held() -> int:
            with app.state.pool.connection() as conn:
                return len(store.links(conn, goal["id"]))

        return watch.took_in(goal, events.read, held)  # pyright: ignore[reportAttributeAccessIssue]

    def issues_view(goal_id: str, goal: dict | None = None) -> tuple[list[dict], list[dict]]:
        """The goal's issues with their tasks' facts and, given the goal, where each stands on its Board and
        what a person may do about it (board.place). Beside them, the goal's own tasks, the ones no issue's card
        shows (board.own_tasks), placed by the same rules; empty without the goal."""
        with app.state.pool.connection() as conn:
            links = store.links(conn, goal_id)
            # The goal's planning runs, and the issues they were given that the goal has or had a link for.
            runs = plans.runs(conn, goal_id) if goal else []
            given = store.links_of(conn, list({ref for run in runs for ref in run.given})) if runs else {}
            held = {ref for ref, link in given.items() if link["goal_id"] == goal_id}
        # What moves each issue with no task next, for its card, reads these (issue_standing.py).
        links = issue_standing.with_tries(links)
        records = issue_standing.read(goal, links) if goal else None
        task_ids = [link["task_id"] for link in links if link["task_id"]]
        with inbound.reading("the goal's tasks", "Reload the page to try again"):
            # Every task of the goal, whether an issue holds it or not: the goal's own tasks show beside them.
            found = tasks.list(None, goal_id, None) if goal or task_ids else []
            known = {task["id"] for task in found}
            for task_id in task_ids:
                if task_id not in known:
                    found.append(tasks.get(task_id))
        with inbound.reading("the tasks' events", "Reload the page to try again"):
            recorded = progress.pull_request_events(events, task_ids) if task_ids else []
            # The issues whose failed task outgrew one run and that a person may split now.
            outgrown = auto_split.offers_split(links, found, events) if task_ids else set()
        rows = progress.issues_progress(links, found, recorded, outgrown, goal, records)
        for row, link in zip(rows, links, strict=True):
            # When the card last changed, for an issue with no task (board.place gives one with a task its own).
            row["changed_at"] = link.get("last_seen_at")
        if goal is None:
            return rows, []
        try:
            # The goal's needs, from the one list (needs.py): what puts an issue in Needs attention.
            asked = needs.of_goal(goal, found) if needs.asks_of(goal) else []
        except Exception as err:  # noqa: BLE001 - the Board still shows, with nothing in Needs attention
            # The Board's own reads ran just before: what fails here is most often the needs' logic.
            log.warning(
                "goal %s: could not read what it needs, for its Board: %s", goal_id, err, extra={"problem": "defect"}
            )
            asked = []
        mine = membership.current(board.own_tasks(found, set(task_ids), runs, held))
        own = progress.issues_progress([board.own_link(t) for t in mine], mine, [], (), goal)
        for row, task in zip(own, mine, strict=True):
            row["stage"] = board.own_stage(task)
        return board.place(goal, rows, found, asked, runs), board.place(goal, own, mine, asked)

    @app.get("/v1/goals/{goal_id}/spend", openapi_extra=spoken.route(SPEND_SPOKEN))
    def goal_spend(goal_id: str, who: str = Depends(operator)) -> dict:
        """Where the goal's money went: each of its tasks with what its runs spent, in all and by kind of run
        (the task's own runs, reviews, fixes), most expensive first, and the goal's total against its budget. Only for
        whoever sees the goal's spend (owners.shows_spend)."""
        from meta_harness.events import pages
        from meta_harness.tasks import spend

        goal = load(goal_id)
        if not owners.shows_spend(goal):
            raise inbound.NotAllowed(*owners.why_no_spend(goal))
        with inbound.reading("the goal's tasks", "Reload the page to try again"):
            found = tasks.list(None, goal_id, None)
        # Every task's spend events in one read for many tasks, not a read for each.
        with inbound.reading("the tasks' events", "Reload the page to try again"):
            every = pages.for_tasks(
                events.read, [str(task["id"]) for task in found], event_type=",".join(spend.SPEND_EVENT_TYPES)
            )
        by_task: dict[str, list[dict]] = {}
        for event in every:
            by_task.setdefault(str(event.get("task_id") or ""), []).append(event)
        rows = []
        for task in found:
            runs = spend.runs(by_task.get(str(task["id"]), []))
            rows.append(
                {
                    "task_id": task["id"],
                    "title": task.get("title"),
                    "status": task["status"],
                    # The one status every page shows for it (shown.py), as the Task API served it.
                    "shown": task.get("shown") or task["status"],
                    "external_ref": task.get("external_ref"),
                    **spend.totals(runs),
                }
            )
        rows.sort(key=lambda row: Decimal(row["usd"]), reverse=True)
        by_kind = {kind: str(sum((Decimal(r["by_kind"][kind]) for r in rows), Decimal(0))) for kind in spend.KINDS}
        total = str(sum((Decimal(r["usd"]) for r in rows), Decimal(0)))
        return {"goal_id": goal_id, "max_usd": goal["max_usd"], "usd": total, "by_kind": by_kind, "tasks": rows}

    @app.post("/v1/goals/{goal_id}/issues", openapi_extra=spoken.route(GOAL_ADD_ISSUES_SPOKEN))
    async def add_issues(goal_id: str, body: RefsIn, who: str = Depends(operator)) -> dict:
        """Hold issues for the goal by ref. An active goal takes them in at once."""
        goal = await asyncio.to_thread(load, goal_id, access_levels.CHANGE)
        if goal["status"] in ("met", "canceled"):
            raise errors.NotNow(f"the goal is {goal['status']}: reopen it first")
        said: list[str] = []
        refs = with_tracker(body.refs, goal.get("tracker") or "github")
        added = await asyncio.to_thread(add, goal, who, refs, said)
        # Each to its pick-up status first, so the goal takes it in as it takes an issue that is ready.
        said += await take_back.pick_up(goal_tracker(tracker, goal), added)
        if added and goal["status"] == "active":
            passes.once("sweep of one goal", sweep_one(goal))
        # What happened to an issue another goal had, for the console to say.
        return {"goal_id": goal_id, "added": added, "said": said}

    def drop(goal_id: str, ref: str, force: bool, who: str) -> dict:
        """Remove an issue from the goal (membership.leave), for the route and Change goal's save."""
        load(goal_id, access_levels.CHANGE)
        return membership.leave(goal_id, ref, force, who, tasks, events)

    @app.delete(
        "/v1/goals/{goal_id}/issues/{ref:path}",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "Removing an issue by its tracker path is done with the x button on an issue in the Work tab of the Goal page."
            )
        ),
    )
    def drop_issue(goal_id: str, ref: str, force: bool = False, who: str = Depends(operator)) -> dict:
        """Remove an issue from the goal, whether or not it has a task yet (membership.leave says what that
        does). A task with a pull request open is refused (409) unless `force` is set."""
        return drop(goal_id, ref, force, who)

    @app.get("/v1/goals/{goal_id}/removed", openapi_extra=spoken.route(REMOVED_SPOKEN))
    def removed_issues(goal_id: str, who: str = Depends(operator)) -> dict:
        """The issues taken out of the goal, newest first, for its page to offer each one back
        (`POST /v1/goals/{goal_id}/issues` holds it again)."""
        load(goal_id)
        return {"goal_id": goal_id, "issues": membership.removed(goal_id)}

    activity_answers = kept.Answers()

    async def activity_answer(
        mine: bool, who: str, count: Callable[[activity.Facts], dict[str, Any]]
    ) -> dict[str, Any]:
        """What `count` makes of the activity facts: every task the asker may read, which for a sysadmin is every user's
        and Muxxy's own work (inbound.lists_every_goal), or with mine only those of the goals they own.

        Both of the tab's answers count the same facts, kept by who may see them until an event that changes a count
        (activity.CHANGED_BY). Then the last facts are counted while new ones are read, and the answer says so with
        `renewing`, for the console to read it again. A Muxxy dev waits for the new ones: they read teammates' goals,
        and one they may no longer read must not show from what was kept."""

        def read() -> activity.Facts:
            with inbound.reading("the tasks", "Reload the page to try again"):
                found = cost_facts.every_task(tasks, brief=True, pr=True)
                return activity.facts(owners.owned_tasks(found, who) if mine else found, events)

        async def build() -> tuple[activity.Facts, bool]:
            return await asyncio.to_thread(read), True

        # With mine on, the asker too, so one sysadmin is never served another's Only mine.
        key, seen_by = (mine, who.strip().lower() if mine else ""), kept.audience(owners.asking_role(), who)
        keeps = activity.KEPT_SECONDS
        if owners.asking_role() == access_levels.MUXXY_DEV:
            on = (*activity.CHANGED_BY, *activity.READERS_CHANGED_BY)
            found, renewing = await activity_answers.answer_async(key, seen_by, build, on=on, seconds=keeps), False
        else:
            found, renewing = await activity_answers.at_once(
                "repos activity", key, seen_by, build, on=activity.CHANGED_BY, seconds=keeps
            )
        answer = await asyncio.to_thread(count, found)
        return {**answer, "renewing": True} if renewing else answer

    @app.get(
        "/v1/activity",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Shows the pull requests Muxxy opened and merged over a year. Say mine to count only yours.",
                (
                    "show the pull request activity",
                    "how many pull requests were merged",
                    "show my pull request activity",
                ),
                takes={"mine": spoken.Input.switch(), "year": spoken.Input.number()},
            )
        ),
    )
    @inbound.lists_every_goal
    async def pull_request_activity(
        year: int | None = None,
        tz: str | None = None,
        mine: bool = False,
        who: str = Depends(operator),
    ) -> dict:
        """The repos with activity on the meta-harness's pull requests in one calendar year (2000 to this year, this
        year when none is sent), dated in the time zone tz names, by latest contribution, for the Repos page's
        Activity tab. Every repo a task opened a pull request in can show, whether or not it is in the registry: a
        user may have reached it with their own GitHub connection. Each repo has its days of activity and its pull
        request count. A console from before the year sends days, which is not read: it gets this year, whose days
        field it draws as its window. A sysadmin's read holds every user's goals and Muxxy's own work; mine keeps
        only the goals they own (Only mine)."""
        zone = activity.zone_of(tz)
        year = datetime.now(zone).year if year is None else year
        activity.check_year(year, zone)
        return await activity_answer(mine, who, lambda found: activity.activity(found, tz=tz, year=year))

    @app.get(
        "/v1/activity/merged",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Counts the pull requests Muxxy has merged in every repo. Say mine to count only yours.",
                (
                    "how many pull requests has Muxxy merged",
                    "show the merged pull requests",
                    "show my merged pull requests",
                ),
                takes={"mine": spoken.Input.switch()},
            )
        ),
    )
    @inbound.lists_every_goal
    async def merged_pull_requests(tz: str | None = None, mine: bool = False, who: str = Depends(operator)) -> dict:
        """The pull requests Muxxy has merged, in every repo and all time, for the chart on the Repos page's Activity
        tab: the total, and each repo's count per bucket from the first merge to today, dated in the time zone tz
        names (activity.merged). Every repo a task opened a pull request in can show, as on GET /v1/activity. A
        sysadmin's read holds every user's goals and Muxxy's own work; mine keeps only the goals they own."""
        activity.zone_of(tz)
        return await activity_answer(mine, who, lambda found: activity.merged(found, tz=tz))

    @app.patch("/v1/goals/{goal_id}", openapi_extra=spoken.route(GOAL_CHANGE_SPOKEN))
    async def patch(goal_id: str, body: GoalPatch, who: str = Depends(operator)) -> dict:
        """Change only the fields sent. A field that may be empty (label, max_usd, max_parallel, provenance) is
        cleared when sent as null; any other sent as null is left as it is. A change to the budget takes effect at
        once: the goal's standing is worked out again, and its tasks held for the budget look again. Answers the
        goal as its own read serves it."""
        fields = {k: v for k, v in body.model_dump().items() if v is not None}
        # Saved by plan_review, not store.update, so it leaves the fields `change` takes.
        review = fields.pop("adversarial_review", None)
        for clearable in ("label", "max_usd", "max_parallel", "provenance"):
            if clearable in body.model_fields_set:
                fields[clearable] = getattr(body, clearable)
        # The Self-healing system goal changes only its budget and level, and no other goal takes its label.
        sent = {*fields, *(["adversarial_review"] if review is not None else [])}
        now = await asyncio.to_thread(load, goal_id, access_levels.CHANGE)
        self_healing.refuse_change(now, sent, fields.get("label"))
        # Turning merging on without naming a level moves the goal to full, so that is checked too.
        mode_allowed(fields.get("autonomy") or ("full" if fields.get("auto_merge") else None))
        # A bad budget is the request's fault (422), not a clash with the goal's state.
        store.check_budget(fields.get("budget_mode"), fields.get("budget_overage_percent"), fields.get("max_usd"))
        if "repos" in fields:
            fields["repos"] = await goal_repos(fields["repos"], who, now)
        if fields:
            goal = await asyncio.to_thread(lambda: change(goal_id, who, **fields))
        else:
            # Only the review was sent: the goal is read first, so a goal that is not there or not theirs is refused.
            goal = await asyncio.to_thread(load, goal_id, access_levels.CHANGE)
        if review is not None:
            await asyncio.to_thread(plan_review.set_enabled, goal_id, review)
        if "repos" in fields:
            await repos_changed(goal, who)
        if {"max_usd", "budget_mode", "budget_overage_percent"} & set(fields):
            try:
                await budget_api.changed(goal, tasks, events, who)
            except Exception as err:  # noqa: BLE001 - the change is saved; the next sweep looks at the budget
                # Most often the task or event service failed under the budget's look.
                log.warning("goal %s: could not look at its new budget: %s", goal_id, err, extra={"problem": "outside"})
        return await served(goal_id)

    @app.get(
        "/v1/supervisor",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Shows what the supervisor found on its last pass and what it fixed.",
                (
                    "what did the supervisor find",
                    "how is the supervisor doing",
                    "show the supervisor",
                ),
            )
        ),
    )
    def supervised(who: str = Depends(operator)) -> dict:
        """What the supervisor's last pass found: when it ran, how many tasks each owner has, what it
        recovered, ended and canceled, and what it could not do. `every_seconds` is how often it runs (0: it
        is off)."""
        failing = {goal_id: found for goal_id, found in app.state.sweeps.items() if found["errors"]}
        if owners.asking() is not None:
            # A console user reads what failed for their own goals only.
            with app.state.pool.connection() as conn:
                mine = {goal["id"] for goal in store.list_goals(conn, None)}
            failing = {goal_id: found for goal_id, found in failing.items() if goal_id in mine}
        return {
            "every_seconds": supervise_seconds,
            "last_pass": app.state.supervised,
            "sweeps_failing": failing,
            "late": supervisor_late(app.state.supervised, supervise_seconds),
            # Each background pass of this service: when it last ran and why it last failed (passes.py). The
            # deployment's own, so an admin reads them.
            "passes": passes.statuses() if owners.asking() is None or owners.asking_admin() else [],
            # The words for a failed pass, with `until` the next pass's time (said.py).
            "said": plain_words.supervisor_failed(
                (app.state.supervised or {}).get("error"),
                (app.state.supervised or {}).get("failed_at"),
                supervise_seconds,
            ),
        }

    @app.get(
        "/v1/supervisor/remedies",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the fixes the supervisor applied, for one goal or one task if you name it.",
                (
                    "what has the supervisor fixed",
                    "list the supervisor's fixes",
                    "show the supervisor fixes for {goal}",
                ),
                takes={"goal_id": spoken.Input.goal(), "task_id": spoken.Input.task()},
            )
        ),
    )
    def remedies_applied(
        task_id: str | None = None,
        goal_id: str | None = None,
        limit: int = Query(100, ge=1, le=500),
        who: str = Depends(operator),
    ) -> dict:
        """What the supervisor did to unstick tasks, newest first: for one task, one goal, or all. Each is one
        try of one remedy, with why it was needed, what was done and what happens next (supervisor/ledger.py)."""
        return {"remedies": ledger.read(task_id, goal_id, limit)}

    @app.get(
        "/v1/limits",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Shows the most task sandboxes that can run at once and what the servers can hold.",
                (
                    "what are the task sandbox limits",
                    "how many task sandboxes can run",
                    "show the limits",
                ),
            )
        ),
    )
    def limits(who: str = Depends(operator)) -> dict:
        """The most sandboxes at once, across all goals, and what the servers hold, the ceiling on it. A goal's own
        limit counts its tasks, so neither bounds it."""
        try:
            ceiling = most_sandboxes()
        except ConfigError:
            ceiling = None
        return {
            "max_parallel": system_max_parallel(),
            "max_sandboxes": ceiling,
            # Every goal is planned before its work starts. Kept for a console from before that rule, for one
            # release (docs/technical-design.md, "Creating a goal").
            "plans_every_goal": True,
            # Where a plan's new tasks go unless the operator says otherwise at approval.
            "track_new_tasks": planning.tracks_new_tasks(),
        }

    def tell_running(goal_id: str, when: str, who: str) -> None:
        """Tells each running task of the goal that its goal was paused or resumed: a coding or fix run stops
        after its turn and holds, and goes on at resume. Reviews, checks and merges go on (VL-15196). A task the
        word does not reach is logged; the goal's status is changed all the same, and no new run starts."""
        try:
            running = tasks.list(["running"], goal_id, None)
        except TaskApiError as err:
            log.error(
                "goal %s: could not read its running tasks to say it was %s: %s",
                goal_id,
                when + "d",
                err,
                extra={"problem": "outside"},
            )
            return
        for task in running:
            try:
                tasks.message(task["id"], when, actor=who)
            except TaskApiError as err:
                log.error(
                    "goal %s: task %s was not told the goal's %s: %s",
                    goal_id,
                    task["id"],
                    when,
                    err,
                    extra={"problem": "outside"},
                )

    @app.post("/v1/goals/{goal_id}/pause", openapi_extra=spoken.route(PAUSE_SPOKEN))
    async def pause(goal_id: str, who: str = Depends(operator)) -> dict:
        """Pause the goal: no task of it starts, and each coding or fix run in progress stops after its current
        turn, keeping its work, until it resumes. Reviews, checks and merges in progress go on."""
        goal = await asyncio.to_thread(change, goal_id, who, status="paused")
        await asyncio.to_thread(tell_running, goal_id, "pause", who)
        return goal_types.as_served(goal)

    @app.post("/v1/goals/{goal_id}/stop", openapi_extra=spoken.route(STOP_SPOKEN))
    async def stop(goal_id: str, body: StopIn, who: str = Depends(operator)) -> dict:
        """A sysadmin stops another user's goal that reviews, plans or runs, for the reason they write: the one change
        a sysadmin may make to a goal they may not change (goal_moves.stop). The goal pauses, its tasks are told as at
        its owner's pause, and its owner gets a notice that names the reason."""
        goal = await asyncio.to_thread(goal_moves.stop, events, goal_id, who, body.reason)
        # Another user's tasks: read and told as the deployment's own work, as the goal was paused.
        with goal_moves.FOR_OWNER.run():
            await asyncio.to_thread(tell_running, goal_id, "pause", who)
        return goal_types.as_served(goal)

    @app.post("/v1/goals/{goal_id}/resume", openapi_extra=spoken.route(RESUME_SPOKEN))
    async def resume(goal_id: str, body: NextIn | None = None, who: str = Depends(operator)) -> dict:
        """Make the goal active, but not a met or canceled one: that is reopen. Its first start, for a goal
        saved without starting, sweeps it at once. A goal that plans its own issues, with no approved plan
        yet, goes to planning instead, and its planning task starts. Build this plan never builds an older plan
        while a newer one waits: a goal that only planned with a newer plan goes to planning instead, for its
        owner to approve that plan (goal_changes_apply.newer_plan). A goal that stopped after a stage goes on to
        the later stop the body names (goal_types.later_stops), else its next stage."""
        current = await asyncio.to_thread(load, goal_id, access_levels.CHANGE)
        stop = body.stop if body is not None else None
        if stop is not None and stop not in goal_types.later_stops(current):
            raise errors.NotNow(plain_words.MOVED_ON)
        if (moved := await document_flow.next_stage(current, who, flow, stop)) is not None:
            return moved
        if await asyncio.to_thread(has_newer_plan, current):
            goal = await plan_again(goal_id, who)
            return {**goal_types.as_served(goal), "said": [goal_changes_apply.NEWER_PLAN]}
        # A goal that waits for others starts now: it takes the issues it waited for, and the wait ends.
        said: list[str] = []
        left: list[tuple[str, str]] = []
        clears: dict[str, Any] = {}
        if current["status"] == "paused" and (current.get("start_after") or current.get("start_after_refs")):
            said, left = await claim_waited(current, who)
            clears = {"start_after": [], "start_after_refs": []}
        if current["status"] == "paused" and store.started(current) == goal_types.REVIEWING:
            # A goal paused in its review goes back to it, never to its plan.
            goal, _ = await asyncio.to_thread(move_with, goal_id, who, goal_types.REVIEWING, {"paused"}, **clears)
            await review_asked(goal)
            return {**goal_types.as_served(await asyncio.to_thread(load, goal_id)), **({"said": said} if said else {})}
        if current["status"] == "paused" and store.started(current) == "planning":
            goal, _ = await asyncio.to_thread(move_with, goal_id, who, "planning", {"paused"}, **clears)
            if not await plan_asked(goal, who):
                if clears:
                    await keep_wait(current, who, left)
                where = (
                    f"Label an open issue `{goal['label']}` in its repos, or pick issues"
                    if goal["label"]
                    else "Pick issues"
                )
                raise errors.NotNow(
                    f"the goal has no open issue to plan yet. {where} with Add issues, then start it again"
                )
            return {**goal_types.as_served(await asyncio.to_thread(load, goal_id)), **({"said": said} if said else {})}
        goal, changed = await asyncio.to_thread(
            move_with, goal_id, who, "active", {"active", "paused", "stalled", "budget_exhausted"}, **clears
        )
        if current["status"] == "paused":
            await asyncio.to_thread(tell_running, goal_id, "resume", who)
        builds_plan = goal_types.stops_after_plan(goal)
        if builds_plan:
            # Build this plan: the goal that only planned now builds what it planned, and a later plan of it
            # builds too.
            goal = await asyncio.to_thread(change, goal_id, who, **goal_types.stop_fields(goal_types.BUILD))
        if "started_at" in changed or builds_plan:
            passes.once("sweep of one goal", sweep_one(goal))
        if watch.watching(goal) and current["status"] != "active":
            # What its label gained while the goal was stopped joins now.
            look_at_once(goal)
        return {**goal_types.as_served(goal), **({"said": said} if said else {})}

    @app.post("/v1/goals/{goal_id}/cancel", openapi_extra=spoken.route(GOAL_CANCEL_SPOKEN))
    async def cancel(goal_id: str, body: CancelIn | None = None, who: str = Depends(operator)) -> dict:
        """Cancel the goal, and end its work: its queued and blocked tasks with no pull request are canceled,
        and its running tasks are asked to stop, whether they have a pull request or not. A parked task with a
        pull request open is left for the operator, and every pull request stays open. The goal comes back with
        `tasks`: the task ids canceled, stopping, left, and any the task service refused. With `close_issues`,
        the open issues the goal's plans created are closed in its tracker as not planned, except the issue of
        each task whose pull request is still open, stopped or left. The goal then comes back with `issues`
        too: the refs closed, and each that could not be with why (cancel_issues.py)."""
        # Under the goal's sweep lock, so a sweep in progress makes no task after these are ended.
        async with goal_lock(goal_id):
            goal = await asyncio.to_thread(change, goal_id, who, status="canceled")
            done = await cancel_goal_tasks(goal, tasks, who)
        for error in done["errors"]:
            log.warning("goal %s: could not end a task on cancel: %s", goal_id, error, extra={"problem": "outside"})
        if body is None or not body.close_issues:
            return {**goal_types.as_served(goal), "tasks": done}
        try:
            kept = await cancel_issues.with_open_pull_request(goal_id, tasks)
        except TaskApiError as err:
            log.warning(
                "goal %s: could not read its tasks to close its issues: %s", goal_id, err, extra={"problem": "work"}
            )
            why = f"the goal's tasks could not be read ({err}), so no issue was closed. Close them from the goal's page"
            return {**goal_types.as_served(goal), "tasks": done, "issues": {"closed": [], "errors": [why]}}
        closed = await cancel_issues.close_created(goal, goal_tracker(tracker, goal), who, kept, events)
        for error in closed["errors"]:
            # Most often the tracker failed; a tracker with no not-planned close also lands here.
            log.warning(
                "goal %s: could not close an issue its plan created: %s", goal_id, error, extra={"problem": "outside"}
            )
        return {**goal_types.as_served(goal), "tasks": done, "issues": closed}

    @app.post("/v1/goals/{goal_id}/complete", openapi_extra=spoken.route(COMPLETE_SPOKEN))
    def complete(goal_id: str, who: str = Depends(operator)) -> dict:
        """Set a goal met by hand, for one whose remaining issues no longer matter, or whose plan finds every part
        already done (plans.all_done). A goal that stopped after a stage
        (goal_types.ending) built nothing to call met: its next stage's button or Cancel ends its wait."""
        found = load(goal_id, access_levels.CHANGE)
        if goal_types.ending(found):
            raise errors.NotNow(plain_words.STOPPED_NOT_MET)
        if goal_types.stage_and_ending(found)["stage"] in goal_types.KEPT_STAGES:
            # Met would end a goal that built nothing, and a met goal reopens to active, past its review and its
            # improvement.
            raise errors.NotNow(plain_words.IN_REVIEW_NOT_MET)
        before = found["status"]
        origins = {"active", "paused", "stalled", "met"}
        if before == "planning":
            # A plan that finds every part already done leaves nothing to build: its goal is finished as met.
            with db.session(autocommit=True) as conn:
                if plans.all_done(plans.latest(conn, goal_id)):
                    origins.add("planning")
        goal = move(goal_id, who, "met", origins)
        if before != "met":
            events.emit(
                "goal_met",
                {"goal_id": goal_id, "reason": f"completed by {who}"},
                actor=who,
                tags={"goal_id": goal_id},
            )
        return goal_types.as_served(goal)

    @app.post("/v1/goals/{goal_id}/reopen", openapi_extra=spoken.route(REOPEN_SPOKEN))
    async def reopen(goal_id: str, who: str = Depends(operator)) -> dict:
        """Make a met or canceled goal active again, and take in its label's open issues at once."""
        goal = await asyncio.to_thread(move, goal_id, who, "active", {"met", "canceled", "active"})
        if goal["status"] == "planning":
            # A goal from before every goal was planned is planned first (store.started).
            await plan_asked(goal, who)
            return goal_types.as_served(await asyncio.to_thread(load, goal_id))
        if goal["status"] == goal_types.REVIEWING:
            # A goal canceled in its review goes back to it (store.started).
            await review_asked(goal)
            return goal_types.as_served(await asyncio.to_thread(load, goal_id))
        passes.once("sweep of one goal", sweep_one(goal))
        return goal_types.as_served(goal)

    @app.post("/v1/goals/{goal_id}/sweep", openapi_extra=spoken.route(SWEEP_SPOKEN))
    async def sweep_now(goal_id: str, who: str = Depends(operator)) -> dict:
        """Sweeps the goal now: it takes in its new issues and makes their tasks, a change of the goal."""
        goal = await asyncio.to_thread(load, goal_id, access_levels.CHANGE)
        if goal["status"] not in ("active", "budget_exhausted"):
            raise errors.NotNow(f"the goal is {goal['status']}")
        # A watching goal's sweep reads no label (sweep.py), so its label is read first: a look takes in what
        # the label gained and sweeps the goal when it took anything.
        looked = await label_watch.look(app.state.label_watch, goal)
        result = looked.swept or await sweep_one(await asyncio.to_thread(load, goal_id))
        return {**asdict(result), "errors": [*looked.problems, *result.errors]}

    async def activate(goal_id: str, who: str) -> None:
        """An approved plan's goal becomes active, and its first sweep takes the created issues in. A goal that
        only plans stops instead, paused: its issues exist, and nothing is built until Build this plan
        resumes it. No sweep takes a paused goal's issues in, and its epic stays open. An intake's plan
        (intake.py) ends the intake and sweeps the goal, which was active all along: no status moves.

        The approval answers once that sweep has made the plan's tasks. It used to answer before: a Plan again
        pressed in that moment found the issues the plan kept with no task, and planned them again. The sweep's
        failure is recorded and logged under its name, as before, and the approval stands."""
        current = await asyncio.to_thread(load, goal_id)
        if current.get("intake_at"):
            await asyncio.to_thread(intake.close, goal_id)
            swept = await asyncio.to_thread(load, goal_id)
            await passes.part("sweep of one goal", lambda: sweep_one(swept))
            return
        if goal_types.stops_after_plan(current):
            await asyncio.to_thread(move_with, goal_id, who, "paused", {"planning"})
            return
        goal, _ = await asyncio.to_thread(move_with, goal_id, who, "active", {"planning"})
        await passes.part("start of a goal", lambda: sweep_one(goal))
        # The planner says the tasks are made, in place of its update that asked for approval: a model writes it.
        passes.once("update of a started goal", update_goals([goal]))

    async def plan_again(goal_id: str, who: str, back: bool = False) -> dict:
        """A goal whose approved plan may be planned again (goal_moves.replannable) goes back to planning. One
        under way keeps its running tasks going, and the scheduler starts none of its others until the new plan is
        approved. One that only planned is paused again by its new plan's approval (activate), and Build this plan
        builds that plan. Any other goal is refused. back: its new planning run did not start, so it goes back to
        work under the plan it has, or to waiting, paused, for Build this plan. A watching goal moves no status:
        its intake runs again (intake.again), and ends when it has no plan of its own and its run did not start
        (intake.back)."""
        goal = await asyncio.to_thread(load, goal_id)
        if goal_types.takes_in(goal):
            return await asyncio.to_thread(intake.back if back else intake.again, goal_id)
        if goal["status"] == goal_types.REVIEWING:
            # It has no plan yet: its document changes where it lives, and Review again reads it.
            raise errors.NotNow(plain_words.REVIEW_FIRST)
        if back:
            to = "paused" if goal_types.stops_after_plan(goal) else "active"
            goal, _ = await asyncio.to_thread(move_with, goal_id, who, to, {"planning"})
        else:
            # move_with refuses a goal the rule does not take, or one whose status changed since this read.
            origins = {goal["status"]} if goal_moves.replannable(goal) else set()
            goal, _ = await asyncio.to_thread(move_with, goal_id, who, "planning", origins)
        return goal

    plan_api.register(
        app,
        operator,
        load,
        events,
        tracker,
        tasks,
        activate,
        issues_to_plan,
        plan_again,
        served,
        sizer=size,
        complete_of=must_be_complete,
        waits=waited,
        look=look_at_waits,
    )
    apply_change = goal_changes_apply.applier(load, plan_again, issues_to_plan, tasks, events)

    async def repos_changed(goal: dict, who: str) -> None:
        """A person changed the goal's repos. Each issue held for its repo that has one of the goal's repos left
        to be in goes there (issue_repo.place), and each issue held for a person in a repo the goal still has is
        lifted (issue_repo.lift_person_holds). The goal is planned again to take those issues in, the way
        a described change plans it again (goal_changes_apply). A watching goal's next intake plans them
        (intake.refs). When the planning run does not start, the change stays saved and the issues wait for
        Plan again, which their need offers (actions.LIFTS, after_plan)."""
        if goal["status"] in goal_changes.CLOSED:
            return

        def place() -> tuple[list[tuple[str, str]], list[str]]:
            changed: list[link_changes.Change] = []
            with app.state.pool.connection() as conn:
                found = issue_repo.place(conn, goal, changed), issue_repo.lift_person_holds(conn, goal, changed)
            link_changes.record(events, changed, who)
            return found

        placed, lifted = await asyncio.to_thread(place)
        # A reviewing goal has no plan to take them in yet: its plan, once its review passes, reads them.
        if not (placed or lifted) or goal_types.takes_in(goal) or goal["status"] == goal_types.REVIEWING:
            return
        try:
            asked = await asyncio.to_thread(goal_changes.add, goal["id"], issue_repo.note(placed, lifted), who, events)
            refused = await apply_change(goal["id"], who, asked["text"])
        except Exception as err:  # noqa: BLE001 - the repos are saved and the issues placed
            refused = [str(err)]
        if refused:
            log.error(
                "goal %s: its repos changed and %d of its issues have a repo now, but the planner could not plan "
                "it again: %s. The change stays saved; Plan again on the goal's page takes the issues in",
                goal["id"],
                len(placed) + len(lifted),
                " ".join(refused),
                extra={"problem": "work"},
            )

    goal_changes.register(app, operator, served, events, apply_change)
    budget_api.register(app, operator, load, change_with, events, tasks)
    base_fix.register(app, operator, load, tracker, events)
    check_limits.register(app, operator, load, tracker, events)
    repo_health.register(app, operator, tasks, events, branch_checks.usual_seconds, last_deploy, branch_checks.names)
    github_api.register(app, operator, events, github_transport)
    reach.register(app, operator, github_transport)
    lessons_api.register(app, operator)
    acts_as_api.register(app, operator, load, events, github_transport)
    watch.register(app, operator, load, events, look_at_once, served)
    self_healing.register(app, operator, tasks)
    speech_api.register(app, operator, gateway_transport)

    def open_goals() -> list[dict]:
        """The asking person's open goals, newest first, each as every list shows it."""
        with app.state.pool.connection() as conn:
            found, _ = store.page_goals(conn, list(store.OPEN_GOAL_STATUSES), 100, 0)
        return rows(found)

    def plan_as_shown(goal_id: str) -> dict:
        """The goal's plan as its page shows it to whoever asks, without its figures for one who may not see the
        goal's spend (owners.spend_shown)."""
        goal = load(goal_id)
        return owners.spend_shown(goal, app.state.plan_shown(goal))

    # A conversation's tools answer from what the pages are served: the goal list's rows, the plan as its page
    # shows it, and the palette's search.
    talk_api.register(
        app,
        operator,
        tasks,
        events,
        gateway_transport,
        talk_tools.Reads(
            goals=open_goals,
            goal=lambda goal_id: rows([load(goal_id)])[0],
            plan=plan_as_shown,
            search=lambda text: search(q=text, who=""),
            goal_page=goals_page,
            attempts=lambda task_id: task_attempts.recorded(events, task_id),
            issues=lambda goal_id: goal_issues(goal_id, ""),
        ),
        clients.scheduler(),
    )
    # An operator waits on this sizing (Fix with AI sizes the changed issue), so it keeps the default deadline.
    size_now = sizer or functools.partial(sizing.size_issue, policy=retrying.DEFAULT)
    sizing_api.register(app, operator, load, events, tracker, sweep_one, tasks=tasks, sizer=size_now)
    ready_api.register(app, operator, load, events, plan_asked, sweep_one, tracker)
    stuck_follow_ups.register(app, operator, tracker)
    unstick_api.register(app, operator, load, tasks)
    aside_api.register(app, operator, load, move, tasks, events, sweep_one, tracker)
    specs.register(app, operator, load)
    goal_types.register(app, operator)
    document_flow.register(app, operator, flow)
    cancel_issues.register(app, operator, load, tracker, tasks, events)
    goal_edits.register(app, operator, goal_repos)
    goal_save.register(
        app,
        operator,
        goal_save.Hooks(
            patch_model=GoalPatch,
            goal_repos=goal_repos,
            mode_allowed=mode_allowed,
            load=load,
            change_with=change_with,
            add=add,
            check_refs=checked_refs,
            lock=goal_lock,
            served=served,
            apply_change=apply_change,
            events=events,
            tasks=tasks,
            tracker=tracker,
            drop=drop,
        ),
    )
    close_removed.register(app, operator, load, tracker, events)
    app.state.plan_issue_again = plan_issue_again.planner(load, tasks, events, apply_change)
    person_hold_api.register(app, operator, app.state.plan_issue_again)
    lanes.register(app, operator, load, tasks)
    goal_cleanup.register(app, operator)
    spec_files.register(app, operator, readable)
    pull_request_goal.register(app, operator, readable)
    issue_finder.register(app, operator, readable, tracker, bound_tracker, goal_settings)

    async def spec_issue(
        ref: str, scheme: str | None, names: list[str], settings: dict[str, str], who: str = ""
    ) -> Any:
        """An issue of a goal's tracker, read to draft the goal from: 422 says why it could not be read, and
        404 that the caller cannot read a repo named."""
        # Every named repo is one the caller may read, as when a goal is created: the read goes out as them.
        spelled = await readable(names, who) if names else []
        # Only an issue the goal could take: of its Jira project, or of a repo it names. New goal drafts from a
        # specification before its repos are chosen: then a GitHub issue's own repo must be one the asker's
        # goal could name, and a Jira issue is still held to the goal's project.
        if spelled or not ref.startswith("github:"):
            checked_refs([ref], spelled or ["no/repo-chosen-yet"], scheme, settings)
        else:
            try:
                await goal_repos([parse_ref(ref)[0]], owners.asking() or "")
            except ValueError as err:
                raise errors.YoursToFix(f"{ref} is not an issue's ref: {err}") from err
        reader = ref_rule.reader(tracker, bound_tracker, scheme, spelled, settings)
        try:
            return await reader.read(ref)
        except (TrackerError, ValueError) as err:
            raise errors.YoursToFix(
                f"the specification {ref} could not be read: {err}. Pick an issue of the goal's tracker, "
                "or write the title and description yourself"
            ) from err

    spec_draft.register(app, operator, spec_issue, spec_drafter, readable)
    users.register(app, operator, events, role_ended)
    trust_api.register(app, operator, events, tracker)
    refresh.register(app, operator, events, tracker, tasks)
    cancel_tasks_api.register(app, operator, events, tasks, goal_lock)
    notices.register(app, operator)
    connections_api.register(app, operator, events)
    invite_email.register(app, operator, events)
    public_pages.register(app, operator, events)
    sysadmin.register(app, operator, events)

    health_api.register(app, operator, tracker, events, tasks, apps=apps)
    health_dispatch_api.register(app, calling)
    health_switch_api.register(app, calling, events)
    # Whether users' own model keys are on is read once here: a setting that is none of its values stops the
    # service, since misreading it would send a user's calls out on the deployment's keys.
    user_keys.backend()
    # Where the image builder writes each image's programs: a bad value falls back, recorded, at startup.
    config_programs.directory()
    user_keys.install(user_keys_api.resolve, user_keys_api.job_profile, user_keys_api.providers_of)
    user_keys_api.register_routes(
        app, operator, events, gateway_transport, tasks=tasks, load=load, provider_transport=provider_transport
    )
    app.state.overview = overview.Overviews(events, tasks, overview_writer, overview_asker)
    overview.register(app, operator, app.state.overview)
    overview_activity.register(app, operator, events)
    narratives.register(app, operator, load, narratives.Narratives(tasks, events, narrative_writer))
    needs.register(app, operator, tasks, events)
    outside_api.register(app, operator, tasks)
    conditions.register(app, operator, tasks, lambda goal: goal_tracker(tracker, goal))
    gateway_version_api.register(app, operator, gateway_transport)

    async def start_goal(fields: dict, who: str, record: start_items.Record) -> dict:
        """Creates a goal as POST /v1/goals does, for one started from another goal's items. The request is about that
        other goal, and making this one is not."""
        try:
            with work.current().on().run():
                return await make_goal(GoalIn(**fields), who, record)
        except ValidationError as err:
            raise errors.YoursToFix(f"the new goal could not be made: {err}. Create it from New goal instead") from err

    next_steps.register(app, operator, load, next_steps.NextSteps(tasks, events, next_steps_writer, tracker))
    start_items.register(app, operator, load, start_items.Starts(tracker, tasks, events, start_goal))

    def goal_or_none(goal_id: str) -> dict | None:
        if not goal_id:
            return None
        try:
            with app.state.pool.connection() as conn:
                return store.get(conn, goal_id)
        except store.NotFound:
            return None

    def task_facts() -> dict[str, dict]:
        """Each task's issue labels and pull request outcome, for costs by label and by outcome."""
        found = cost_facts.every_task(tasks, brief=True)
        ends = cost_facts.pull_request_ends(events)
        with app.state.pool.connection() as conn:
            return cost_facts.task_facts(conn, found, ends)

    app.state.harvest_costs = costs_api.register(app, operator, events, tasks, goal_or_none, task_facts)
    spoken.register(app, "planner")

    return app
