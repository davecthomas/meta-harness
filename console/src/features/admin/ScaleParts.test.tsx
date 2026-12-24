import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { AutoscaleStanding, VmDemand, VmDemandDay, VmNow, VmPlan, VmResize } from "../../api";
import { forget } from "../../data";
import { monthDay, time } from "../../display";
import { fakeTime, pass } from "../../testClock";
import { theme } from "../../theme";
import { autoscaleSaid } from "./ScaleAutoscale";
import { ScaleDemand } from "./ScaleDemand";
import { ScaleMemory } from "./ScaleMemory";
import { ScaleNow } from "./ScaleNow";
import { ScaleResizes } from "./ScaleResizes";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  forget();
});

const draw = (part: ReactNode) => render(<MantineProvider theme={theme}><MemoryRouter>{part}</MemoryRouter></MantineProvider>);

// Now

const NOW: VmNow = { sandboxes: 3, limit: 12, waiting: 2, longest_wait_since: "2026-12-04T21:36:00Z", tasks_in_flight: 9, drain: null };

// Draws Now over what its read answers, and waits for it.
async function drawNow(now: VmNow | { detail: string }, status = 200): Promise<string> {
  cleanup();
  forget();
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(now), { status, headers: { "Content-Type": "application/json" } })));
  draw(<ScaleNow />);
  return (await screen.findByTestId(status === 200 ? "scale-now" : "read-failed")).textContent ?? "";
}

test("Now shows the sandboxes in use, what waits with its longest wait, and the tasks in flight", async () => {
  const shown = await drawNow(NOW);
  expect(shown).toContain("Task sandboxes in use3 of 12");
  expect(shown).toContain("Waiting for a task sandbox2The longest ");
  expect(shown).toContain("Tasks in flight9");
  expect(screen.queryByTestId("scale-drain")).toBeNull();
  expect(await drawNow({ ...NOW, limit: null, waiting: 0, longest_wait_since: null })).toBe("Task sandboxes in use3Waiting for a task sandbox0Tasks in flight9");
});

test("the longest wait counts up on the page, with no second read", async () => {
  fakeTime("2026-12-04T21:40:05Z");
  const reads = vi.fn(() => Promise.resolve(new Response(JSON.stringify(NOW), { status: 200, headers: { "Content-Type": "application/json" } })));
  vi.stubGlobal("fetch", reads);
  draw(<ScaleNow />);
  await pass(0);
  expect(screen.getByTestId("scale-now").textContent).toContain("The longest 4 min 05 s");
  await pass(3000);
  expect(screen.getByTestId("scale-now").textContent).toContain("The longest 4 min 08 s");
  expect(reads).toHaveBeenCalledTimes(1);
});

test("a drain says who set it and why, with its end when that is known, and leaves its button to the banner", async () => {
  const until = "2026-12-04T21:40:00Z";
  const drain = { by: "deploy", why: "a deploy is under way", since: "2026-12-04T21:30:00Z", until };
  await drawNow({ ...NOW, drain });
  expect(screen.getByTestId("scale-drain").textContent).toBe(`Muxxy starts no task sandbox until ${time(until)}: a deploy is under way.`);
  // The info beside Task sandboxes in use is the one button here.
  expect(screen.getAllByRole("button").map((button) => button.getAttribute("aria-label"))).toEqual(["About Task sandboxes in use"]);
  await drawNow({ ...NOW, drain: { ...drain, by: "ada@example.com", why: "Maintenance.", until: null } });
  expect(screen.getByTestId("scale-drain").textContent).toBe("Muxxy starts no task sandbox: ada@example.com set this, Maintenance.");
  await drawNow({ ...NOW, drain: { ...drain, why: "", until: null } });
  expect(screen.getByTestId("scale-drain").textContent).toBe("Muxxy starts no task sandbox: a deploy is under way.");
});

test("a read of Now that fails says so in its place", async () => {
  expect(await drawNow({ detail: "the scheduler did not answer" }, 409)).toBe("Could not read the task sandboxes in use: the scheduler did not answer. The page tries again in 15 seconds.");
  expect(screen.queryByTestId("scale-now")).toBeNull();
});

