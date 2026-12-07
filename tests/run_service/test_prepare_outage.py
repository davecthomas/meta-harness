"""A code host that does not answer while a task reads its ticket is an outage, never a wrong setting."""

import asyncio

import pytest
from temporalio.exceptions import ApplicationError

from meta_harness.run_service import activities
from meta_harness import code_hosts
from meta_harness.run_service.shared import RunTaskInput
from meta_harness.supervisor import failures


def _raised(monkeypatch, err: code_hosts.CodeHostError) -> ApplicationError:
    async def read_ticket(ref: str):
        raise err

    monkeypatch.setattr(code_hosts.GitHub, "read_ticket", staticmethod(read_ticket))
    with pytest.raises(ApplicationError) as raised:
        asyncio.run(activities._prepare_repo_task(RunTaskInput(ticket="o/r#1"), None))
    return raised.value


def test_an_outage_is_the_code_hosts_error_and_reads_as_a_wait_on_it(monkeypatch):
    down = _raised(monkeypatch, code_hosts.CodeHostError("GitHub GET /repos/o/r/issues/1 answered 503: unavailable"))
    assert down.type == "CodeHostError" and not down.non_retryable
    read = failures.read(str(down), "run_code_host_error", {"cause": down.type})
    assert (read.kind, read.outside) == (failures.TRANSIENT, "github_api")


def test_a_refusal_for_good_is_still_a_setting(monkeypatch):
    gone = _raised(monkeypatch, code_hosts.CodeHostError("no such repo o/r", retryable=False, status=404))
    assert gone.type == "HarnessConfigError" and gone.non_retryable
