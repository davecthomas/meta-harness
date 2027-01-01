"""The goal types: one definition for each kind of goal (docs/technical-design.md, "Goal types").

    GET /v1/goals/types   every goal type: its card in New goal's step 1, its stages in order, the ones it may stop
                          after, and whether only a sysadmin may start it

A type is one record in TYPES, in the order New goal offers them. A goal stores its type (`goal_type`), the stage it
stops after (`stops_after`) and the stage it is in (`stage`). This module is the one reader of those columns
(store.TYPE_COLUMNS). The create route stores a new goal's type, the one its fields make it (`worked_out`, `for_new`),
and its stop, the one its request names as `stops_after` (Stop), else its type's last stage. A goal's stage is
worked out from its status and its plan's approval where the stage column does not keep it (KEPT_STAGES).

Each type's card in New goal's step 1, its label and the words under it, is in said.py (said.GOAL_TYPE_CARDS). The
list serves it (`served`), and step 1 draws its cards from the list.

Code asks this module what kind of goal a goal is and where it stands, and reads none of the fields that said so
before. Every goal row the store reads holds the type columns (`kept_in`), so most code asks of the row it holds:
`takes_in` (its issues come in by a watch), `stops_after_plan`, `started_status` (the status a start, resume, reopen
or raised budget moves it to), `ending` (how a goal that stopped after a stage ended) and `stop_of` (the stage it
stops after, which its page's words say). `of` and `stops_after` read the columns again for code that holds a
connection. `plans_from_text` answers for a goal not saved yet, from what was sent.

The planner serves no type column. Every goal row a route answers with goes through `give` or `as_served`, which put
on it the type's stages, the stage the goal is in, the one it stops after and how it ended, and take the type columns
off. A short list of goals that reads a few of their columns reads ASKED_COLUMNS too and serves `stage_and_ending`
beside each goal's status.

The stages are a state machine. A spec goal's document is reviewed before it is planned (document_review.py), and
improved in a pull request when its review leaves a fix (document_improve.py): its stages are review, improve, plan
and build. STAGE_MOVES lists, for each type, the moves between stages that the stage column records. `advance` makes
one, or stops the goal at the stage it stops after (STOP): one store.update that sets the stage, the status the stage
runs under (STAGE_STATUS), the stop and how the stage ended together, on the condition that the goal's status and stage
column are still the ones the caller read, so two passes moving a goal at once make one move and a repeated move
changes nothing. Each records one goal_stage_moved event. The column records only the stages a goal's
status cannot tell (KEPT_STAGES): a goal works its review and its improvement under the status `reviewing`, and
pauses or is canceled in them. Once it leaves them, its status and its plan say plan or build, as for a goal of any
type: so code from before, which approves a plan during a deploy and writes no stage, leaves no goal in the wrong
stage.

A goal that stopped after a stage pauses there. One that stopped after its review or its improvement keeps how that
stage ended in its stage_ending column (REVIEWED, IMPROVED, ACCEPTED, or UNREVIEWED for one accepted with no review
that ran), with the findings that block it left open (stage_open_findings). One that stopped after its plan reads
PLANNED from its plan's approval. Its next stage's button (`next_stage`, STAGE_BUTTONS) moves its stop one stage on
and runs that stage.
"""

from meta_harness import spoken
import dataclasses
import json
from collections.abc import Callable, Mapping
from typing import Any, Literal, LiteralString, cast

import psycopg
from fastapi import Depends, FastAPI

from meta_harness import db, errors, fallback, owners, said
from meta_harness.health import settings as health_settings
from meta_harness.planner import store
from meta_harness.run_service.paths import REPO_ROOT