// Auto-scaling

const PLAN: VmPlan = {
  machine_type: "e2-highmem-16", later_machine_type: null, slots_needed: 9, days: [{ day: "2026-12-04", demand: 9 }, { day: "2026-12-10", demand: 9 }],
  days_above: 0, counted_above: 0, days_read: 28, days_recorded: 28, minutes: 10, repeat_days: 2, worked_out_at: "2026-12-10T18:00:00+00:00",
  runs: { machine_type: "e2-highmem-16", slots: 12 }, case: "keep",
};
const day = (demand: number, date = "2026-12-04") => ({ day: date, demand });

const RECORDED: VmDemand = { days: [], slots_needed: 9, came_from: [], minutes: 10, repeat_days: 2, days_read: 28, days_recorded: 28, marks: [] };
const ON: AutoscaleStanding = { on: true, ceiling: "n2-highmem-32", floor: null, waits: "", machine_type: null, tries: 0, not_before: null, by: null };
const LISTED = [
  { machine_type: "e2-highmem-8", slots: 4, usd_per_month: 263.82 },
  { machine_type: "e2-highmem-16", slots: 12, usd_per_month: 527.57 },
  { machine_type: "n2-highmem-32", slots: 28, usd_per_month: 1529.39 },
];
const said = (standing: Partial<AutoscaleStanding>, plan: Partial<VmPlan> = {}) => autoscaleSaid({ ...ON, ...standing }, { ...PLAN, ...plan }, RECORDED, LISTED);

test.each<[string, Partial<VmPlan>, string]>([
  ["the VM's size fits", {}, "Work wanted at most 9 task sandboxes on 2 days of the last 28. The server can run 12."],
  [
    "one day above the level that counts",
    { days: [day(33), day(9, "2026-12-10")], days_above: 1, counted_above: 1 },
    "Work wanted more than 9 task sandboxes on only 1 day of the last 28. The server can run 12.",
  ],
  [
    "two days next to each other above it, which count once",
    { days: [day(33), day(9, "2026-12-10")], days_above: 2, counted_above: 1 },
    "Work wanted more than 9 task sandboxes on only 2 days of the last 28. Those days count as 1 day, since they are next to each other. The server can run 12.",
  ],
  [
    "three days in a row above it, which count as two",
    { days: [day(33), day(33, "2026-12-06"), day(9, "2026-12-10")], repeat_days: 3, days_above: 3, counted_above: 2 },
    "Work wanted more than 9 task sandboxes on only 3 days of the last 28. Those days count as 2 days, since some are next to each other. The server can run 12.",
  ],
  [
    "one day above it, with some days not recorded",
    { days: [day(33), day(9, "2026-12-10")], days_above: 1, counted_above: 1, days_recorded: 19 },
    "Work wanted more than 9 task sandboxes on only 1 day of the 19 recorded. The server can run 12.",
  ],
  [
    "a level reached on too few days, two of them next to each other",
    { slots_needed: 0, days: [], days_above: 2, counted_above: 1 },
    "Work wanted a task sandbox for 10 minutes in a row on only 2 days of the last 28. Those days count as 1 day, since they are next to each other. The server can run 12.",
  ],
  ["no level held", { slots_needed: 0, days: [] }, "Work wanted no task sandbox for 10 minutes in a row in the last 28 days. The server can run 12."],
  [
    "a VM whose size is not known",
    { case: null, runs: null, days: [day(9), day(9, "2026-12-08"), day(9, "2026-12-10")], repeat_days: 3 },
    "Work wanted 9 task sandboxes for 10 minutes on Dec 4, Dec 8 and Dec 10.",
  ],
])("with nothing to do, the box says what the work wanted: %s", (_, change, sentence) => {
  expect(said({}, change)).toBe(sentence);
});

