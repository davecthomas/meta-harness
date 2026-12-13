// Created by the meta-harness in run t-943fcbf9acea:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useEffect, useRef } from "react";
import { useLocation } from "react-router-dom";
import { MAIN_ID } from "./SkipLink";

// How long a page's h1 may take to appear and still get focus. A page whose h1 comes after a slow read, or that
// has none, keeps focus where it is.
export const H1_WAIT_MS = 2000;

// Moves focus to the new page's h1 when the path changes, so a screen reader reads it. The first load moves
// nothing, so the skip link stays first. A page whose h1 comes after its data loads gets focus once it appears,
// within H1_WAIT_MS. Focus moves only to help the reader, never away from where they went (WCAG 2.4.3): once
// focus moves anywhere but the main element, the wait ends. The link that opened the page may keep focus while
// it loads, since that is not moving on.
export function RouteFocus() {
  const { pathname } = useLocation();
  const previous = useRef(pathname);

  useEffect(() => {
    if (previous.current === pathname) return;
    previous.current = pathname;
    const main = document.getElementById(MAIN_ID);
    if (!main) return;
    const focus = (h1: HTMLElement): void => {
      h1.tabIndex = -1;
      h1.focus();
    };
    const now = main.querySelector("h1");
    if (now) {
      focus(now);
      return;
    }
    const stop = (): void => {
      watch.disconnect();
      clearTimeout(timer);
      document.removeEventListener("focusin", moved);
    };
    const moved = (event: FocusEvent): void => {
      if (event.target !== main) stop();
    };
    const watch = new MutationObserver(() => {
      const h1 = main.querySelector("h1");
      if (h1) {
        stop();
        focus(h1);
      }
    });
    const timer = setTimeout(stop, H1_WAIT_MS);
    watch.observe(main, { childList: true, subtree: true });
    document.addEventListener("focusin", moved);
    return stop;
  }, [pathname]);

  return null;
}
