import { act, cleanup, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { AccessProvider, accessOf, type Level } from "../../access";
import { changed, forget } from "../../data";
import { timeOrDay } from "../../display";
import { fakeTime, pass } from "../../testClock";
import { theme } from "../../theme";
import type { HealthLine } from "./api";
import { MuxxyHealth } from "./HealthBrief";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  forget();
});

const SEEN = "2026-12-20T10:00:00Z";
const line = (more: Partial<HealthLine>): HealthLine => ({ kind: "defect", service: "planner", state: "seen", count: 1, last_seen: SEEN, ...more });

// The page for someone with these levels. Returns the addresses it reads.
function show(areas: Record<string, Level>, lines: HealthLine[] = [], incomplete?: boolean): string[] {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    const known = url === "/v1/sysadmin/health-brief";
    return Promise.resolve(new Response(JSON.stringify(known ? { lines, incomplete } : { detail: "not stubbed" }), { status: known ? 200 : 404, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><AccessProvider value={accessOf({ areas })}><MuxxyHealth /></AccessProvider></MemoryRouter></MantineProvider>);
  return asked;
}

test("someone who does not read the problems sees how many there are and how far each fix is, and asks for no problem", async () => {
  const asked = show({ health_brief: "read" }, [
    line({ count: 3 }),
    line({ state: "fixing" }),
    line({ service: "tasks", state: "regressed" }),
    line({ kind: "setup", service: "", count: 2 }),
  ]);
  const rows = (await screen.findAllByTestId("health-brief-line")).map((row) => [...row.children].map((cell) => cell.textContent));
  expect(rows).toEqual([
    ["3 defects", "planner", "No fix started", timeOrDay(SEEN)],
    ["1 defect", "planner", "Being fixed", timeOrDay(SEEN)],
    ["1 defect", "tasks", "Came back after its fix", timeOrDay(SEEN)],
    ["2 settings wrong or missing", "Muxxy's setup", "Waits for an admin", timeOrDay(SEEN)],
  ]);
  expect(asked).toEqual(["/v1/sysadmin/health-brief"]);
});

test("the page is read again when what it says changed, and by nothing else", async () => {
  fakeTime(SEEN);
  const lines = [line({})];
  const asked = show({ health_brief: "read" }, lines);
  await pass(3_600_000);
  expect(asked).toHaveLength(1);
  lines[0] = line({ state: "fixing" });
  await act(() => changed({ kinds: ["muxxy_health"] }));
  expect(screen.getByTestId("health-brief-line").textContent).toContain("Being fixed");
  expect(asked).toHaveLength(2);
});

test("with nothing to fix the page says so", async () => {
  show({ health_brief: "read" });
  expect(await screen.findByText("Nothing in Muxxy needs a fix now.")).toBeTruthy();
});

test("an empty brief with missing reports cannot show an all-clear", async () => {
  show({ health_brief: "read" }, [], true);
  expect(await screen.findByText(/Some health reports are missing/)).toBeTruthy();
  expect(screen.queryByText("Nothing in Muxxy needs a fix now.")).toBeNull();
});

test("whoever reads the problems gets the page that lists them", async () => {
  const asked = show({ health: "read", health_brief: "read" });
  await vi.waitFor(() => expect(asked).toContain("/v1/sysadmin/health"));
  expect(asked).not.toContain("/v1/sysadmin/health-brief");
});
