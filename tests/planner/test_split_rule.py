"""How finely the planner divides work: one rule for the planner, the sizer and a Split draft, and a cap on how
many tasks one issue becomes."""

from meta_harness import fallback
from meta_harness.config import advanced, kinds
from meta_harness.planner import planning, plans, sizing, split_rule

import advanced_values

ISSUE = [{"ref": "jira:VL-1", "repo": "o/r", "title": "Every page draws server text"}]


def _draft(draft_id: str) -> dict:
    return {
        "draft_id": draft_id,
        "repo": "o/r",
        "title": f"Build {draft_id}",
        "body": f"Build {draft_id}.\n\n## Acceptance checks\n\n- make test",
        "labels": [],
        "depends_on": [],
    }


def _split(parts: int) -> tuple[list[dict], list[dict]]:
    drafts = [_draft(f"part-{n}") for n in range(parts)]
    item = plans.clean_item(
        {"ref": "jira:VL-1", "decision": "split", "reason": "big", "replaced_by": [d["draft_id"] for d in drafts]}
    )
    return drafts, [item]


def test_a_plan_that_splits_one_issue_past_the_limit_cannot_be_approved():
    drafts, items = _split(32)

    reasons = plans.problems(drafts, ["o/r"], items, ISSUE, max_parts=8)

    assert len(reasons) == 1
    _, model, person = reasons[0]
    assert model.startswith("jira:VL-1: is split into 32 tasks, and an issue becomes at most 8")
    assert person == "The plan splits VL-1 into 32 tasks, more than the 8 one issue may become."


def test_a_split_up_to_the_limit_is_fine():
    drafts, items = _split(8)
    assert plans.validate(drafts, ["o/r"], items, ISSUE, 8) == []


def test_the_limit_is_read_from_the_advanced_settings_and_falls_back_to_its_default_when_set_badly(monkeypatch):
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", None)
    document = advanced_values.given(monkeypatch)
    document.pop("max_split_parts", None)
    assert split_rule.max_parts() == split_rule.DEFAULT_MAX_PARTS
    for bad in (0, -1, 21, "8", True, 2.5):
        document["max_split_parts"] = bad
        assert split_rule.max_parts() == split_rule.DEFAULT_MAX_PARTS, bad
        assert advanced.check({"max_split_parts": bad}), bad
    document["max_split_parts"] = 5
    assert split_rule.max_parts() == 5


def test_the_planning_configurations_old_key_keeps_only_its_type():
    for bad in ("8", True, 2.5):
        assert split_rule.check({"max_split_parts": bad}) == [
            "max_split_parts must be a whole number: how many tasks one issue may become"
        ]
    for taken in (0, 21, 5):
        assert split_rule.check({"max_split_parts": taken}) == [], "the Advanced settings hold its range"


def test_the_shipped_planning_configuration_names_the_limit_and_passes_its_check():
    document = kinds.KINDS["planning"].seed()
    assert document["max_split_parts"] == split_rule.DEFAULT_MAX_PARTS
    assert not [r for r in kinds.check_planning(document) if "max_split_parts" in r]


def test_the_planner_and_the_sizer_are_told_the_same_rule_and_no_longer_to_prefer_small_tasks():
    prompt = planning.prompt({"id": "g-1", "title": "g", "statement": "d", "repos": ["o/r"]}, None, None)
    sizer = sizing.system_prompt().text

    for told in (prompt, sizer):
        assert "The same edit repeated across many files is one change" in told
        assert "An issue stays one task unless one coding run cannot finish it" in told
        assert f"at most {split_rule.max_parts()}." in told
        assert "Where an issue says how its work is divided" in told
    assert "Prefer several small" not in prompt
    assert "stays one task: it names the files it touches" in prompt
    assert "several separable changes" not in str(sizing.SIZE_SCHEMA)