# The stages, in the order a goal's work goes through them. merge: Muxxy merges each pull request that passes its checks
# and review. A type with a merge stage decides merging by its stop (merges_by_stop): a goal that stops after build
# leaves its pull requests for a person to merge, whatever its autonomy. A type without one merges as its autonomy says.
# comment: a pull request goal's review alone, posted on the pull request, with nothing pushed to it (tasks/kinds.py
# PULL_REQUEST_REVIEW).
REVIEW, IMPROVE, PLAN, COMMENT, BUILD, MERGE = "review", "improve", "plan", "comment", "build", "merge"
# Every stage, in that order: each type's stages are some of them, in this order.
STAGE_ORDER = (REVIEW, IMPROVE, PLAN, COMMENT, BUILD, MERGE)
# How a goal that stopped after a stage ended, while it waits there. reviewed: its document's review found nothing
# that blocks. improved: its document was fixed in a pull request as its review asked, and nothing blocks now.
# accepted: its owner accepted the document as it is, with findings that block still open. unreviewed: its owner
# accepted it with no review that ran. planned: its plan is approved, until Build this plan moves its stop on.
REVIEWED, IMPROVED, ACCEPTED, UNREVIEWED, PLANNED = "reviewed", "improved", "accepted", "unreviewed", "planned"
# How a goal's review and improve stages may end (stage_ending).
REVIEW_ENDINGS = (REVIEWED, IMPROVED, ACCEPTED, UNREVIEWED)
# The status a goal works its review and its improvement under. The scheduler starts only the goal's review runs and
# its fix issue's task in it.
REVIEWING = "reviewing"
# The stages the stage column says, since no status tells them: plan and build follow the status and the plan.
KEPT_STAGES = (REVIEW, IMPROVE)
# A stop as a request names it (stops_after): one of the stages, which the goal's type must offer (for_new).
Stop = Literal["review", "improve", "plan", "comment", "build", "merge"]
# Where `advance` takes a goal that ends at the stage it stops after, in place of a next stage: it pauses there,
# keeping how the stage ended.
STOP = "stop"
# The status a goal works each stage under, which `advance` moves it to: its review and its improvement under
# `reviewing`, its plan under `planning`. A goal that stops pauses.
STAGE_STATUS = {REVIEW: REVIEWING, IMPROVE: REVIEWING, PLAN: "planning", STOP: "paused"}
# The move that runs each stage, for a goal that stopped after the one before it (next_stage): Improve this
# document, Plan this document, Build this plan. The moves (goal_moves.for_goal), the needs (stages.asks) and the
# resume route (document_flow.next_stage) read it.
STAGE_BUTTONS = {IMPROVE: "improve_document", PLAN: "plan_document", BUILD: "build"}
# The move that plans a goal stopped after its review or its improvement and builds once its plan is approved: Plan
# and build this document, the stop after build for a goal not planned yet (stop_button).
PLAN_AND_BUILD = "plan_build_document"


@dataclasses.dataclass(frozen=True)
class GoalType:
    """One kind of goal. name: as a goal stores it. stages: in order. may_stop_after: the stages a goal of the type
    may stop after. sysadmin: only a sysadmin may start it."""

    name: str
    stages: tuple[str, ...]
    may_stop_after: tuple[str, ...]
    sysadmin: bool = False
    # The stop a new goal of the type starts on when it names none; None: its last stage.
    default_stop: str | None = None

    @property
    def last(self) -> str:
        """The stage a goal of the type stops after unless it is told to stop sooner: its default stop."""
        return self.default_stop or self.stages[-1]


