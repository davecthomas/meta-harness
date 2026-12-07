// Created by the meta-harness in run t-943fcbf9acea:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useEffect, useRef } from "react";
import { useLocation } from "react-router-dom";
import { MAIN_ID } from "./SkipLink";

// Moves focus to the new page's h1 when the path changes, so a screen reader reads it. The first load moves
// nothing, so the skip link stays first. A page whose h1 comes after its data loads gets focus once it appears.
export function RouteFocus() {
  const { pathname } = useLocation();
  const previous = useRef(pathname);

  useEffect(() => {
    if (previous.current === pathname) return;
    previous.current = pathname;
    const find = () => document.getElementById(MAIN_ID)?.querySelector("h1") ?? null;
    const focus = (h1: HTMLElement): void => {
      h1.tabIndex = -1;
      h1.focus();
    };
    const now = find();
    if (now) {
      focus(now);
      return;
    }
    const main = document.getElementById(MAIN_ID);
    if (!main) return;
    const watch = new MutationObserver(() => {
      const h1 = find();
      if (h1) {
        watch.disconnect();
        focus(h1);
      }
    });
    watch.observe(main, { childList: true, subtree: true });
    return () => watch.disconnect();
  }, [pathname]);

  return null;
}
