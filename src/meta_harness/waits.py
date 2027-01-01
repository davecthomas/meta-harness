"""What ends each kind of wait: one entry for each, so no wait is kept with nothing that ends it.

Work waits in these places, and each lists its own kinds: an issue on hold in its goal (`failures.HOLDS`), a queued
task (`scheduler/holds.py` KINDS), a task the Task Manager waits on (`rules.GOES_STALE`, `rules.ENDS_ITSELF`), a stopped
task by what stopped it (`waiting.KINDS`), and one that a rule keeps from any step (`waiting.RULES`). Each place has one
pass that looks at its waits again. An entry says what ends its wait, by one or more of:

    events    event types that say it may have ended. Each wakes the pass, so the wait ends when it happens
    after     a time: the longest it lasts before the next step
    person    what a person does
    asked     what the pass asks again at each look, for what no event says

An issue waited a day for one that had closed because nobody had asked what ends that wait (VL-16721). So
tests/test_waits.py fails a kind with no entry, and an entry with an event that does not wake its pass.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from meta_harness.scheduler import holds
from meta_harness.stop_steps import waiting
from meta_harness.supervisor import failures, rules


@dataclass(frozen=True)
class Ends:
    """What ends one kind of wait. At least one of these is said."""

    events: tuple[str, ...] = ()
    after: str = ""
    person: str = ""
    asked: str = ""


@dataclass(frozen=True)
class Place:
    """One place work waits: its name, the pass that looks at its waits again (passes.py), the kinds its own module
    lists, and each kind's entry."""

    name: str
    looked_at_by: str
    kinds: tuple[str, ...]
    ends: Mapping[str, Ends]


# Run as written, Run it too and Run as one task lift the hold and record it.
_RUN = ("issue_released",)

ISSUE_HOLDS = {
    "reread": Ends(events=_RUN, person="reads the issue again and presses Run as written"),
    "outsider": Ends(events=_RUN, person="reads the issue and presses Run as written"),
    "no_repo": Ends(
        events=_RUN, person="names the repo in the issue, or changes the goal's repos", asked="the repo the issue names"
    ),
    "access": Ends(
        person="lets the GitHub App change workflow files", asked="whether the GitHub App may change workflow files"
    ),
    "outside": Ends(asked="the system that did not answer"),
    "copy": Ends(events=("issue_dropped", *_RUN), person="removes the copy, or presses Run it too"),
    "after_plan": Ends(person="has the goal planned again", asked="whether the goal's approved plan covers the issue"),
    "size": Ends(events=_RUN, person="presses Split, or Run as one task"),
    # Muxxy closes the issue once each of its parts is closed.
    "split": Ends(events=("issue_closed",), asked="whether each part is closed"),
    "by_plan": Ends(events=("issue_closed",), asked="whether each part is closed"),
    "person": Ends(
        events=("issue_closed", *_RUN),
        person="takes the step and presses Done, or presses Plan again",
        asked="whether the issue is closed in its tracker",
    ),
    # One held only for its wait on another held issue ends with that wait: the other closes, leaves the goal, joins
    # another one, or has its own hold lifted (plan_holds.release_over).
    "plan_problem": Ends(
        events=("issue_closed", "issue_dropped", "issue_added", "issue_released"),
        person="edits the issue, or presses Plan again",
        asked="whether the issue's text changed",
    ),
}

QUEUED_HOLDS = {
    "goal_budget": Ends(
        events=("goal_changed", "goal_grant_returned", "config_changed"),
        after="24 hours, for what a run set aside that was never recorded",
        person="raises the goal's budget",
    ),
    "goal_status": Ends(events=("goal_changed",), person="approves or resumes the goal"),
    "goal_parallel": Ends(events=("task_status_changed", "goal_changed")),
    "system_parallel": Ends(
        events=("sandbox_slot_freed", "task_status_changed", "config_changed", "server_state_changed")
    ),
    "goal_unread": Ends(asked="the goal, until it can be read"),
    "repo_area": Ends(events=("task_status_changed",)),
    "issue": Ends(asked="the task's issue, once a minute"),
    "kill_switch": Ends(events=("kill_switch_changed",), person="turns the kill switch off"),
    "draining": Ends(events=("kill_switch_changed",), after="the time the deploy gave it"),
    "start_failed": Ends(asked="the start of the task's run, again"),
    "outside": Ends(events=("outside_observed",), asked="whether the system answers"),
}

# After it, rules.GOES_STALE turns the wait into a stop that asks a person (loop.WAIT_LONGEST).
_A_DAY = "24 hours, and then a person is asked"

TASK_MANAGERS = {
    "merge_waiting": Ends(after=_A_DAY, asked="whether GitHub can merge the pull request"),
    "merge_waits_for_base": Ends(events=("base_check_ran",), after=_A_DAY, asked="the base branch's checks"),
    "waits_for_issue": Ends(
        events=("issue_closed",), asked="whether the issue closed, and whether its task has stopped for a person"
    ),
    "waits_for_work": Ends(
        events=("pull_request_merged",), after=_A_DAY, asked="whether the default branch has moved since the run"
    ),
    failures.REVIEW_WAIT: Ends(
        after=_A_DAY, person="approves the pull request on GitHub", asked="the pull request's reviews"
    ),
    "retry_waiting": Ends(after="the wait before the next try, 2 hours at most"),
    "checks_missing_waiting": Ends(
        after="the time checks have to start, and then they are started again once",
        asked="whether the checks have started",
    ),
    "failure_unread": Ends(asked="the model that reads failures"),
    failures.REVIEW_UNREAD: Ends(asked="whether the pull request needs an approving review"),
}

