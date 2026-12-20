"""A sysadmin's preview of a celebration says the milestone's line as the planner serves it (planner/notices.py
KINDS): the console's samples (console/src/features/celebrate/api.ts SAMPLES) carry a copy, held to it here."""

import json
import re
from pathlib import Path

import pytest

from meta_harness.planner import notices

pytestmark = pytest.mark.console_source

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "console" / "src" / "features" / "celebrate" / "api.ts"


def test_each_celebrated_kind_has_a_sample_with_its_line() -> None:
    source = SAMPLES.read_text()
    found = dict(re.findall(r'kind: "([a-z_]+)", says: ("(?:[^"\\]|\\.)*")', source))
    celebrated = {kind: k.says for kind, k in notices.KINDS.items() if k.celebrate}
    assert {kind: json.loads(says) for kind, says in found.items()} == celebrated, (
        "change the sample's line in console/src/features/celebrate/api.ts to the one in planner/notices.py KINDS"
    )
