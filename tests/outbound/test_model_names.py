"""Text for people names a model alone, never with its harness profile.

Nobody outside Configuration knows what a harness profile is. So a pull request's description, a provenance line, a
commit, a review, a file header and a sentence name the model through `display.model_name`:
tests/run_service/test_provenance.py and test_provenance_headers.py check each one. The records keep the pair,
harness:<profile>/<engine>:<model>: the event record, the database, a log line and what a tool reads.

The scans here fail a new offender outside src/meta_harness/config, whose words are the Configuration pages' own:

- a string that says a pair's form or "harness profile";
- an f-string that puts a candidate or a reviewer in its words without `display.model_name`.

The files that still do either are listed with how often and what reads them. Neither list grows, and no count in
one rises.
"""

import ast
import re
from collections import Counter

import pytest

from .test_fixed_strings import SRC, python_strings

# The strings' extraction reads the console's source too, so the console's check runs this file
# (tests/test_console_source_mark.py).
pytestmark = pytest.mark.console_source

# The Configuration pages' own words, and the one module that reads and writes a pair.
CONFIGURATION = "config/"
# A pair's form, or the name of what it pairs a model with. "meta-harness:" and "run_harness:" are neither.
SAYS = re.compile(r"(?<![\w-])harness:|\bharness profiles?\b", re.IGNORECASE)
# Each file whose words still say one, how often, and who reads them.
SAYS_IT = {
    # The Configuration tab's name on a System health card, which a sysadmin and a Muxxy dev read.
    "health/causes.py": 1,
    # What is wrong with a saved pair, which a sysadmin fixes in Configuration.
    "run_service/routing.py": 3,
    # The worker's error for an image the machine lacks, which a sysadmin fixes in Configuration.
    "run_service/sandbox.py": 1,
    # The operator's help at the command line for running one pair.
    "run_service/starter.py": 1,
}
# What holds a pair where an f-string reads it: a run's candidate, a reviewer, the label of the model that wrote or
# fixes the work, and a pair taken from the task policy.
HOLDS_A_PAIR = re.compile(r"\bcandidate\b|\breviewer\b|\b(?:author|wrote)\.label\b|^pair$|\bpinned\(")
NAMED_ALONE = "display.model_name("
# Each file whose f-strings still put a pair in their words, how often, and what reads them.
WRITES_IT = {
    # The operator's command line.
    "cli.py": 1,
    "run_service/starter.py": 1,
    "run_service/tasks.py": 1,
    # The worker's log, and a reviewer pair that cannot run, which the worker's log and the record keep.
    "run_service/activities.py": 2,
    "run_service/routing.py": 2,
    # The model column of a run's row.
    "run_service/task_activities.py": 2,
    # Why a run or a review ended, as the record keeps it: the cause's classifier reads it (supervisor/failures.py),
    # and said.py takes the pair out before a person reads it (INTERNALS).
    "run_service/resume_activities.py": 1,
    "run_service/workflows.py": 12,
}


def says(strings: list[tuple[str, int, str]]) -> Counter[str]:
    """How often each file's strings for people say a pair's form or "harness profile"."""
    return Counter(file.removeprefix("src/meta_harness/") for file, _, text in strings if SAYS.search(text))


def writes(source: str) -> list[str]:
    """Each part of an f-string in the source that holds a pair and is not named through display.model_name."""
    parts = [
        ast.unparse(part.value)
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.JoinedStr)
        for part in node.values
        if isinstance(part, ast.FormattedValue)
    ]
    return [part for part in parts if HOLDS_A_PAIR.search(part) and not part.startswith(NAMED_ALONE)]


def _outside_configuration(found: Counter[str]) -> dict[str, int]:
    return {file: count for file, count in sorted(found.items()) if not file.startswith(CONFIGURATION)}


def test_no_string_for_people_says_a_pair_or_a_harness_profile_outside_configuration():
    found = _outside_configuration(says(python_strings()))
    assert found == SAYS_IT, (
        "name the model alone with display.model_name, and say no harness profile. "
        "Lower a count in SAYS_IT when a file says it less often"
    )
    assert len(SAYS_IT) <= 4 and sum(SAYS_IT.values()) <= 6, "the list never grows"


def test_no_f_string_puts_a_pair_in_its_words_outside_configuration():
    found: Counter[str] = Counter()
    for path in sorted(SRC.rglob("*.py")):
        if "migrations" in path.parts:
            continue
        found[path.relative_to(SRC).as_posix()] += len(writes(path.read_text(encoding="utf-8")))
    found = Counter({file: count for file, count in found.items() if count})
    assert _outside_configuration(found) == WRITES_IT, (
        "write it as display.model_name(...), so a person reads the model alone. "
        "Lower a count in WRITES_IT when a file writes it less often"
    )
    assert len(WRITES_IT) <= 8 and sum(WRITES_IT.values()) <= 22, "the list never grows"


def test_the_scans_find_each_way_a_pair_reaches_a_persons_words():
    assert says(
        [
            ("src/meta_harness/a.py", 1, "It ran on harness:pi-lean/claude:claude-opus-5-6."),
            ("src/meta_harness/a.py", 2, "Its harness profile is not set up."),
            ("src/meta_harness/b.py", 1, "Open Harness profiles."),
            ("src/meta_harness/b.py", 2, "It ran on claude-opus-5-6."),
            ("src/meta_harness/c.py", 1, "run_harness: run 2 left no summary, under meta-harness:goal-7"),
        ]
    ) == {"a.py": 2, "b.py": 1}
    assert writes('f"Run {request.run_id} on {request.candidate}."') == ["request.candidate"]
    assert writes('f"by `{request.reviewer}`"') == ["request.reviewer"]
    assert writes('f"fix runs are on {loop.author.label}"') == ["loop.author.label"]
    assert writes('f"reviewer {pair} cannot run"') == ["pair"]
    assert writes('f"Run {request.run_id} on {display.model_name(request.candidate)}."') == []
    assert writes('f"{setting.label} goes up to {most}."') == [], "another thing's label holds no pair"