# Issues that exist, by label, picked by hand or assigned to Muxxy.
ISSUES = GoalType("issues", (PLAN, BUILD), (PLAN, BUILD))
# A document: a file in one of the goal's repos, an issue whose description it is, or an upload (specs.py). Its
# document is reviewed before it is planned (document_review.py), and improved in a pull request when its review
# leaves a fix (document_improve.py).
SPEC = GoalType("spec", (REVIEW, IMPROVE, PLAN, BUILD), (REVIEW, IMPROVE, PLAN, BUILD))
# What the person describes.
DESCRIBE = GoalType("describe", (PLAN, BUILD), (PLAN, BUILD))
# Each open issue with a label, now and later (watch.py). It never stops after its plan.
WATCH = GoalType("watch", (PLAN, BUILD), (BUILD,))
# A pull request Muxxy did not open, which its one task reviews, and fixes unless it stops after comment (sweep.py,
# tasks/kinds.py PULL_REQUEST and PULL_REQUEST_REVIEW). It starts with an empty plan its creator approved, as a watch
# does, so no planning run spends on it. It starts on build, "Review, comment, and fix": a person merges the pull
# request someone else wrote unless the goal's owner picks Merge.
PULL_REQUEST = GoalType("pull_request", (COMMENT, BUILD, MERGE), (COMMENT, BUILD, MERGE), default_stop=BUILD)
# The issues System health files, watched by the Self-healing system goal (self_healing.py).
SELF_HEALING = GoalType("self_healing", (PLAN, BUILD), (BUILD,), sysadmin=True)
TYPES = (ISSUES, SPEC, DESCRIBE, WATCH, PULL_REQUEST, SELF_HEALING)
_BY_NAME = {kind.name: kind for kind in TYPES}
# The types whose issues come in as they come, by a watch of a label, through an intake (intake.py).
WATCHING = (WATCH, SELF_HEALING)
# The types that plan their issues from text, a document or what the person describes, so they need no open issue.
FROM_TEXT = (SPEC, DESCRIBE)
# The settings people tune for a type, under its name: how many reviews of a spec goal's document Muxxy starts unasked
# (round_limit), counted again from each review a person asks for. It is the default of Document reviews Muxxy starts
# itself on the Advanced settings (config/advanced.py).
SETTINGS_PATH = REPO_ROOT / "config" / "goal_types.json"
DEFAULT_ROUND_LIMIT = 2


def filed_round_limit() -> int:
    """config/goal_types.json's spec.round_limit, read on each use. One that is not a whole number above 0 falls back
    to DEFAULT_ROUND_LIMIT, logged and listed in what needs the operator (fallback.py): the default costs no more than
    a person would expect."""
    try:
        found = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        found = {}
    raw = ((found.get(SPEC.name) or {}) if isinstance(found, dict) else {}).get("round_limit", DEFAULT_ROUND_LIMIT)
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 1:
        return raw
    return fallback.defaulted(
        f"goal_types.{SPEC.name}.round_limit",
        json.dumps(raw),
        DEFAULT_ROUND_LIMIT,
        "a whole number, 1 or more",
        place=f"config:goal_types.{SPEC.name}.round_limit",
    )


def check_settings() -> None:
    """Reads the types' settings as the planner starts, so a bad round limit is reported then (filed_round_limit)."""
    filed_round_limit()


def round_limit() -> int:
    """How many reviews of a spec goal's document Muxxy starts unasked: Document reviews Muxxy starts itself, on the
    Advanced settings, read on each use. config/goal_types.json's round_limit is its default."""
    from meta_harness.config import advanced

    return int(advanced.value("document_review_rounds"))


# The moves between stages that the stage column records (advance), by type: from a stage, the stages it may move to.
# A type with none moves only as its status says. A spec goal's review moves to its improvement when it leaves a fix,
# or to its plan; its improvement moves back to review once the fix lands (or a person asks for a review), or on to its plan
# when its owner accepts the document as it is.
STAGE_MOVES: dict[str, dict[str, tuple[str, ...]]] = {SPEC.name: {REVIEW: (IMPROVE, PLAN), IMPROVE: (REVIEW, PLAN)}}


def is_health_label(label: Any) -> bool:
    """Whether the label is System health's, the one the Self-healing system watches, in any case."""
    return str(label or "").strip().lower() == health_settings.LABEL.lower()


def is_self_healing(goal: Mapping[str, Any]) -> bool:
    """Whether the goal is the Self-healing system: a sysadmin goal that watches System health's label
    (self_healing.py)."""
    return owners.for_sysadmin(dict(goal)) and bool(goal.get("watch")) and is_health_label(goal.get("label"))


def worked_out(goal: Mapping[str, Any], has_spec: bool) -> GoalType:
    """The type a new goal's fields make it (for_new): a goal that names a pull request reviews and fixes it. A watch
    of System health's label on a sysadmin goal is the Self-healing system, and any other watch watches a label. A goal with a specification is planned from it, one
    with a planned modality from its description, and the rest work on issues that exist. has_spec: whether the goal
    is being saved with a specification."""
    if goal.get("pull_request"):
        return PULL_REQUEST
    if goal.get("watch"):
        return SELF_HEALING if is_self_healing(goal) else WATCH
    if has_spec:
        return SPEC
    if goal.get("modality") in store.PLANNED_MODALITIES:
        return DESCRIBE
    return ISSUES


