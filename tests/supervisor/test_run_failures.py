# Created by the meta-harness in run t-4fc20f05bf0c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""of_run: one answer for a run's failure, and the module's imports stay standard-library for the workflow sandbox."""

import ast
import sys
from pathlib import Path

import pytest

from meta_harness.supervisor import failures


@pytest.mark.parametrize(
    ("error_type", "end_reason"),
    [
        ("TimeoutError", ""),
        ("WorkerShutdown", ""),
        ("SandboxUnavailable", ""),
        ("HarnessUnavailable", ""),
        ("GatewayUnavailable", ""),
        ("", "harness_error"),
        ("", "server_shutdown"),
    ],
)
def test_muxxy_failures_are_taken_up_again(error_type: str, end_reason: str) -> None:
    got = failures.of_run(error_type, end_reason, "x")
    assert (got.whose, got.step) == ("muxxy", "take_up_again")


def test_provider_failure_goes_to_the_next_candidate() -> None:
    got = failures.of_run("", "model_error", "ended FAILED (model_error)")
    assert (got.whose, got.step) == ("provider", "next_candidate")


@pytest.mark.parametrize("end_reason", ["max_turns", "cut_off", "spend_limit", "blocked", "needs_work", ""])
def test_work_failure_is_final_as_the_workflow_gives_it(end_reason: str) -> None:
    got = failures.of_run("", end_reason, "x")
    assert (got.whose, got.step) == ("work", "final")


def test_unknown_error_type_is_final() -> None:
    assert failures.of_run("CodeHostError", "", "clone failed").step == "final"


@pytest.mark.parametrize("error_type", ["ServiceLost", "ImageMissing"])
def test_a_run_the_same_sandbox_cannot_carry_starts_on_the_next_candidate_with_its_own(error_type: str) -> None:
    got = failures.of_run(error_type, "", "its database stopped, or its image is not here")
    assert (got.whose, got.step) == ("muxxy", "next_candidate")


@pytest.mark.parametrize(
    ("error_type", "end_reason", "step"),
    [
        ("TimeoutError", "", "next_candidate"),
        ("HarnessUnavailable", "", "next_candidate"),
        ("ServiceLost", "", "next_candidate"),
        ("ImageMissing", "", "next_candidate"),
        ("WorkerShutdown", "", "final"),
        ("CodeHostError", "", "final"),
        ("", "harness_error", "next_candidate"),
        ("", "model_error", "next_candidate"),
        ("", "max_turns", "final"),
        ("", "needs_work", "final"),
        ("", "", "final"),
    ],
)
def test_the_earlier_step_is_the_one_the_workflow_took_before_it_asked(error_type: str, end_reason: str, step: str):
    """A workflow from before patch run-failure-owner replays as it ran, so it must take the step it took then."""
    assert failures.earlier_step(error_type, end_reason) == step


def test_module_imports_only_the_standard_library() -> None:
    tree = ast.parse(Path(failures.__file__).read_text())
    names = {
        (node.module or "").split(".")[0] if isinstance(node, ast.ImportFrom) else alias.name.split(".")[0]
        for top in tree.body
        for node in ast.walk(top)
        if isinstance(node, ast.Import | ast.ImportFrom) and not isinstance(top, ast.FunctionDef)
        for alias in getattr(node, "names", [])[:1]
    }
    assert names <= set(sys.stdlib_module_names)