const LARGER: Partial<VmPlan> = { case: "larger", machine_type: "n2-highmem-32", slots_needed: 14, days: [day(14), day(14, "2026-12-10")] };
const SMALLER: Partial<VmPlan> = { case: "smaller", machine_type: "e2-highmem-8", slots_needed: 3, days: [day(3), day(3, "2026-12-10")] };
const LATER: Partial<VmPlan> = { ...SMALLER, case: "later", machine_type: "e2-highmem-16", later_machine_type: "e2-highmem-8", days_recorded: 19 };
const AT = "2026-12-23T22:10:00+00:00";
const at = `${monthDay(AT)} at ${time(AT)}`;
const FIRST = "2026-12-22T22:10:00+00:00";
const WANTED = "Work wanted 14 task sandboxes for 10 minutes on Dec 4 and Dec 10. The server can run 12.";
const FEW = "Work wanted at most 3 task sandboxes on 2 days of the last 28. The server can run 12.";

test.each<[string, Partial<AutoscaleStanding>, Partial<VmPlan>, string]>([
  ["a larger size that waits for a quiet moment", { waits: "quiet", machine_type: "n2-highmem-32", by: AT }, LARGER, `${WANTED} Muxxy moves to a server for 28 task sandboxes (n2-highmem-32) when none is in use, or on ${at}.`],
  [
    "one within a day of Muxxy's last deploy",
    { waits: "quiet", machine_type: "n2-highmem-32", not_before: FIRST, by: AT },
    LARGER,
    `${WANTED} Muxxy moves to a server for 28 task sandboxes (n2-highmem-32) when none is in use after ${monthDay(FIRST)} at ${time(FIRST)}, or on ${at}.`,
  ],
  ["one that moves as soon as Muxxy may deploy again", { waits: "quiet", machine_type: "n2-highmem-32", not_before: AT, by: AT }, LARGER, `${WANTED} Muxxy moves to a server for 28 task sandboxes (n2-highmem-32) on ${at}.`],
  ["one that waits for no quiet moment", { waits: "next_deploy", machine_type: "n2-highmem-32", not_before: AT, by: AT }, LARGER, `${WANTED} Muxxy moves to a server for 28 task sandboxes (n2-highmem-32) at the next deploy, or on ${at}.`],
  ["a smaller size, which has no time by which it moves", { waits: "quiet", machine_type: "e2-highmem-8" }, SMALLER, `${FEW} Muxxy moves to a server for 4 task sandboxes (e2-highmem-8) when none is in use.`],
  ["a smaller size that waits for its days", { waits: "days", machine_type: "e2-highmem-8" }, LATER, "Muxxy moves to a server for 4 task sandboxes (e2-highmem-8) once it has 28 days of records. It has 19."],
  ["a deploy under way", { waits: "deploy", machine_type: "n2-highmem-32" }, LARGER, "A deploy is moving Muxxy to a server for 28 task sandboxes (n2-highmem-32)."],
  ["a move no deploy could make", { waits: "failed", machine_type: "n2-highmem-32", tries: 3 }, LARGER, "Muxxy could not move to a server for 28 task sandboxes (n2-highmem-32) in 3 deploys."],
  [
    "more than the largest size holds",
    { waits: "largest", ceiling: "e2-highmem-16" },
    { slots_needed: 14, days: LARGER.days },
    `${WANTED} That is the most task sandboxes auto-scaling may use.`,
  ],
  [
    "a largest size that has left the list",
    { waits: "largest", ceiling: "n2-highmem-64" },
    { slots_needed: 14, days: LARGER.days },
    `${WANTED} Muxxy moves to a larger server once you pick a size in Machine prices for Most task sandboxes at once.`,
  ],
  [
    "more than any size in Machine prices holds, with no largest size set",
    { waits: "largest", ceiling: null },
    { slots_needed: 14, days: LARGER.days },
    `${WANTED} Machine prices lists no larger server.`,
  ],
  [
    "a level the VM holds without its spare",
    { waits: "quiet", machine_type: "n2-highmem-32" },
    { ...LARGER, slots_needed: 11, spare_percent: 15, slots_with_spare: 13, days: [day(11), day(11, "2026-12-10")] },
    "Work wanted 11 task sandboxes for 10 minutes on Dec 4 and Dec 10. With 15% spare, the server needs room for 13. It can run 12. Muxxy moves to a server for 28 task sandboxes (n2-highmem-32) when none is in use.",
  ],
  [
    "a level the VM holds with its spare, after two days next to each other above it",
    {},
    { spare_percent: 15, slots_with_spare: 11, days_above: 2, counted_above: 1 },
    "Work wanted more than 9 task sandboxes on only 2 days of the last 28. Those days count as 1 day, since they are next to each other. With 15% spare, the server needs room for 11. It can run 12.",
  ],
  [
    "a level the VM holds without its spare, with days above it that the rule does not count",
    { waits: "quiet", machine_type: "n2-highmem-32" },
    { ...LARGER, slots_needed: 11, spare_percent: 15, slots_with_spare: 13, days: [day(11), day(11, "2026-12-10")], days_above: 2, counted_above: 1 },
    "Work wanted 11 task sandboxes for 10 minutes on Dec 4 and Dec 10. With 15% spare, the server needs room for 13. It can run 12. Muxxy moves to a server for 28 task sandboxes (n2-highmem-32) when none is in use.",
  ],
  ["a spare that adds no sandbox", {}, { slots_needed: 0, days: [], spare_percent: 15, slots_with_spare: 0 }, "Work wanted no task sandbox for 10 minutes in a row in the last 28 days. The server can run 12."],
  ["off, with another size to move to", { on: false, waits: "off", machine_type: "n2-highmem-32" }, LARGER, "Auto-scaling is off. Muxxy would move to a server for 28 task sandboxes (n2-highmem-32)."],
  ["off, with nothing to do", { on: false }, {}, "Auto-scaling is off. Muxxy would stay on a server for 12 task sandboxes (e2-highmem-16)."],
  ["off, with a smaller size that waits for its days", { on: false, waits: "days", machine_type: "e2-highmem-8" }, LATER, "Auto-scaling is off. Muxxy would move to a server for 4 task sandboxes (e2-highmem-8) once it has 28 days of records. It has 19."],
  ["off, on a VM whose size is not known", { on: false }, { case: null, runs: null }, "Auto-scaling is off. Muxxy would pick a server for 12 task sandboxes (e2-highmem-16)."],
  // A size that is not in Machine prices is named by its machine type alone.
  ["a larger size whose slots are not known", { waits: "quiet", machine_type: "z9-huge-1", by: AT }, LARGER, `${WANTED} Muxxy moves to z9-huge-1 when no task sandbox is in use, or on ${at}.`],
  ["a failed move to a size whose slots are not known", { waits: "failed", machine_type: "z9-huge-1", tries: 1 }, LARGER, "Muxxy could not move to z9-huge-1 in 1 deploy."],
  [
    "more than the largest size holds, on a VM whose slots are not known",
    { waits: "largest", ceiling: "e2-highmem-16" },
    { slots_needed: 14, days: LARGER.days, runs: { machine_type: "e2-highmem-16", slots: null } },
    "Work wanted 14 task sandboxes for 10 minutes on Dec 4 and Dec 10. The server can run the most task sandboxes auto-scaling may use.",
  ],
])("the box says where the next move stands: %s", (_, standing, plan, sentence) => {
  expect(said(standing, plan)).toBe(sentence);
});

