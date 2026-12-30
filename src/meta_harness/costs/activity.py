# Created by the meta-harness in run t-23d14974fd3b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""What a cost's money did: the job Muxxy was doing, named as the AI models page names its jobs.

Most activities are a job's key (`config/ai_models.py` JOBS). The ones the page does not list as a job of its own
are here: a task's coding run, the review and fix of a goal's document, the router's classification, and the two jobs
Agent Chat had, whose past calls still count. A cost harvested before the column existed has no activity and counts as
Other.
"""

from meta_harness.config import ai_models
from meta_harness.tasks import kinds

CODING = "coding"
DOCUMENT_REVIEW = kinds.DOCUMENT_REVIEW
DOCUMENT_FIX = kinds.DOCUMENT_FIX
CLASSIFY = "classify"
OTHER = "Other"

# Names for the activities that are no job of the AI models page's list.
EXTRA = {
    CODING: "Write code",
    DOCUMENT_REVIEW: "Review a document",
    DOCUMENT_FIX: "Fix a document",
    CLASSIFY: "Classify a request",
    "chatroom": "Agent Chat",
    "decision": "Write an architecture decision",
}
NAMES = {**{job.key: job.name for job in ai_models.JOBS}, **EXTRA}

# The activity of each event that records a single model call.
OF_EVENT = {
    "goal_drafted": "write",
    "goal_titled": "write",
    "split_drafted": "write",
    "issue_fix_drafted": "write",
    "plan_fixes_assessed": "write",
    "issue_sized": "size",
    "goal_update_written": "report",
    "overview_report_written": "report",
    "overview_question_answered": "report",
    "narrative_written": "report",
    "next_steps_written": "report",
    "task_names_written": "report",
    "failure_diagnosed": "report",
    "writing_checked": "clean_up",
}
# What a call is counted as, or the gateway's records name it as, when that is not its job's key.
OF_WORKFLOW = {
    "speech": "talk",
    "embed": "similar_goals",
    "classifier": CLASSIFY,
    "router": CLASSIFY,
    "writing": "clean_up",
    "lessons": "write",
    "narratives": "report",
}


def of_run(task: dict | None, tier: str | None) -> str:
    """What a task's run did: reviewed a pull request, reviewed or fixed a document, reviewed a plan, planned,
    or else wrote code (a fix of a pull request is coding too)."""
    if tier == "review":
        return "pr_review"
    task_type = (task or {}).get("task_type")
    if task_type == "plan":
        return "plan"
    if task_type in (kinds.PLAN_REVIEW, DOCUMENT_REVIEW, DOCUMENT_FIX):
        return str(task_type)
    return CODING


def of_workflow(workflow: str) -> str:
    """The activity of a call by its purpose (ai.py), or by the workflow the gateway recorded it under. None for one
    that names no job."""
    found = OF_WORKFLOW.get(workflow, workflow)
    return found if found in NAMES else ""
