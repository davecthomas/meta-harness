# Created by the meta-harness in run t-13e5d470c886:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Every model the router's tiers name gets an output limit, from its entry or the default."""

import json

from meta_harness.run_service import routing
from meta_harness.run_service.paths import REPO_ROOT


def test_every_tier_model_gets_a_positive_limit():
    document = json.loads((REPO_ROOT / "config" / "models.json").read_text())
    pairs = [m for tier in document["router"]["tiers"] for m in tier["models"]]
    assert pairs
    for pair in pairs:
        model = pair.split("/", 1)[1].split(":", 1)[1]
        limit = routing.output_limit(model)
        assert isinstance(limit, int) and limit > 0
        assert limit == document["output_limits"]["models"].get(model, document["output_limits"]["default"])


def test_a_model_with_no_entry_gets_the_default():
    document = json.loads((REPO_ROOT / "config" / "models.json").read_text())
    assert routing.output_limit("no-such-model") == document["output_limits"]["default"]
