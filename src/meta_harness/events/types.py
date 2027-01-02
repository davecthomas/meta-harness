"""The schema registry's contents: every event type a meta-harness producer may append.

A producer adds its event types here. The event service writes this registry to
its `event_type` table at startup, and validates each appended event's payload
against its type's JSON Schema. A changed payload shape gets a new
schema_version; the old version stays, so stored events keep their schema.
"""

from dataclasses import dataclass
from typing import Any

from meta_harness.events import problem


@dataclass(frozen=True)
class EventType:
    name: str
    schema_version: int
    json_schema: dict[str, Any]
    # short: per-turn text and tool output, dropped first. long: runs, routing, attempts, audit.
    retention_class: str = "long"


def _object(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": True,
    }


# A check that stopped where no failure was the work's (run_service/shared.py StoppedCheck, as dataclasses.asdict sends
# it): why it stopped (code_hosts' stop), the host's own words, its time limit and usual time in seconds, the step its
# job was running, and whether Muxxy had started it again at that commit before it stopped this time. The waits for a
# pull request's checks and for a merge commit's both send it (pull_request_checks v2, merge_checks v2).
_STOPPED_CHECK = _object(
    {
        "name": {"type": "string"},
        "stop": {"type": "string"},
        "reason": {"type": "string"},
        "limit_seconds": {"type": ["integer", "null"]},
        "usual_seconds": {"type": ["integer", "null"]},
        "step": {"type": "string"},
        "started": {"type": "boolean"},
    },
    ["name"],
)


