# Created by the meta-harness in run t-13e5d470c886:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Every model the router's tiers name gets an output limit, from its entry or the default."""

import json

from meta_harness.run_service import routing
from meta_harness.run_service.paths import REPO_ROOT


LIMITS = json.loads((REPO_ROOT / "config" / "output_limits.json").read_text())


def test_every_tier_model_gets_a_positive_limit():
    document = json.loads((REPO_ROOT / "config" / "models.json").read_text())
    pairs = [m for tier in document["router"]["tiers"] for m in tier["models"]]
    assert pairs
    for pair in pairs:
        model = pair.split("/", 1)[1].split(":", 1)[1]
        limit = routing.output_limit(model)
        assert isinstance(limit, int) and limit > 0
        assert limit == LIMITS["models"].get(model, LIMITS["default"])


def test_a_model_with_no_entry_gets_the_default():
    assert routing.output_limit("no-such-model") == LIMITS["default"]


# The most output tokens Anthropic's SDK takes in a request without streaming: above it, a reply could run past 10
# minutes, and the SDK refuses the call. The HTTP Gateway calls Claude without streaming, so every Claude run failed
# at once with 64,000 (2026-12-09). Raise a Claude limit past this only once the gateway streams Claude calls.
CLAUDE_UNSTREAMED_MOST = 21_333


def test_every_claude_model_stays_under_the_limit_of_a_request_without_streaming():
    document = json.loads((REPO_ROOT / "config" / "models.json").read_text())
    pairs = {m.split("/", 1)[1] for tier in document["router"]["tiers"] for m in tier["models"]}
    claude = {pair.split(":", 1)[1] for pair in pairs if pair.startswith("claude:")}
    claude |= {model for model in LIMITS["models"] if model.startswith("claude-")}
    assert claude
    for model in claude:
        assert routing.output_limit(model) <= CLAUDE_UNSTREAMED_MOST, model
