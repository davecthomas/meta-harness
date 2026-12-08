"""A health summary is written to the shipped speak-simply skill, which is locked."""

import pytest

from meta_harness import prompts
from meta_harness.config import skills
from meta_harness.health import summary


def test_the_summarys_prompt_carries_the_locked_skills_rules():
    assert summary.SKILL in skills.locked()
    summary.check_settings()
    told = summary.system_prompt().text
    assert told.startswith(prompts.source("health-summary").split("\n\n")[0])
    assert "The reader is no engineer" in told and "plain-language rules below" in told
    text = summary.skill_text()
    assert not text.startswith("---") and text.startswith("# Speak Simply") and "25 words or fewer" in text
    assert f"<plain_language_skill>\n{text}\n</plain_language_skill>" in told


def test_a_deployment_that_does_not_lock_the_skill_stops(tmp_path, monkeypatch):
    (tmp_path / "locked.json").write_text('{"locked": []}', encoding="utf-8")
    monkeypatch.setenv("MH_SKILLS_DIR", str(tmp_path))
    with pytest.raises(RuntimeError, match="speak-simply must be locked"):
        summary.check_settings()