class UnknownType(errors.YoursToFix):
    """A list of goals was asked for by a name that is no goal type's."""


@dataclasses.dataclass(frozen=True)
class Stored:
    """What a goal stores of its type, its stop, its stage and how the stage it stopped after ended, each None when
    it has none."""

    goal_type: str | None = None
    stops_after: str | None = None
    stage: str | None = None
    stage_ending: str | None = None
    stage_open_findings: int | None = None


def kept_in(goal: Mapping[str, Any]) -> Stored:
    """What the goal stores, as its row holds it: every goal row the store reads holds the type columns
    (store.TYPE_COLUMNS)."""
    return Stored(
        goal.get("goal_type"),
        goal.get("stops_after"),
        goal.get("stage"),
        stage_ending=goal.get("stage_ending"),
        stage_open_findings=goal.get("stage_open_findings"),
    )


def stored(conn: psycopg.Connection, goal_id: str) -> Stored:
    """What the goal stores, in one read."""
    row = conn.execute(
        "SELECT goal_type, stops_after, stage, stage_ending, stage_open_findings FROM planner.goal WHERE id = %s",
        (goal_id,),
    ).fetchone()
    return Stored(*row) if row else Stored()


def type_from(goal: Mapping[str, Any], kept: Stored) -> GoalType:
    """The goal's type: the one it stores. The create route stores one on every goal (for_new), and each goal from
    before types had its type stored as the planner started, from the release that added the column. A row with none,
    which store.create saves only when it is given no type, works as its fields make it (worked_out)."""
    return _BY_NAME.get(kept.goal_type or "") or worked_out(goal, has_spec=False)


def only(name: str) -> Callable[[Mapping[str, Any]], bool] | None:
    """Whether a goal is of the type with this name, for a list narrowed to it (store.page_goals). None for no name,
    which narrows nothing. Asked of each row, since a row may store no type (type_from).

    Raises:
        UnknownType: The name is no type's.
    """
    if not name:
        return None
    if (kind := _BY_NAME.get(name)) is None:
        raise UnknownType(f"{name!r} is not a goal type.", f"Use one of {', '.join(_BY_NAME)}.")
    return lambda goal: type_from(goal, kept_in(goal)) is kind


def stop_from(goal: Mapping[str, Any], kept: Stored) -> str:
    """The stage the goal stops after: the one it stores, when its type offers it, else its type's last stage."""
    kind = type_from(goal, kept)
    return str(kept.stops_after) if kept.stops_after in kind.may_stop_after else kind.last


# The statuses only a goal past its plan reaches: under way, stalled, out of budget, or met, when Muxxy has done its
# work. Each needs an approved plan, but a goal made before plans needed approval has none.
PAST_THE_PLAN = ("active", "stalled", "budget_exhausted", "met")


def stage_from(goal: Mapping[str, Any], kept: Stored) -> str:
    """The stage the goal is in: one the stage column says when its type has it (KEPT_STAGES), else the one its
    status and its plan say. A goal is in plan while it plans, the first time or again, and while it has no approved
    plan, unless its status says it got past its plan (PAST_THE_PLAN). A goal past its plan builds, unless it stops
    after plan, when it stays in plan. A pull request goal that stops after comment is in comment: it only reviews."""
    if kept.stage in KEPT_STAGES and kept.stage in type_from(goal, kept).stages:
        return str(kept.stage)
    if stop_from(goal, kept) == COMMENT:
        return COMMENT
    status = goal.get("status")
    if status == "planning" or (status not in PAST_THE_PLAN and not goal.get("plan_approved_at")):
        return PLAN
    return PLAN if stop_from(goal, kept) == PLAN else BUILD


def takes_in(goal: Mapping[str, Any]) -> bool:
    """Whether the goal's issues come in as they come, by its watch, through an intake (intake.py): it watches a label
    or is the Self-healing system, with its watch on or stopped. Such a goal never moves to planning. A watch makes
    its type one of those before a specification could (worked_out), so the row says it. Whether the watch is on now
    is the goal's state, which goal_moves.watching says."""
    return type_from(goal, kept_in(goal)) in WATCHING


