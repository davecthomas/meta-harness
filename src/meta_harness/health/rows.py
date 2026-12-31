"""System Health tables whose rows follow a task's read rule."""


def by_task() -> tuple[str, ...]:
    return ("planner.health_repair_task", "planner.health_start")
