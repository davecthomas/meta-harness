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


# The shared set of button styles, named once in the console (components/ui/buttonStyles.ts).
SRC = Path(__file__).resolve().parents[1] / "console" / "src"
BUTTONS = ("Button", "ActionButton", "ConfirmButton", "CommandButton", "ActionIcon", "ActionIconButton")


def _names(const: str) -> set[str]:
    text = (SRC / "components" / "ui" / "buttonStyles.ts").read_text(encoding="utf-8")
    found = re.search(rf"export const {const} = \[([^\]]*)\]", text)
    assert found, f"buttonStyles.ts has no {const}"
    return set(re.findall(r'"(\w+)"', found.group(1)))


def _tag(text: str, start: int) -> str:
    """The opening tag that begins at `start`, up to its closing `>` outside braces and strings."""
    depth, quote, i = 0, "", start
    while i < len(text):
        ch = text[i]
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"'`":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == ">" and depth == 0:
            return text[start:i]
        i += 1
    return text[start:]


def _prop(tag: str, name: str) -> list[str] | None:
    """The string values a tag gives a prop, or None when it does not set the prop."""
    found = re.search(rf"\s{name}=", tag)
    if not found:
        return None
    rest = tag[found.end() :]
    if rest.startswith('"'):
        return [rest[1 : rest.index('"', 1)]]
    depth, i = 0, 0
    for i, ch in enumerate(rest):
        depth += ch == "{"
        depth -= ch == "}"
        if depth == 0:
            break
    value = re.sub(r"\w+\([^()]*\)", "", rest[:i])  # what a call is given is not a style
    value = re.sub(r"[=!]==\s*\"[\w-]+\"", "", value)  # nor is what a test compares with
    return re.findall(r'"([\w-]+)"', value)


def _button_styles() -> list[tuple[str, str, list[str] | None, list[str] | None]]:
    out = []
    names = "|".join(BUTTONS)
    for path in sorted(SRC.rglob("*.tsx")):
        if path.name.endswith(".test.tsx"):
            continue
        text = path.read_text(encoding="utf-8")
        for found in re.finditer(rf"<(?:{names})(?=[\s>])", text):
            tag = _tag(text, found.start())
            where = f"{path.relative_to(SRC)}:{text.count(chr(10), 0, found.start()) + 1}"
            out.append((where, found.group(0)[1:], _prop(tag, "variant"), _prop(tag, "color")))
    return out


def test_the_scan_finds_the_buttons_of_the_console() -> None:
    assert len(_button_styles()) > 200


def test_a_button_uses_only_the_shared_variants_and_colors() -> None:
    variants, colors = _names("BUTTON_VARIANTS"), _names("BUTTON_COLORS")
    outside = []
    for where, name, variant, color in _button_styles():
        for value in variant or []:
            if value not in variants:
                outside.append(f"{where}: {name} variant {value}")
        for value in color or []:
            if value not in colors:
                outside.append(f"{where}: {name} color {value}")
    assert not outside, "a button is outside the shared styles (components/ui/buttonStyles.ts):\n" + "\n".join(outside)


def test_no_button_is_filled_teal() -> None:
    filled = []
    for where, name, variant, color in _button_styles():
        if "filled" in (variant or []) and "teal" in (color or []):
            filled.append(f"{where}: {name} is filled teal")
    assert not filled, "a filled button keeps the theme's color:\n" + "\n".join(filled)