def merges_by_stop(kind: GoalType) -> bool:
    """Whether a goal of this type merges by its stop, not its autonomy: its type has a merge stage (MERGE)."""
    return MERGE in kind.stages


def merging(kind: GoalType, stop: str) -> bool:
    """Whether a goal of a type that merges by its stop merges its clean pull requests: it stops after merge. The goal's
    auto_merge holds the answer, so every reader of auto_merge (the run service's merge, the Task Manager, what needs a
    person) follows the stop (store.update)."""
    return stop == MERGE


def adopts(goal: Mapping[str, Any]) -> bool:
    """Whether the goal reviews and fixes a pull request Muxxy did not open (PULL_REQUEST): it holds no issue, takes
    nothing in by a label and runs no planning, and its one task is made from the goal itself (sweep.py)."""
    return type_from(goal, kept_in(goal)) is PULL_REQUEST


def reviews_only(goal: Mapping[str, Any]) -> bool:
    """Whether the goal is a pull request goal that stops after comment: its one task reviews the pull request once,
    posts the review on it and pushes nothing (tasks/kinds.py PULL_REQUEST_REVIEW)."""
    return adopts(goal) and stop_of(goal) == COMMENT


def plans_from_text(modality: str | None, has_spec: bool) -> bool:
    """Whether a goal sent with this modality, and with a specification or none, plans its issues from text
    (worked_out, FROM_TEXT): a specification is broken down, and a planned modality drafts the issues from the goal's
    description. Such a goal needs no open issue and no label. For a goal not saved yet: a saved goal's type is
    `of`'s."""
    return worked_out({"modality": modality}, has_spec) in FROM_TEXT


def stop_of(goal: Mapping[str, Any]) -> str:
    """The stage the goal stops after, as its row says (stop_from, kept_in)."""
    return stop_from(goal, kept_in(goal))


def stops_after_plan(goal: Mapping[str, Any]) -> bool:
    """Whether the goal stops after its plan, as its row says (stop_of)."""
    return stop_of(goal) == PLAN


def started_status(goal: Mapping[str, Any]) -> str:
    """The status a start, a resume, a reopen or a raised budget moves the goal to (store.started): reviewing while
    its stage is review or improve, never planning, so no goal skips its review; else active once its plan is
    approved, and planning until then, so no goal works without an approved plan."""
    if stage_from(goal, kept_in(goal)) in KEPT_STAGES:
        return REVIEWING
    return "active" if goal.get("plan_approved_at") else "planning"


def ending(goal: Mapping[str, Any]) -> str | None:
    """How the goal ended, when it stopped after a stage and waits there, paused. reviewed, improved, accepted or
    unreviewed for a goal that stopped after its review or its improvement, as that stage kept it (stage_ending).
    planned once a goal that stops after its plan has that plan approved and pauses (service.activate), until Build
    this plan moves its stop on. None for any other goal: met and canceled say how one that ended its work ended."""
    if goal.get("status") != "paused":
        return None
    kept = kept_in(goal)
    if stage_from(goal, kept) in KEPT_STAGES and stop_from(goal, kept) == stage_from(goal, kept):
        return kept.stage_ending if kept.stage_ending in REVIEW_ENDINGS else None
    return PLANNED if goal.get("plan_approved_at") and stops_after_plan(goal) else None


def stage_of(goal: Mapping[str, Any]) -> str | None:
    """The stage of its document a goal works in now (REVIEW or IMPROVE, which the stage column keeps), for the stage
    that runs it (stages.of): None for a goal not reviewing, which works none. goal: its row as the store reads it."""
    if goal.get("status") != REVIEWING:
        return None
    stage = stage_from(goal, kept_in(goal))
    return stage if stage in KEPT_STAGES else None


def after(kind: GoalType, stage_name: str) -> str | None:
    """The stage after this one in the type's order, or None after its last."""
    at = kind.stages.index(stage_name) if stage_name in kind.stages else -1
    return kind.stages[at + 1] if 0 <= at < len(kind.stages) - 1 else None


