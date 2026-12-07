// Created by the meta-harness in run t-943fcbf9acea:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useState } from "react";

// The id of the main content, where the skip link sends focus.
export const MAIN_ID = "main-content";

// A link first in the tab order that is hidden until it has focus. It moves focus to the main content, so a
// keyboard or screen reader user passes the header and the menu.
export function SkipLink() {
  const [shown, setShown] = useState(false);
  return (
    <a
      href={`#${MAIN_ID}`}
      onFocus={() => setShown(true)}
      onBlur={() => setShown(false)}
      onClick={(e) => {
        e.preventDefault();
        document.getElementById(MAIN_ID)?.focus();
      }}
      style={
        shown
          ? { position: "fixed", top: 8, left: 8, zIndex: 10000, padding: "8px 16px", background: "var(--mantine-color-body)", color: "var(--mantine-color-text)", border: "2px solid currentColor", borderRadius: 4 }
          : { position: "absolute", left: -10000, top: "auto", width: 1, height: 1, overflow: "hidden" }
      }
    >
      Skip to main content
    </a>
  );
}
