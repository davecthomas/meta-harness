"""The jobs a commit's checks are, and which job waits on which, from the workflow files."""

import base64
from pathlib import Path

from meta_harness import kept
from meta_harness.code_hosts import check_flow
from meta_harness.code_hosts.base import CodeHostError
from meta_harness.code_hosts.check_flow import flows_from, workflow_jobs, workflow_texts

ROOT = Path(__file__).parents[1]
NAMES = [
    "which control plane checks this change needs",
    "control plane tests part (planner 1 of 2, runs and events)",
    "control plane tests part (planner 2 of 2)",
    "control plane tests part (the rest)",
    "control plane tests",
    "type errors this change adds",
    "what this change adds unchecked",
    "console web app part (types and unit tests 1 of 2)",
    "console web app part (unit tests 2 of 2 and build)",
    "console web app part (browser)",
    "console web app",
    "license/cla",
]


def test_a_workflow_file_names_which_check_is_which_job_and_which_job_waits():
    text = (ROOT / ".github/workflows/control-plane.yml").read_text()
    flows = flows_from([(".github/workflows/control-plane.yml", text)], NAMES)
    assert [flow["name"] for flow in flows] == ["control plane"]
    jobs = {job["id"]: job for job in flows[0]["jobs"]}
    assert jobs["test-parts"]["needs"] == ["scope"]
    assert jobs["test"]["needs"] == ["scope", "test-parts"]
    assert jobs["quality"]["needs"] == ["scope", "test-parts"]
    assert jobs["console"]["needs"] == ["scope", "console-parts"]
    assert set(jobs["test-parts"]["checks"]) == {
        "control plane tests part (planner 1 of 2, runs and events)",
        "control plane tests part (planner 2 of 2)",
        "control plane tests part (the rest)",
    }
    assert jobs["test"]["checks"] == ["control plane tests"]
    assert jobs["scope"]["checks"] == ["which control plane checks this change needs"]
    # A check that is no job of the workflow is not drawn as one.
    assert all("license/cla" not in job["checks"] for job in flows[0]["jobs"])


def test_a_part_is_not_claimed_by_the_job_that_gathers_the_parts_and_a_needs_of_one_name_is_kept():
    text = """
name: sample
jobs:
  gather:
    name: tests
    needs: parts
  parts:
    name: tests
    strategy:
      matrix:
        part: [one, two]
"""
    flows = flows_from([("sample.yml", text)], ["tests", "tests (one)", "tests (two)"])
    jobs = {job["id"]: job for job in flows[0]["jobs"]}
    assert jobs["gather"]["checks"] == ["tests"]
    assert jobs["gather"]["needs"] == ["parts"]
    assert set(jobs["parts"]["checks"]) == {"tests (one)", "tests (two)"}


def test_a_file_that_is_not_a_workflow_is_skipped():
    assert flows_from([("notes.yml", "just: text"), ("broken.yml", ": : :")], ["tests"]) == []


def _file(payload, ref="abc"):
    async def file(repo, path, at=""):
        assert repo == "o/r" and at == ref
        if path not in payload:
            raise CodeHostError("missing", status=404)
        return payload[path]

    return file


async def test_a_commits_workflow_files_are_read_and_a_missing_directory_is_kept_as_none():
    body = "name: sample\njobs:\n  test:\n    name: tests\n"
    encoded = {"type": "file", "encoding": "base64", "content": base64.b64encode(body.encode()).decode()}
    listing = [{"name": "sample.yml", "path": ".github/workflows/sample.yml", "type": "file"}]
    texts, keep = await workflow_texts(
        "o/r", "abc", _file({".github/workflows": listing, ".github/workflows/sample.yml": encoded})
    )
    assert keep is True
    assert texts == [(".github/workflows/sample.yml", body)]
    assert await workflow_texts("o/r", "abc", _file({})) == ([], True)
    assert await workflow_texts("o/r", "abc", _file({".github/workflows": []})) == ([], True)

    async def down(repo, path, ref=""):
        raise CodeHostError("GitHub did not answer")

    assert await workflow_texts("o/r", "abc", down) == ([], False)


async def test_a_workflow_file_that_could_not_be_read_is_left_out_and_not_kept():
    listing = [
        {"name": "ok.yml", "path": ".github/workflows/ok.yml", "type": "file"},
        {"name": "no.yml", "path": ".github/workflows/no.yml", "type": "file"},
    ]
    body = "name: sample\njobs:\n  test:\n    name: tests\n"
    encoded = {"type": "file", "encoding": "base64", "content": base64.b64encode(body.encode()).decode()}

    async def file(repo, path, at=""):
        assert repo == "o/r" and at == "abc"
        if path == ".github/workflows":
            return listing
        if path.endswith("ok.yml"):
            return encoded
        raise CodeHostError("GitHub did not answer", status=500)

    texts, keep = await workflow_texts("o/r", "abc", file)
    assert keep is False
    assert texts == [(".github/workflows/ok.yml", body)]


async def test_a_kept_read_parses_a_workflow_file_once(monkeypatch):
    body = "name: sample\njobs:\n  test:\n    name: tests\n"
    encoded = {"type": "file", "encoding": "base64", "content": base64.b64encode(body.encode()).decode()}
    listing = [{"name": "sample.yml", "path": ".github/workflows/sample.yml", "type": "file"}]
    loads = 0
    real = check_flow.yaml.safe_load

    def count(text):
        nonlocal loads
        loads += 1
        return real(text)

    monkeypatch.setattr(check_flow.yaml, "safe_load", count)
    answers = kept.Answers()

    async def read():
        return await answers.answer_async(
            ("workflows", "o/r", "abc"),
            "tester",
            lambda: workflow_jobs(
                "o/r", "abc", _file({".github/workflows": listing, ".github/workflows/sample.yml": encoded})
            ),
            seconds=600,
        )

    first = await read()
    assert await read() == first
    assert loads == 1
    assert check_flow.match(first, ["tests"])[0]["jobs"][0]["checks"] == ["tests"]
