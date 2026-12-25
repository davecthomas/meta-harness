"""Whose GitHub access a goal uses has one read rule, `acting.of` (src/meta_harness/acting.py). Code that read the
goal's stored `acts_as` by itself would use a Muxxy dev's own token on Muxxy's own repo, or a sysadmin's connection
for someone else, whatever the rule says."""

import re
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "src" / "meta_harness"

# A read of a goal's stored value: `goal["acts_as"]` or `goal.get("acts_as")`. Setting it is not a read.
STORED = re.compile(r"""\[\s*["']acts_as["']\s*\](?!\s*=[^=])|\.get\(\s*["']acts_as["']""")
# A read of whose access a piece of work names. The code that reads it, each with what it does with the name.
NAMED = re.compile(r"\.acts_as\b")
OF_THE_WORK = {
    "acting.py": "asks acting.for_repo before each call",
    "work.py": "keeps the name",
    "chatroom/notes.py": "refuses a worker handoff if the caller acts as a code host user",
    "code_hosts/base.py": "says in words whose access a call uses",
    "code_hosts/github.py": "asks acting.for_repo before each call and each token (GitHub._who)",
    "trackers/github.py": "asks acting.for_repo for each repo it searches",
    "planner/label_watch.py": "asks only whether the goal has an account to search as",
    "planner/branch_checks.py": "keeps each answer apart by whose access read it",
    "supervisor/loop.py": "asks acting.for_repo, and keeps what GitHub did not answer apart by whose access asked",
    "run_service/acting_interceptor.py": "says in words what it sets",
    "run_service/merge_as.py": "asks acting.for_repo whether an approver's merge is theirs already",
}


def _files(pattern: re.Pattern[str]) -> set[str]:
    return {
        str(path.relative_to(SOURCE))
        for path in SOURCE.rglob("*.py")
        if pattern.search(path.read_text(encoding="utf-8"))
    }


def test_only_the_read_rule_reads_whose_access_a_goal_recorded():
    assert _files(STORED) == {"acting.py"}, (
        "read whose GitHub access a goal uses with acting.of(goal), a task's with acting.of_task_row(task), and what a "
        "goal recorded with acting.stored(goal)"
    )


def test_every_file_that_reads_whose_access_a_piece_of_work_names_is_known():
    assert _files(NAMED) == set(OF_THE_WORK), (
        "whose access a call uses depends on the repo: ask acting.for_repo(identity, repo), and add the file here with "
        "what it does with the name"
    )


@pytest.mark.parametrize(
    ("line", "reads"),
    [
        ('who = goal.get("acts_as")', True),
        ("who = goal['acts_as']", True),
        ('if goal["acts_as"] == who:', True),
        ('goal["acts_as"] = who', False),
        ('{"acts_as": who}', False),
    ],
)
def test_the_guard_tells_a_read_from_a_write(line, reads):
    assert bool(STORED.search(line)) is reads
