import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { AccessProvider, accessOf, type Access } from "../../access";
import type { AutoscaleStanding, Headroom, ServersChange, VmDemand, VmDemandDay, VmNow } from "../../api";
import { forget } from "../../data";
import { monthDay, time } from "../../display";
import { fakeTime, pass } from "../../testClock";
import { theme } from "../../theme";
import { standingSaid } from "./ScaleAutoscale";
import { ScaleChanges } from "./ScaleChanges";
import { ScaleDemand } from "./ScaleDemand";
import { ScaleMemory } from "./ScaleMemory";
import { ScaleNow } from "./ScaleNow";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  forget();
});

const draw = (part: ReactNode) => render(<MantineProvider theme={theme}><MemoryRouter>{part}</MemoryRouter></MantineProvider>);

// Now

const NOW: VmNow = { sandboxes: 3, limit: 12, waiting: 2, longest_wait_since: "2026-12-04T21:36:00Z", tasks_in_flight: 9, drain: null };

// Draws Now over what its read answers, with the headroom the page's own read gave it, and waits for it.
async function drawNow(now: VmNow | { detail: string }, status = 200, headroom?: Headroom | null): Promise<string> {
  cleanup();
  forget();
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(now), { status, headers: { "Content-Type": "application/json" } })));
  draw(<ScaleNow headroom={headroom} />);
  return (await screen.findByTestId(status === 200 ? "scale-now" : "read-failed")).textContent ?? "";
}

// One of 12 wanted at the busiest of 7 days, as production had it when the figure was drawn first.
const HEADROOM: Headroom = { percent: 91.67, busiest: 1, room: 12, days: 7, low: false, per_day: -2.14 };

// The headroom tile's big number, and the color its arrow has.
const headroomShown = () => {
  const tile = screen.getByText("Headroom").closest(".mantine-Card-root") as HTMLElement;
  const colored = (part: Element | null | undefined) => /color-(red|teal)/.exec(part?.getAttribute("style") ?? "")?.[1] ?? "";
  return { value: colored(within(tile).getByText(/^\d+%$/)), arrow: colored(tile.querySelector("[data-rate] [aria-hidden]")), rate: tile.querySelector("[data-rate]")?.getAttribute("data-rate") };
};

test("Headroom leads the row: the share the busiest of the last days left free, where it is heading and the busiest", async () => {
  const shown = await drawNow(NOW, 200, HEADROOM);
  expect(shown).toContain("Headroom92%Falling 2% per dayBusiest in 7 days: 1 of 12Task sandboxes in use3 of 12");
  // Less headroom is the bad way, the reverse of a cost.
  expect(headroomShown()).toEqual({ value: "", arrow: "red", rate: "falling" });
  // The i says what the number is, how its arrow is drawn and when it is red.
  fireEvent.mouseEnter(screen.getByRole("button", { name: "About Headroom" }));
  expect((await screen.findByText(/^The share of task sandboxes still free when work wanted the most in the last 7 days\./)).textContent).toMatch(/The number is red once that work and the spare room Muxxy keeps no longer fit\.$/);

  // A server came, so the room grew: more headroom is the good way.
  expect(await drawNow({ ...NOW, limit: 19 }, 200, { percent: 47.37, busiest: 10, room: 19, days: 7, low: false, per_day: 6.2 })).toContain("Headroom47%Rising 6% per dayBusiest in 7 days: 10 of 19");
  expect(headroomShown()).toEqual({ value: "", arrow: "teal", rate: "rising" });
});

test("Headroom is red while it is low, and says how many were wanted when they did not fit", async () => {
  expect(await drawNow(NOW, 200, { ...HEADROOM, percent: 8.33, busiest: 11, low: true, per_day: -10 })).toContain("Headroom8%Falling 10% per dayBusiest in 7 days: 11 of 12");
  expect(headroomShown().value).toBe("red");
  expect(await drawNow(NOW, 200, { ...HEADROOM, percent: 0, busiest: 15, low: true, per_day: -0.2 })).toContain("Headroom0%FlatBusiest in 7 days: 15 wanted, 12 fit");
  expect(headroomShown()).toEqual({ value: "red", arrow: "", rate: "flat" });
  // One day on record has no trend, and one day read is said as one.
  expect(await drawNow(NOW, 200, { ...HEADROOM, days: 1, per_day: null })).toContain("Headroom92%Busiest in 1 day: 1 of 12Task");
});

