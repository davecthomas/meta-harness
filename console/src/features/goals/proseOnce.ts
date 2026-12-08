// Created by the meta-harness in run t-a0fddcfb6f25:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { saysOnce, type SaysOnceOptions } from "../../saysOnce";

// A test helper for the goal page: saysOnce on what the page says, with its controls left out. A button or a link
// named the same on each of several cards (Retry, Show the recorded error) is a control, not a repeated fact.
export function proseOnce(element: Element, options: SaysOnceOptions = {}): void {
  const copy = element.cloneNode(true) as Element;
  copy.querySelectorAll("button, a, summary, [role=button]").forEach((control) => control.remove());
  saysOnce(copy, options);
}
