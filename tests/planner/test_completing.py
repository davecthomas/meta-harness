"""Completing an issue (planner/completing.py): the drafting Fix with AI's routes use, without a model or a database.
Each section's text is pinned as it was written before the drafting moved out of the routes (planner/fix_issue.py).
A draft's model call goes to a fake HTTP Gateway."""

import itertools
import json
from typing import Any

import httpx
import pytest

from meta_harness import ai
from meta_harness.planner import completing
from meta_harness.planner.tracker import Issue, acceptance_checks, issue_paths
from meta_harness.trackers.base import with_section


def _issue(body: str = "") -> Issue:
    return Issue(
        ref="github:o/r#1",
        repo="o/r",
        number=1,
        title="t",
        body=body,
        labels=[],
        state="open",
        checks=acceptance_checks(body),
        paths=issue_paths(body),
    )


def test_the_shipped_fixing_settings_pass_their_check(monkeypatch):
    completing.check_settings()
    monkeypatch.setattr(completing, "settings", lambda: {"engine": "claude", "model": "", "body_chars": 1})
    with pytest.raises(RuntimeError, match="issue_fixing.model"):
        completing.check_settings()


def test_a_doubted_part_goes_under_its_own_heading():
    issue = Issue(ref="github:o/r#1", repo="o/r", number=1, title="t", body="", labels=[], state="open")
    issue.checks = ["make test"]
    assert completing.heading_for("acceptance_checks", issue) == "More acceptance checks"
    assert completing.heading_for("paths", issue) == "Paths"
    # A heading over a sentence is taken, though the issue lacks the part.
    assert completing.heading_for("paths", _issue("## Paths\n\nChange src/a.py.")) == "More paths"
    sized = {"missing": ["testable_outcome"], "doubts": [{"part": "acceptance_checks", "reason": "old parser"}]}
    assert completing.marked_parts(sized) == {"acceptance_checks": "old parser", "testable_outcome": ""}


def test_the_models_parts_are_written_as_they_were():
    checks = {
        "acceptance_checks": [
            "uv run pytest -q tests/planner/test_fix_issue.py",
            " `uv run ruff check .` ",
            "",
            "uv  run pytest -q tests/planner/test_fix_issue.py",
        ]
    }
    assert completing.draft_text("acceptance_checks", checks) == (
        "- `uv run pytest -q tests/planner/test_fix_issue.py`\n- `uv run ruff check .`"
    )
    paths = {"paths": ["src/sizing_card.py", " `docs` ", "", "src/sizing_card.py"]}
    assert completing.draft_text("paths", paths) == "Paths: src/sizing_card.py, docs"
    assert completing.draft_text("paths", {"paths": []}) == ""
    outcome = {"testable_outcome": " The card  shows\n the size. "}
    assert completing.draft_text("testable_outcome", outcome) == "The card shows the size."


def test_a_persons_parts_are_written_as_they_were_and_an_empty_one_is_refused():
    written = completing.section_text("acceptance_checks", "make test\n* make lint\n\n- `uv run pytest -q`\n")
    assert written == "- make test\n* make lint\n- `uv run pytest -q`"
    assert completing.section_text("paths", "src/a,\n docs, \nconsole/src") == "Paths: src/a, docs, console/src"
    assert completing.section_text("paths", " Paths: src/a, docs \n") == "Paths: src/a, docs"
    assert completing.section_text("testable_outcome", " The card shows the size. ") == "The card shows the size."
    with pytest.raises(ValueError, match="paths is empty"):
        completing.section_text("paths", " \n ")


def test_a_plan_adds_only_the_checks_and_paths_the_issue_does_not_hold():
    issue = _issue("Fix it.\n\nPaths: src/a\n\n## Acceptance checks\n\n- `make test`\n\nSee docs/guide.md.")
    checks = ["make test", "uv run pytest -q tests/a", " npm test "]
    paths = ["src/a", "docs/guide.md", "console/src"]

    adds = completing.plan_adds(issue, checks, paths)

    assert adds == {
        "acceptance_checks": "- `uv run pytest -q tests/a`\n- `npm test`",
        "paths": "Paths: docs/guide.md, console/src",
    }, "a sentence that names docs/guide.md is not a Paths: line"
    assert completing.plan_adds(issue, ["make test"], ["src/a"]) == {}, "what it holds is added once"
    assert list(completing.plan_adds(_issue(), [], ["src/b"])) == ["paths"]


def test_a_plan_adds_a_check_and_a_path_the_issue_names_only_in_a_sentence():
    issue = _issue("Change src/export.py and run make test.")

    adds = completing.plan_adds(issue, ["make test"], ["src/export.py"])

    assert adds == {"acceptance_checks": "- `make test`", "paths": "Paths: src/export.py"}