// Demand

const demandDay = (date: string, more: Partial<VmDemandDay> = {}): VmDemandDay => ({ day: date, recorded: true, demand: 0, alive: 0, waiting: 0, slots: 12, waited_minutes: 0, ...more });
const DEMAND: VmDemand = {
  days: [
    demandDay("2026-12-03", { recorded: false }),
    demandDay("2026-12-04", { demand: 14, alive: 12, waiting: 2, waited_minutes: 34 }),
    demandDay("2026-12-05"),
    demandDay("2026-12-06", { demand: 14, alive: 14, slots: 28 }),
  ],
  slots_needed: 14, came_from: ["2026-12-04", "2026-12-06"], minutes: 10, repeat_days: 2, days_read: 4, days_recorded: 3,
  marks: [{ at: "2026-12-06T09:00:00+00:00", machine_type: "n2-highmem-32", slots: 28, label: "n2-highmem-32, 28 task sandboxes", change: "e2-highmem-16, 12 task sandboxes to n2-highmem-32, 28 task sandboxes" }],
};

test("the demand chart shades a day with no record, names the days that count and marks a resize", () => {
  draw(<ScaleDemand demand={DEMAND} />);
  const chart = screen.getByTestId("scale-demand-chart");
  expect(chart.getAttribute("aria-label")).toBe("Task sandboxes work wanted per day, Dec 3 to Dec 6, at most 14. 3 of 4 days recorded.");
  expect([...chart.querySelectorAll("[data-missing]")].map((r) => r.getAttribute("data-missing"))).toEqual(["2026-12-03"]);
  expect([...chart.querySelectorAll("[data-named]")].map((t) => t.textContent)).toEqual(["Dec 4: 14", "Dec 6: 14"]);
  expect(chart.querySelectorAll('[data-guide="average"]')).toHaveLength(1);
  expect(chart.querySelectorAll('[data-mark="n2-highmem-32"]')).toHaveLength(1);
  expect(screen.getByTestId("scale-demand-legend").textContent).toBe("RunningWaitingNot recordedTask sandboxes the server can runTask sandboxes needed");

  const tip = (name: RegExp) => {
    fireEvent.focus(within(chart).getByRole("img", { name }));
    return screen.getByTestId("scale-demand-tip").textContent;
  };
  expect(tip(/^Dec 4:/)).toBe("Dec 414 wanted for 10 minutes12Running2Waiting12 task sandboxes the server can runWork waited in 34 minutes");
  expect(tip(/^Dec 3:/)).toBe("Dec 3Not recorded12 task sandboxes the server can run");
  expect(tip(/^Dec 5:/)).toBe("Dec 5No task sandbox wanted for 10 minutes in a row12 task sandboxes the server can runNo work waited");
});

