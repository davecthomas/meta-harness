"""The console's Skills page says what uses each locked skill, so none reads as a skill nothing loads."""

import re
from pathlib import Path

import pytest

from meta_harness.config import kinds, skills

pytestmark = pytest.mark.console_source

ROOT = Path(__file__).resolve().parents[2]
VIEW = ROOT / "console/src/features/config/SkillsView.tsx"


def _used_by_muxxy() -> set[str]:
    """The skills the console's USED_BY_MUXXY names: those Muxxy uses itself, whatever loads them."""
    source = VIEW.read_text(encoding="utf-8")
    block = source[source.index("export const USED_BY_MUXXY") :]
    block = block[: block.index("};")]
    return set(re.findall(r'^\s*"([a-z0-9-]+)":', block, flags=re.MULTILINE))


def test_every_locked_skill_says_what_uses_it():
    """A locked skill no shipped profile loads, such as review-core, which reaches a reviewer inside another skill,
    would show "No profile loads it, so no run uses it" without its line in USED_BY_MUXXY."""
    loaded = {name for profile in kinds.seed_profiles()["profiles"].values() for name in profile.get("skills") or []}
    unsaid = sorted(skills.locked() - loaded - _used_by_muxxy())
    assert unsaid == [], f"add a line for {unsaid} to USED_BY_MUXXY in {VIEW.relative_to(ROOT)}"


def test_the_review_skills_ship_locked_for_the_page_to_show_them_so():
    shipped = skills.seed_skills()["skills"]
    for name in ("review-core", "pull-request-review"):
        assert shipped[name]["source"] == {"kind": "shipped", "locked": True}, "the page draws the lock from this"
        assert name in _used_by_muxxy()
