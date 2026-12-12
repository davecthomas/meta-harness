// Created by the meta-harness in run t-d3c90257b8b2:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import jsxA11y from "eslint-plugin-jsx-a11y";
import tseslint from "typescript-eslint";

// The source carries eslint-disable comments for react-hooks. That plugin is
// not installed, so this stub declares the rule name and keeps them valid.
const reactHooksStub = {
  rules: { "exhaustive-deps": { meta: { schema: [] }, create: () => ({}) } },
};

// Mantine components that render a native element, so the jsx-a11y rules
// check them as that element. A layout box with a click handler is checked
// as the div it draws. A literal `component` prop names the element in its
// place: <Card component="button"> is checked as a button.
const components = {
  ActionIcon: "button",
  Image: "img",
  "Table.Tr": "tr",
  Box: "div",
  Card: "div",
  Group: "div",
  Paper: "div",
  Stack: "div",
};

// A table row or cell counts as a control to jsx-a11y, so it never asks a
// clickable one to take focus or keys. This rule does: a row or cell with a
// click handler is focusable and opens from the keyboard too.
const clickableRow =
  'JSXOpeningElement:matches([name.name=/^(tr|td|th)$/], [name.object.name="Table"][name.property.name=/^(Tr|Td|Th)$/])' +
  ':has(> JSXAttribute[name.name="onClick"])' +
  ':not(:has(> JSXAttribute[name.name="tabIndex"]):has(> JSXAttribute[name.name="onKeyDown"]))';

export default tseslint.config({
  files: ["src/**/*.{ts,tsx}"],
  languageOptions: { parser: tseslint.parser },
  plugins: { "jsx-a11y": jsxA11y, "react-hooks": reactHooksStub },
  linterOptions: { reportUnusedDisableDirectives: "off" },
  settings: {
    "jsx-a11y": { components, polymorphicPropName: "component", polymorphicAllowList: Object.keys(components) },
  },
  rules: {
    "jsx-a11y/control-has-associated-label": [
      "error",
      {
        depth: 3,
        controlComponents: ["ActionIcon"],
        ignoreElements: ["audio", "canvas", "embed", "input", "textarea", "tr", "video"],
        ignoreRoles: [
          "grid", "listbox", "menu", "menubar", "radiogroup", "row", "tablist", "toolbar", "tree", "treegrid",
        ],
      },
    ],
    "jsx-a11y/alt-text": ["error", { img: ["Image"] }],
    "jsx-a11y/no-static-element-interactions": "error",
    "jsx-a11y/click-events-have-key-events": "error",
    "jsx-a11y/no-noninteractive-element-interactions": "error",
    // An element given a control's role with a handler takes focus (components/press.ts).
    "jsx-a11y/interactive-supports-focus": "error",
    "no-restricted-syntax": [
      "error",
      {
        selector: clickableRow,
        message:
          "A table row or cell that opens on a click must open from the keyboard too. Give it tabIndex={0}, a role and " +
          "an onKeyDown for Enter (components/press.ts for a button's Enter and Space), or put a button in it.",
      },
    ],
  },
});