test("the chart's info says the rule, and leaves out days next to each other where one day is enough", async () => {
  const info = async (repeat_days: number) => {
    cleanup();
    draw(<ScaleDemand demand={{ ...DEMAND, repeat_days }} />);
    fireEvent.mouseEnter(screen.getByRole("button", { name: "About Demand per day" }));
    return (await screen.findByRole("tooltip")).textContent;
  };
  const day = "The most task sandboxes work wanted for 10 minutes in a row that day, running and waiting. A day runs from midnight to midnight UTC.";
  expect(await info(2)).toBe(`${day} Task sandboxes needed is the most wanted on 2 days. Two days next to each other count once.`);
  expect(await info(1)).toBe(`${day} Task sandboxes needed is the most wanted on 1 day.`);
});

test("the chart's line is at the slots needed with their spare, and says so only when the spare adds a sandbox", async () => {
  // The line's height on the chart, its name in the legend and what the info says of it.
  const line = async (more: Partial<VmDemand>) => {
    cleanup();
    draw(<ScaleDemand demand={{ ...DEMAND, ...more }} />);
    const y = screen.getByTestId("scale-demand-chart").querySelector('[data-guide="average"]')?.getAttribute("y1");
    fireEvent.mouseEnter(screen.getByRole("button", { name: "About Demand per day" }));
    return { y, legend: screen.getByTestId("scale-demand-legend").textContent, info: (await screen.findByRole("tooltip")).textContent };
  };
  const needed = await line({});
  const spare = await line({ spare_percent: 15, slots_with_spare: 17 });
  expect(needed.y).toBeTruthy();
  expect(spare.y).toBe((await line({ slots_needed: 17 })).y);
  expect(spare.y).not.toBe(needed.y);
  expect(spare.legend).toBe("RunningWaitingNot recordedTask sandboxes the server can runTask sandboxes needed with spare");
  expect(spare.info).toMatch(/Two days next to each other count once\. The line adds 15% spare\.$/);
  const none = await line({ spare_percent: 0, slots_with_spare: 14 });
  expect(none).toEqual(needed);
});