@pytest.mark.parametrize(
    ("body", "adds"),
    [
        ("## Acceptance checks\n\n- `make test` passes", {}),
        ("## Acceptance checks\n\n- Run `make test`", {}),
        ("## Acceptance checks\n\n- `make test`.", {}),
        ("Run `make test`.\n\n## Acceptance checks\n\n- `make lint`", {"acceptance_checks": "- `make test`"}),
    ],
    ids=["words after", "words before", "a full stop", "a sentence elsewhere"],
)
def test_a_plan_adds_no_check_that_one_of_the_issues_checks_names(body: str, adds: dict[str, str]) -> None:
    assert completing.plan_adds(_issue(body), ["make test"], []) == adds


@pytest.mark.parametrize("body", ["Do it.", "Paths: src/z\n\n## Tests\n\n- make lint"], ids=["lacks both", "has both"])
@pytest.mark.parametrize(
    ("checks", "paths"),
    [
        (["make test"], ["src/a.py"]),
        (["`uv  run pytest -q` "], ["./src/a/", "/src/b"]),
        (["echo `date` now"], ["src/a, src/b"]),
    ],
    ids=["plain", "spaces and slashes", "backticks and a comma"],
)
def test_a_plan_adds_nothing_to_an_issue_that_has_its_sections(body: str, checks: list[str], paths: list[str]) -> None:
    issue = _issue(body)
    adds = completing.plan_adds(issue, checks, paths)
    assert list(adds) == ["acceptance_checks", "paths"]
    for part, text in adds.items():
        body = with_section(body, completing.heading_for(part, issue), completing.section_text(part, text))

    assert completing.plan_adds(_issue(body), checks, paths) == {}


# Files of a repo, and an issue that names five of them in prose with no `Paths:` line, as a person writes one. It
# also names code that is no path, a file the repo does not have, and the `tests` and `console` folders as words.
TREE = [
    "Makefile",
    "console/src/components/ui.tsx",
    "console/src/features/goals/GoalBoard.tsx",
    "console/src/features/goals/GoalTable.tsx",
    "src/meta_harness/planner/board.py",
    "tests/planner/test_board.py",
]
NAMES_FIVE = """The columns: `GoalBoard` in `console/src/features/goals/GoalBoard.tsx`.

The table (console/src/features/goals/GoalTable.tsx) draws the Hide link with the shared `ScrollFold` in
`console/src/components/ui.tsx`. The console reads src/meta_harness/planner/board.py:120, and `GoalLanes` goes in
`console/src/features/goals/GoalLanes.tsx`.

## Acceptance checks

- `uv run pytest -q tests/planner/test_board.py`
- The tests pass.
"""
FIVE = [
    "console/src/features/goals/GoalBoard.tsx",
    "console/src/features/goals/GoalTable.tsx",
    "console/src/components/ui.tsx",
    "src/meta_harness/planner/board.py",
    "tests/planner/test_board.py",
]


