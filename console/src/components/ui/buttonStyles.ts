// Created by Muxxy in run t-d17877e15616:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

// The styles a button in the console may use, named once. A button picks a variant from VARIANTS and, when it
// sets a color, one from COLORS. A filled button keeps the theme's color: filled teal is outside the set. A button outside
// this set looks like nothing else on the page; tests/test_console_styles.py reads this file and fails one.
export const BUTTON_VARIANTS = ["default", "filled", "light", "subtle", "transparent", "white"] as const;
export const BUTTON_COLORS = ["gray", "orange", "red", "teal", "violet"] as const;