test("with every day recorded nothing is shaded, and with no slot needed no line says one is", () => {
  draw(<ScaleDemand demand={{ ...DEMAND, days: DEMAND.days.slice(2, 3), slots_needed: 0, came_from: [], days_recorded: 1, marks: [] }} />);
  const chart = screen.getByTestId("scale-demand-chart");
  expect(chart.querySelector("[data-missing]")).toBeNull();
  expect(chart.querySelector("[data-guide]")).toBeNull();
  expect(screen.getByTestId("scale-demand-legend").textContent).toBe("Running: NoneWaiting: NoneTask sandboxes the server can run");
});

// Sandbox memory

test("the memory line says the most a run used of what is kept, and how many reached their limit", () => {
  const GB = 1024 ** 3;
  const said = (at_limit: number) => {
    cleanup();
    draw(<ScaleMemory memory={{ runs: 2400, most_bytes: 2.9 * GB, kept_bytes: 8 * GB, at_limit }} days={28} />);
    return screen.getByTestId("scale-memory").textContent;
  };
  const used = "A run used at most 2.9 GB of the 8 GB kept for it, in 2,400 runs over 28 days.";
  expect(said(0)).toBe(`${used} None reached its limit. Set the limit in Configuration, Harness profiles.`);
  expect(said(1)).toContain("1 reached its limit.");
  expect(said(3)).toContain("3 reached their limit.");
  expect(screen.getByRole("link", { name: "Configuration, Harness profiles" }).getAttribute("href")).toBe("/config?kind=profiles");
  cleanup();
  draw(<ScaleMemory memory={{ runs: 0, most_bytes: null, kept_bytes: 8 * GB, at_limit: 0 }} days={28} />);
  expect(screen.getByTestId("scale-memory").textContent).toBe("No run's memory is recorded yet.");
});

// Resizes

const RESIZE: VmResize = { at: "2026-12-08T12:09:00+00:00", machine_type: "e2-highmem-16", from_machine_type: "e2-standard-32", asked_by: "ada", outcome: "done", tries: 1, stopped_seconds: 240 };

test("the resizes say from which size to which, who asked, how it went and how long no sandbox could start", () => {
  draw(
    <ScaleResizes
      resizes={[
        { ...RESIZE, at: "2026-12-09T12:00:00+00:00", outcome: null, stopped_seconds: null },
        RESIZE,
        { ...RESIZE, at: "2026-12-07T12:00:00+00:00", outcome: "failed", tries: 3, stopped_seconds: null },
        { ...RESIZE, at: "2026-12-06T12:00:00+00:00", outcome: "replaced", stopped_seconds: null },
        { ...RESIZE, at: "2026-12-05T12:00:00+00:00", outcome: "canceled", stopped_seconds: null },
        { ...RESIZE, at: "2026-12-04T12:00:00+00:00", asked_by: null, tries: null, stopped_seconds: null },
        { ...RESIZE, at: "2026-12-03T12:00:00+00:00", asked_by: "auto-scaling", outcome: null, when_quiet: true, stopped_seconds: null },
        // What a viewer who reads no other user is served: a person asked, and their name is left out.
        { ...RESIZE, at: "2026-12-02T12:00:00+00:00", asked_by: undefined, stopped_seconds: null },
      ]}
    />,
  );
  const rows = within(screen.getByTestId("scale-resizes")).getAllByRole("listitem").map((row) => row.textContent ?? "");
  expect(rows).toHaveLength(8);
  expect(rows[0]).toContain("Waits for a deploy");
  expect(rows[1]).toMatch(/^e2-standard-32 to e2-highmem-16Dec 8, 2026, .*Asked for by adaDoneNo task sandbox could start for 4 min$/);
  expect(rows[2]).toContain("Failed in 3 deploys");
  expect(rows[3]).toContain("Replaced by a later size");
  expect(rows[4]).toContain("Canceled");
  expect(rows[5]).toMatch(/Not asked for on this pageDone$/);
  expect(rows[6]).toMatch(/Auto-scalingWaits for a quiet moment$/);
  expect(rows[7]).toMatch(/Asked for by a sysadminDone$/);
});