_CHANGE = ("issue_closed", "pull_request_merged")
# A step a person takes on a stopped task, noted on its stop (stop_steps/stops.py).
_NOTED = ("task_stop_changed",)

# By the condition of the stop. An event ends the wait of a task whose condition is about what the event names
# (stop_steps/waiting.py), so each entry here is also which events reach such a task (supervisor/loop.py reached).
STOPPED = {
    "system_down": Ends(events=("outside_observed",), asked="whether the system answers"),
    "change_not_merged": Ends(events=_CHANGE, asked="whether the change it needs is on the default branch"),
    "check_limit_low": Ends(events=_CHANGE, asked="whether the default branch has a new workflow file"),
    "check_failing": Ends(person="has the checks run again or fixed", asked="the pull request's checks and reviews"),
    "conflict": Ends(person="has the conflict resolved", asked="whether the pull request still conflicts"),
    "too_big": Ends(events=_NOTED, person="splits or edits the issue, or runs it with a stronger model"),
    "issue_text": Ends(events=_NOTED, person="splits or edits the issue, or runs it with a stronger model"),
    "disk_full": Ends(events=("config_changed", *_NOTED), person="gives runs more disk, or edits the issue"),
    "no_model_key": Ends(events=("user_key_set",), person="adds a model key"),
    "no_github": Ends(events=("github_connected",), person="connects GitHub again"),
    "app_missing": Ends(person="gives the GitHub App the access it lacks", asked="what the GitHub App may do"),
    "sandbox_refuses": Ends(events=_NOTED, person="allows it in the task sandbox and says so, or edits the issue"),
    "not_a_muxxy_dev": Ends(events=("user_role_changed",), person="makes the goal's owner a Muxxy dev"),
    "setting_wrong": Ends(events=_NOTED, person="corrects the setting and says so"),
    "muxxy_failed": Ends(events=_NOTED, person="says that the error is fixed"),
    "money_task": Ends(person="lets the task spend again or more, or splits its issue"),
    "money_goal": Ends(events=("goal_changed",), person="raises the goal's budget", asked="what the goal has left"),
    "findings": Ends(person="has the findings fixed, or merges as it is", asked="the pull request's reviews"),
    "fix_unfinished": Ends(person="has the fix finished, or merges as it is", asked="the pull request's reviews"),
    "pull_closed": Ends(person="reopens the pull request", asked="whether the pull request is open"),
    "held": Ends(person="decides on the pull request", asked="how the pull request stands"),
}

# By the rule that keeps a stopped task from any step (stop_steps/decide.py, Before any step). Each event here names the
# task, its issue or its goal, or names nothing and so reaches every task.
RULES = {
    "issue_left": Ends(events=("issue_dropped", "issue_added"), asked="which goal has the issue"),
    "goal_canceled": Ends(events=("goal_changed",)),
    "goal_met": Ends(events=("goal_changed",)),
    "goal_waits": Ends(events=("goal_changed",), person="approves or resumes the goal"),
    "split": Ends(events=("issue_split", "issue_split_undone"), asked="whether its issue is still split"),
    "splitting": Ends(events=_NOTED, asked="whether the split has ended"),
    "merged": Ends(events=("pull_request_merged",), asked="whether the pull request merged"),
    "pull_closed": Ends(events=("pull_request_closed",), asked="whether the pull request is open"),
    "switched_off": Ends(events=("kill_switch_changed",), person="turns the kill switch off"),
    "system_down": Ends(events=("outside_observed",), asked="whether each system a run needs answers"),
    "not_read": Ends(asked="what could not be read"),
    "no_room": Ends(person="raises the goal's budget", asked="what the goal has left"),
}

PLACES = (
    Place("an issue on hold", "sweep", tuple(failures.HOLDS), ISSUE_HOLDS),
    Place("a queued task", "admission", tuple(holds.KINDS), QUEUED_HOLDS),
    Place(
        "a task the Task Manager waits on",
        "supervisor",
        (*rules.GOES_STALE, *rules.ENDS_ITSELF),
        TASK_MANAGERS,
    ),
    Place("a stopped task", "supervisor", waiting.KINDS, STOPPED),
    Place("a stopped task that a rule keeps from any step", "supervisor", waiting.RULES, RULES),
)


def unsaid(places: tuple[Place, ...] = PLACES) -> list[str]:
    """Each kind of wait with no entry that says what ends it, and each entry of a kind its place no longer has."""
    found = []
    for place in places:
        found += [
            f"{place.name}: {kind} has no entry" for kind in place.kinds if place.ends.get(kind, Ends()) == Ends()
        ]
        found += [f"{place.name}: {kind} is no kind of wait" for kind in place.ends if kind not in place.kinds]
    return found


def unheard(on: Mapping[str, tuple[str, ...]], places: tuple[Place, ...] = PLACES) -> list[str]:
    """Each event an entry says ends its wait that does not wake the pass that looks at the wait. on: the event types
    each pass names (signals.passes_declared)."""
    return [
        f"{place.name}: {kind} ends with {event}, which does not wake the {place.looked_at_by} pass"
        for place in places
        for kind, ends in place.ends.items()
        for event in ends.events
        if event not in on.get(place.looked_at_by, ())
    ]
