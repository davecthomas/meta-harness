import { useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { LINE, LINE_WIDTH } from "./line";
import { place, type FlowNode } from "./layout";

export type { FlowNode };

// How wide one box is, and the gap a line is drawn through. A task's path uses its own column width, because
// its columns are the task's stages, not one box per thing that waits.
const CARD = 220;
const GUTTER = 44;

// How wide the boxes of this many columns are, including the gaps the lines run through. The task's path
// widens a stage that holds a picture of a commit's checks by this much.
export function columnsWidth(count: number): number {
  return count * CARD + Math.max(0, count - 1) * GUTTER;
}

interface Wires {
  d: string;
  w: number;
  h: number;
}

// The lines from each box to the boxes that wait for it, in the bars a task's path uses (line.ts).
// stacked: the columns run down the page, so a line leaves the bottom of a box and meets the top of the one
// that waits. Otherwise it leaves the right edge and meets the left.
function measure(root: HTMLElement, boxes: Map<string, HTMLDivElement>, edges: { from: string; to: string }[], stacked: boolean): Wires {
  const origin = root.getBoundingClientRect();
  const at = (id: string) => {
    const el = boxes.get(id);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {
      x1: r.left - origin.left, x2: r.right - origin.left, y1: r.top - origin.top, y2: r.bottom - origin.top,
      x: r.left + r.width / 2 - origin.left, y: r.top + r.height / 2 - origin.top,
    };
  };
  const parts: string[] = [];
  for (const edge of edges) {
    const from = at(edge.from);
    const to = at(edge.to);
    if (!from || !to) continue;
    if (stacked) {
      const mid = (from.y2 + to.y1) / 2;
      parts.push(`M ${from.x} ${from.y2} V ${mid} H ${to.x} V ${to.y1}`);
    } else {
      const mid = (from.x2 + to.x1) / 2;
      parts.push(`M ${from.x2} ${from.y} H ${mid} V ${to.y} H ${to.x1}`);
    }
  }
  return { d: parts.join(" "), w: root.clientWidth, h: root.clientHeight };
}

// Boxes in the order they can run, each to the right of the ones it waits on, joined by the diagram's bars.
// card draws one box. The same layout serves any set of things that wait on each other; the checks flow is
// the one that uses it now.
// stacked: below the task path's narrow breakpoint the columns run down the page, at the width of the screen,
// instead of sliding sideways.
export function Flow<T extends FlowNode>({ nodes, card, label, stacked = false }: { nodes: readonly T[]; card: (node: T) => ReactNode; label: string; stacked?: boolean }) {
  const placed = useMemo(() => place(nodes), [nodes]);
  const root = useRef<HTMLDivElement>(null);
  const boxes = useRef(new Map<string, HTMLDivElement>());
  const [wires, setWires] = useState<Wires | null>(null);
  useLayoutEffect(() => {
    const el = root.current;
    if (!el) return;
    const draw = () => setWires((prev) => {
      const next = measure(el, boxes.current, placed.edges, stacked);
      return prev && prev.d === next.d && prev.w === next.w && prev.h === next.h ? prev : next;
    });
    draw();
    if (typeof ResizeObserver === "undefined") return;
    const watcher = new ResizeObserver(draw);
    watcher.observe(el);
    return () => watcher.disconnect();
  }, [placed, stacked]);
  const byId = new Map(nodes.map((node) => [node.id, node]));
  return (
    <div ref={root} role="group" aria-label={label} data-stacked={stacked || undefined} style={{ position: "relative", display: "flex", flexDirection: stacked ? "column" : "row", alignItems: stacked ? "stretch" : "center", gap: GUTTER, overflowX: stacked ? "hidden" : "auto", minWidth: 0 }}>
      {wires && wires.d && (
        <svg width={wires.w} height={wires.h} style={{ position: "absolute", left: 0, top: 0, pointerEvents: "none" }} aria-hidden="true">
          <path d={wires.d} fill="none" stroke={LINE} strokeWidth={LINE_WIDTH} />
        </svg>
      )}
      {placed.columns.map((column, index) => (
        <div key={index} style={{ display: "flex", flexDirection: "column", gap: 8, width: stacked ? "100%" : CARD, flex: "none", position: "relative", zIndex: 1 }}>
          {column.map((id) => {
            const node = byId.get(id);
            if (!node) return null;
            return (
              <div key={id} data-flow-id={id} ref={(el) => { if (el) boxes.current.set(id, el); else boxes.current.delete(id); }}>
                {card(node)}
              </div>
            );
          })}
        </div>
      ))}
    </div>
  );
}
