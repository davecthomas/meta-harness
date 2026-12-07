// Created by the meta-harness in run t-d3c90257b8b2:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import jsxA11y from "eslint-plugin-jsx-a11y";
import tseslint from "typescript-eslint";

// Mantine components that render a native element, so the jsx-a11y rules
// check them as that element.
// The source carries eslint-disable comments for react-hooks. That plugin is
// not installed, so this stub declares the rule name and keeps them valid.
const reactHooksStub = {
  rules: { "exhaustive-deps": { meta: { schema: [] }, create: () => ({}) } },
};

const components = {
  ActionIcon: "button",
  Image: "img",
};

export default tseslint.config({
  files: ["src/**/*.{ts,tsx}"],
  languageOptions: { parser: tseslint.parser },
  plugins: { "jsx-a11y": jsxA11y, "react-hooks": reactHooksStub },
  linterOptions: { reportUnusedDisableDirectives: "off" },
  settings: { "jsx-a11y": { components } },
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
  },
});
