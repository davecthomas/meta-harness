"""How a task counts toward its goal, by who has it: the table planner/goal_standing.py and planner/actions.py read.

A goal's standing itself is worked out in one place, planner/goal_standing.py, from its current tasks and its
needs, so the goal's banner and its list of needs never disagree.
"""

# How a task counts toward its goal's standing, by who has it (rules.OWNERS): moving without anyone's help, a
# person's, or waiting on an outside system. Every owner is here: tests/supervisor fails one that is not.
COUNTS_AS = {
    "workflow": "moving",
    "scheduler": "moving",
    "supervisor": "moving",
    "planner": "moving",
    "operator": "yours",
    "outside": "outside",
}
# Tasks that are finished for the goal's purposes, whoever has them.
FINISHED = ("closed", "canceled")
# Why a task ended when its goal was canceled: each such task's status carries it. The goal's end took the task with
# it, so nobody answered for the task's issue itself.
GOAL_CANCELED_REASON = "its goal was canceled"