def next_stage(goal: Mapping[str, Any]) -> str | None:
    """The stage the goal's next stage's button runs, for a goal that stopped after a stage (ending): the stage after
    the one it stops after, as its type orders them. Improve this document after a review, Plan this document after
    an improvement, Build this plan after a plan. None for any other goal."""
    how = ending(goal)
    if how is None:
        return None
    if how == PLANNED:
        return BUILD
    kept = kept_in(goal)
    return after(type_from(goal, kept), stop_from(goal, kept))


def later_stops(goal: Mapping[str, Any]) -> list[str]:
    """The stops a goal that stopped after a stage (ending) may go on to, in its type's order: each stage it may stop
    after that comes after the one it stopped after. After its review, improve, plan and build; after its improvement,
    plan and build; after its plan, build. Its owner picks one, and the goal runs to it (document_flow.next_stage, the
    resume route). Empty for any other goal."""
    if ending(goal) is None:
        return []
    kept = kept_in(goal)
    kind = type_from(goal, kept)
    at = kind.stages.index(stop_from(goal, kept))
    return [stop for stop in kind.may_stop_after if kind.stages.index(stop) > at]


def stop_button(goal: Mapping[str, Any], stop: str) -> str:
    """The move whose button takes a goal that stopped after a stage on to stop `stop` (later_stops): Improve this
    document, Plan this document, Plan and build this document for a goal not planned yet (PLAN_AND_BUILD), and Build
    this plan for one whose plan is approved."""
    if stop == BUILD and next_stage(goal) != BUILD:
        return PLAN_AND_BUILD
    return STAGE_BUTTONS[stop]


# The goal columns the questions of a row read besides its status: for a query that reads a few of a goal's columns
# to show its status (stage_and_ending).
ASKED_COLUMNS = ("plan_approved_at", "watch", "modality", "label", "audience", *store.TYPE_COLUMNS)


def columns(alias: LiteralString = "") -> LiteralString:
    """ASKED_COLUMNS for a query's select list, each under the table's alias when one is given. This code's own text,
    so a query may hold it."""
    return cast(LiteralString, ", ".join(f"{alias}.{name}" if alias else name for name in ASKED_COLUMNS))


def stage_and_ending(goal: Mapping[str, Any]) -> dict[str, str | None]:
    """The stage the goal is in (worked out by stage_from, which stands in for the stored column where its status
    says it), how it ended, and the words for its ending (`ending_said`, "" for none), as a page shows them beside its
    status. A row read with its status and ASKED_COLUMNS is enough, so a short list of goals says an ending in the
    same words as the goal's own read."""
    kept = kept_in(goal)
    ended = ending(goal)
    return {
        "stage": stage_from(goal, kept),
        "ending": ended,
        "ending_said": said.ending(ended, int(kept.stage_open_findings or 0)),
    }


def give(goals: list[dict[str, Any]]) -> None:
    """Make each goal row ready to serve: put on it the type's name (`type`), its stages in order (`stages`), the stage the goal is in and
    how it ended (stage_and_ending), the stage it stops after (`stop`) and the words for its ending (`ending_said`),
    and take off the type columns, which no page reads. The console shows them in place of working them out. The rows
    change in place, so the planner gives a row only as it answers with it, and asks no question of it after."""
    for goal in goals:
        kept = kept_in(goal)
        goal["type"] = type_from(goal, kept).name
        goal["stages"] = runs(goal, kept)
        goal["stage_labels"] = said.stage_labels(type_from(goal, kept).name, goal["stages"])
        goal["stop"] = stop_from(goal, kept)
        goal.update(stage_and_ending(goal))
        for column in store.TYPE_COLUMNS:
            if column != "stage":
                goal.pop(column, None)


def runs(goal: Mapping[str, Any], kept: Stored) -> list[str]:
    """The stages the goal runs, in order: its type's, less the review and improve stages for a goal that stores no
    stage. Every goal made since those stages stores its stage, and each move stores the next (`advance`), so such a
    goal is one from before them: it never reviewed or improved its document, and its page shows no stage it
    skipped."""
    stages = list(type_from(goal, kept).stages)
    if kept.stage is None:
        return [stage for stage in stages if stage not in KEPT_STAGES]
    return stages


