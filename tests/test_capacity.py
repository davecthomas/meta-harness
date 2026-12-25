"""The rule that works out how many runs a machine holds (src/meta_harness/capacity.py)."""

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from meta_harness import capacity
from meta_harness.run_service import sandbox

ROOT = Path(__file__).resolve().parents[1]


def test_a_machine_holds_what_its_memory_leaves_after_the_services_less_one_for_smoke():
    # A 128 GB machine reports a little less in MemTotal: 16 for the services, then 13 runs at 6 GB and 2 GB,
    # one of them smoke.
    assert capacity.slots(125.3, 6) == 12
    # The n2-standard-48 it replaced reports about 188 GiB.
    assert capacity.slots(188.0, 6) == 20
    assert capacity.slots(16, 6) == 0
    assert capacity.slots(8, 6) == 0


def test_a_server_that_holds_only_task_sandboxes_keeps_less_and_no_place_for_smoke():
    # An e2-highmem-8 has 64 GB, and reports a little less.
    assert capacity.server_room(62.8, 6) == 7
    assert [capacity.server_room(memory, 6) for memory in (4, 11.9, 12, 125.3)] == [0, 0, 1, 15]
    assert capacity.server_room(62.8, 10) == 4


def test_the_rule_takes_the_largest_profile_cap_and_the_sandboxes_own_limits():
    profiles = {"lean": {"resources": {"memory_gb": 6}}, "plain": {}, "big": {"resources": {"memory_gb": 10}}}
    assert capacity.largest_sandbox_gb(profiles) == 10
    assert capacity.largest_sandbox_gb({"plain": {}}) == capacity.SANDBOX_GB
    assert sandbox.DATABASE_MEMORY == f"{capacity.DATABASE_GB}g"
    assert sandbox.Resources().memory_gb == capacity.SANDBOX_GB


def test_the_machines_memory_is_read_from_memtotal():
    meminfo = "MemTotal:       131386028 kB\nMemFree:        1000 kB\n"
    assert round(capacity.machine_gib(meminfo), 1) == 125.3


@pytest.mark.parametrize(("args", "rule"), [([], capacity.slots), (["server"], capacity.server_room)])
def test_run_as_a_script_it_prints_this_machines_slots(args: list[str], rule: Callable[[float, float], int]) -> None:
    """boot.sh runs it this way, with the system's Python, isolated from the folder it sits in, and boot-server.sh for
    a server that holds only task sandboxes."""
    printed = subprocess.run(
        [sys.executable, "-I", str(ROOT / "src" / "meta_harness" / "capacity.py"), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if not Path("/proc/meminfo").exists():
        assert printed.returncode != 0
        return
    profiles = json.loads((ROOT / "config" / "harness_profiles.json").read_text())["profiles"]
    memory = capacity.machine_gib(Path("/proc/meminfo").read_text())
    assert printed.stdout.strip() == str(rule(memory, capacity.largest_sandbox_gb(profiles)))


def test_the_script_answers_each_server_by_its_own_rule(monkeypatch, tmp_path, capsys) -> None:
    """Where there is no /proc/meminfo, the test above says nothing."""
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       65850000 kB\n")
    monkeypatch.setattr(capacity, "MEMINFO", meminfo)
    largest = capacity.largest_sandbox_gb(json.loads(capacity.PROFILES.read_text())["profiles"])
    memory = capacity.machine_gib(meminfo.read_text())
    assert capacity.main() == 0 and capacity.main("server") == 0
    slots, room = map(int, capsys.readouterr().out.split())
    assert (slots, room) == (capacity.slots(memory, largest), capacity.server_room(memory, largest)) and slots < room
