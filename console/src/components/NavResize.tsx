// Created by the meta-harness in run t-2c475e1bf0d8:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { Box } from "@mantine/core";

export const NAV_MIN = 200;
export const NAV_MAX = 480;
export const NAV_DEFAULT = 300;
export const NAV_STEP = 16;
const NAV_WIDTH = "mh:nav-width";

function clamp(width: number): number {
  return Math.min(NAV_MAX, Math.max(NAV_MIN, Math.round(width)));
}

// The width kept last time. Storage that cannot be read, or holds something else, gives the default.
function readWidth(): number {
  try {
    const kept = window.localStorage.getItem(NAV_WIDTH);
    const n = kept === null ? NaN : Number(kept);
    return Number.isFinite(n) ? clamp(n) : NAV_DEFAULT;
  } catch {
    return NAV_DEFAULT;
  }
}

function keepWidth(width: number): void {
  try {
    window.localStorage.setItem(NAV_WIDTH, String(width));
  } catch {
    // Not kept: the width still holds for this visit.
  }
}

// The nav bar's width, between the limits, kept for the next visit.
export function useNavWidth() {
  const [width, setWidth] = useState(() => readWidth());
  const change = useCallback((next: number) => {
    const w = clamp(next);
    setWidth(w);
    keepWidth(w);
  }, []);
  return [width, change] as const;
}

// The nav bar's right edge as a drag handle: a pointer drag, the arrow keys, or a double click for the default.
export function NavResizeHandle({ width, onChange }: { width: number; onChange: (width: number) => void }) {
  const drag = useRef<{ x: number; width: number } | null>(null);
  const [dragging, setDragging] = useState(false);
  const [over, setOver] = useState(false);

  // The cursor and the text selection are the page's for the whole drag, wherever the pointer is.
  useEffect(() => {
    if (!dragging) return;
    const { cursor, userSelect } = document.body.style;
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    return () => {
      document.body.style.cursor = cursor;
      document.body.style.userSelect = userSelect;
    };
  }, [dragging]);

  function down(e: PointerEvent<HTMLDivElement>) {
    if (e.button > 0) return;
    e.preventDefault();
    drag.current = { x: e.clientX, width };
    e.currentTarget.setPointerCapture?.(e.pointerId);
    setDragging(true);
  }
  function move(e: PointerEvent<HTMLDivElement>) {
    if (drag.current) onChange(drag.current.width + e.clientX - drag.current.x);
  }
  function end(e: PointerEvent<HTMLDivElement>) {
    drag.current = null;
    e.currentTarget.releasePointerCapture?.(e.pointerId);
    setDragging(false);
  }
  function key(e: KeyboardEvent<HTMLDivElement>) {
    if (e.key === "ArrowLeft") onChange(width - NAV_STEP);
    else if (e.key === "ArrowRight") onChange(width + NAV_STEP);
    else return;
    e.preventDefault();
  }

  const line = over || dragging;
  return (
    // A separator that takes focus and has a value is a splitter, a control in ARIA. jsx-a11y counts every one as
    // structure.
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- a focusable splitter is a control.
    <Box
      role="separator"
      aria-orientation="vertical"
      aria-label="Resize the menu"
      aria-valuenow={width}
      aria-valuemin={NAV_MIN}
      aria-valuemax={NAV_MAX}
      tabIndex={0}
      data-testid="nav-resize"
      visibleFrom="sm"
      onPointerDown={down}
      onPointerMove={move}
      onPointerUp={end}
      onPointerCancel={end}
      onPointerEnter={() => setOver(true)}
      onPointerLeave={() => setOver(false)}
      onDoubleClick={() => onChange(NAV_DEFAULT)}
      onKeyDown={key}
      style={{
        position: "absolute",
        top: 0,
        bottom: 0,
        right: 0,
        width: 6,
        cursor: "col-resize",
        touchAction: "none",
        zIndex: 1,
        boxShadow: line ? "inset -2px 0 0 var(--mantine-primary-color-filled)" : undefined,
      }}
    />
  );
}
