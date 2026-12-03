// Created by the meta-harness in run t-8c1bedbabe4f:run-1 on harness:pi-careful/claude:claude-opus-5-5.

import { useEffect, useRef, type ReactNode } from "react";
import "./SideScroll.css";

// How far from the box's edge the chosen item is kept, so the fade (SideScroll.css) does not cover it.
const FADE = 32;

// The item that is chosen now: the selected tab, or the segment whose radio is checked.
function chosenIn(box: HTMLElement): HTMLElement | null {
  return box.querySelector<HTMLElement>('[aria-selected="true"]') ?? box.querySelector<HTMLInputElement>("input:checked")?.parentElement ?? null;
}

// Marks each edge that has items past it, which turns on the fade there. A box that fits marks neither.
function markEdges(box: HTMLElement): boolean {
  const more = box.scrollWidth - box.clientWidth;
  box.toggleAttribute("data-more-start", more > 1 && box.scrollLeft > 1);
  box.toggleAttribute("data-more-end", more > 1 && box.scrollLeft < more - 1);
  return more > 1;
}

// Scrolls the box sideways, and only the box, until the chosen item is clear of the fade.
function reveal(box: HTMLElement): void {
  const item = chosenIn(box);
  if (!item) return;
  const edge = box.getBoundingClientRect();
  const at = item.getBoundingClientRect();
  let by = 0;
  if (at.left < edge.left + FADE) by = at.left - edge.left - FADE;
  else if (at.right > edge.right - FADE) by = at.right - edge.right + FADE;
  if (by) box.scrollLeft = Math.max(0, Math.min(box.scrollWidth - box.clientWidth, box.scrollLeft + by));
}

// A tab bar or a button group that scrolls sideways below the sm breakpoint, with a fade at an edge that has
// more items past it, so a phone can reach the last item and sees there is one. The chosen item, named by
// `chosen`, is scrolled into view when the bar first shows and each time the choice changes. At sm and wider
// the box takes no part in the layout (SideScroll.css), so the bar is as it was.
export function SideScroll({ chosen, children }: { chosen?: string | null; children: ReactNode }) {
  const box = useRef<HTMLDivElement>(null);
  const pending = useRef(true);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const update = () => {
      if (markEdges(el) && pending.current) {
        pending.current = false;
        reveal(el);
        markEdges(el);
      }
    };
    update();
    el.addEventListener("scroll", update, { passive: true });
    window.addEventListener("resize", update);
    // The bar's width changes as its labels load or a tab comes and goes, with no resize of the window.
    const watch = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(update);
    watch?.observe(el);
    if (el.firstElementChild) watch?.observe(el.firstElementChild);
    return () => {
      el.removeEventListener("scroll", update);
      window.removeEventListener("resize", update);
      watch?.disconnect();
    };
  }, []);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    pending.current = true;
    if (markEdges(el)) {
      pending.current = false;
      reveal(el);
      markEdges(el);
    }
  }, [chosen]);

  return <div ref={box} className="mh-side-scroll">{children}</div>;
}
