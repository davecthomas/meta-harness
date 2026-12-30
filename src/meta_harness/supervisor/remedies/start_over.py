"""The remedy that starts a task over on the current base, once, before an operator is asked.

A task parked at a pull request the base has left behind (it conflicts, and the fix runs did not resolve it),
or one whose review never came clean after its fix rounds, has one step left that needs no person: close the
pull request, delete its branch, and run the task fresh from the base as it is now. An operator's Start over
does the same, with one difference: what the task spent so far still counts against its spend limit, since
only a person decides to spend a task's limit twice. It is tried once per task and no more: the task policy's
`remedies.start_over` (0 turns it off), counted in the ledger.
"""

from meta_harness.config.kinds import remedy_tries
from meta_harness.run_service import routing
from meta_harness.supervisor import ledger
from meta_harness.supervisor.remedies.drive import Drive


class StartOver(Drive):
    id = "start_over"
    action = "restart"
    did = "closed its pull request and started it over from the current default branch"
    next = (
        "it runs fresh, with a new pull request; if its review does not pass either, the Task Manager takes the "
        "next step its goal allows"
    )

    def of(self, task: dict) -> int | None:
        return remedy_tries(routing.task_policy(), self.id)

    def tries(self, task: dict) -> int:
        return ledger.tries(task["id"], self.id)

    def counted(self, task: dict) -> bool:
        # A new attempt at the task, which counts its tries from nothing.
        return False