def as_served(goal: Mapping[str, Any]) -> dict[str, Any]:
    """One goal row ready to serve (give), as a copy: for a route that answers with a goal row it read or changed.
    It carries what whoever asks may do with the goal (owners.give), as every goal row does."""
    served_row = dict(goal)
    hidden = owners.give([served_row]) if "access" not in served_row else set()
    give([served_row])
    owners.hide_spend([served_row], hidden)
    return served_row


def of(conn: psycopg.Connection, goal: Mapping[str, Any]) -> GoalType:
    """The goal's type (type_from)."""
    return type_from(goal, stored(conn, goal["id"]))


def stops_after(conn: psycopg.Connection, goal: Mapping[str, Any]) -> str:
    """The stage the goal stops after (stop_from)."""
    return stop_from(goal, stored(conn, goal["id"]))


def stop_fields(stop: str) -> dict[str, Any]:
    """The goal's fields that say it stops after this stage."""
    return {"stops_after": stop}


def asked_modality(modality: str | None, names_work: bool) -> str:
    """The modality of a new goal, from what its request gives: the one it names, else the one its other fields make
    it. A request that names something to work on (names_work: a label, issues, a document, a pull request) is for work
    that exists. One that gives only a description is planned from it, as New goal's description card asks for."""
    if modality is not None:
        return modality
    return "fix" if names_work else "feature"


def asked_stop(stops_after: str | None, plan_only: bool | None) -> str | None:
    """The stage a new goal's request asks it to stop after: its stops_after. A New goal page loaded before
    stops_after, its form half filled, is not reloaded by a new version and sends only plan_only, and True there asks
    for plan (tests/test_compat.py LEGACY). None when it asks for neither: the goal stops after its type's last stage
    (for_new)."""
    if stops_after is not None:
        return stops_after
    return PLAN if plan_only else None


def for_new(new: store.NewGoal, has_spec: bool, stop: str | None = None) -> dict[str, Any]:
    """What a new goal stores of its type, its stop and its stage: the type its fields make it (worked_out), the stop
    its request names, else its type's last stage, and its type's first stage when the stage column says it
    (KEPT_STAGES). has_spec: whether it is saved with a specification.

    Raises:
        store.Invalid: The stop is one its type does not offer.
    """
    kind = worked_out(dataclasses.asdict(new), has_spec)
    if stop is not None and stop not in kind.may_stop_after:
        raise store.Invalid(
            f"This kind of goal can't stop after its {stop} stage. Choose one of: {', '.join(kind.may_stop_after)}."
        )
    first = kind.stages[0]
    return {"goal_type": kind.name, **stop_fields(stop or kind.last), "stage": first if first in KEPT_STAGES else None}


class StageError(errors.Fault, ValueError):
    """A move between stages the stage table does not list: Muxxy asked for a move it never makes."""


def moves_of(kind: GoalType) -> dict[str, tuple[str, ...]]:
    """The moves between the type's stages that the stage column records (STAGE_MOVES)."""
    return STAGE_MOVES.get(kind.name, {})


def may_move(kind: GoalType, frm: str, to: str) -> bool:
    """Whether the stage table lists a move of the type from one stage to the other."""
    return to in moves_of(kind).get(frm, ())


def later(kind: GoalType, one: str, other: str) -> str:
    """The later of two stages in the type's order."""
    order = {name: at for at, name in enumerate(kind.stages)}
    return other if order.get(other, -1) > order.get(one, -1) else one