test("with no headroom from the server, the row is the three counts of right now", async () => {
  const three = "Task sandboxes in use3 of 12Waiting for a task sandbox2The longest ";
  expect(await drawNow(NOW, 200, null)).toContain(three);
  expect(screen.queryByText("Headroom")).toBeNull();
  // A planner from before the figure sends none.
  expect(await drawNow(NOW)).toContain(three);
  expect(screen.queryByText("Headroom")).toBeNull();
});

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
  expect(await drawNow({ detail: "the scheduler did not answer" }, 409)).toBe("Could not read the task sandboxes in use: the scheduler did not answer. The page tries again in 30 seconds.");
  expect(screen.queryByTestId("scale-now")).toBeNull();
});

// Auto-scaling

const ONE = { key: "mh-server-1", name: "Server 1" };
const TWO = { key: "mh-server-2", name: "Server 2" };
const THREE = { key: "mh-server-3", name: "Server 3" };
const ON: AutoscaleStanding = {
  on: true, limit: 300, up_to: 1, waits: "", more: 0, goes: [], comes: [], tasks: 0, after: null, tries: 0, raise_to: null, needed: 9, days_read: 28,
  can_run: 19, usd_per_month: 821.39, server: { machine_type: "e2-highmem-8", slots: 7, usd_per_month: 278.82 }, room_for_one: false,
};
const AT = "2026-12-25T22:10:00+00:00";
const at = `${monthDay(AT)} at ${time(AT)}`;

test.each<[string, Partial<AutoscaleStanding>, string]>([
  ["the servers hold the work", {}, "The servers can run 19 task sandboxes at once, for about $821 per month."],
  ["a server has no price", { usd_per_month: null }, "The servers can run 19 task sandboxes at once."],
  ["what the main server runs is not known", { can_run: null, usd_per_month: null }, "Muxxy has not read yet what the main server can run."],
  ["off, and the work needs more", { on: false, waits: "off_more", more: 1, needed: 17, can_run: 12 }, "Work needs 17 task sandboxes, and the servers can run 12."],
  ["off, and the work needs less", { on: false, waits: "off_less", more: 1, goes: [TWO] }, "Work needs 9 task sandboxes, and the servers can run 19."],
  ["Muxxy is about to ask", { waits: "more", more: 1, needed: 17, can_run: 12 }, "Work needs 17 task sandboxes, and the servers can run 12."],
  ["the record is too short", { waits: "days" }, "Muxxy removes a server once it has 28 days of demand on record."],
  ["a deploy adds one", { waits: "adding", more: 1, comes: [ONE] }, "Muxxy is adding a server. Running tasks keep going."],
  ["a deploy adds two", { waits: "adding", more: 2, comes: [ONE, TWO] }, "Muxxy is adding 2 servers. Running tasks keep going."],
  ["one waits for the next start", { waits: "add_waits", more: 1, comes: [ONE], after: AT }, `Muxxy adds a server at the next deploy, or by itself after ${at}.`],
  ["one goes, with tasks on it", { waits: "removing", more: 1, goes: [TWO], tasks: 3 }, "Server 2 goes once its 3 tasks finish."],
  ["one goes, with one task on it", { waits: "removing", more: 1, goes: [TWO], tasks: 1 }, "Server 2 goes once its task finishes."],
  ["two go", { waits: "removing", more: 2, goes: [ONE, TWO], tasks: 5 }, "Server 1 and Server 2 go once their 5 tasks finish."],
  ["an empty one waits for the next start", { waits: "remove_waits", more: 1, goes: [TWO], after: AT }, `Muxxy removes Server 2 at the next deploy, or by itself after ${at}.`],
  ["a deploy removes one", { waits: "removing_now", more: 1, goes: [TWO] }, "Muxxy is removing Server 2. Running tasks keep going."],
  ["one is to take another's place", { waits: "replacing", more: 1, goes: [ONE], comes: [TWO] }, "Server 2 takes Server 1's place at the next deploy or within 24 hours."],
  ["a deploy replaces one", { waits: "adding", more: 1, goes: [ONE], comes: [TWO] }, "Server 2 is taking Server 1's place. Running tasks keep going."],
  ["the limit allows fewer", { waits: "limit", more: 2, raise_to: 900 }, "Work needs 2 more servers than the $300 limit allows."],
  ["the limit allows one fewer", { waits: "limit", more: 1, raise_to: 600 }, "Work needs 1 more server than the $300 limit allows."],
  ["no machine type fits", { waits: "no_type", server: null }, "No machine type in Machine prices holds 1 to 8 task sandboxes."],
  ["no deploy could add one", { waits: "failed", comes: [ONE], tries: 3 }, "Muxxy could not add a server in 3 deploys."],
  ["no deploy could remove one", { waits: "failed", goes: [TWO], tries: 1 }, "Muxxy could not remove Server 2 in 1 deploy."],
  ["no deploy could replace one", { waits: "failed", goes: [ONE], comes: [THREE], tries: 3 }, "Muxxy could not replace Server 1 in 3 deploys."],
])("the box says where adding and removing servers stands: %s", (_, standing, sentence) => {
  expect(standingSaid({ ...ON, ...standing })).toBe(sentence);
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
  expect(screen.getByTestId("scale-demand-legend").textContent).toBe("RunningWaitingNot recordedTask sandboxes the servers can runTask sandboxes needed");

  const tip = (name: RegExp) => {
    fireEvent.focus(within(chart).getByRole("img", { name }));
    return screen.getByTestId("scale-demand-tip").textContent;
  };
  expect(tip(/^Dec 4:/)).toBe("Dec 414 wanted for 10 minutes12Running2Waiting12 task sandboxes the servers can runWork waited in 34 minutes");
  expect(tip(/^Dec 3:/)).toBe("Dec 3Not recorded12 task sandboxes the servers can run");
  expect(tip(/^Dec 5:/)).toBe("Dec 5No task sandbox wanted for 10 minutes in a row12 task sandboxes the servers can runNo work waited");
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
  expect(spare.legend).toBe("RunningWaitingNot recordedTask sandboxes the servers can runTask sandboxes needed with spare");
  expect(spare.info).toMatch(/Two days next to each other count once\. The line adds 15% spare\.$/);
  const none = await line({ spare_percent: 0, slots_with_spare: 14 });
  expect(none).toEqual(needed);
});

