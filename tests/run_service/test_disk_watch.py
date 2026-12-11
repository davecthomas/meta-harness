# Created by the meta-harness in run t-801af3b5285d:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A run over its disk limit is stopped, its space is freed, and no other model is tried."""

import logging

import httpx
import pytest

from meta_harness import fallback
from meta_harness.run_service import disk_watch, sandbox, workflows
from meta_harness.supervisor import failures

GB = disk_watch.GB


class _Docker:
    """A fake for docker: answers `inspect --size` with the container's writable layer."""

    def __init__(self, layer: int) -> None:
        self.layer = layer

    async def __call__(self, *args: str, env=None):
        assert args[:2] == ("inspect", "--size")
        return 0, f"{self.layer}\n", ""


@pytest.fixture
def runs(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "RUNS_DIR", tmp_path)
    monkeypatch.setattr(sandbox, "SERVICE_WATCH_SECONDS", 0)
    monkeypatch.delenv("RUN_DISK_LIMIT_GB", raising=False)
    return tmp_path


def _fill(ref: str, run_id: str, workspace: int = 0) -> None:
    folder = sandbox.workspace_for(ref, run_id)
    folder.mkdir(parents=True)
    (folder / "big").write_bytes(b"x" * workspace)
    sandbox.reads_dir_for(ref, run_id).mkdir(parents=True)
    sandbox.git_dir_for(ref, run_id).mkdir(parents=True)


async def _watch(posted: list[str]) -> str:
    def harness(request: httpx.Request) -> httpx.Response:
        posted.append(request.url.path)
        return httpx.Response(200, json={"status": "CANCELED"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(harness), base_url="http://harness") as client:
        return await disk_watch.watch(client, "[run]", "t-1:run-1", "ref")


async def test_a_workspace_over_the_limit_stops_the_run(runs, monkeypatch):
    monkeypatch.setenv("RUN_DISK_LIMIT_GB", "1")
    monkeypatch.setattr(disk_watch, "GB", 1000)  # a small "GB" keeps the test's file small
    monkeypatch.setattr(sandbox, "_docker", _Docker(0))
    _fill("ref", "t-1:run-1", workspace=1500)
    posted: list[str] = []

    why = await _watch(posted)

    assert posted == ["/cancel"]
    assert "its files" in why and "limit of 1 GB" in why


async def test_a_container_over_the_limit_stops_the_run(runs, monkeypatch):
    monkeypatch.setattr(sandbox, "_docker", _Docker(11 * GB))
    _fill("ref", "t-1:run-1")
    posted: list[str] = []

    why = await _watch(posted)

    assert posted == ["/cancel"]
    assert "container" in why and "11.0 GB" in why and "limit of 10 GB" in why


async def test_a_failed_measurement_does_not_stop_the_run(runs, monkeypatch, caplog):
    _fill("ref", "t-1:run-1")
    looks = iter([sandbox.SandboxError("docker did not answer"), 11 * GB])

    async def layer(run_id: str) -> int:
        answer = next(looks)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(sandbox, "writable_layer", layer)
    posted: list[str] = []
    with caplog.at_level(logging.WARNING):
        why = await _watch(posted)

    assert "could not measure the disk" in caplog.text
    assert posted == ["/cancel"], "the run was stopped by the second look, not the failed one"
    assert "container" in why


async def test_a_run_under_the_limit_is_left_alone(runs, monkeypatch):
    files, layer = 1, 2
    assert disk_watch.over(files, layer, 10 * GB) == ""


def test_the_stop_frees_the_folders_and_keeps_the_log(runs):
    _fill("ref", "t-1:run-1", workspace=100)
    log = sandbox.log_path_for("ref", "t-1:run-1")
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("harness log")

    freed = disk_watch.free("ref", "t-1:run-1")

    assert freed >= 100
    assert not any(folder.exists() for folder in disk_watch.folders_of("ref", "t-1:run-1"))
    assert log.read_text() == "harness log"


def test_no_second_model_is_tried_and_the_task_says_what_to_do():
    assert failures.of_run(disk_watch.DISK_LIMIT, "", "").step == failures.FINAL
    assert workflows.ERROR_KINDS[disk_watch.DISK_LIMIT] == "run_disk_limit"


def test_a_bad_setting_falls_back_to_ten_gb(monkeypatch, caplog):
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setenv("RUN_DISK_LIMIT_GB", "lots")
    with caplog.at_level(logging.WARNING):
        assert disk_watch.limit_bytes() == 10 * GB
    assert "RUN_DISK_LIMIT_GB" in caplog.text
    monkeypatch.setenv("RUN_DISK_LIMIT_GB", "3")
    assert disk_watch.limit_bytes() == 3 * GB
