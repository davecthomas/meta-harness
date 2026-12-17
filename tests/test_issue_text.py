"""What an issue's text says: which of its acceptance checks are commands to run."""

from meta_harness import issue_text

BODY = (
    "Fix it.\n\n## Acceptance checks\n\n"
    "- `uv run pytest -q tests/approvals`\n"
    "- pnpm test -- run in the browser\n"
    "- Checked in Chrome before the merge\n"
)


def test_a_check_in_backticks_is_a_command():
    assert issue_text.is_command("`uv run pytest -q tests/approvals`")
    assert issue_text.is_command("`uv run pytest -q tests/planner/test_plan_review.py -k approve`")
    assert issue_text.is_command("`make test` passes")
    assert issue_text.is_command("  `./scripts/check.sh`  ")


def test_a_check_that_starts_with_a_known_runner_is_a_command():
    for check in (
        "uv run pytest -q",
        "npm test",
        "pnpm test -- run in the browser",
        "npx playwright test",
        "make",
        "pytest -q tests",
        "cargo test",
        "go test ./...",
    ):
        assert issue_text.is_command(check), check


def test_a_check_in_words_is_no_command():
    for check in (
        "Checked in Chrome before the merge",
        "The owner approves the change",
        "Make sure the page reads right on a phone",
        "Go to the settings page and look",
        "the tests pass",
        "",
    ):
        assert not issue_text.is_command(check), check


def test_the_checks_as_written_keep_their_backticks_and_acceptance_checks_drop_them():
    written = issue_text.checks_as_written(BODY)
    assert written == [
        "`uv run pytest -q tests/approvals`",
        "pnpm test -- run in the browser",
        "Checked in Chrome before the merge",
    ]
    assert issue_text.acceptance_checks(BODY) == [check.strip("`") for check in written]
    assert [issue_text.is_command(check) for check in written] == [True, True, False]


def test_checks_are_read_under_the_headings_people_use():
    assert issue_text.checks_as_written("## Tests\n\n- a\n- b\n") == ["a", "b"]
    assert issue_text.checks_as_written("### Acceptance criteria:\n- a\n") == ["a"]
    assert issue_text.checks_as_written("Why.\n\n## Done when\n\n- [ ] a\n") == ["a"]
    assert issue_text.checks_as_written("## Notes\n\n- a\n") == []


def test_an_issue_lacks_the_checks_or_the_paths_its_text_does_not_show():
    assert issue_text.lacking([], []) == ["acceptance_checks", "paths"]
    assert issue_text.lacking(["make test"], []) == ["paths"]
    assert issue_text.lacking([], ["src"]) == ["acceptance_checks"]
    assert issue_text.lacking(["make test"], ["src"]) == []


def test_the_written_checks_and_paths_read_back_as_written():
    body = "\n".join(
        [
            "Fix it.",
            "",
            issue_text.paths_line(["console/src", "src/meta_harness/planner"]),
            "",
            *issue_text.checks_section(["Each one passes.", "", *issue_text.check_items(["make test", "npm test"])]),
        ]
    )
    assert body == (
        "Fix it.\n\nPaths: console/src, src/meta_harness/planner\n\n"
        "## Acceptance checks\n\nEach one passes.\n\n- `make test`\n- `npm test`"
    )
    assert issue_text.issue_paths(body) == ["console/src", "src/meta_harness/planner"]
    assert issue_text.checks_as_written(body) == ["`make test`", "`npm test`"]
    assert all(issue_text.is_command(check) for check in issue_text.checks_as_written(body))
    assert issue_text.lacking(issue_text.acceptance_checks(body), issue_text.issue_paths(body)) == []