class Gateway:
    """A fake HTTP Gateway: it answers a draft's model calls with ANSWERS in turn, the last one from then on, and keeps
    each request."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *answers: dict[str, Any]) -> None:
        monkeypatch.setenv("GATEWAY_URL", "http://gateway")
        monkeypatch.setenv("GATEWAY_API_KEY", "gw-key")
        self.answers = list(answers)
        self.seen: list[dict[str, Any]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(json.loads(request.content))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return httpx.Response(200, json={"data": answer, "finish_reason": "complete", "usd_cost": "0.0021"})

    async def draft(self, body: str, parts: dict[str, str], tree: list[str] | None) -> dict[str, str]:
        """The text drafted for each of PARTS of an issue that says BODY, in a repo that holds TREE."""
        drafts, _, _ = await completing.draft_fix(
            _issue(body), parts, [], [], transport=httpx.MockTransport(self.handle), tree=tree
        )
        return drafts


MIXES = [mix for count in range(1, 4) for mix in itertools.combinations(completing.PARTS, count)]


@pytest.mark.parametrize("parts", MIXES, ids="+".join)
def test_a_calls_schema_holds_the_parts_asked_for_and_never_says_to_leave_one_empty(parts: tuple[str, ...]) -> None:
    schema = completing.schema_for(parts)

    assert tuple(schema["properties"]) == parts and schema["required"] == list(parts)
    assert schema["additionalProperties"] is False
    assert "empty" not in json.dumps(schema).lower()


async def test_a_call_that_asks_for_paths_alone_sends_a_schema_of_paths_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = Gateway(monkeypatch, {"paths": ["src/meta_harness/planner/"]})

    drafts = await gateway.draft("Fix the board.", {"paths": ""}, TREE)

    assert drafts == {"paths": "Paths: src/meta_harness/planner"}
    [asked] = gateway.seen
    assert list(asked["response_schema"]["properties"]) == asked["response_schema"]["required"] == ["paths"]


@pytest.mark.parametrize("answered", [[], ["src/made_up.py"]], ids=["no path", "no path the repo has"])
async def test_an_issue_with_no_drafted_path_gets_the_ones_its_text_names_once_the_asks_run_out(
    monkeypatch: pytest.MonkeyPatch, answered: list[str]
) -> None:
    gateway = Gateway(monkeypatch, {"paths": answered, "testable_outcome": "The link shows."})

    drafts = await gateway.draft(NAMES_FIVE, {"paths": "", "testable_outcome": ""}, TREE)

    assert drafts == {"paths": f"Paths: {', '.join(FIVE)}", "testable_outcome": "The link shows."}
    assert len(gateway.seen) == ai.ASKS


async def test_a_path_the_model_gives_when_asked_again_is_kept_over_the_ones_the_text_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = Gateway(monkeypatch, {"paths": ["src/made_up.py"]}, {"paths": ["Makefile"]})

    assert await gateway.draft(NAMES_FIVE, {"paths": ""}, TREE) == {"paths": "Paths: Makefile"}
    assert NO_PATH_IN_REPO in gateway.seen[1]["prompt"] and len(gateway.seen) == 2


async def test_a_drafted_path_the_repo_has_is_kept_over_the_ones_the_text_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = Gateway(monkeypatch, {"paths": ["Makefile", "src/made_up.py"]})

    assert await gateway.draft(NAMES_FIVE, {"paths": ""}, TREE) == {"paths": "Paths: Makefile"}


@pytest.mark.parametrize(
    ("text", "named"),
    [
        (NAMES_FIVE, FIVE),
        ("Run the tests from the console, with the Makefile.", ["Makefile"]),
        ("See [the board](src/meta_harness/planner/board.py#L12), then ./Makefile.", [TREE[4], "Makefile"]),
        ("Everything under `tests/planner/`, and **tests/planner/test_board.py**.", ["tests/planner", TREE[5]]),
        ("Makefile, then Makefile again.", ["Makefile"]),
        ("The page https://example.com/tests/planner opens at /tests/planner.", []),
        ("", []),
    ],
    ids=["prose", "words", "link", "folder", "once", "address", "nothing"],
)
def test_the_tree_tells_the_paths_a_text_names_from_its_words(text: str, named: list[str]) -> None:
    assert completing.named_paths(text, TREE) == named


def test_a_text_gives_no_path_without_a_tree_and_no_more_than_the_most_an_issue_takes() -> None:
    many = [f"src/part_{number:02}.py" for number in range(completing.MAX_PATHS + 5)]

    assert completing.named_paths(" ".join(many), None) == []
    assert completing.named_paths(" ".join(many), many) == many[: completing.MAX_PATHS]


NO_PATH_IN_REPO = "The repo has none of the paths the model named."


@pytest.mark.parametrize(
    ("parts", "answer", "tree", "said"),
    [
        ({"paths": ""}, {"paths": [" "]}, TREE, "The model left the paths empty."),
        ({"paths": ""}, {"paths": []}, None, "The model left the paths empty."),
        ({"paths": ""}, {"paths": ["src/made_up.py"]}, TREE, NO_PATH_IN_REPO),
        (
            {"acceptance_checks": "", "paths": ""},
            {"acceptance_checks": [], "paths": []},
            TREE,
            "The model left the acceptance checks and paths empty.",
        ),
        (
            {"acceptance_checks": "", "paths": ""},
            {"acceptance_checks": [], "paths": ["src/made_up.py"]},
            TREE,
            f"The model left the acceptance checks empty. {NO_PATH_IN_REPO}",
        ),
        (
            {"paths": "", "testable_outcome": ""},
            {"paths": ["Makefile"], "testable_outcome": " "},
            TREE,
            "The model left the testable outcome empty.",
        ),
    ],
    ids=["no path", "no path, no tree", "no path the repo has", "two parts", "both", "the other part"],
)
async def test_a_failed_draft_says_what_the_model_left_out(
    monkeypatch: pytest.MonkeyPatch, parts: dict[str, str], answer: dict[str, Any], tree: list[str] | None, said: str
) -> None:
    gateway = Gateway(monkeypatch, answer)

    with pytest.raises(completing.FixError) as failed:
        await gateway.draft("Fix the board.", parts, tree)

    assert failed.value.what == said


async def test_doubted_paths_are_never_taken_from_the_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """The text of an issue whose paths are doubted names the very paths the doubt is about."""
    gateway = Gateway(monkeypatch, {"paths": []})

    with pytest.raises(completing.FixError, match="The model left the paths empty."):
        await gateway.draft(NAMES_FIVE, {"paths": "It names one file and changes two."}, TREE)
