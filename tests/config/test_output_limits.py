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
# minutes, and the SDK refuses the call. The HTTP Gateway pinned at NO_STREAMING called Claude without streaming, so
# every Claude run failed at once with 64,000 (2026-12-09). From v1.42.3 (ai-api-unified 4.5.1) it streams a Claude
# call above 16,000, and the VM runs the gateway at the commit deploy/vm/gateway.ref names.
CLAUDE_UNSTREAMED_MOST = 21_333
NO_STREAMING = "a62aa957e9b4d9d03f0a6d603af5fa6d5ab9f2f9"


def test_a_claude_limit_past_the_unstreamed_most_runs_on_a_gateway_that_streams():
    document = json.loads((REPO_ROOT / "config" / "models.json").read_text())
    pairs = {m.split("/", 1)[1] for tier in document["router"]["tiers"] for m in tier["models"]}
    claude = {pair.split(":", 1)[1] for pair in pairs if pair.startswith("claude:")}
    claude |= {model for model in LIMITS["models"] if model.startswith("claude-")}
    assert claude
    pinned = (REPO_ROOT / "deploy" / "vm" / "gateway.ref").read_text().strip()
    for model in claude:
        if routing.output_limit(model) > CLAUDE_UNSTREAMED_MOST:
            assert pinned != NO_STREAMING, model


def test_the_gateway_can_price_the_5_6_models_the_console_offers():
    """The console offers the models this repo's ai-api-unified prices, and the gateway refuses a run on one its own
    copy cannot price. The 5.6 models came with the gateway's 3.2.0."""
    pinned = (REPO_ROOT / "deploy" / "vm" / "gateway.ref").read_text().strip()
    version = pinned.partition(":")[2].partition("@")[0]
    assert tuple(int(part) for part in version.split(".")) >= (3, 2, 0), pinned