def advance(
    goal: Mapping[str, Any],
    to: str,
    who: str,
    events: Any,
    ending: str | None = None,
    open_findings: int = 0,
    stop: str | None = None,
) -> dict | None:
    """Moves the goal to stage `to`, or with STOP ends it at the stage it stops after, in one update: the only write
    of the stage of its document (KEPT_STAGES), and of its stop and how its stage ended there. goal: its row as the
    store read it, before the move. Plan and build follow the goal's status and plan, so they are no move here yet:
    resume's Build this plan writes the stop of a goal that stopped after its plan (service.py, stop_fields) and
    records no goal_stage_moved.

    A move sets the stage, the status the stage runs under (STAGE_STATUS) and clears how a stage ended. The stop never
    stays before the stage the goal moves to: a person's next stage's button moves it on to that stage, as does
    Improve the document on a goal that stops after its review. stop: the stop the person picked for the move, at or
    after `to` (later_stops), as Plan and build this document picks build. STOP pauses the goal at the stage it stops after,
    moving it there first when it is in the one before (as a review that passes on a goal that stops after its
    improvement does), and keeps how the stage ended (`ending`, one of REVIEW_ENDINGS) and for ACCEPTED how many
    findings that block it left open.

    Only a goal whose status and stage are still the ones `goal` holds moves: two passes moving it at once make one
    move, and a repeated move changes nothing. Records one goal_stage_moved event, with `ending` for a stop, and
    goal_changed for its status and stop. Returns the goal as it is now, or None when it was not where `goal` says.

    Raises:
        StageError: The stage table lists no such move for the goal's type, the goal stops after no stage the
            stage column keeps, or the stop picked is one its type does not offer or comes before `to`.
    """
    from meta_harness.planner import goal_moves

    kept_changed: dict[str, Any] = {}
    with db.session() as conn, conn.transaction():
        fresh = store.get(conn, str(goal["id"]))
        kept = stored(conn, str(goal["id"]))
        frm = stage_from(fresh, kept)
        if fresh["status"] != goal["status"] or frm != stage_from(goal, kept_in(goal)):
            return None
        kind, now_stop = type_from(fresh, kept), stop_from(fresh, kept)
        target = now_stop if to == STOP else to
        if to == STOP and (now_stop not in KEPT_STAGES or later(kind, frm, now_stop) != now_stop):
            raise StageError(
                f"a {kind.name} goal that stops after its {now_stop} stage is never stopped in its {frm} stage"
            )
        if target != frm and not may_move(kind, frm, target):
            raise StageError(f"a {kind.name} goal never moves from its {frm} stage to {target}")
        picked = stop or to
        if to != STOP and (picked not in kind.may_stop_after or later(kind, to, picked) != picked):
            raise StageError(f"a {kind.name} goal moving to its {to} stage never stops after {picked}")
        fields: dict[str, Any] = {"status": STAGE_STATUS[to], "stage": target, "stage_ending": None}
        if to == STOP:
            fields["stage_ending"] = ending
            fields["stage_open_findings"] = open_findings if ending == ACCEPTED else None
        elif later(kind, now_stop, picked) != now_stop:
            fields.update(stop_fields(picked))
        fresh, changed = store.update(
            conn, str(goal["id"]), only_if=goal["status"], stage_was=kept.stage, kept_changed=kept_changed, **fields
        )
    if not (changed or kept_changed):
        return None
    moved: dict[str, Any] = {"goal_id": goal["id"], "from": frm, "to": target}
    payload = {**moved, "ending": ending} if to == STOP else moved
    events.emit("goal_stage_moved", payload, actor=who, tags={"goal_id": goal["id"]}, schema_version=2)
    goal_moves.record_change(events, fresh, changed, who, **({"ending": ending} if to == STOP else {}))
    return fresh


def served(kind: GoalType) -> dict[str, Any]:
    """A goal type as the planner serves it, with its card in New goal's step 1 (said.GOAL_TYPE_CARDS): step 1 draws
    the label and the words from here, so they are said in one place."""
    label, says = said.GOAL_TYPE_CARDS[kind.name]
    return {
        "name": kind.name,
        "label": label,
        "says": says,
        "stages": list(kind.stages),
        "may_stop_after": list(kind.may_stop_after),
        "labels": said.stage_labels(kind.name, kind.stages),
        "default_stop": kind.last,
        "sysadmin": kind.sysadmin,
    }


def register(app: FastAPI, operator: Callable[..., str]) -> None:
    """Adds the route."""

    @app.get(
        "/v1/goals/types",
        openapi_extra=spoken.route(
            spoken.Unspoken("It lists the goal types New goal offers, in its order.", never=spoken.Never.FORM)
        ),
    )
    def goal_types(who: str = Depends(operator)) -> dict:
        """Every goal type, in the order New goal offers them."""
        return {"types": [served(kind) for kind in TYPES]}

    # The goal's own read, GET /v1/goals/{goal_id}, is added earlier and would take "types" for a goal's id: this
    # route goes in front of it, as budget_api's does.
    app.router.routes.insert(0, app.router.routes.pop())