REGISTRY: list[EventType] = [
    # A test producer's event, for `mh events emit` and the event service checks.
    EventType("debug_ping", 1, _object({"n": {"type": "integer"}, "note": {"type": "string"}}, ["n"]), "short"),
    # Task service
    EventType(
        "task_created",
        1,
        _object(
            {
                "external_ref": {"type": "string"},
                "repo": {"type": "string"},
                "task_type": {"type": "string"},
                "status": {"type": "string"},
                "goal_id": {"type": ["string", "null"]},
                "parent_task_id": {"type": ["string", "null"]},
            },
            ["external_ref", "repo", "task_type", "status"],
        ),
    ),
    EventType(
        "task_status_changed",
        1,
        _object(
            {"from": {"type": "string"}, "to": {"type": "string"}, "reason": {"type": ["string", "null"]}},
            ["from", "to"],
        ),
    ),
    # The version that carries the change's kind and facts (said.py KINDS) and what a person reads: the kind's
    # sentence, or the reason cleaned, at every voice (said.served).
    EventType(
        "task_status_changed",
        2,
        _object(
            {
                "from": {"type": "string"},
                "to": {"type": "string"},
                "reason": {"type": ["string", "null"]},
                "reason_kind": {"type": ["string", "null"]},
                "reason_facts": {"type": ["object", "null"]},
                "said": {
                    "type": ["object", "null"],
                    "properties": {
                        "text": {"type": "string"},
                        "raw": {"type": "string"},
                        "kind": {"type": ["string", "null"]},
                        "voices": {"type": "object"},
                    },
                },
            },
            ["from", "to"],
        ),
    ),
    # The same, with the sentence at each tone and detail setting under `wordings`.
    EventType(
        "task_status_changed",
        3,
        _object(
            {
                "from": {"type": "string"},
                "to": {"type": "string"},
                "reason": {"type": ["string", "null"]},
                "reason_kind": {"type": ["string", "null"]},
                "reason_facts": {"type": ["object", "null"]},
                "said": {
                    "type": ["object", "null"],
                    "properties": {
                        "text": {"type": "string"},
                        "raw": {"type": "string"},
                        "kind": {"type": ["string", "null"]},
                        "wordings": {"type": "object"},
                    },
                },
            },
            ["from", "to"],
        ),
    ),
    # The same, with the failed task's diagnosed cause and next step. Other status changes carry both as null.
    EventType(
        "task_status_changed",
        4,
        _object(
            {
                "from": {"type": "string"},
                "to": {"type": "string"},
                "reason": {"type": ["string", "null"]},
                "reason_kind": {"type": ["string", "null"]},
                "reason_facts": {"type": ["object", "null"]},
                "said": {
                    "type": ["object", "null"],
                    "properties": {
                        "text": {"type": "string"},
                        "raw": {"type": "string"},
                        "kind": {"type": ["string", "null"]},
                        "wordings": {"type": "object"},
                    },
                },
                "cause": {"type": ["string", "null"]},
                "next": {"type": ["string", "null"]},
            },
            ["from", "to", "cause", "next"],
        ),
    ),
    # The same, with the title of the step a review loop stopped at when no review's findings stand: its card's
    # summary (supervisor/explain.py stop_title), such as "A check stopped at its time limit". Null otherwise.
    EventType(
        "task_status_changed",
        5,
        _object(
            {
                "from": {"type": "string"},
                "to": {"type": "string"},
                "reason": {"type": ["string", "null"]},
                "reason_kind": {"type": ["string", "null"]},
                "reason_facts": {"type": ["object", "null"]},
                "said": {
                    "type": ["object", "null"],
                    "properties": {
                        "text": {"type": "string"},
                        "raw": {"type": "string"},
                        "kind": {"type": ["string", "null"]},
                        "wordings": {"type": "object"},
                    },
                },
                "cause": {"type": ["string", "null"]},
                "next": {"type": ["string", "null"]},
                "summary": {"type": ["string", "null"]},
            },
            ["from", "to", "cause", "next", "summary"],
        ),
    ),
    EventType("task_cancel_requested", 1, _object({"reason": {"type": "string"}}, ["reason"])),
    # Meta-harness run service: the RunTask workflow's route and run activities
    EventType(
        "task_routed",
        1,
        _object(
            {
                "route_no": {"type": "integer"},
                "tier": {"type": "string"},
                "method": {"type": "string"},
                "confidence": {"type": ["number", "null"]},
                "candidates": {"type": "array", "items": {"type": "string"}},
                "floor": {"type": ["string", "null"]},
                "ceiling": {"type": ["string", "null"]},
                "classifier_usd": {"type": "string"},
            },
            ["route_no", "tier", "method", "candidates"],
        ),
    ),
    EventType(
        "attempt_finished",
        1,
        _object(
            {
                "attempt": {"type": "integer"},
                "tier": {"type": ["string", "null"]},
                "candidate": {"type": "string"},
                "decision": {"type": "string", "enum": ["finished", "next_candidate", "final"]},
                "detail": {"type": "string"},
                "spent_usd": {"type": "string"},
                "status": {"type": ["string", "null"]},
                "end_reason": {"type": ["string", "null"]},
            },
            ["attempt", "candidate", "decision", "detail", "spent_usd"],
        ),
    ),
    # The same, with `paused`: a run its goal's pause stopped after its turn, whose work waits for the resume.
    EventType(
        "attempt_finished",
        2,
        _object(
            {
                "attempt": {"type": "integer"},
                "tier": {"type": ["string", "null"]},
                "candidate": {"type": "string"},
                "decision": {"type": "string", "enum": ["finished", "next_candidate", "final", "paused"]},
                "detail": {"type": "string"},
                "spent_usd": {"type": "string"},
                "status": {"type": ["string", "null"]},
                "end_reason": {"type": ["string", "null"]},
            },
            ["attempt", "candidate", "decision", "detail", "spent_usd"],
        ),
    ),
    # The same, with `step_up`: a run still going at its turn checkpoint, whose work a stronger model goes on from.
    EventType(
        "attempt_finished",
        3,
        _object(
            {
                "attempt": {"type": "integer"},
                "tier": {"type": ["string", "null"]},
                "candidate": {"type": "string"},
                "decision": {"type": "string", "enum": ["finished", "next_candidate", "final", "paused", "step_up"]},
                "detail": {"type": "string"},
                "spent_usd": {"type": "string"},
                "status": {"type": ["string", "null"]},
                "end_reason": {"type": ["string", "null"]},
            },
            ["attempt", "candidate", "decision", "detail", "spent_usd"],
        ),
    ),
    # The filled-in prompt a run was given, recorded on the task before the run starts.
    EventType(
        "run_prompt",
        1,
        _object(
            {
                "run_id": {"type": "string"},
                "kind": {"type": "string", "enum": ["task", "review", "fix"]},
                "template": {"type": "string"},
                "prompt": {"type": "string"},
            },
            ["run_id", "kind", "template", "prompt"],
        ),
    ),
    # The repository's guidance a run was given in its system prompt: its AGENTS.md files at the task's base
    # commit, with their git blob ids, and those the 32 KB limit left out or cut (run_service/guidance.py).
    EventType(
        "run_guidance",
        1,
        _object(
            {
                "run_id": {"type": "string"},
                "base": {"type": "string"},
                "files": {
                    "type": "array",
                    "items": _object({"path": {"type": "string"}, "blob": {"type": "string"}}, ["path", "blob"]),
                },
                "left_out": {"type": "array", "items": {"type": "string"}},
                "cut": {"type": "array", "items": {"type": "string"}},
            },
            ["run_id", "base", "files", "left_out", "cut"],
        ),
    ),
    # What Muxxy asked a coding run to write into the repo's root rules file: the rules it learned there, each with the
    # tasks it came from, and its standard rules. missing: the repo had no such file, so the run is asked to add one.
    # Nothing records one, v1 or v2: both stay for those already recorded.
    EventType(
        "guidance_write_asked",
        1,
        _object(
            {
                "run_id": {"type": "string"},
                "file": {"type": "string"},
                "missing": {"type": "boolean"},
                "learned": {
                    "type": "array",
                    "items": _object(
                        {"text": {"type": "string"}, "tasks": {"type": "array", "items": {"type": "string"}}},
                        ["text", "tasks"],
                    ),
                },
                "standard": {"type": "array", "items": {"type": "string"}},
            },
            ["run_id", "file", "missing", "learned", "standard"],
        ),
    ),
    # v2 also holds the rules people decided, each with its decision.
    EventType(
        "guidance_write_asked",
        2,
        _object(
            {
                "run_id": {"type": "string"},
                "file": {"type": "string"},
                "missing": {"type": "boolean"},
                "learned": {
                    "type": "array",
                    "items": _object(
                        {"text": {"type": "string"}, "tasks": {"type": "array", "items": {"type": "string"}}},
                        ["text", "tasks"],
                    ),
                },
                "standard": {"type": "array", "items": {"type": "string"}},
                "decisions": {
                    "type": "array",
                    "items": _object(
                        {"id": {"type": "string"}, "title": {"type": "string"}, "text": {"type": "string"}},
                        ["id", "title", "text"],
                    ),
                },
            },
            ["run_id", "file", "missing", "learned", "standard", "decisions"],
        ),
    ),
    # A person decided something about a repo. Nothing records one: the type stays for those already recorded.
    EventType("repo_decision_changed", 1, _object({"repo": {"type": "string"}}, ["repo"])),
    # A run was stopped because a service it was given had stopped: its database, or the egress proxy.
    EventType("run_service_lost", 1, _object({"reason": {"type": "string"}}, ["reason"])),
    # Where a run came from, as the control plane knows it (run_service/run_provenance.py), before the run starts.
    EventType(
        "run_provenance",
        1,
        _object(
            {
                "task_id": {"type": "string"},
                "run_id": {"type": "string"},
                "attempt": {"type": "integer"},
                "kind": {"type": "string", "enum": ["task", "review", "fix"]},
                "candidate": {"type": "string"},
                "template": {"type": "string"},
                "tier": {"type": ["string", "null"]},
                "follows": {"type": ["string", "null"]},
                "workflow": {"type": "integer", "minimum": 1},
                "goal_id": {"type": ["string", "null"]},
                "issue": {"type": ["string", "null"]},
                "parent_task_id": {"type": ["string", "null"]},
                "task_type": {"type": ["string", "null"]},
                "repo": {"type": ["string", "null"]},
            },
            ["task_id", "run_id", "attempt", "kind", "candidate", "template", "workflow"],
        ),
    ),
    # Original creation on the host. A task can publish to an existing PR many times.
    EventType(
        "pull_request_created",
        1,
        _object({"pr_url": {"type": "string"}, "created_at": {"type": "string"}}, ["pr_url", "created_at"]),
    ),
    EventType(
        "pull_request_opened",
        1,
        _object(
            {"pr_url": {"type": "string"}, "branch": {"type": "string"}, "files": {"type": "array"}},
            ["pr_url", "branch"],
        ),
    ),
    # The summary a run's pull request description holds, from the opening (fix_round 0) or a fix round, and
    # where it came from: the run's own words, or a fallback the meta-harness wrote (run_service/pr_summary.py).
    EventType(
        "pull_request_summary",
        1,
        _object(
            {
                "pr_url": {"type": "string"},
                "fix_round": {"type": "integer"},
                "source": {"type": "string", "enum": ["run", "recorded", "files"]},
                "heading": {"type": "string"},
                "text": {"type": "string"},
            },
            ["pr_url", "fix_round", "source"],
        ),
    ),
    # v2 adds, for a fix round, whether its run changed anything: false for a fix run that pushed nothing, whose
    # summary is its answer of why (run_service/activities.py _record_summary). Left out where it is not known: the
    # opening summary, and a fix round of a workflow that did not say the head before its run.
    EventType(
        "pull_request_summary",
        2,
        _object(
            {
                "pr_url": {"type": "string"},
                "fix_round": {"type": "integer"},
                "source": {"type": "string", "enum": ["run", "recorded", "files"]},
                "heading": {"type": "string"},
                "text": {"type": "string"},
                "changed": {"type": "boolean"},
            },
            ["pr_url", "fix_round", "source"],
        ),
    ),
    # v3 adds, for a fix round, what it was asked to fix (run_service/shared.py ASKS), with the failed checks by name
    # when it was asked for them and the review's round when it was asked for its findings. A round that left the
    # head where it was stores no new checks event (events.checks_id), so the next fix run's list of earlier rounds
    # is built from these (run_service/earlier_rounds.py). Left out of a fix round of a workflow from before it.
    EventType(
        "pull_request_summary",
        3,
        _object(
            {
                "pr_url": {"type": "string"},
                "fix_round": {"type": "integer"},
                "source": {"type": "string", "enum": ["run", "recorded", "files"]},
                "heading": {"type": "string"},
                "text": {"type": "string"},
                "changed": {"type": "boolean"},
                "asked": {"type": "string", "enum": ["checks", "findings", "security", "conflict"]},
                "checks": {"type": "array", "items": {"type": "string"}},
                "review_round": {"type": "integer"},
            },
            ["pr_url", "fix_round", "source"],
        ),
    ),
    # The review loop on a task's pull request
    # An operator sent a task whose workflow had ended back to the queue: a retry, or a merge they asked for
    EventType(
        "task_retried",
        1,
        _object(
            {
                "action": {"type": "string", "enum": ["retry", "merge"]},
                "resume": {"type": ["string", "null"]},
                "max_usd": {"type": ["string", "null"]},
                "retries": {"type": "integer"},
            },
            ["action", "retries"],
        ),
    ),
    # An operator started a task over: its pull request is closed and it runs fresh from the current base.
    EventType(
        "task_restarted",
        1,
        _object(
            {
                "max_usd": {"type": ["string", "null"]},
                "retries": {"type": "integer"},
                "pr_url": {"type": "string"},
            },
            ["retries"],
        ),
    ),
    # A review held for an operator before its fix run, a finding they dismissed, and their word to go on
    # An operator took a task's review over, gave it back, or gave their verdict
    EventType("operator_review_claimed", 1, _object({}, [])),
    # A task's push waits for a person to approve its change to a workflow file (tasks/workflow_changes.py), and
    # that person's approval of exactly that change. The actor of the approval is the person.
    # A model other than the author's read a change for its security, where the goal's level asks no person
    # (run_service/security_review.py). subject is the workflow change's digest, or a digest of the pull request's whole change.
    EventType(
        "security_reviewed",
        1,
        _object(
            {
                "subject": {"type": "string"},
                "passed": {"type": "boolean"},
                "summary": {"type": "string"},
                "findings": {"type": "integer"},
                "goal_id": {"type": "string"},
                "reviewer": {"type": "string"},
                "run_id": {"type": "string"},
            },
            ["subject", "passed", "reviewer", "run_id"],
        ),
    ),
    # template: the prompt that gave the verdict (security_review.TEMPLATE). A verdict belongs to its prompt.
    EventType(
        "security_reviewed",
        2,
        _object(
            {
                "subject": {"type": "string"},
                "passed": {"type": "boolean"},
                "summary": {"type": "string"},
                "findings": {"type": "integer"},
                "goal_id": {"type": "string"},
                "reviewer": {"type": "string"},
                "run_id": {"type": "string"},
                "template": {"type": "string"},
            },
            ["subject", "passed", "reviewer", "run_id", "template"],
        ),
    ),
    EventType("workflow_change_held", 1, _object({"reason": {"type": "string"}}, ["reason"])),
    EventType(
        "workflow_change_approved",
        1,
        _object(
            {"digest": {"type": "string"}, "files": {"type": "array", "items": {"type": "string"}}},
            ["digest", "files"],
        ),
    ),
    # A change to Muxxy's own repo waits for a person who may approve it (run_service/change_gate.py): who that is
    # (needs), why, and, when an approval it had no longer covers it, why (ended) and which files changed since.
    EventType(
        "approval_waits",
        1,
        _object(
            {
                "pr_url": {"type": "string"},
                "head_sha": {"type": "string"},
                "needs": {"type": "string"},
                "why": {"type": "string"},
                "ended": {"type": "string"},
                "changed": {"type": "array", "items": {"type": "string"}},
            },
            ["pr_url", "head_sha", "needs", "why"],
        ),
    ),
    # What that person pressed (tasks/approval_api.py): Merge now or YOLO, Review again, or Send back. The comment of a
    # change sent back is no part of its event, since a model reads some events: the task's own page shows it.
    EventType(
        "approval_given",
        1,
        _object(
            {
                "pr_url": {"type": "string"},
                "head_sha": {"type": "string"},
                "yolo": {"type": "boolean"},
                "why": {"type": "string"},
            },
            ["pr_url", "head_sha", "yolo"],
        ),
    ),
    EventType(
        "approval_review_asked",
        1,
        _object({"pr_url": {"type": "string"}, "head_sha": {"type": "string"}}, ["pr_url", "head_sha"]),
    ),
    EventType(
        "approval_sent_back",
        1,
        _object({"pr_url": {"type": "string"}, "head_sha": {"type": "string"}}, ["pr_url", "head_sha"]),
    ),
    # Someone asked for a run of a change after it was approved, so it waits for an approval again. why: in words.
    EventType("approval_ended", 1, _object({"why": {"type": "string"}}, ["why"])),
    # A change to Muxxy's own repo merged on a sysadmin's approval, and their own GitHub connection did not make the
    # merge (run_service/merge_as.py). merged_as: whose did, "" for the GitHub App.
    EventType(
        "merged_on_approval",
        1,
        _object(
            {"pr_url": {"type": "string"}, "approved_by": {"type": "string"}, "merged_as": {"type": "string"}},
            ["pr_url", "approved_by", "merged_as"],
        ),
    ),
    EventType("operator_review_released", 1, _object({}, [])),
    EventType(
        "operator_review_submitted",
        1,
        _object(
            {
                "verdict": {"type": "string", "enum": ["clean", "changes"]},
                "kept": {"type": "integer"},
                "findings": {"type": "integer"},
            },
            ["verdict"],
        ),
    ),
    EventType("review_hold", 1, _object({"reason": {"type": "string"}}, ["reason"])),
    EventType(
        "finding_dismissed",
        1,
        _object(
            {"round": {"type": "integer"}, "finding": {"type": "integer"}, "reason": {"type": "string"}},
            ["round", "finding", "reason"],
        ),
    ),
    # The plain lines of a finding the writer wrote in place of the reviewer's, which were missing or broke a rule
    # (outbound/findings.py): what the change is for, the problem and the fix, as the pull request shows them. round
    # and finding name it, as finding_resolved's do. Its evidence stays in review_submitted.
    EventType(
        "finding_worded",
        1,
        _object(
            {
                "round": {"type": "integer"},
                "finding": {"type": "integer"},
                "purpose": {"type": "string"},
                "problem": {"type": "string"},
                "fix": {"type": "string"},
            },
            ["round", "finding", "purpose", "problem", "fix"],
        ),
    ),
    # A finding's outcome as the next round's reviewer judged it: fixed or not. round and finding name it (its
    # round, and its number in that round's list from 1); judged_in is the round that judged it.
    EventType(
        "finding_resolved",
        1,
        _object(
            {
                "round": {"type": "integer"},
                "finding": {"type": "integer"},
                "outcome": {"type": "string", "enum": ["fixed", "not_fixed"]},
                "judged_in": {"type": "integer"},
                "reviewer": {"type": "string"},
            },
            ["round", "finding", "outcome", "judged_in"],
        ),
    ),
    EventType("review_proceeded", 1, _object({"round": {"type": "integer"}}, ["round"])),
    # A sysadmin saved the invite email's words, or went back to the ones Muxxy ships with (shipped true)
    EventType(
        "invite_email_changed",
        1,
        _object({"subject": {"type": "string"}, "shipped": {"type": "boolean"}}, ["subject", "shipped"]),
    ),
    # The VM's size changed (costs/machine.py): its machine type and run slots before and after, and when the
    # change took effect. The planner records one at startup when the size differs from the last recorded, and
    # an admin records an earlier change through POST /v1/costs/sizes. Slots are null on a machine with no ceiling.
    EventType(
        "machine_size_changed",
        1,
        _object(
            {
                "changed_at": {"type": "string"},
                "machine_type": {"type": "string"},
                "slots": {"type": ["integer", "null"]},
                "from_machine_type": {"type": ["string", "null"]},
                "from_slots": {"type": ["integer", "null"]},
            },
            ["changed_at", "machine_type"],
        ),
    ),
    # v2: who asked for the machine type, and what the VM alone costs per month at the new and the old one. asked_by: the
    # person's name as the ask holds it (costs/restart.py), auto-scaling for an ask of auto-scaling's, "" when no ask's
    # deploy brought the change. The prices are the machine price list's when the change is recorded, null for a machine type
    # the list lacks. Every sysadmin's Inbox tells of a resize auto-scaling asked for (planner/informs.py).
    EventType(
        "machine_size_changed",
        2,
        _object(
            {
                "changed_at": {"type": "string"},
                "machine_type": {"type": "string"},
                "slots": {"type": ["integer", "null"]},
                "from_machine_type": {"type": ["string", "null"]},
                "from_slots": {"type": ["integer", "null"]},
                "asked_by": {"type": "string"},
                "usd_per_month": {"type": ["number", "null"]},
                "from_usd_per_month": {"type": ["number", "null"]},
            },
            ["changed_at", "machine_type", "asked_by"],
        ),
    ),
    # v3: servers and from_servers, the servers that hold only task sandboxes after and before the change, each by name
    # with its machine type and its slots: {"mh-server-1": {"machine_type": "e2-highmem-8", "slots": 7}}. slots counts
    # them beside the main server's, machine_type stays the main server's, and the costs are of every server with its
    # disks, at list price. The pass that adds and removes servers records each change of them (costs/autoscale.py).
    EventType(
        "machine_size_changed",
        3,
        _object(
            {
                "changed_at": {"type": "string"},
                "machine_type": {"type": "string"},
                "slots": {"type": ["integer", "null"]},
                "servers": {"type": "object"},
                "from_machine_type": {"type": ["string", "null"]},
                "from_slots": {"type": ["integer", "null"]},
                "from_servers": {"type": "object"},
                "asked_by": {"type": "string"},
                "usd_per_month": {"type": ["number", "null"]},
                "from_usd_per_month": {"type": ["number", "null"]},
            },
            ["changed_at", "machine_type", "servers", "from_servers", "asked_by"],
        ),
    ),
    # A server for task sandboxes stands otherwise than before (scheduler/servers.py shown): ready, starting, updating,
    # finishing, not_answering or not_ready, or removed once it is gone. Any word, so a new state needs no new version.
    # from_state: null for a server that is new.
    EventType(
        "server_state_changed",
        1,
        _object(
            {
                "server": {"type": "string"},
                "state": {"type": "string"},
                "from_state": {"type": ["string", "null"]},
            },
            ["server", "state", "from_state"],
        ),
    ),
    # What the work's demand calls for changed, or where adding and removing servers stands (costs/autoscale.py): the
    # slots needed, and the days they came from, each with its demand. The rule it was worked out by: the days read, how
    # many had a record, and the minutes and days a level must hold. slots: what the servers run once what is asked for
    # is done, and from_slots: what they run now. machine_type and from_machine_type: the main server's, which stays the
    # same. Before servers could be added, they named the size picked for the main server and the one it ran. waits: a
    # short word for where it stands, "" when the servers hold the work. It is any word, not a list, so a new reason
    # needs no new version.
    EventType(
        "vm_size_planned",
        1,
        _object(
            {
                "slots_needed": {"type": "integer"},
                "days": {
                    "type": "array",
                    "items": _object({"day": {"type": "string"}, "demand": {"type": "integer"}}, ["day", "demand"]),
                },
                "days_read": {"type": "integer"},
                "days_recorded": {"type": "integer"},
                "minutes": {"type": "integer"},
                "repeat_days": {"type": "integer"},
                "machine_type": {"type": "string"},
                "slots": {"type": ["integer", "null"]},
                "from_machine_type": {"type": ["string", "null"]},
                "from_slots": {"type": ["integer", "null"]},
                "waits": {"type": "string"},
            },
            ["slots_needed", "days", "machine_type", "from_machine_type", "waits"],
        ),
    ),
    # A sysadmin saved the privacy policy or the terms of service, or went back to Muxxy's own (shipped true)
    EventType(
        "public_page_changed",
        1,
        _object({"name": {"type": "string"}, "shipped": {"type": "boolean"}}, ["name", "shipped"]),
    ),
    # The VM's update started or ended (deploy/vm/services.sh, health/deploys.py): the id its start and end share, the
    # commit it deploys, when a start began if before it was sent (a boot), and how it ended (updated, rolled_back,
    # failed or booted). System health gives a problem seen only inside one to the deploy.
    EventType(
        "deploy_window",
        1,
        _object(
            {
                "state": {"type": "string", "enum": ["started", "ended"]},
                "deploy_id": {"type": "string"},
                "commit": {"type": "string"},
                "since": {"type": "string"},
                "outcome": {"type": "string"},
            },
            ["state", "deploy_id", "commit"],
        ),
    ),
    # Edge evidence for comparison only. A later revision replaces the whole route-minute, including zeros.
    EventType(
        "health_edge_minute",
        1,
        _object(
            {
                "route": {"type": "string"},
                "minute": {"type": "string"},
                "measurement_version": {"const": 1},
                "revision": {"type": "integer", "minimum": 1},
                "reads": {"type": "integer", "minimum": 0},
                "slow": {"type": "integer", "minimum": 0},
                "slowest_ns": {"type": "integer", "minimum": 0},
                "first_slow": {"type": ["string", "null"]},
                "last_slow": {"type": ["string", "null"]},
                "failures": {"type": "integer", "minimum": 0},
                "last_failure": {"type": ["string", "null"]},
            },
            [
                "route",
                "minute",
                "measurement_version",
                "revision",
                "reads",
                "slow",
                "slowest_ns",
                "first_slow",
                "last_slow",
                "failures",
                "last_failure",
            ],
        ),
    ),
    EventType(
        "health_edge_coverage",
        1,
        _object(
            {
                "checked": {"type": "string"},
                "since": {"type": "string"},
                "provisional": {"type": ["string", "null"]},
                "settled": {"type": ["string", "null"]},
                "valid_until": {"type": "string"},
                "complete": {"type": ["boolean", "null"]},
            },
            ["checked", "since", "provisional", "settled", "valid_until", "complete"],
        ),
    ),
    # A service logged an error, or a warning that is not a retry (problems.py): what it said, and how many
    # times since it was last sent. The planner lists the day's as what needs the sysadmin.
    EventType(
        "service_problem",
        1,
        _object(
            {
                "service": {"type": "string"},
                "level": {"type": "string"},
                "signature": {"type": "string"},
                "message": {"type": "string"},
                "count": {"type": "integer"},
            },
            ["service", "level", "signature", "message", "count"],
        ),
    ),
    # The same, with where it was logged, the kind its log call marked, and the task and goal ids it named
    # (problems.py VERSION), which System health reads (meta_harness/health).
    EventType(
        "service_problem",
        2,
        _object(
            {
                "service": {"type": "string"},
                "level": {"type": "string"},
                "signature": {"type": "string"},
                "message": {"type": "string"},
                "count": {"type": "integer"},
                "logger": {"type": "string"},
                "path": {"type": "string"},
                "line": {"type": "integer"},
                "mark": {"enum": ["setup", "work", "defect"]},
                "named": {"type": "array", "items": {"type": "string"}},
                "held_since": {"type": "string"},
            },
            ["service", "level", "signature", "message", "count", "logger", "path", "line", "named"],
        ),
    ),
    # The same, with a signature that includes the file the log call is in, so two files logging the same words
    # under the same logger are two problems, and template_signature, the version 2 signature (problems.py).
    EventType(
        "service_problem",
        3,
        _object(
            {
                "service": {"type": "string"},
                "level": {"type": "string"},
                "signature": {"type": "string"},
                "template_signature": {"type": "string"},
                "message": {"type": "string"},
                "count": {"type": "integer"},
                "logger": {"type": "string"},
                "path": {"type": "string"},
                "line": {"type": "integer"},
                "mark": {"enum": ["setup", "work", "defect"]},
                "named": {"type": "array", "items": {"type": "string"}},
                "held_since": {"type": "string"},
            },
            [
                "service",
                "level",
                "signature",
                "template_signature",
                "message",
                "count",
                "logger",
                "path",
                "line",
                "named",
            ],
        ),
    ),
    # The same, with where a setup problem is fixed (problems.py FIX_AT), which the Health card draws as a button.
    EventType(
        "service_problem",
        4,
        _object(
            {
                "service": {"type": "string"},
                "level": {"type": "string"},
                "signature": {"type": "string"},
                "template_signature": {"type": "string"},
                "message": {"type": "string"},
                "count": {"type": "integer"},
                "logger": {"type": "string"},
                "path": {"type": "string"},
                "line": {"type": "integer"},
                "mark": {"enum": ["setup", "work", "defect"]},
                "fix_at": {"type": "string"},
                "named": {"type": "array", "items": {"type": "string"}},
                "held_since": {"type": "string"},
            },
            [
                "service",
                "level",
                "signature",
                "template_signature",
                "message",
                "count",
                "logger",
                "path",
                "line",
                "named",
            ],
        ),
    ),
    # The same, whose mark may say outside: another system failed or did not answer (problems.MARKS).
    EventType(
        "service_problem",
        5,
        _object(
            {
                "service": {"type": "string"},
                "level": {"type": "string"},
                "signature": {"type": "string"},
                "template_signature": {"type": "string"},
                "message": {"type": "string"},
                "count": {"type": "integer"},
                "logger": {"type": "string"},
                "path": {"type": "string"},
                "line": {"type": "integer"},
                "mark": {"enum": ["setup", "work", "defect", "outside"]},
                "fix_at": {"type": "string"},
                "named": {"type": "array", "items": {"type": "string"}},
                "held_since": {"type": "string"},
            },
            [
                "service",
                "level",
                "signature",
                "template_signature",
                "message",
                "count",
                "logger",
                "path",
                "line",
                "named",
            ],
        ),
    ),
    # The same, with the frames of the exception the record carried (problems.frames), the innermost last: what a
    # filed issue names a cause from.
    EventType(
        "service_problem",
        6,
        _object(
            {
                "service": {"type": "string"},
                "level": {"type": "string"},
                "signature": {"type": "string"},
                "template_signature": {"type": "string"},
                "message": {"type": "string"},
                "count": {"type": "integer"},
                "logger": {"type": "string"},
                "path": {"type": "string"},
                "line": {"type": "integer"},
                "mark": {"enum": ["setup", "work", "defect", "outside"]},
                "fix_at": {"type": "string"},
                "frames": {"type": "array", "items": {"type": "string"}},
                "named": {"type": "array", "items": {"type": "string"}},
                "held_since": {"type": "string"},
            },
            [
                "service",
                "level",
                "signature",
                "template_signature",
                "message",
                "count",
                "logger",
                "path",
                "line",
                "named",
            ],
        ),
    ),
    # When the records occurred and which ones named each task or goal, independent of delivery time.
    EventType(problem.EVENT, problem.VERSION, _object(problem.PROPERTIES, problem.REQUIRED)),
    EventType(problem.INTERVAL, 1, _object(problem.INTERVAL_FIELDS, list(problem.INTERVAL_FIELDS)), "short"),
    # A person pressed Restart checks: the task's pull request was closed and reopened so GitHub starts its
    # checks again (planner/restart_checks_api.py)
    EventType(
        "pull_request_checks_restarted",
        1,
        _object(
            {"repo": {"type": "string"}, "number": {"type": "integer"}, "head_sha": {"type": "string"}},
            ["repo", "number"],
        ),
    ),
    # A service saw a system outside Muxxy give up or answer again (outside.py): which system, whether it
    # worked, and whether that was observed or read from its status page. Folded into which systems are down.
    EventType(
        "outside_observed",
        1,
        _object(
            {
                "system": {"type": "string"},
                "ok": {"type": "boolean"},
                "source": {"type": "string"},
                "why": {"type": "string"},
                "id": {"type": "string"},
            },
            ["system", "ok", "source"],
        ),
    ),
    # The planner's needs watch read a change to what needs the operator that no other event told: a goal's
    # needs, or with no goal the deployment's own (planner/needs.py watch). It carries nothing else: a page reads
    # the list again.
    EventType("needs_changed", 1, _object({"goal_id": {"type": "string"}}, [])),
    # A deployment-wide change, without the names or work IDs of the people it concerns.
    EventType("user_activity_changed", 1, _object({})),
    # A service's settings report, sent as it starts and each time it changes: the settings with a safe default that
    # were set badly, so it runs on the default (fallback.py). The newest for a service is what needs the operator; an
    # empty list clears it.
    EventType(
        "settings_checked",
        1,
        _object(
            {
                "service": {"type": "string"},
                "defaulted": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "setting": {"type": "string"},
                            "value": {"type": "string"},
                            "default": {"type": "string"},
                            "fix": {"type": "string"},
                        },
                        "required": ["setting", "value", "default", "fix"],
                    },
                },
            },
            ["service", "defaulted"],
        ),
    ),
    # The supervisor: who has a task when that changes, and a task it sent back for want of a workflow
    EventType(
        "task_standing",
        1,
        _object(
            {
                "owner": {"enum": ["workflow", "scheduler", "planner", "supervisor", "operator"]},
                "situation": {"type": "string"},
                "reason": {"type": "string"},
                "ask": {"type": "string"},
            },
            ["owner", "situation", "reason"],
        ),
    ),
    # The same, with the sixth owner: `outside`, a task that waits on a system outside Muxxy that is down, and
    # which system that is (meta_harness/outside.py).
    EventType(
        "task_standing",
        2,
        _object(
            {
                "owner": {"enum": ["workflow", "scheduler", "planner", "supervisor", "operator", "outside"]},
                "situation": {"type": "string"},
                "reason": {"type": "string"},
                "ask": {"type": "string"},
                "system": {"type": "string"},
            },
            ["owner", "situation", "reason"],
        ),
    ),
    # The same, with the decision's kind and facts (said.py KINDS) and what a person reads at every voice.
    EventType(
        "task_standing",
        3,
        _object(
            {
                "owner": {"enum": ["workflow", "scheduler", "planner", "supervisor", "operator", "outside"]},
                "situation": {"type": "string"},
                "reason": {"type": "string"},
                "ask": {"type": "string"},
                "system": {"type": "string"},
                "kind": {"type": "string"},
                "facts": {"type": "object"},
                "said": {"type": "object"},
            },
            ["owner", "situation", "reason"],
        ),
    ),
    # The same, with what a person reads at the goal's autonomy (said.served): at Assertive and YOLO one sentence,
    # with the sentences of the other levels under `details`.
    EventType(
        "task_standing",
        4,
        _object(
            {
                "owner": {"enum": ["workflow", "scheduler", "planner", "supervisor", "operator", "outside"]},
                "situation": {"type": "string"},
                "reason": {"type": "string"},
                "ask": {"type": "string"},
                "system": {"type": "string"},
                "kind": {"type": "string"},
                "facts": {"type": "object"},
                "autonomy": {"enum": ["ask", "standard", "full", "yolo"]},
                "said": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string"},
                        "raw": {"type": "string"},
                        "kind": {"type": ["string", "null"]},
                        "voices": {"type": "object"},
                        "until": {"type": ["string", "null"]},
                        "autonomy": {"enum": ["full", "yolo"]},
                        "details": {
                            "type": "object",
                            "properties": {"text": {"type": "string"}, "voices": {"type": "object"}},
                        },
                    },
                },
            },
            ["owner", "situation", "reason", "autonomy"],
        ),
    ),
    # The same, with the sentence at each tone and detail setting under `wordings`.
    EventType(
        "task_standing",
        5,
        _object(
            {
                "owner": {"enum": ["workflow", "scheduler", "planner", "supervisor", "operator", "outside"]},
                "situation": {"type": "string"},
                "reason": {"type": "string"},
                "ask": {"type": "string"},
                "system": {"type": "string"},
                "kind": {"type": "string"},
                "facts": {"type": "object"},
                "autonomy": {"enum": ["ask", "standard", "full", "yolo"]},
                "said": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string"},
                        "raw": {"type": "string"},
                        "kind": {"type": ["string", "null"]},
                        "wordings": {"type": "object"},
                        "until": {"type": ["string", "null"]},
                        "autonomy": {"enum": ["full", "yolo"]},
                        "details": {
                            "type": "object",
                            "properties": {"text": {"type": "string"}, "wordings": {"type": "object"}},
                        },
                    },
                },
            },
            ["owner", "situation", "reason", "autonomy"],
        ),
    ),
    # A task stopped stuck: set aside, or handed to a person with every step used (supervisor/stops.py). Every
    # sysadmin's Inbox tells of one in another user's goal (planner/informs.py). It names no goal, task or owner where
    # the event service looks for one, so only sysadmins receive it (owners.event_clause). goal_owner: whose goal it
    # is, empty for a task of no goal; cause: the situation it stopped in; reason: what happened, in one sentence.
    EventType(
        "task_stopped",
        1,
        _object(
            {
                "task": {"type": "string"},
                "title": {"type": "string"},
                "goal": {"type": "string"},
                "goal_owner": {"type": "string"},
                "cause": {"type": "string"},
                "reason": {"type": "string"},
            },
            ["task", "title", "goal", "goal_owner", "cause", "reason"],
        ),
    ),
    EventType(
        "task_recovered",
        1,
        _object(
            {
                "from": {"type": "string"},
                "to": {"type": "string"},
                "recoveries": {"type": "integer"},
                "why": {"type": "string"},
            },
            ["from", "to", "recoveries", "why"],
        ),
    ),
    EventType(
        "task_driven",
        1,
        _object(
            {
                # What the supervisor sent the task back for: merge or review today. A string, not a fixed
                # list, so a new kind of drive needs no new version of the event.
                "action": {"type": "string"},
                "why": {"type": "string"},
                "drives": {"type": "integer"},
                "resume": {"type": "string"},
            },
            ["action", "why", "drives"],
        ),
    ),
    # Something was noted on a task's stop (stop_steps/stops.py): stop is its id in tasks.stop. what: pressed (a step a
    # person pressed that starts the task later), splitting, split_ended, fixed (a sysadmin said its error is),
    # new_words (its issue was edited) or waits (the issues it waits for changed). A string, so that a new one needs no
    # new version of the event. The stop itself, and what answers it, are told by task_status_changed.
    EventType(
        "task_stop_changed",
        1,
        _object({"stop": {"type": "string"}, "what": {"type": "string"}}, ["stop", "what"]),
    ),
    # A task's block changed. Readers check the task service for the cause and any release.
    EventType("task_impact_changed", 1, _object({"revision": {"type": "integer", "minimum": 1}}, ["revision"])),
    # A post to a tracker or a code host that the writing pass left with no sentence: withheld, with its text as written
    EventType(
        "post_withheld",
        1,
        _object(
            {
                "destination": {"enum": ["github", "jira", "own"]},
                "kind": {"enum": ["body", "comment", "title"]},
                "text": {"type": "string"},
                "reason": {"type": "string"},
            },
            ["destination", "kind", "text", "reason"],
        ),
    ),
    # The writing pass on the texts of one post: a pull request description, a review, a comment, an issue
    EventType(
        "writing_checked",
        1,
        _object(
            {
                "kind": {"enum": ["pull_request", "review", "comment", "issue"]},
                "texts": {"type": "integer"},
                "findings": {"type": "integer"},
                "categories": {"type": "object"},
                "rewritten": {"type": "integer"},
                "kept": {"type": "integer"},
                "reasons": {"type": "array", "items": {"type": "string"}},
                "model": {"type": "string"},
                "usd_cost": {"type": "string"},
                "changes": {
                    "type": "array",
                    "items": _object({"before": {"type": "string"}, "after": {"type": "string"}}, ["before", "after"]),
                },
            },
            ["kind", "texts", "findings", "rewritten", "kept"],
        ),
    ),
    # The files a run created that carry a provenance header (run_service/provenance_headers.py): count is how many,
    # files the first of them
    EventType(
        "provenance_added",
        1,
        _object(
            {
                "run_id": {"type": "string"},
                "count": {"type": "integer"},
                "files": {"type": "array", "items": {"type": "string"}},
            },
            ["run_id", "count", "files"],
        ),
    ),
    # A running task held for budget, and the operator's answer
    EventType("budget_hold", 1, _object({"reason": {"type": "string"}}, ["reason"])),
    # A task in flight whose next run waits for a free sandbox, or waits no longer (RunTask._say_slot_wait).
    EventType("sandbox_wait", 1, _object({"waiting": {"type": "boolean"}}, ["waiting"])),
    # A run starts again on another server, since the one its task sandbox was on stopped answering
    # (scheduler/servers.py tell_moved). said: the sentence for it (said.served).
    EventType(
        "run_moved",
        1,
        _object(
            {"from_server": {"type": "string"}, "to_server": {"type": "string"}, "said": {"type": "object"}},
            ["from_server", "to_server"],
        ),
    ),
    EventType(
        "budget_decision",
        1,
        _object(
            {"action": {"type": "string", "enum": ["raise", "end"]}, "max_usd": {"type": ["string", "null"]}},
            ["action"],
        ),
    ),
    EventType(
        "merge_checks",
        1,
        _object(
            {
                "merge_sha": {"type": "string"},
                "state": {"type": "string", "enum": ["passed", "failed", "none", "pending"]},
                "failed": {"type": "array", "items": {"type": "string"}},
                "round": {"type": "integer"},
            },
            ["merge_sha", "state"],
        ),
    ),
    # v2 names every field the wait for a merge commit's checks sends (run_service/events.py merge_checks_payload):
    # the deploy check and whether the merge is live, the base's own failures (inherited), and the checks that stopped
    # where no failure was the work's (supervisor/failures.py of_check), with their cause. Those are the base's, as
    # the failures in inherited are, so a merge whose every other check passed is passed. failed still holds only the
    # change's own failures.
    EventType(
        "merge_checks",
        2,
        _object(
            {
                "merge_sha": {"type": "string"},
                "state": {"type": "string", "enum": ["passed", "failed", "none", "pending"]},
                "failed": {"type": "array", "items": {"type": "string"}},
                "round": {"type": "integer"},
                "deploy_check": {"type": "string"},
                "live": {"type": "boolean"},
                "inherited": {"type": "array", "items": {"type": "string"}},
                "cause": {"type": "string"},
                "stopped": {"type": "array", "items": _STOPPED_CHECK},
            },
            ["merge_sha", "state"],
        ),
    ),
    # The release a merge shipped in: the first release of the repo whose commit holds the merge commit
    # (planner/shipped.py). version is the release's tag, url its page.
    EventType(
        "shipped_version",
        1,
        _object(
            {
                "merge_sha": {"type": "string"},
                "version": {"type": "string"},
                "url": {"type": "string"},
                "release_sha": {"type": "string"},
            },
            ["merge_sha", "version", "url"],
        ),
    ),
    EventType(
        "pull_request_checks",
        1,
        _object(
            {
                "head_sha": {"type": "string"},
                "state": {"type": "string", "enum": ["passed", "failed", "none"]},
                "failed": {"type": "array", "items": {"type": "string"}},
            },
            ["head_sha", "state"],
        ),
    ),
    # v2 tells a check that stopped from one that failed (supervisor/failures.py of_check). stopped: no failure is the
    # work's, and the checks in `stopped` went to their owner, named by cause. replaced: a newer commit holds the
    # checks, and head is the pull request's head now. failed still holds only the change's own failures.
    EventType(
        "pull_request_checks",
        2,
        _object(
            {
                "head_sha": {"type": "string"},
                "state": {"type": "string", "enum": ["passed", "failed", "none", "stopped", "replaced"]},
                "failed": {"type": "array", "items": {"type": "string"}},
                "inherited": {"type": "array", "items": {"type": "string"}},
                "cause": {"type": "string"},
                "stopped": {"type": "array", "items": _STOPPED_CHECK},
                "head": {"type": "string"},
            },
            ["head_sha", "state"],
        ),
    ),
    EventType(
        "pull_request_reviewed",
        1,
        _object(
            {
                "round": {"type": "integer"},
                "verdict": {"type": "string", "enum": ["clean", "changes"]},
                "reviewer": {"type": "string"},
                "head_sha": {"type": "string"},
                "findings": {"type": "integer"},
                "review_url": {"type": "string"},
            },
            ["round", "verdict", "reviewer", "head_sha"],
        ),
    ),
    EventType(
        "pull_request_merged",
        1,
        _object(
            {"pr_url": {"type": "string"}, "head_sha": {"type": "string"}, "merge_sha": {"type": "string"}},
            ["pr_url", "head_sha"],
        ),
    ),
    # Version 2 names the repo it merged in, so what waits for a change to that repo hears of it. merged_at: when it
    # merged, for a merge that the planner only found.
    EventType(
        "pull_request_merged",
        2,
        _object(
            {
                "pr_url": {"type": "string"},
                "repo": {"type": "string"},
                "head_sha": {"type": "string"},
                "merge_sha": {"type": "string"},
                "merged_at": {"type": "string"},
            },
            ["pr_url", "repo", "head_sha"],
        ),
    ),
    # The base was brought into a reviewed pull request before it merged: which of its files' changes moved,
    # and whether its clean review stands (run_service/activities.py _base_brought_in).
    EventType(
        "base_brought_in",
        1,
        _object(
            {
                "pr_url": {"type": "string"},
                "base": {"type": "string"},
                "head_sha": {"type": "string"},
                "review_stands": {"type": "boolean"},
                "moved": {"type": "array", "items": {"type": "string"}},
                "said": {"type": "object"},
            },
            ["pr_url", "base", "head_sha", "review_stands"],
        ),
    ),
    # A task's pull request closed without merging: as the planner's sweep found it, or as the run workflow closed it
    # when an operator started the task over (run_service/restart_activities.py).
    EventType(
        "pull_request_closed",
        1,
        _object({"pr_url": {"type": "string"}, "head_sha": {"type": "string"}}, ["pr_url"]),
    ),
    # Planner
    EventType(
        "goal_created",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "statement": {"type": "string"},
                "repos": {"type": "array", "items": {"type": "string"}},
                "label": {"type": "string"},
                "modality": {"type": "string"},
                "auto_merge": {"type": "boolean"},
            },
            ["goal_id", "statement", "repos", "label", "modality"],
        ),
    ),
    EventType(
        "goal_titled",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "title": {"type": "string"},
                "model": {"type": "string"},
                "usd_cost": {"type": "string"},
            },
            ["goal_id", "title", "model", "usd_cost"],
        ),
    ),
    # The planner wrote an update for a goal's page (planner/updates.py): one model call, and what it cost.
    EventType(
        "goal_update_written",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "number": {"type": "integer"},
                "model": {"type": "string"},
                "usd_cost": {"type": "string"},
            },
            ["goal_id", "number", "model", "usd_cost"],
        ),
    ),
    # The planner wrote its Overview report on all running goals (planner/overview.py): the report itself, the
    # one model call and what it cost.
    EventType(
        "overview_report_written",
        1,
        _object(
            {
                "digest": {"type": "string"},
                "headline": {"type": "string"},
                "goals": {"type": "integer"},
                "model": {"type": "string"},
                "usd_cost": {"type": "string"},
                "written_at": {"type": "string"},
            },
            ["digest", "headline", "model", "usd_cost", "written_at"],
        ),
    ),
    # The planner wrote a narrative summary for one reader (planner/narratives.py): of a goal (scope is its id)
    # or of all running goals (scope "overview"), with the one model call's cost. A writing that fails records it too,
    # with what its calls cost: it tells a page to read again, and the read says whether there is a narrative.
    EventType(
        "narrative_written",
        1,
        _object(
            {
                "scope": {"type": "string"},
                "persona": {"type": "string"},
                "digest": {"type": "string"},
                "model": {"type": "string"},
                "usd_cost": {"type": "string"},
            },
            ["scope", "persona", "digest", "model", "usd_cost"],
        ),
    ),
    # The planner wrote a goal's next steps (planner/next_steps.py): how many, with the one model call's cost. A writing
    # that fails records it too, with no steps, as a narrative's does.
    EventType(
        "next_steps_written",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "digest": {"type": "string"},
                "steps": {"type": "integer"},
                "model": {"type": "string"},
                "usd_cost": {"type": "string"},
            },
            ["goal_id", "digest", "steps", "model", "usd_cost"],
        ),
    ),
    # The planner answered the operator's question about the work from the Overview's facts (planner/overview.py):
    # the question, the answer, the one model call and what it cost.
    EventType(
        "overview_question_answered",
        1,
        _object(
            {
                "question": {"type": "string"},
                "answer": {"type": "string"},
                "in_record": {"type": "boolean"},
                "model": {"type": "string"},
                "usd_cost": {"type": "string"},
                "answered_at": {"type": "string"},
            },
            ["question", "answer", "model", "usd_cost", "answered_at"],
        ),
    ),
    EventType(
        "goal_drafted",
        1,
        _object(
            {
                "label": {"type": "string"},
                "repos": {"type": "array", "items": {"type": "string"}},
                "issues": {"type": "integer"},
                "model": {"type": "string"},
                "usd_cost": {"type": "string"},
            },
            ["label", "issues", "model"],
        ),
    ),
    EventType("goal_changed", 1, _object({"goal_id": {"type": "string"}, "changes": {"type": "object"}}, ["goal_id"])),
    # A user's own settings changed: each setting by its dotted path, with its old and new value.
    EventType("user_settings_changed", 1, _object({"changes": {"type": "object"}}, ["changes"])),
    # The first time a goal's spend reaches its budget, and each month for a goal whose budget is per month:
    # block_at is null for a goal that only warns
    EventType(
        "goal_budget_reached",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "spent_usd": {"type": "string"},
                "max_usd": {"type": "string"},
                "mode": {"type": "string", "enum": ["block", "warn"]},
                "block_at": {"type": ["string", "null"]},
            },
            ["goal_id", "spent_usd", "max_usd", "mode"],
        ),
    ),
    EventType("goal_met", 1, _object({"goal_id": {"type": "string"}, "reason": {"type": "string"}}, ["goal_id"])),
    # A person turned a goal's label watch off (on false) or on again (planner/watch.py). by: who.
    EventType(
        "goal_watch_set",
        1,
        _object(
            {"goal_id": {"type": "string"}, "on": {"type": "boolean"}, "by": {"type": "string"}},
            ["goal_id", "on", "by"],
        ),
    ),
    # The console's users: an admin invited one, changed a role, or ended one's access
    EventType(
        "user_invited",
        1,
        _object(
            {"email": {"type": "string"}, "role": {"type": "string", "enum": ["admin", "user"]}}, ["email", "role"]
        ),
    ),
    # v2: a Muxxy dev, a user who may steer the agents that change Muxxy's own code (planner/users.py)
    EventType(
        "user_invited",
        2,
        _object(
            {"email": {"type": "string"}, "role": {"type": "string", "enum": ["admin", "muxxy_dev", "user"]}},
            ["email", "role"],
        ),
    ),
    # A sysadmin copied the invite email and opened a draft (planner/users.py invite_sent)
    EventType("user_invite_sent", 1, _object({"email": {"type": "string"}}, ["email"])),
    EventType(
        "user_role_changed",
        1,
        _object({"email": {"type": "string"}, "from": {"type": "string"}, "to": {"type": "string"}}, ["email", "to"]),
    ),
    EventType("user_deprovisioned", 1, _object({"email": {"type": "string"}}, ["email"])),
    # A Muxxy dev's trust record gained an entry (planner/trust.py). It names no goal, task or owner, so only
    # sysadmins receive it (owners.event_clause).
    EventType(
        "trust_entry_added",
        1,
        _object({"email": {"type": "string"}, "outcome": {"type": "string"}}, ["email", "outcome"]),
    ),
    # A Muxxy dev's trust level moved. It names only them, whose console alone is told, and not the level: their own
    # read says it (GET /v1/me/trust).
    EventType("trust_level_changed", 1, _object({"owner": {"type": "string"}}, ["owner"])),
    # What a sysadmin did to a dev's trust record, for the Audit page: started it over, marked a merged change as
    # reverted, or removed that mark. change: the change's pull request.
    EventType(
        "trust_started_over",
        1,
        _object({"email": {"type": "string"}, "reason": {"type": "string"}}, ["email"]),
    ),
    EventType(
        "trust_change_marked_reverted",
        1,
        _object({"email": {"type": "string"}, "change": {"type": "string"}}, ["email", "change"]),
    ),
    EventType(
        "trust_mark_removed",
        1,
        _object({"email": {"type": "string"}, "change": {"type": "string"}}, ["email", "change"]),
    ),
    # A user signed in for the first time since they were invited (planner/users.py signed_in). Every sysadmin's
    # Inbox tells of it (planner/informs.py). first_name: the one Google gave, or none.
    EventType(
        "user_first_sign_in",
        1,
        _object({"email": {"type": "string"}, "first_name": {"type": ["string", "null"]}}, ["email"]),
    ),
    # A notice came due for one person (planner/notices.py), such as the celebration of their first merged pull
    # request. owner: the person, whose console alone is told (owners.event_clause); kind and key: which notice.
    EventType(
        "user_notice_due",
        1,
        _object(
            {"owner": {"type": "string"}, "kind": {"type": "string"}, "key": {"type": "string"}},
            ["owner", "kind", "key"],
        ),
    ),
    # A person's own conversations changed. Nothing records one: the type stays for those already recorded.
    EventType(
        "chatroom_changed",
        1,
        {
            "type": "object",
            "properties": {
                "owner": {"type": "string", "minLength": 1},
                "revision": {"type": "integer", "minimum": 1},
            },
            "required": ["owner", "revision"],
            "additionalProperties": False,
        },
    ),
    # A user set or removed their own model provider key. The key itself is never in an event
    EventType("user_key_set", 1, _object({"provider": {"type": "string"}}, ["provider"])),
    EventType("user_key_removed", 1, _object({"provider": {"type": "string"}}, ["provider"])),
    # A user set or removed their own sign-in to a tracker. The token itself is never in an event
    EventType("user_tracker_set", 1, _object({"tracker": {"type": "string"}}, ["tracker"])),
    EventType("user_tracker_removed", 1, _object({"tracker": {"type": "string"}}, ["tracker"])),
    # What the planner's check of Muxxy's sign-in to a tracker found, when it differs from the check before
    # (trackers/accounts.py): who it signs in as, each thing the account can't do, each place not checked, and why a
    # check could not be made.
    EventType(
        "tracker_login_checked",
        1,
        _object(
            {
                "tracker": {"type": "string"},
                "account": {"type": ["object", "null"]},
                "missing": {"type": "array", "items": {"type": "string"}},
                "unchecked": {"type": "array", "items": {"type": "string"}},
                "failed": {"type": "string"},
            },
            ["tracker"],
        ),
    ),
    # An admin changed the email domains a user may be invited from
    EventType(
        "invite_domains_changed",
        1,
        _object(
            {
                "from": {"type": "array", "items": {"type": "string"}},
                "to": {"type": "array", "items": {"type": "string"}},
            },
            ["to"],
        ),
    ),
    # Configuration: every saved or rolled-back version, with the operator as actor
    EventType(
        "config_changed",
        1,
        _object(
            {
                "kind": {"type": "string"},
                "version": {"type": "integer"},
                "origin": {"type": "string"},
                "note": {"type": ["string", "null"]},
                "rolled_back_from": {"type": ["integer", "null"]},
            },
            ["kind", "version", "origin"],
        ),
    ),
    EventType(
        "model_catalog_changed",
        1,
        _object(
            {
                "service_version": {"type": "string"},
                "library_version": {"type": "string"},
                "from_service_version": {"type": ["string", "null"]},
            },
            ["service_version", "library_version", "from_service_version"],
        ),
    ),
    EventType(
        "model_standing_changed",
        1,
        _object(
            {
                "model": {"type": "string"},
                "standing": {"enum": ["deprecated", "overdue", "retired"]},
                "was": {"type": ["string", "null"]},
                "sunset_date": {"type": ["string", "null"]},
                "replacement": {"type": ["string", "null"]},
                "used_by": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            },
            ["model", "standing", "was", "sunset_date", "replacement", "used_by"],
        ),
    ),
    EventType(
        "issue_joined",
        1,
        _object(
            {"ref": {"type": "string"}, "goal_id": {"type": "string"}, "depends_on": {"type": "array"}},
            ["ref", "goal_id"],
        ),
    ),
    EventType(
        "issue_refused", 1, _object({"ref": {"type": "string"}, "reason": {"type": "string"}}, ["ref", "reason"])
    ),
    EventType("issue_closed", 1, _object({"ref": {"type": "string"}}, ["ref"])),
    # An issue sized before it became a task, with the model and its cost; and an operator's answer to one the
    # sweep held for its size or its gaps: run it anyway, or split it into the issues created
    EventType(
        "issue_sized",
        1,
        _object(
            {
                "ref": {"type": "string"},
                "goal_id": {"type": "string"},
                "size": {"type": "string", "enum": ["small", "medium", "large"]},
                "reasons": {"type": "array", "items": {"type": "string"}},
                "missing": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["acceptance_checks", "paths", "testable_outcome"]},
                },
                "split": {"type": "array", "items": {"type": "string"}},
                "model": {"type": "string"},
                "usd_cost": {"type": "string"},
            },
            ["ref", "goal_id", "size", "model", "usd_cost"],
        ),
    ),
    # A goal that asks nobody goes on without the issue (planner/aside.py).
    EventType(
        "issue_set_aside",
        1,
        _object(
            {"ref": {"type": "string"}, "goal_id": {"type": "string"}, "reason": {"type": "string"}},
            ["ref", "goal_id", "reason"],
        ),
    ),
    EventType(
        "issue_released",
        1,
        _object(
            {"ref": {"type": "string"}, "goal_id": {"type": "string"}, "held_reason": {"type": ["string", "null"]}},
            ["ref", "goal_id"],
        ),
    ),
    # An issue of a goal is held, or another thing holds it now: the kind of hold (supervisor/failures.py HOLDS), and
    # its cause when the hold records one (planner/plan_holds.py). `issue_released` says the hold is over.
    EventType(
        "issue_held",
        1,
        _object(
            {
                "ref": {"type": "string"},
                "goal_id": {"type": "string"},
                "held_kind": {"type": "string"},
                "held_cause": {"type": "string"},
            },
            ["ref", "goal_id", "held_kind"],
        ),
    ),
    # Nothing moved an open issue of a goal, and nobody was asked about it, for long enough to call it stuck, and why in
    # one sentence; Muxxy tried to plan it again itself for that, and whether a planning run started; and it is stuck no
    # longer (planner/stuck.py).
    EventType(
        "issue_stuck",
        1,
        _object(
            {"ref": {"type": "string"}, "goal_id": {"type": "string"}, "cause": {"type": "string"}},
            ["ref", "goal_id", "cause"],
        ),
    ),
    EventType(
        "issue_planned_again",
        1,
        _object(
            {"ref": {"type": "string"}, "goal_id": {"type": "string"}, "started": {"type": "boolean"}},
            ["ref", "goal_id", "started"],
        ),
    ),
    EventType(
        "issue_unstuck",
        1,
        _object({"ref": {"type": "string"}, "goal_id": {"type": "string"}}, ["ref", "goal_id"]),
    ),
    # A goal's closed issue was opened again, so the goal works on it again (planner/store.py reopen_link).
    EventType(
        "issue_reopened",
        1,
        _object({"ref": {"type": "string"}, "goal_id": {"type": "string"}}, ["ref", "goal_id"]),
    ),
    # A field that other parts of Muxxy act on changed, and none of the events that announce it was recorded: the table
    # and field, the row (an issue's ref, a goal's id or a task's id), the goal or the task it is about, and the event
    # types that should have said it. Nothing records one: the type stays registered.
    EventType(
        "change_found",
        1,
        _object(
            {
                "table": {"type": "string"},
                "field": {"type": "string"},
                "row": {"type": "string"},
                "goal_id": {"type": "string"},
                "task_id": {"type": "string"},
                "ref": {"type": "string"},
                "missing": {"type": "array", "items": {"type": "string"}},
            },
            ["table", "field", "row", "missing"],
        ),
    ),
    # What the goal's owner chose for issues in another status than their project asks for (planner/ready.py).
    EventType(
        "issue_statuses_chosen",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "included": {"type": "array", "items": {"type": "string"}},
                "left_out": {"type": "array", "items": {"type": "string"}},
            },
            ["goal_id", "included", "left_out"],
        ),
    ),
    EventType(
        "issue_split",
        1,
        _object(
            {
                "ref": {"type": "string"},
                "goal_id": {"type": "string"},
                "issues": {"type": "array", "items": {"type": "string"}},
            },
            ["ref", "goal_id", "issues"],
        ),
    ),
    # A person undid a split: the original took back its parts that were not done (planner/undo_split.py).
    EventType(
        "issue_split_undone",
        1,
        _object(
            {
                "ref": {"type": "string"},
                "goal_id": {"type": "string"},
                "taken_back": {"type": "array", "items": {"type": "string"}},
                "done": {"type": "array", "items": {"type": "string"}},
            },
            ["ref", "goal_id", "taken_back", "done"],
        ),
    ),
    # A split's part created without its original's parent, which the tracker refused (planner/split_issue.py).
    EventType(
        "issue_parent_refused",
        1,
        _object(
            {
                "ref": {"type": "string"},
                "parent": {"type": "string"},
                "from_ref": {"type": "string"},
                "goal_id": {"type": "string"},
                "action": {"type": "string"},
            },
            ["ref", "parent", "from_ref", "goal_id", "action"],
        ),
    ),
    # System health filed one of Muxxy's own defects as an issue, or linked it to the open issue that already holds
    # its signature (linked). by: the sysadmin who pressed File issue, or "automatic". model and usd_cost: the
    # health_check job's check the issue was made from (health/assess.py), empty and "0" for a link, or for an issue
    # a sysadmin opened again, which pay for none (docs/technical-design.md).
    EventType(
        "health_issue_filed",
        1,
        _object(
            {
                "signature": {"type": "string"},
                "ref": {"type": "string"},
                "by": {"type": "string"},
                "linked": {"type": "boolean"},
                "model": {"type": "string"},
                "usd_cost": {"type": "string"},
            },
            ["signature", "ref", "by"],
        ),
    ),
    # System health checked a problem's code before it filed the problem or opened its closed issue again
    # (health/assess.py), and kept the answer. verdict: bug, not_a_bug or unsure. model and usd_cost: the
    # health_check job's call.
    EventType(
        "health_problem_checked",
        1,
        _object(
            {
                "signature": {"type": "string"},
                "verdict": {"type": "string", "enum": ["bug", "not_a_bug", "unsure"]},
                "model": {"type": "string"},
                "usd_cost": {"type": "string"},
            },
            ["signature", "verdict"],
        ),
    ),
    # System health started a goal of its own on a filed problem's issue. by: the sysadmin who pressed Fix it, or
    # "auto_start" for a goal it started by itself. ref is the issue the goal holds. Nothing records one since the
    # Self-healing system goal took over its fixes: it stays registered for the events recorded before.
    EventType(
        "health_goal_started",
        1,
        _object(
            {
                "signature": {"type": "string"},
                "goal_id": {"type": "string"},
                "ref": {"type": "string"},
                "by": {"type": "string"},
            },
            ["signature", "goal_id", "ref", "by"],
        ),
    ),
    # A System health problem changed in a way Needs you reads. Its fix moved on (health/verifying.py): to fixing
    # when a goal took in its issue, or its issue's task was made, to fix merged when that task merged a pull
    # request, back to filed when the task ended with none or the goal let the issue go first, to verified 24 quiet
    # hours after the deploy that holds the merge, or to regressed and filed again when it came back. A sysadmin
    # dismissed it, undid a dismissal or set its kind (planner/health_api.py). A filing failed, an automatic pass
    # left it unfiled, or its issue was closed, opened again or found gone (health/filing.py). A sweep found it
    # applies again or no longer applies (health/store.py). state: the state it is in now, the same as from when only
    # something else changed. from: the state it left. goal_id: the goal that worked its issue, which keeps the
    # record to that goal's readers and the sysadmin (owners.py); left out for none.
    EventType(
        "health_problem_changed",
        1,
        _object(
            {
                "signature": {"type": "string"},
                "state": {"type": "string"},
                "from": {"type": "string"},
                "reason": {"type": "string"},
                "goal_id": {"type": "string"},
            },
            ["signature", "state", "from", "reason"],
        ),
    ),
    # What a feed of System health stored differs from what it had (health/feeds.py), so System health decides again.
    # feed: which one. A string, so that a new feed needs no new version of the event.
    EventType("health_evidence_changed", 1, _object({"feed": {"type": "string"}}, ["feed"])),
    # The planner filed an issue for an open security alert on a repo's code host (planner/security_alerts.py):
    # a code scanning or dependency alert of high or critical severity. ref is the issue.
    EventType(
        "security_alert_filed",
        1,
        _object(
            {
                "repo": {"type": "string"},
                "kind": {"type": "string", "enum": ["code_scanning", "dependency"]},
                "number": {"type": "integer"},
                "severity": {"type": "string"},
                "ref": {"type": "string"},
            },
            ["repo", "kind", "number", "ref"],
        ),
    ),
    # The planner started the one task that fixes a repo's failing base branch (planner/base_fix.py). ref is
    # the task's issue. The actor is the operator who pressed Fix it, or the planner for a goal that does not ask.
    EventType(
        "base_fix_started",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "repo": {"type": "string"},
                "commit": {"type": "string"},
                "ref": {"type": "string"},
            },
            ["goal_id", "repo", "ref"],
        ),
    ),
    # The issue that raises a repo's time limits that are too low, which the planner filed (planner/check_limits.py),
    # with the checks it names. The actor is the operator who pressed Raise the time limit.
    EventType(
        "check_limit_raise_started",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "repo": {"type": "string"},
                "ref": {"type": "string"},
                "checks": {"type": "array", "items": {"type": "string"}},
            },
            ["goal_id", "repo", "ref", "checks"],
        ),
    ),
    # The issue the planner filed for a merged pull request's follow-up findings (planner/follow_ups.py).
    EventType(
        "follow_ups_filed",
        1,
        _object(
            {
                "ref": {"type": "string"},
                "from_ref": {"type": "string"},
                "goal_id": {"type": "string"},
                "pr_url": {"type": "string"},
                "findings": {"type": "integer"},
            },
            ["ref", "from_ref", "goal_id", "findings"],
        ),
    ),
    # A merged pull request's follow-up findings raised again, added as a comment to the open follow-up issue that
    # already holds them (planner/follow_ups.py). Its own type: a reader that counts the issues Muxxy filed reads
    # follow_ups_filed alone, and one that lists every follow-up of a goal reads both.
    EventType(
        "follow_ups_added",
        1,
        _object(
            {
                "ref": {"type": "string"},
                "from_ref": {"type": "string"},
                "goal_id": {"type": "string"},
                "pr_url": {"type": "string"},
                "findings": {"type": "integer"},
            },
            ["ref", "from_ref", "goal_id", "pr_url", "findings"],
        ),
    ),
    EventType(
        "pull_request_commented",
        1,
        _object(
            {
                "path": {"type": "string"},
                "line": {"type": "integer"},
                "start_line": {"type": ["integer", "null"]},
                "body": {"type": "string"},
                "url": {"type": "string"},
            },
            ["path", "line", "body"],
        ),
    ),
    EventType(
        "operator_message",
        1,
        _object(
            {
                "message_id": {"type": "integer"},
                "text": {"type": "string"},
                "when": {"type": "string", "enum": ["next_turn", "after_stop", "stop"]},
            },
            ["message_id", "text", "when"],
        ),
    ),
    # An operator's question about a task between its runs, and Muxxy's answer from the task's record
    # (tasks/questions.py): the answer, the one model call and what it cost.
    EventType("task_question_asked", 1, _object({"question": {"type": "string"}}, ["question"])),
    EventType(
        "task_question_answered",
        1,
        _object(
            {
                "question": {"type": "string"},
                "answer": {"type": "string"},
                "in_record": {"type": "boolean"},
                "model": {"type": "string"},
                "usd_cost": {"type": "string"},
            },
            ["question", "answer", "model", "usd_cost"],
        ),
    ),
    EventType(
        "attempt_chosen",
        1,
        _object({"message_id": {"type": "integer"}, "attempt": {"type": "integer"}}, ["message_id", "attempt"]),
    ),
    EventType(
        "issue_added",
        1,
        _object({"ref": {"type": "string"}, "goal_id": {"type": "string"}}, ["ref", "goal_id"]),
    ),
    # The planner could not assign a goal's issue to the person the goal names, or its owner
    # (planner/assignees.py): the issue, the person, why, and what the operator can do.
    EventType(
        "issue_not_assigned",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "ref": {"type": "string"},
                "person": {"type": "string"},
                "reason": {"type": "string"},
                "todo": {"type": "string"},
            },
            ["goal_id", "ref", "person", "reason", "todo"],
        ),
    ),
    # The planner assigned a goal's issue (planner/assignees.py); it resolves the issue's issue_not_assigned.
    EventType(
        "issue_assigned",
        1,
        _object(
            {"goal_id": {"type": "string"}, "ref": {"type": "string"}, "person": {"type": "string"}},
            ["goal_id", "ref", "person"],
        ),
    ),
    # An issue the planner created for a goal that its tracker would not move to its project's pick-up status, and why.
    # Nothing records one since every issue Muxxy files goes through the issue builder, whose moves are recorded as
    # filed_issue_pickup: it stays registered for the events recorded before.
    EventType(
        "issue_not_ready",
        1,
        _object(
            {"goal_id": {"type": "string"}, "ref": {"type": "string"}, "reason": {"type": "string"}},
            ["goal_id", "ref", "reason"],
        ),
    ),
    # What became of an issue Muxxy filed and could not move to its project's pick-up status (planner/filings.py), the
    # retry list: state is refused, untried or unset while it waits, then ready, closed, or started once a task works
    # on it. Needs you lists the refused and untried ones: on the goal's page for an issue an open goal holds, and to a
    # sysadmin for the rest.
    EventType(
        "filed_issue_pickup",
        1,
        _object(
            {"ref": {"type": "string"}, "state": {"type": "string"}, "reason": {"type": "string"}},
            ["ref", "state", "reason"],
        ),
    ),
    # A feature goal's plan: a planning task asked for, a plan version saved, and the plan approved
    EventType(
        "plan_requested",
        1,
        _object(
            {"goal_id": {"type": "string"}, "task_id": {"type": "string"}, "note": {"type": ["string", "null"]}},
            ["goal_id", "task_id"],
        ),
    ),
    # The planner sorted a plan's gaps for fixes it could make itself (planner/suggestions.py): one model call.
    EventType(
        "plan_fixes_assessed",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "version": {"type": "integer"},
                "fixes": {"type": "integer"},
                "model": {"type": "string"},
                "usd_cost": {"type": "string"},
            },
            ["goal_id", "version", "fixes", "model", "usd_cost"],
        ),
    ),
    # The supervisor applied a remedy to a stuck task (supervisor/remedies): one try, with why, what it did and
    # what comes next in plain sentences. of is the most tries the remedy makes before asking; 0 for no limit.
    EventType(
        "remedy_applied",
        1,
        _object(
            {
                "situation": {"type": "string"},
                "remedy": {"type": "string"},
                "try": {"type": "integer"},
                "of": {"type": "integer"},
                "outcome": {"type": "string", "enum": ["started", "done", "failed"]},
                "because": {"type": "string"},
                "did": {"type": "string"},
                "next": {"type": "string"},
                "error": {"type": "string"},
            },
            ["situation", "remedy", "try", "of", "outcome", "because", "did", "next"],
        ),
    ),
    # v2 is what a run of checks again records (run_service/checks_again.py record): the same, with the checks it ran
    # again by name, which Repo health counts re-runs by (planner/repo_health.py). Its words come from a said.py kind,
    # and no reader parses them. The Task Manager's own remedies record v1.
    EventType(
        "remedy_applied",
        2,
        _object(
            {
                "situation": {"type": "string"},
                "remedy": {"type": "string"},
                "try": {"type": "integer"},
                "of": {"type": "integer"},
                "outcome": {"type": "string", "enum": ["started", "done", "failed"]},
                "because": {"type": "string"},
                "did": {"type": "string"},
                "next": {"type": "string"},
                "error": {"type": "string"},
                "checks": {"type": "array", "items": {"type": "string"}},
            },
            ["situation", "remedy", "try", "of", "outcome", "because", "did", "next", "checks"],
        ),
    ),
    # The supervisor had a model read a failure its rules could not sort (supervisor/diagnose.py): one call.
    EventType(
        "failure_diagnosed",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "kind": {"type": "string", "enum": ["transient", "permanent"]},
                "model": {"type": "string"},
                "usd_cost": {"type": "string"},
            },
            ["goal_id", "kind", "model", "usd_cost"],
        ),
    ),
    # A model drafted the parts of a held issue for an operator to edit before splitting it (planner/splits.py).
    EventType(
        "split_drafted",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "ref": {"type": "string"},
                "parts": {"type": "integer"},
                "model": {"type": "string"},
                "usd_cost": {"type": "string"},
            },
            ["goal_id", "ref", "parts", "model", "usd_cost"],
        ),
    ),
    # A model drafted what a goal's issue lacks, the parts its sizing marked, for an operator to edit and accept
    # (planner/fix_issue.py): one model call. parts names those drafted.
    EventType(
        "issue_fix_drafted",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "ref": {"type": "string"},
                "parts": {"type": "array", "items": {"type": "string"}},
                "model": {"type": "string"},
                "usd_cost": {"type": "string"},
            },
            ["goal_id", "ref", "parts", "model", "usd_cost"],
        ),
    ),
    # The planner gave a goal's tasks their short names (planner/naming.py): one model call. goal_id is empty
    # for tasks of no goal.
    EventType(
        "task_names_written",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "tasks": {"type": "integer"},
                "model": {"type": "string"},
                "usd_cost": {"type": "string"},
            },
            ["goal_id", "tasks", "model", "usd_cost"],
        ),
    ),
    # An operator accepted the planner's suggested fix, which became the plan's next version, or dismissed it.
    EventType(
        "plan_fix_accepted",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "for_version": {"type": "integer"},
                "version": {"type": "integer"},
                "drafts": {"type": "integer"},
            },
            ["goal_id", "for_version", "version"],
        ),
    ),
    EventType("plan_fix_dismissed", 1, _object({"goal_id": {"type": "string"}}, ["goal_id"])),
    # The planner took a step on a yolo goal's plan with nobody asked (planner/yolo.py): which button of the
    # plan's decision, on which version
    EventType(
        "plan_step_taken",
        1,
        _object(
            {"goal_id": {"type": "string"}, "action": {"type": "string"}, "version": {"type": "integer"}},
            ["goal_id", "action", "version"],
        ),
    ),
    # One of a repo's standing checks was run on a commit of its base branch, in the sandbox a task runs in
    # (run_service/base_checks.py). It runs once for a commit. output is the end of what it printed. goal_id
    # is the goal whose task ran it, when it has one.
    EventType(
        "base_check_ran",
        1,
        _object(
            {
                "repo": {"type": "string"},
                "commit": {"type": "string"},
                "command": {"type": "string"},
                "passed": {"type": "boolean"},
                "exit_code": {"type": "integer"},
                "output": {"type": "string"},
                "goal_id": {"type": "string"},
            },
            ["repo", "commit", "command", "passed"],
        ),
    ),
    # A person described a change to a goal (planner/goal_changes.py): saved on the goal, oldest first, and
    # taken in by a plan later. The actor is the person.
    EventType(
        "goal_change_asked",
        1,
        _object({"goal_id": {"type": "string"}, "text": {"type": "string"}}, ["goal_id", "text"]),
    ),
    # An operator said one of a plan version's open questions (gaps) is not a problem (planner/plan_api.py).
    # The gap leaves that version's gaps. The actor is the operator.
    EventType(
        "plan_gap_dismissed",
        1,
        _object(
            {"goal_id": {"type": "string"}, "version": {"type": "integer"}, "gap": {"type": "string"}},
            ["goal_id", "version", "gap"],
        ),
    ),
    # What a plan waits on outside it changed, with no new version (planner/plan_waits.py). asks: the issues its owner
    # is asked about now. settled: those it no longer waits on, or no longer asks about, by what Muxxy found. added: one
    # the actor added to the goal. without: one the actor starts the tasks without.
    EventType(
        "plan_waits_changed",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "version": {"type": "integer"},
                "asks": {"type": "array", "items": {"type": "string"}},
                "settled": {"type": "array", "items": {"type": "string"}},
                "added": {"type": "string"},
                "without": {"type": "string"},
            },
            ["goal_id", "version", "asks"],
        ),
    ),
    # An operator connected their own GitHub account to the console, or disconnected it (planner/github_api.py).
    # The actor is the operator. Never the token.
    EventType(
        "github_connected",
        1,
        _object({"login": {"type": "string"}, "scopes": {"type": "string"}}, ["login"]),
    ),
    EventType("github_disconnected", 1, _object({})),
    # A person connected an AI app, such as Claude Code, to Muxxy, the app was used for the first time, or the person
    # disconnected it (planner/connections_api.py). No later use is told. The actor is the person. app: the name the app
    # gave itself. Never a token.
    *(
        EventType(
            name, 1, _object({"app": {"type": "string"}, "connection": {"type": "string"}}, ["app", "connection"])
        )
        for name in ("app_connected", "app_first_used", "app_disconnected")
    ),
    # New goal showed a person an open goal like the one they were writing, or the person said what it is. answer:
    # shown, opened, not_duplicate, same_work, different. No service writes it now, and the recorded ones stay readable.
    EventType(
        "goal_similarity_judged",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "score": {"type": "number"},
                "answer": {"type": "string"},
                "cutoff": {"type": "number"},
                "model": {"type": "string"},
                "new_goal_id": {"type": "string"},
            },
            ["goal_id", "score", "answer"],
        ),
    ),
    # An operator took a goal over: it uses their GitHub connection from now on (planner/acts_as_api.py). was:
    # the operator it acted as before, empty for the GitHub App.
    EventType(
        "goal_acts_as_changed",
        1,
        _object(
            {"goal_id": {"type": "string"}, "acts_as": {"type": "string"}, "was": {"type": "string"}},
            ["goal_id", "acts_as"],
        ),
    ),
    # A plan's adversarial review (planner/plan_review.py): a reviewer of another model family than the planner's
    # was started on a plan version, and its run ended with what it found. state: done, partial, failed, canceled.
    EventType(
        "plan_review_started",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "version": {"type": "integer"},
                "round": {"type": "integer"},
                "task_id": {"type": "string"},
                "reviewer": {"type": "string"},
            },
            ["goal_id", "version", "round", "task_id", "reviewer"],
        ),
    ),
    EventType(
        "plan_review_finished",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "version": {"type": "integer"},
                "round": {"type": "integer"},
                "state": {"type": "string"},
                "findings": {"type": "integer"},
                "blocking": {"type": "integer"},
            },
            ["goal_id", "version", "round", "state", "findings", "blocking"],
        ),
    ),
    # A goal's document review (planner/document_review.py): a reviewer was started on a version of the document,
    # its text's hash, and its run ended with what it found. state: done, partial, failed, canceled.
    EventType(
        "document_review_started",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "version": {"type": "string"},
                "round": {"type": "integer"},
                "task_id": {"type": "string"},
                "reviewer": {"type": "string"},
            },
            ["goal_id", "version", "round", "task_id", "reviewer"],
        ),
    ),
    EventType(
        "document_review_finished",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "version": {"type": "string"},
                "round": {"type": "integer"},
                "state": {"type": "string"},
                "findings": {"type": "integer"},
                "blocking": {"type": "integer"},
            },
            ["goal_id", "version", "round", "state", "findings", "blocking"],
        ),
    ),
    # The goal's owner accepted its document as it is, with this many findings that block left open.
    EventType(
        "document_review_accepted",
        1,
        _object({"goal_id": {"type": "string"}, "open": {"type": "integer"}}, ["goal_id", "open"]),
    ),
    # A question of a goal's document review was answered (planner/document_questions.py): by a person, or by Muxxy on a
    # YOLO goal. option: which of the answers it offered, from 1, or null for the person's own words, which the review's
    # row keeps.
    EventType(
        "document_question_answered",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "finding_id": {"type": "string"},
                "option": {"type": ["integer", "null"]},
                "answered_by": {"type": "string", "enum": ["person", "muxxy"]},
            },
            ["goal_id", "finding_id", "option", "answered_by"],
        ),
    ),
    # The fix issue Muxxy filed for a review of a goal's document that left a fix, and its task
    # (planner/document_improve.py), and how that fix ended: landed (its pull request merged) or ended (its pull
    # request closed, or its task failed or was canceled), with why.
    EventType(
        "document_fix_filed",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "round": {"type": "integer"},
                "version": {"type": "string"},
                "ref": {"type": "string"},
                "task_id": {"type": "string"},
            },
            ["goal_id", "round", "version", "ref", "task_id"],
        ),
    ),
    EventType(
        "document_fix_ended",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "round": {"type": "integer"},
                "version": {"type": "string"},
                "state": {"type": "string"},
                "why": {"type": "string"},
            },
            ["goal_id", "round", "version", "state", "why"],
        ),
    ),
    # A goal moved from one stage of its type to the next (planner/goal_types.py advance).
    EventType(
        "goal_stage_moved",
        1,
        _object(
            {"goal_id": {"type": "string"}, "from": {"type": "string"}, "to": {"type": "string"}},
            ["goal_id", "from", "to"],
        ),
    ),
    # The version that also records a goal that ended at the stage it stops after: `to` is that stage, which it may
    # have moved to from the one before, and `ending` how the stage ended (goal_types.REVIEW_ENDINGS). A move has none.
    EventType(
        "goal_stage_moved",
        2,
        _object(
            {
                "goal_id": {"type": "string"},
                "from": {"type": "string"},
                "to": {"type": "string"},
                "ending": {"type": ["string", "null"]},
            },
            ["goal_id", "from", "to"],
        ),
    ),
    # An operator settled findings of a plan's review: dismissed them, or sent the planner back for them.
    EventType(
        "plan_findings_settled",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "findings": {"type": "array", "items": {"type": "string"}},
                "how": {"type": "string", "enum": ["dismissed", "sent_back"]},
            },
            ["goal_id", "findings", "how"],
        ),
    ),
    EventType(
        "plan_saved",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "version": {"type": "integer"},
                "source": {"type": "string", "enum": ["planned", "edited"]},
                "drafts": {"type": "integer"},
                "invalid": {"type": "array", "items": {"type": "string"}},
            },
            ["goal_id", "version", "source", "drafts"],
        ),
    ),
    # An approval of a goal's plan began creating its tasks, and one that stopped before it finished. The plan of one
    # that created them all is plan_approved. Both tell a page showing the goal to read it again.
    EventType("plan_approval_started", 1, _object({"goal_id": {"type": "string"}}, ["goal_id"])),
    EventType(
        "plan_approval_stopped",
        1,
        _object({"goal_id": {"type": "string"}, "reason": {"type": "string"}}, ["goal_id", "reason"]),
    ),
    EventType(
        "plan_approved",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "version": {"type": "integer"},
                "issues": {"type": "array", "items": {"type": "string"}},
            },
            ["goal_id", "version", "issues"],
        ),
    ),
    EventType(
        "issue_dropped",
        1,
        _object({"ref": {"type": "string"}, "goal_id": {"type": "string"}}, ["ref", "goal_id"]),
    ),
    EventType("task_unblocked", 1, _object({"ref": {"type": "string"}}, ["ref"])),
    # Meta-harness scheduler
    EventType(
        "task_admitted",
        1,
        _object({"repo": {"type": "string"}, "areas": {"type": "array", "items": {"type": "string"}}}, ["repo"]),
    ),
    EventType("task_held", 1, _object({"reason": {"type": "string"}}, ["reason"])),
    # A run asked for its task sandbox's slot, and was given it or waits for it (scheduler/service.py). Its ids are in the
    # payload, so the event is no line of a task's own log.
    EventType(
        "sandbox_slot_asked",
        1,
        _object({"run_id": {"type": "string"}, "waits": {"type": "boolean"}}, ["run_id", "waits"]),
        "short",
    ),
    # A place on a server is free again: a run gave its slot back or gave it up, or a look found room on a server.
    # server: its name (run_service/sandbox.py), null for a run that waited for a slot and no longer does.
    EventType("sandbox_slot_freed", 1, _object({"server": {"type": ["string", "null"]}}, ["server"]), "short"),
    # Which runs hold a slot, which wait for one, how many tasks are in flight, or the most sandboxes at once changed
    # (scheduler/slots.py InUse). The minute's demand was saved just before.
    EventType(
        "sandboxes_changed",
        1,
        _object(
            {
                "alive": {"type": "integer"},
                "waiting": {"type": "integer"},
                "in_flight": {"type": "integer"},
                "slots": {"type": ["integer", "null"]},
            },
            ["alive", "waiting", "in_flight", "slots"],
        ),
        "short",
    ),
    # A goal's run was recorded, so the goal holds no more of its budget for it (run_service/goal_grants.py).
    EventType("goal_grant_returned", 1, _object({"goal_id": {"type": "string"}}, ["goal_id"]), "short"),
    # The workflow of a running task held for an answer wrote the task again: it took the answer, so the task waits no
    # more, or waits for what is short now. waiting_on: what it waits for, empty for nothing.
    EventType("task_wait_changed", 1, _object({"waiting_on": {"type": "string"}}, ["waiting_on"]), "short"),
    # What Muxxy does with a goal's ended planning run before it saves the plan moved on (planner/planning.py step):
    # reading, sizing (sized of `of` tasks so far) or writing.
    EventType(
        "plan_collecting",
        1,
        _object(
            {
                "goal_id": {"type": "string"},
                "step": {"type": "string"},
                "sized": {"type": "integer"},
                "of": {"type": "integer"},
            },
            ["goal_id", "step"],
        ),
        "short",
    ),
    # An approval of a goal's plan is over: its tasks exist, and the goal went on. One that stopped is
    # plan_approval_stopped.
    EventType("plan_approval_finished", 1, _object({"goal_id": {"type": "string"}}, ["goal_id"])),
    # How Muxxy itself is doing changed, as anyone may read it (planner/muxxy_health.py). It reaches every console, so
    # it says which part and nothing of what that part says.
    EventType("muxxy_health_changed", 1, _object({"part": {"type": "string"}}, ["part"]), "short"),
    EventType(
        "kill_switch_changed",
        1,
        _object({"engaged": {"type": "boolean"}, "reason": {"type": ["string", "null"]}}, ["engaged"]),
    ),
    # The harness server Run API event stream, as the run activity's Wait step reads it. The payload is
    # the harness server event's data; seq is its event id.
    *[
        EventType(name, 1, _object({}), retention)
        for name, retention in (
            ("turn_started", "short"),
            ("model_call", "long"),
            ("tool_call", "short"),
            ("tool_result", "short"),
            ("file_changed", "short"),
            ("tests_run", "long"),
            ("guardrail_blocked", "long"),
            ("review_submitted", "long"),
            ("plan_updated", "short"),
            ("issue_drafted", "long"),
            # A planning run's decision on an issue its goal already had, and its summary of the plan.
            ("issue_planned", "long"),
            ("plan_summarized", "long"),
            ("operator_message_delivered", "long"),
            ("compacted", "short"),
            ("model_text", "short"),
            ("turn_finished", "short"),
            ("run_finished", "long"),
        )
    ],
    # v2 of a planning run's decision on an issue: a kept issue may also carry the acceptance checks (commands) and
    # the paths the run worked out for it (planner/plans.py clean_item). v1 stays for events already stored.
    EventType(
        "issue_planned",
        2,
        _object(
            {
                "ref": {"type": "string"},
                "decision": {"type": "string"},
                "reason": {"type": "string"},
                "checks": {"type": "array", "items": {"type": "string"}},
                "paths": {"type": "array", "items": {"type": "string"}},
            }
        ),
    ),
]