test("with every day recorded nothing is shaded, and with no slot needed no line says one is", () => {
  draw(<ScaleDemand demand={{ ...DEMAND, days: DEMAND.days.slice(2, 3), slots_needed: 0, came_from: [], days_recorded: 1, marks: [] }} />);
  const chart = screen.getByTestId("scale-demand-chart");
  expect(chart.querySelector("[data-missing]")).toBeNull();
  expect(chart.querySelector("[data-guide]")).toBeNull();
  expect(screen.getByTestId("scale-demand-legend").textContent).toBe("Running: NoneWaiting: NoneTask sandboxes the servers can run");
});

// Sandbox memory

test("the memory line says the most a run used of what is kept, and how many reached their limit", () => {
  const GB = 1024 ** 3;
  // Drawn for a sysadmin unless the test says who reads (access.ts).
  const said = (at_limit: number, access?: Access) => {
    cleanup();
    const line = <ScaleMemory memory={{ runs: 2400, most_bytes: 2.9 * GB, kept_bytes: 8 * GB, at_limit }} days={28} />;
    draw(access ? <AccessProvider value={access}>{line}</AccessProvider> : line);
    return screen.getByTestId("scale-memory").textContent;
  };
  const used = "A run used at most 2.9 GB of the 8 GB kept for it, in 2,400 runs over 28 days.";
  expect(said(0)).toBe(`${used} None reached its limit. Change the limit in Configuration, Harness profiles`);
  expect(said(1)).toContain("1 reached its limit.");
  expect(said(3)).toContain("3 reached their limit.");
  expect(screen.getByRole("link", { name: "Change the limit in Configuration, Harness profiles" }).getAttribute("href")).toBe("/config?kind=profiles");
  // A Muxxy dev reads Harness profiles, so the link says See. A regular user cannot open it, so they get no link.
  expect(said(0, accessOf({ areas: { scale: "read", profiles: "read" } }))).toBe(`${used} None reached its limit. See the limit in Configuration, Harness profiles`);
  expect(said(0, accessOf({ areas: { scale: "read", profiles: "none" } }))).toBe(`${used} None reached its limit. `);
  expect(screen.queryByRole("link")).toBeNull();
  cleanup();
  draw(<ScaleMemory memory={{ runs: 0, most_bytes: null, kept_bytes: 8 * GB, at_limit: 0 }} days={28} />);
  expect(screen.getByTestId("scale-memory").textContent).toBe("No run's memory is recorded yet.");
});

