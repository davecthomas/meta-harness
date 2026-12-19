"""What a task is for, beside its type: its kind, set once when it is made (tasks.task.kind).

Muxxy makes three kinds of task that run apart from a goal's ordinary work, and each service that treats one
differently reads its kind and nothing else:

- PLAN_REVIEW: the review of a goal's plan (planner/plan_review.py, through review_run.start);
- DOCUMENT_REVIEW: the review of a goal's document (planner/document_review.py, through review_run.start);
- DOCUMENT_FIX: the fix of a goal's document in a pull request (planner/document_improve.py, through
  sweep.new_task).

The scheduler starts a reviewing goal's document review and fix (scheduler/admission.py), the Task Manager runs that
fix as an active goal's task (supervisor/loop.py), and the run service picks each one's prompt and holds a fix's merge
to its one file (run_service/activities.py, run_service/document_fix.py).

An ordinary task's kind is "". The task client sends a kind with every task it submits (TaskClient.create), the Task
API stores "" for a request that names none, and tasks migration 0025 stored the kind of each task made before kinds
were kept. The column takes no kind too, as a Task API from before this one stores for a request that names none: a
task with no kind is an ordinary one (`of`).
"""

from collections.abc import Mapping
from typing import Any

PLAN_REVIEW = "plan_review"
DOCUMENT_REVIEW = "document_review"
DOCUMENT_FIX = "document_fix"
KINDS = (PLAN_REVIEW, DOCUMENT_REVIEW, DOCUMENT_FIX)
# The kinds a goal reviewing its document runs while it holds every other task (scheduler/admission.py).
WHILE_REVIEWING = (DOCUMENT_REVIEW, DOCUMENT_FIX)


def of(task: Mapping[str, Any]) -> str:
    """The task's kind: one of KINDS, or "" for an ordinary task."""
    return str(task.get("kind") or "")