# The harness server Run API event types the run activity forwards to the event service.
HARNESS_EVENT_TYPES = frozenset(
    {
        "turn_started",
        "model_call",
        "tool_call",
        "tool_result",
        "file_changed",
        "tests_run",
        "guardrail_blocked",
        "review_submitted",
        "plan_updated",
        "issue_drafted",
        "issue_planned",
        "plan_summarized",
        "operator_message_delivered",
        "compacted",
        "model_text",
        "turn_finished",
        "run_finished",
    }
)


def by_key() -> dict[tuple[str, int], EventType]:
    return {(t.name, t.schema_version): t for t in REGISTRY}


# What each event type changes of what a page shows, declared in code: the kinds in CHANGED, or nothing. This is
# the one place that says it. The event service sends the kinds with each event to a stream that asks for what
# changed (`/v1/events/tail?shown=true`), and a reader acts on them and keeps no list of types of its own.
#
# A type names a kind when a route a page reads answers differently once the event is recorded: the route reads
# events of that type, or the code that sends the event has just written what the route reads. A type read only
# as a line of a task's own run log names none: that log is a stream of its own on the task's page. Neither does
# a type whose only effect on a page is the answer to the request that sent it, or a cost counted at the next
# harvest. tests/events/test_changes.py holds the declarations.
CHANGES: dict[str, tuple[str, ...]] = {
    "approval_ended": ("task", "needs"),
    "approval_given": ("task", "needs"),
    "approval_review_asked": ("task", "needs"),
    "approval_sent_back": ("task", "needs"),
    "approval_waits": ("task", "needs"),
    "attempt_chosen": ("task",),
    # A run's end: the task's row carries its run times (tasks/run_times.py), and its cost is the task's spend.
    "attempt_finished": ("task", "spend"),
    "base_brought_in": ("task",),
    "base_check_ran": ("repo",),
    "base_fix_started": ("repo", "needs"),
    "budget_decision": ("task", "needs"),
    "budget_hold": ("task", "needs"),
    # Whichever of the three the row found is: a goal, one of its issues, or a task.
    "change_found": ("goal", "task", "issue", "needs"),
    "chatroom_changed": (),
    "check_limit_raise_started": ("repo", "needs"),
    "compacted": (),
    "config_changed": ("config",),
    "model_catalog_changed": ("config", "needs"),
    "model_standing_changed": ("needs",),
    "debug_ping": (),
    "failure_diagnosed": (),
    "file_changed": (),
    "finding_dismissed": ("task",),
    "finding_resolved": ("task",),
    "finding_worded": ("task",),
    # Each names the goal whose findings the follow-up holds, and a goal's follow-ups are part of what its page
    # shows (docs/technical-design.md, "What's left"). A sweep marks a goal met before it files its last pull
    # request's follow-ups, so one can arrive after the page last read the goal.
    "filed_issue_pickup": ("issue", "needs"),
    "follow_ups_added": ("goal",),
    "follow_ups_filed": ("goal",),
    "app_connected": ("account",),
    "app_disconnected": ("account",),
    "app_first_used": ("account",),
    "github_connected": ("account", "needs"),
    "github_disconnected": ("account", "needs"),
    # Whose GitHub connection a goal acts as decides whether it asks for a missing permission (actions.for_scopes).
    "goal_acts_as_changed": ("goal", "needs"),
    "goal_budget_reached": ("goal", "needs"),
    # A pause or a resume changes what every task and issue of the goal shows (shown.py), not the goal alone.
    "goal_changed": ("goal", "task", "issue", "needs"),
    "goal_created": ("goal", "needs"),
    "goal_drafted": (),
    "goal_grant_returned": (),
    "goal_met": ("goal", "needs"),
    "goal_similarity_judged": (),
    # Each of a goal's needs names it by its title.
    "goal_titled": ("goal", "needs"),
    "goal_update_written": ("goal",),
    # A goal that stopped watching is no longer offered Stop watching beside its budget's raise (actions.asks).
    "goal_watch_set": ("goal", "needs"),
    "guardrail_blocked": (),
    # No page reads evidence: a decision it changes is a health_problem_changed.
    "health_evidence_changed": (),
    "health_goal_started": ("health", "needs"),
    "health_issue_filed": ("health", "needs"),
    "health_problem_changed": ("health", "needs"),
    # An unsure answer is asked about in Needs you (planner/actions.for_health).
    "health_problem_checked": ("health", "needs"),
    "invite_domains_changed": ("users",),
    "invite_email_changed": ("users",),
    "issue_added": ("issue", "needs"),
    "issue_assigned": ("issue",),
    "issue_closed": ("issue", "needs"),
    "issue_drafted": (),
    "issue_dropped": ("issue", "needs"),
    "issue_fix_drafted": (),
    "issue_held": ("issue", "needs"),
    "issue_joined": ("issue", "needs"),
    "issue_not_assigned": ("issue",),
    "issue_not_ready": ("issue", "needs"),
    "issue_parent_refused": (),
    "issue_planned": (),
    "issue_planned_again": ("issue", "needs"),
    "issue_refused": ("issue", "needs"),
    "issue_released": ("issue", "needs"),
    "issue_reopened": ("issue", "needs"),
    "issue_set_aside": ("issue", "needs"),
    "issue_sized": ("issue", "needs"),
    "issue_split": ("issue", "needs"),
    "issue_split_undone": ("issue", "needs"),
    "issue_statuses_chosen": ("issue", "needs"),
    "issue_stuck": ("issue", "needs"),
    "issue_unstuck": ("issue", "needs"),
    "kill_switch_changed": ("config",),
    "merge_checks": ("repo",),
    "merged_on_approval": ("task",),
    "model_call": (),
    "model_text": (),
    "muxxy_health_changed": ("muxxy_health",),
    "narrative_written": ("report",),
    "needs_changed": ("needs",),
    "next_steps_written": ("goal",),
    "operator_message": ("task",),
    "operator_message_delivered": (),
    "operator_review_claimed": ("task", "needs"),
    "operator_review_released": ("task", "needs"),
    "operator_review_submitted": ("task", "needs"),
    "outside_observed": ("outside", "needs"),
    "overview_question_answered": (),
    "overview_report_written": ("report",),
    "plan_approval_finished": ("plan", "goal", "needs"),
    "plan_approval_started": ("plan", "needs"),
    "plan_approval_stopped": ("plan", "needs"),
    "plan_approved": ("plan", "goal", "needs"),
    "plan_collecting": ("plan",),
    "plan_findings_settled": ("plan", "needs"),
    "plan_fix_accepted": ("plan", "needs"),
    "plan_fix_dismissed": ("plan", "needs"),
    "plan_fixes_assessed": ("plan", "needs"),
    "goal_change_asked": ("goal",),
    # A goal's document review: the goal's page shows its findings, and a finding that blocks is a need.
    "document_review_started": ("goal", "needs"),
    "document_review_finished": ("goal", "needs"),
    "document_review_accepted": ("goal", "needs"),
    "document_question_answered": ("goal", "needs"),
    "goal_stage_moved": ("goal", "needs"),
    # The fix of a goal's document: its issue's card shows on the goal's board, and a fix that ended is a need.
    "document_fix_filed": ("goal", "task", "needs"),
    "document_fix_ended": ("goal", "task", "needs"),
    "plan_gap_dismissed": ("plan", "needs"),
    "plan_requested": ("plan", "needs"),
    "plan_review_finished": ("plan", "needs"),
    "plan_review_started": ("plan", "needs"),
    "plan_saved": ("plan", "goal", "needs"),
    "plan_step_taken": ("plan",),
    "plan_summarized": (),
    "plan_updated": ("plan", "needs"),
    "plan_waits_changed": ("plan", "goal", "needs"),
    "provenance_added": (),
    "public_page_changed": ("config",),
    "pull_request_checks": ("task",),
    "pull_request_checks_restarted": ("task",),
    "pull_request_closed": ("task", "issue"),
    "pull_request_commented": ("task",),
    "pull_request_created": ("task",),
    "pull_request_merged": ("task", "issue", "needs"),
    "pull_request_opened": ("task", "issue"),
    "pull_request_reviewed": ("task",),
    "pull_request_summary": ("task", "issue"),
    "remedy_applied": ("task", "needs"),
    "repo_decision_changed": (),
    "review_hold": ("task", "needs"),
    "review_proceeded": ("task", "needs"),
    "review_submitted": ("task",),
    "run_finished": ("spend",),
    "run_guidance": (),
    "guidance_write_asked": (),
    # A run's start: the task's row carries its run times (tasks/run_times.py).
    "run_prompt": ("task",),
    "run_moved": ("task",),
    "run_provenance": (),
    "run_service_lost": ("task", "needs"),
    "sandbox_slot_asked": (),
    "sandbox_slot_freed": (),
    "sandbox_wait": ("task",),
    "sandboxes_changed": ("sandboxes",),
    "security_alert_filed": (),
    "security_reviewed": ("task",),
    "deploy_window": ("health",),
    "health_edge_minute": (),
    "health_edge_coverage": (),
    # A need for a server goes once it is there (actions.for_servers), and every sysadmin's Inbox tells of a server
    # Muxxy added or removed by itself (planner/informs.py).
    "machine_size_changed": ("config", "needs"),
    "vm_size_planned": ("config", "needs"),
    "server_state_changed": ("config",),
    "service_problem": ("health", "needs"),
    problem.INTERVAL: (),
    # The planner sends its report again when the tracker's lists turn System health off or on, which the Health
    # page and System health's needs read (health/settings.py current).
    "settings_checked": ("needs", "health"),
    "shipped_version": (),
    "split_drafted": ("issue",),
    "task_admitted": (),
    "task_cancel_requested": ("task",),
    "task_created": ("task", "issue"),
    "task_driven": ("task", "needs"),
    "task_held": ("task", "needs"),
    # A task's need names it by its short name (actions._title).
    "task_names_written": ("task", "needs"),
    "task_question_answered": ("task",),
    "task_question_asked": ("task",),
    "task_recovered": ("task", "needs"),
    "task_restarted": ("task", "needs"),
    "task_retried": ("task", "needs"),
    "task_routed": (),
    "task_standing": ("task", "needs"),
    "task_status_changed": ("task", "issue", "needs"),
    "task_impact_changed": (),
    "task_stop_changed": ("task", "needs"),
    # Every sysadmin's Inbox tells of one in another user's goal. Its owner's pages read the standing.
    "task_stopped": ("needs",),
    "task_unblocked": ("task",),
    "task_wait_changed": ("task", "needs"),
    "tests_run": (),
    "post_withheld": (),
    "tool_call": (),
    "tool_result": (),
    "trust_change_marked_reverted": ("users",),
    "trust_entry_added": ("users",),
    # What the dev may approve moves with their level, and so do their needs.
    "trust_level_changed": ("account", "needs"),
    "trust_mark_removed": ("users",),
    "trust_started_over": ("users",),
    "turn_finished": (),
    "turn_started": (),
    "user_activity_changed": ("user_activity",),
    "user_deprovisioned": ("users", "needs"),
    # A first sign-in shows on the Users page and in every sysadmin's Inbox (planner/informs.py).
    "user_first_sign_in": ("users", "needs"),
    "user_invite_sent": ("users", "needs"),
    "user_invited": ("users",),
    "user_key_removed": ("account", "needs", "config"),
    "user_key_set": ("account", "needs", "config"),
    # The person's notices due, which the console reads to celebrate a milestone (planner/notices.py).
    "user_notice_due": ("notices",),
    "user_role_changed": ("users",),
    "user_settings_changed": ("account", "needs"),
    "user_tracker_removed": ("account",),
    # The Issue trackers configuration shows what the check found (GET /v1/trackers, `login`).
    "tracker_login_checked": ("config",),
    "user_tracker_set": ("account",),
    "workflow_change_approved": ("task", "needs"),
    "workflow_change_held": ("task", "needs"),
    "writing_checked": ("spend",),
}

