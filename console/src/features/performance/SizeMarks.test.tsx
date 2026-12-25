import { render } from "@testing-library/react";
import { expect, test } from "vitest";
import { markPlace, SizeMarks } from "./SizeMarks";

test("a change falls where its time is among the chart's buckets, and nowhere outside them", () => {
  const days = ["2026-11-09", "2026-11-10", "2026-11-11"];
  expect(markPlace("2026-11-10T18:00:00Z", days, "day")).toBe(1.75);
  expect(markPlace("2026-11-09T00:00:00Z", days, "day")).toBe(0);
  expect(markPlace("2026-11-12T00:00:00Z", days, "day")).toBeNull();
  expect(markPlace("2026-11-08T23:59:00Z", days, "day")).toBeNull();
  expect(markPlace("2026-11-12T12:00:00Z", ["2026-11-02", "2026-11-09"], "week")).toBeCloseTo(1 + 3.5 / 7);
  expect(markPlace("2026-12-16T12:00:00Z", ["2026-11-01", "2026-12-01"], "month")).toBeCloseTo(1 + 15.5 / 31);
});

test("a narrow chart's label counts the servers, and names the machine type of a change from before there were several", () => {
  const added = { at: "2026-12-24T12:00:00Z", machine_type: "e2-highmem-16", slots: 19, label: "2 servers, 19 task sandboxes", short: "2 servers", change: "1 server, 12 task sandboxes to 2 servers, 19 task sandboxes" };
  // As a planner from before the short label serves it.
  const resized = { at: "2026-12-09T01:25:12Z", machine_type: "e2-highmem-16", slots: 12, label: "e2-highmem-16, 12 task sandboxes", change: "n2-standard-48, 14 task sandboxes to e2-highmem-16, 12 task sandboxes" };
  const labels = (width: number) => {
    const { container, unmount } = render(<svg><SizeMarks marks={[resized, added]} x={(mark) => (mark === added ? 200 : 40)} top={20} bottom={280} width={width} right={width} /></svg>);
    const found = [...container.querySelectorAll("text")].map((text) => text.textContent);
    unmount();
    return found;
  };
  expect(labels(360)).toEqual(["e2-highmem-16", "2 servers"]);
  expect(labels(1180)).toEqual(["e2-highmem-16, 12 task sandboxes", "2 servers, 19 task sandboxes"]);
});

test("no line runs through a label: the labels sit in rows above every line", () => {
  // Three changes close together near the right edge, as production's were, so labels flip and stack.
  const mark = (at: string, machine_type: string, slots: number) => ({ at, machine_type, slots, label: `${machine_type}, ${slots} task sandboxes`, change: "" });
  const marks = [mark("2026-11-29T22:57:43Z", "e2-standard-32", 12), mark("2026-12-04T17:37:49Z", "n2-standard-48", 14), mark("2026-12-09T01:25:12Z", "e2-highmem-16", 12)];
  const xs: Record<string, number> = { "e2-standard-32": 915, "n2-standard-48": 1042, "e2-highmem-16": 1157 };
  const { container } = render(
    <svg>
      <SizeMarks marks={marks} x={(m) => xs[m.machine_type]} top={20} bottom={280} width={860} right={1180} />
    </svg>,
  );
  const labels = [...container.querySelectorAll("text")].map((t) => Number(t.getAttribute("y")));
  const lineTops = [...container.querySelectorAll("line")].map((l) => Number(l.getAttribute("y1")));
  expect(new Set(labels).size).toBeGreaterThan(1);
  // A label's baseline plus its descent stays above where every line starts.
  expect(Math.max(...labels) + 3).toBeLessThan(Math.min(...lineTops));
});
