"""Every button in the console shows where it starts and ends.

Mantine draws a light, subtle or transparent button with no edge, and one read as a label or a link. The
edge was added once for the default variant and the others went without it, so this reads the stylesheet and
fails a variant that has none.
"""

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.console_source

CSS = (Path(__file__).resolve().parents[1] / "console" / "src" / "styles.css").read_text(encoding="utf-8")


def test_a_button_of_every_variant_without_a_fill_of_its_own_has_an_edge() -> None:
    rule = re.search(r"((?:\.mantine-Button-root\[data-variant=\"\w+\"\]:not\(:disabled\),?\s*)+)\{([^}]*)\}", CSS)
    assert rule, "styles.css has no edge rule for buttons: add one for the light, subtle and transparent variants"
    for variant in ("light", "subtle", "transparent"):
        assert f'data-variant="{variant}"' in rule.group(1), f"a {variant} button has no edge: add it to the rule"
    assert "border: 1px solid var(--button-color)" in rule.group(2)


def test_an_icon_button_that_cannot_be_pressed_is_not_filled() -> None:
    assert re.search(
        r"\.mantine-ActionIcon-root\[data-variant=\"subtle\"\]:disabled \{[^}]*background: transparent", CSS
    )