// Servers added and removed

const CHANGE: ServersChange = { at: "2026-12-08T12:09:00+00:00", added: ["Server 1"], removed: [], machine_type: "e2-highmem-16", from_machine_type: "e2-highmem-16", slots: 19, asked_by: "ada", outcome: "done", tries: 1 };

test("the servers added and removed say which, who asked, how it went and what the servers run after", () => {
  draw(
    <ScaleChanges
      changes={[
        { ...CHANGE, at: "2026-12-10T12:00:00+00:00", outcome: null, slots: null },
        CHANGE,
        { ...CHANGE, at: "2026-12-07T12:00:00+00:00", added: [], removed: ["Server 2"], slots: 12, asked_by: "auto-scaling" },
        { ...CHANGE, at: "2026-12-06T12:00:00+00:00", added: ["Server 3"], removed: ["Server 1"], asked_by: "auto-scaling" },
        { ...CHANGE, at: "2026-12-05T12:00:00+00:00", added: ["Server 4", "Server 5"], outcome: "failed", tries: 3, slots: null },
        { ...CHANGE, at: "2026-12-04T12:00:00+00:00", added: [], removed: ["Server 2"], outcome: "canceled", slots: null },
        { ...CHANGE, at: "2026-12-03T12:00:00+00:00", added: ["Server 3"], removed: ["Server 1"], outcome: "replaced", slots: null },
        // A server deleted on Google Cloud: nobody asked here.
        { ...CHANGE, at: "2026-12-02T12:00:00+00:00", added: [], removed: ["Server 1"], asked_by: null, tries: null, slots: 12 },
        // What a viewer who reads no other user is served: a person asked, and their name is left out.
        { ...CHANGE, at: "2026-12-01T12:00:00+00:00", asked_by: undefined },
        // From before added servers: the main server's machine type.
        { ...CHANGE, at: "2026-11-20T12:00:00+00:00", added: [], from_machine_type: "e2-standard-32", slots: 12 },
        // Muxxy's own: only Auto-scaling adds a server, and it resized the main one before that.
        { ...CHANGE, at: "2026-11-19T12:00:00+00:00", asked_by: "auto-scaling" },
        { ...CHANGE, at: "2026-11-18T12:00:00+00:00", added: [], from_machine_type: "e2-standard-32", slots: 12, asked_by: "auto-scaling" },
      ]}
    />,
  );
  const rows = within(screen.getByTestId("scale-changes")).getAllByRole("listitem").map((row) => row.textContent ?? "");
  expect(rows).toHaveLength(12);
  expect(rows[0]).toMatch(/^Add Server 1Dec 10, 2026, .*Asked for by adaWaits for a deploy$/);
  expect(rows[1]).toMatch(/^Added Server 1Dec 8, 2026, .*Asked for by adaDone19 task sandboxes after$/);
  expect(rows[2]).toMatch(/^Removed Server 2.*MuxxyDone12 task sandboxes after$/);
  expect(rows[3]).toMatch(/^Replaced Server 1 with Server 3.*MuxxyDone19 task sandboxes after$/);
  expect(rows[4]).toMatch(/^Add Server 4 and Server 5.*Failed in 3 deploys$/);
  expect(rows[5]).toMatch(/^Remove Server 2.*Canceled$/);
  expect(rows[6]).toMatch(/^Replace Server 1 with Server 3.*Replaced by a later change$/);
  expect(rows[7]).toMatch(/^Removed Server 1.*Not asked for on this pageDone12 task sandboxes after$/);
  expect(rows[8]).toMatch(/^Added Server 1.*Asked for by a sysadminDone/);
  expect(rows[9]).toMatch(/^e2-standard-32 to e2-highmem-16.*Done12 task sandboxes after$/);
  expect(rows[10]).toMatch(/^Added Server 1.*Auto-scalingDone19 task sandboxes after$/);
  expect(rows[11]).toMatch(/^e2-standard-32 to e2-highmem-16.*Auto-scalingDone12 task sandboxes after$/);
});