# The events that are a win: a goal met, a pull request merged, and a merged change live, once its repo's deploy job has
# passed. Each has the field of its payload that must be true for it to be one, or "" when it always is. The event
# service says so on each line it sends to a stream of what changed (store.changed), and the console's logo changes its
# camouflage at each (console/src/components/Logo.tsx).
WINS = {"goal_met": "", "pull_request_merged": "", "merge_checks": "live"}
# The things a declaration may name: what a page's read shows.
CHANGED = (
    # The work: a task, a goal's issue, a goal, its plan, and what needs the operator.
    "task",
    "issue",
    "goal",
    "plan",
    "needs",
    # What a task's runs and the writing passes on its posts cost, and so what its goal has spent
    # (tasks/spend.py).
    "spend",
    # What Muxxy wrote for a reader about the work: the Overview's report, a narrative.
    "report",
    # A repo's base branch and its checks.
    "repo",
    # The signed-in person's own settings, keys and connections.
    "account",
    # The deployment's configuration, its switches, its size and its public pages.
    "config",
    # Which runs hold or wait for a task sandbox, on each server.
    "sandboxes",
    # Which systems outside Muxxy are down.
    "outside",
    # Who may sign in.
    "users",
    # The sysadmin's counts of work across accounts.
    "user_activity",
    # System health's problems and what it did about them.
    "health",
    # How Muxxy itself is doing, as anyone may read it: what the Task Manager could not check, and how many problems
    # Muxxy has.
    "muxxy_health",
    # What the console tells the signed-in person once: a celebration of a milestone, or a notice.
    "notices",
)
# The kinds every console shows, whoever owns the work. An event that names one reaches every stream that asks
# for what changed, which is sent no payload (owners.event_clause).
EVERYONES = ("config", "sandboxes", "outside", "muxxy_health")
# The kinds that are a person's own. An event that names one reaches the person who did it.
OWN = ("account",)


def naming(*kinds: str) -> list[str]:
    """The event types that change one of these kinds, or with no kind named, the types that change anything."""
    return sorted(name for name, changes in CHANGES.items() if (set(changes) & set(kinds) if kinds else changes))
