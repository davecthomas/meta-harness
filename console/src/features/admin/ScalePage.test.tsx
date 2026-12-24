import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { api, type AutoscaleStanding, type Scale, type ScaleSize, type VmDemand, type VmNow } from "../../api";
import { changed, forget } from "../../data";
import { fakeTime, pass } from "../../testClock";
import { theme } from "../../theme";
import { Holds, type Level } from "../../access";
import { TASK_SANDBOX_INFO } from "../config/advanced";
import { reasonTarget } from "../config/staging";
import { ScalePage } from "./ScalePage";

afterEach(() => {
  vi.unstubAllGlobals();
  forget();
});

const size = (machine_type: string, slots: number, per_month: number, more: Partial<ScaleSize> = {}): ScaleSize => ({
  machine_type, vcpus: 16, memory_gib: 128, usd_per_hour: 0.72, slots,
  vm_per_day: 17.35, per_day: per_month / 30.4, per_month, per_task: per_month / 100, waits: 0, current: false, ...more,
});

const SCALE: Scale = {
  from: "2026-12-01", to: "2026-12-07", cloud_connected: true, ai_usd: 420, cloud_usd: 364, compute_engine_usd: 350,
  other_per_day: 69.01, delivered: 23, busiest: { at: "2026-12-05T10:00:00+00:00", tasks: 8 },
  current: { machine_type: "n2-standard-48", slots: 14 }, region: "us-central1",
  ask: null, max_tries: 3, deploys_url: "https://github.com/octo/muxxy/actions/workflows/deploy.yml",
  sizes: [
    size("e2-highmem-8", 4, 2362, { waits: 6 }),
    size("e2-highmem-16", 12, 2625),
    size("n2-standard-48", 14, 3800, { current: true }),
  ],
  demand: {
    days: ["2026-12-03", "2026-12-04", "2026-12-05"].map((day) => ({ day, recorded: true, demand: 8, alive: 8, waiting: 0, slots: 14, waited_minutes: 0 })),
    slots_needed: 8, came_from: ["2026-12-04", "2026-12-05"], minutes: 10, repeat_days: 2, days_read: 28, days_recorded: 28, marks: [],
  },
  plan: {
    machine_type: "e2-highmem-16", later_machine_type: null, slots_needed: 8, days: [{ day: "2026-12-04", demand: 8 }, { day: "2026-12-05", demand: 8 }],
    days_above: 0, counted_above: 0, days_read: 28, days_recorded: 28, minutes: 10, repeat_days: 2, worked_out_at: "2026-12-05T18:00:00+00:00",
    runs: { machine_type: "n2-standard-48", slots: 14 }, case: "smaller",
  },
  autoscale: { on: false, ceiling: null, floor: null, waits: "off", machine_type: "e2-highmem-16", tries: 0, not_before: null, by: null },
  memory: { runs: 0, most_bytes: null, kept_bytes: 8 * 1024 ** 3, at_limit: 0 },
  resizes: [],
};

const NOW: VmNow = { sandboxes: 3, limit: 14, waiting: 0, longest_wait_since: null, tasks_in_flight: 9, drain: null };

// What the parts of the page that every task changes read, each on its own.
const LIVE: Record<string, unknown> = { "/v1/costs/scale/now": NOW, "/v1/costs/scale/servers": { servers: [{ name: "Main server", machine_type: "n2-standard-48", room: 14, state: "ready", in_use: 3 }] } };

const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

function show(found: Scale = SCALE, restart?: (body: { machine_type: string }) => unknown, at = "/sysadmin/scale") {
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/costs/scale/restart" && restart) return json(restart(JSON.parse(String(init?.body))));
    return json(url === "/v1/costs/scale" ? found : (LIVE[url] ?? {}));
  });
  render(<MantineProvider theme={theme}><MemoryRouter initialEntries={[at]}><ScalePage /></MemoryRouter></MantineProvider>);
}

test("the page opens on the size Muxxy runs on, and picking a row models another without changing anything", async () => {
  show();
  expect((await screen.findByTestId("scale-pick")).textContent).toBe("14 on n2-standard-48");
  const figures = () => screen.getByTestId("scale-figures").textContent ?? "";
  expect(figures()).toContain("$3,800");
  expect(figures()).toContain("Same as now");
  expect(screen.getByText("14 now")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { pressed: false, name: /^4 task sandboxes/ }));
  expect(screen.getByTestId("scale-pick").textContent).toBe("4 on e2-highmem-8");
  expect(figures()).toContain("$1,438 less per month than now");
  expect(figures()).toContain("At the demand Muxxy sizes for");
  expect(figures()).toContain("4 run, 4 wait");
  expect(figures()).toContain("8 task sandboxes at once. Now: all run");
  expect(screen.getByRole("button", { pressed: true }).getAttribute("data-size")).toBe("e2-highmem-8");
});

test("the servers are under the three tiles, before the rest", async () => {
  show();
  const servers = await screen.findByTestId("scale-servers");
  expect(servers.previousElementSibling).toBe(screen.getByTestId("scale-now"));
  expect(servers.nextElementSibling).toBe(screen.getByTestId("scale-autoscale"));
});

test("one who may only read the page models a size and is offered no restart", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push(`${init?.method ?? "GET"} ${url}`);
    return json(LIVE[url] ?? SCALE);
  });
  render(<MantineProvider theme={theme}><MemoryRouter><Holds level="read"><ScalePage /></Holds></MemoryRouter></MantineProvider>);

  fireEvent.click(await screen.findByRole("button", { pressed: false, name: /^4 task sandboxes/ }));
  expect(screen.getByTestId("scale-pick").textContent).toBe("4 on e2-highmem-8");
  expect(screen.queryByTestId("scale-restart")).toBeNull();
  expect(screen.queryByRole("button", { name: /Restart/ })).toBeNull();
  // The page only reads: nothing it sends may change anything.
  expect(asked).toContain("GET /v1/costs/scale");
  expect(asked.filter((sent) => !sent.startsWith("GET "))).toEqual([]);
});

test("the basis line says what the model is made of, and where the prices are changed", async () => {
  show();
  const basis = await screen.findByTestId("scale-basis");
  expect(basis.textContent).toContain("From Dec 1 to Dec 7: 23 tasks merged, $420.00 of AI and $364.00 of Google Cloud, $350.00 of it Compute Engine.");
  expect(screen.getByRole("link", { name: "Configuration, Machine prices" }).getAttribute("href")).toBe("/config?kind=machine_prices");
});

test("the Restart button is off at the size Muxxy runs, and on another size asks for it and says a deploy brings it", async () => {
  const asked: string[] = [];
  const ask = { asked_at: "2026-12-08T12:00:00+00:00", machine_type: "e2-highmem-16", asked_by: "ada", tries: 0, settled_at: null, outcome: null };
  let found = SCALE;
  show(SCALE, (body) => {
    asked.push(body.machine_type);
    found = { ...SCALE, ask };
    vi.stubGlobal("fetch", (url: string) => json(url === "/v1/costs/scale" ? found : (LIVE[url] ?? {})));
    return { ask, canceled: null, started: true, why: "" };
  });
  const button = await screen.findByRole("button", { name: "Restart with new settings" });
  expect((button as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByTestId("scale-restart-note").textContent).toBe("Muxxy runs on this size now. Pick another size to model it.");

  fireEvent.click(screen.getByRole("button", { pressed: false, name: /^12 task sandboxes/ }));
  expect(screen.getByTestId("scale-restart-note").textContent).toContain("Moves Muxxy to a server for 12 task sandboxes (e2-highmem-16).");
  fireEvent.click(screen.getByRole("button", { name: "Restart with new settings" }));
  expect(await screen.findByRole("button", { name: "Restart asked" })).toBeTruthy();
  expect(asked).toEqual(["e2-highmem-16"]);
  expect(screen.getByTestId("scale-restart-note").textContent).toContain("Muxxy restarts on a server for 12 task sandboxes (e2-highmem-16) at the next deploy.");
  expect(screen.getByRole("link", { name: "Deploys on GitHub" }).getAttribute("href")).toBe(SCALE.deploys_url);

  // Back on the size it runs, the button keeps it there, which cancels the ask.
  fireEvent.click(screen.getByRole("button", { pressed: false, name: /^14 task sandboxes/ }));
  expect(screen.getByRole("button", { name: "Stay on n2-standard-48" })).toBeTruthy();
  expect(screen.getByTestId("scale-restart-note").textContent).toBe("A restart on a server for 12 task sandboxes (e2-highmem-16) waits for a deploy.");
});

test("an ask whose deploys did not bring the VM to it says so, and the button asks again", async () => {
  show({ ...SCALE, ask: { asked_at: "2026-12-08T12:00:00+00:00", machine_type: "e2-highmem-8", asked_by: "ada", tries: 3, settled_at: "2026-12-08T15:00:00+00:00", outcome: "failed" } });
  expect((await screen.findByTestId("scale-restart-failed")).textContent).toBe("The restart on a server for 4 task sandboxes (e2-highmem-8) failed in 3 deploys. Deploys on GitHub");
  fireEvent.click(screen.getByRole("button", { pressed: false, name: /^4 task sandboxes/ }));
  expect((screen.getByRole("button", { name: "Restart with new settings" }) as HTMLButtonElement).disabled).toBe(false);
});

test("the slider steps through each run slot count once, and a count two machine types share picks the cheaper", async () => {
  show({ ...SCALE, sizes: [SCALE.sizes[0], size("e2-standard-16", 4, 2500), ...SCALE.sizes.slice(1)] });
  const thumb = await screen.findByRole("slider");
  expect(["4", "12", "14 now"].map((label) => screen.getAllByText(label).length)).toEqual([1, 1, 1]);
  fireEvent.keyDown(thumb, { key: "ArrowLeft" });
  expect(screen.getByTestId("scale-pick").textContent).toMatch(/^12 on e2-highmem-16/);
  fireEvent.keyDown(thumb, { key: "ArrowLeft" });
  expect(screen.getByTestId("scale-pick").textContent).toMatch(/^4 on e2-highmem-8/);
});

test("the address opens the page at a size, and a size the list lacks opens it at the one Muxxy runs", async () => {
  show(SCALE, undefined, "/sysadmin/scale?size=e2-highmem-8");
  expect((await screen.findByTestId("scale-pick")).textContent).toBe("4 on e2-highmem-8");
  cleanup();
  forget();
  show(SCALE, undefined, "/sysadmin/scale?size=z9-huge-1");
  expect((await screen.findByTestId("scale-pick")).textContent).toBe("14 on n2-standard-48");
});

test("Muxxy's pick is named in its row, and the button above picks it", async () => {
  show();
  const row = await screen.findByRole("button", { name: /Muxxy's pick/ });
  expect(row.getAttribute("data-size")).toBe("e2-highmem-16");
  expect(screen.getByTestId("scale-autoscale-said").textContent).toBe("Auto-scaling is off. Muxxy would move to a server for 12 task sandboxes (e2-highmem-16).");
  fireEvent.click(screen.getByRole("button", { name: "Pick e2-highmem-16" }));
  expect(screen.getByTestId("scale-pick").textContent).toBe("12 on e2-highmem-16");
});

test("with no day recorded the page says so and draws no chart", async () => {
  show({ ...SCALE, plan: null, demand: { ...SCALE.demand!, days: SCALE.demand!.days.map((d) => ({ ...d, recorded: false, demand: 0, alive: 0 })), slots_needed: 0, came_from: [], days_recorded: 0 } });
  expect((await screen.findByTestId("scale-autoscale-said")).textContent).toBe("Muxxy has no record of demand yet.");
  expect(screen.queryByTestId("scale-demand")).toBeNull();
  expect(screen.queryByTestId("scale-resizes")).toBeNull();
  expect(screen.getByTestId("scale-memory").textContent).toBe("No run's memory is recorded yet.");
  expect(screen.getByTestId("scale-figures").textContent).toContain("No day's demand is recorded yet.");
});

test("a planner that has yet to restart, which serves none of the new facts, still shows the sizes", async () => {
  const { demand: _demand, plan: _plan, autoscale: _autoscale, memory: _memory, resizes: _resizes, ...before } = SCALE;
  show(before);
  expect((await screen.findByTestId("scale-pick")).textContent).toBe("14 on n2-standard-48");
  expect(screen.queryByTestId("scale-autoscale")).toBeNull();
});

test("the task sandboxes in use and the servers are read again on each change and every 15 seconds, and the sizes are not", async () => {
  fakeTime();
  const reads: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    reads.push(url);
    return json(url === "/v1/costs/scale" ? SCALE : (LIVE[url] ?? {}));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><ScalePage /></MemoryRouter></MantineProvider>);
  await pass(0);
  const read = () => reads.splice(0).filter((url) => url.startsWith("/v1/costs/")).sort();
  const both = ["/v1/costs/scale/now", "/v1/costs/scale/servers"];
  expect(read()).toEqual(["/v1/costs/scale", ...both]);
  await act(() => changed({ kinds: ["task"] }));
  expect(read()).toEqual(both);
  // A drain, and the most task sandboxes at once: the sizes change with the config too.
  await act(() => changed({ kinds: ["config"] }));
  expect(read()).toEqual(["/v1/costs/scale", ...both]);
  // Another user's task, and a server that stops, are told by no event.
  await pass(15_000);
  expect(read(), "both on one pace, so the tile and the boxes agree").toEqual(both);
  expect([api.costsScaleNow(), api.costsScaleServers()].map(({ about }) => about.every?.ms)).toEqual([15_000, 15_000]);
});

test("a price list problem points at its field", () => {
  expect(reasonTarget("machine_prices", {}, "machines.2.usd_per_hour needs the machine's price per hour in dollars, above 0")).toBe("machines.2.usd_per_hour");
  expect(reasonTarget("machine_prices", {}, "region needs the Google Cloud region the prices are for, such as us-central1")).toBe("region");
});

test("Restart is busy from the press, and a refusal shows under it", async () => {
  let answer: (status: number, body: unknown) => void = () => undefined;
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/costs/scale/restart") return new Promise<Response>((resolve) => (answer = (status, body) => resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }))));
    return json(url === "/v1/costs/scale" ? SCALE : (LIVE[url] ?? {}));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><ScalePage /></MemoryRouter></MantineProvider>);
  await screen.findByRole("button", { name: "Restart with new settings" });
  fireEvent.click(screen.getByRole("button", { pressed: false, name: /^12 task sandboxes/ }));
  const button = screen.getByRole("button", { name: "Restart with new settings" });
  fireEvent.click(button);
  expect(button.getAttribute("aria-busy")).toBe("true");
  expect(button.textContent).toBe("Asking…");
  answer(409, { detail: "A deploy is running." });
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("A deploy is running. Nothing changed.");
  expect(button.parentElement?.contains(failed)).toBe(true);
});

// The Auto-scaling box

const CHOICES = { type: "choice", section: "runs", default: null };

// What the info beside a name says, by the name of its button.
async function infoOf(name: string): Promise<string | null> {
  fireEvent.mouseEnter(await screen.findByRole("button", { name }));
  return (await screen.findByRole("tooltip")).textContent;
}

// Draws the page with these settings saved. Returns every send, and answers a save of the settings as the service does.
function showScaling(standing: Partial<AutoscaleStanding>, settings: Record<string, unknown> = {}, at = "/sysadmin/scale", refuse?: string, press: unknown = { ask: null, canceled: null, started: true, why: "" }, level: Level = "change", scale: Scale = SCALE) {
  const sent: { url: string; body: any }[] = [];
  const choices = { ...CHOICES, choices: scale.sizes.map((s) => s.machine_type) };
  let document = settings;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method && init.method !== "GET") {
      const body = JSON.parse(String(init.body));
      sent.push({ url, body });
      if (url !== "/v1/config/advanced") return json(press);
      if (refuse) return json({ detail: { reasons: [refuse] } }, 422);
      document = body.document;
    }
    if (url === "/v1/config/advanced") return json({ kind: "advanced", version: 4, document });
    if (url === "/v1/config") return json({ kinds: [], source: "db", advanced: { autoscale: { type: "switch", section: "runs", default: false }, autoscale_ceiling: choices, autoscale_floor: choices } });
    return json(url === "/v1/costs/scale" ? { ...scale, autoscale: { ...SCALE.autoscale, ...standing } } : (LIVE[url] ?? {}));
  });
  render(<MantineProvider theme={theme}><MemoryRouter initialEntries={[at]}><Holds level={level}><ScalePage /></Holds></MemoryRouter></MantineProvider>);
  return sent;
}

test("the switch and the two sizes save through the settings, each as a version that keeps the rest", async () => {
  const sent = showScaling({}, { task_steps: 40 });
  fireEvent.click(await screen.findByRole("button", { name: "Edit Most task sandboxes at once" }));
  const field = screen.getByRole("combobox", { name: "Most task sandboxes at once" });
  fireEvent.change(field, { target: { value: "z9-huge-1" } });
  fireEvent.keyDown(field, { key: "Enter" });
  expect(await screen.findByText("Machine prices has no size named z9-huge-1: pick one from the list, or leave it empty for automatic")).toBeTruthy();
  expect(sent).toEqual([]);
  fireEvent.change(field, { target: { value: "n2-standard-48" } });
  fireEvent.keyDown(field, { key: "Enter" });
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/config/advanced", body: { document: { task_steps: 40, autoscale_ceiling: "n2-standard-48" }, note: "Changed on Scale and cost" } }]));

  const box = () => screen.getByTestId("scale-autoscale");
  await waitFor(() => expect(box().textContent).toContain("14, $525 per month"));
  fireEvent.click(screen.getByRole("switch", { name: "Auto-scaling" }));
  await waitFor(() => expect(sent).toHaveLength(2));
  expect(sent[1].body.document).toEqual({ task_steps: 40, autoscale_ceiling: "n2-standard-48", autoscale: true });
});

test("a save the service refuses says why under its field", async () => {
  const why = "autoscale_ceiling must be a value from its list on the Advanced tab";
  showScaling({}, { autoscale_ceiling: "n2-highmem-64" }, "/sysadmin/scale", why);
  fireEvent.click(await screen.findByRole("switch", { name: "Auto-scaling" }));
  expect(await screen.findByText(why)).toBeTruthy();
});

const BETWEEN = {
  smallest: { machine_type: "e2-highmem-8", slots: 4, usd_per_month: 263.82 },
  largest: { machine_type: "n2-highmem-48", slots: 44, usd_per_month: 2294.08 },
  now: { machine_type: "e2-highmem-16", slots: 12, usd_per_month: 527.57 },
};

test("one press turns auto-scaling on with no size picked, and an empty limit reads Automatic with the task sandboxes and cost of the size that stands for it", async () => {
  const sent = showScaling({ between: BETWEEN });
  await screen.findByRole("switch", { name: "Auto-scaling" });
  const box = () => screen.getByTestId("scale-autoscale").textContent ?? "";
  expect(box()).toContain("Automatic (44, $2,294 per month)");
  expect(box()).toContain("Automatic (4, $264 per month)");
  expect(box()).not.toContain("None");
  fireEvent.click(screen.getByRole("switch", { name: "Auto-scaling" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/config/advanced", body: { document: { autoscale: true }, note: "Changed on Scale and cost" } }]));
});

// The sizes with what each costs per hour, so each has a cost per month of its own.
const PRICED = { ...SCALE, sizes: [size("e2-highmem-8", 4, 2362, { usd_per_hour: 0.3616 }), size("e2-highmem-16", 12, 2625, { usd_per_hour: 0.7231, current: true }), size("n2-highmem-32", 28, 3627, { usd_per_hour: 2.0962 })] };

test("a saved limit reads as its task sandboxes and its cost per month, and the list names the machine type too", async () => {
  const sent = showScaling({ on: true, ceiling: "n2-highmem-32", floor: "e2-highmem-8" }, { autoscale: true, autoscale_ceiling: "n2-highmem-32", autoscale_floor: "e2-highmem-8" }, "/sysadmin/scale", undefined, undefined, "change", PRICED);
  const field = async (label: string) => (await screen.findByRole("button", { name: `Edit ${label}` })).parentElement?.textContent;
  expect(await field("Most task sandboxes at once")).toBe("28, $1,529 per month");
  expect(await field("Fewest task sandboxes at once")).toBe("4, $264 per month");

  fireEvent.click(screen.getByRole("button", { name: "Edit Most task sandboxes at once" }));
  const input = screen.getByRole<HTMLInputElement>("combobox", { name: "Most task sandboxes at once" });
  expect(input.value).toBe("28, $1,529 per month (n2-highmem-32)");
  fireEvent.change(input, { target: { value: "" } });
  const options = await screen.findAllByRole("option");
  expect(options.map((option) => option.textContent)).toEqual(["4, $264 per month (e2-highmem-8)", "12, $528 per month (e2-highmem-16)", "28, $1,529 per month (n2-highmem-32)"]);
  // The one picked saves its machine type.
  fireEvent.click(options[1]);
  expect(input.value).toBe("12, $528 per month (e2-highmem-16)");
  fireEvent.keyDown(input, { key: "Enter" });
  await waitFor(() => expect(sent.map((s) => s.body.document)).toEqual([{ autoscale: true, autoscale_ceiling: "e2-highmem-16", autoscale_floor: "e2-highmem-8" }]));
});

test("a limit closed as it was saves nothing", async () => {
  const sent = showScaling({ on: true, ceiling: "n2-highmem-32" }, { autoscale: true, autoscale_ceiling: "n2-highmem-32" }, "/sysadmin/scale", undefined, undefined, "change", PRICED);
  fireEvent.click(await screen.findByRole("button", { name: "Edit Most task sandboxes at once" }));
  const input = screen.getByRole("combobox", { name: "Most task sandboxes at once" });
  // Typed as its machine type, it is the size already saved.
  fireEvent.change(input, { target: { value: "n2-highmem-32" } });
  fireEvent.keyDown(input, { key: "Enter" });
  await waitFor(() => expect(screen.queryByRole("combobox")).toBeNull());
  expect(sent).toEqual([]);
});

test.each([
  ["the task sandboxes in use", "About Task sandboxes in use", TASK_SANDBOX_INFO],
  ["the slider", "About Task sandboxes at once", TASK_SANDBOX_INFO],
  ["the most", "What Most task sandboxes at once is", `${TASK_SANDBOX_INFO} This is the largest server auto-scaling may move to, from Machine prices. With none set, it is the largest one there.`],
  ["the fewest", "What Fewest task sandboxes at once is", `${TASK_SANDBOX_INFO} This is the smallest server auto-scaling may move to, from Machine prices. With none set, it is the smallest one there. Set one to keep room for work you know is coming.`],
])("the info says what a task sandbox is, beside %s", async (_, name, info) => {
  expect(TASK_SANDBOX_INFO).toBe("A task sandbox is where Muxxy works on one task. More task sandboxes mean more tasks worked on at the same time.");
  showScaling({});
  expect(await infoOf(name)).toBe(info);
});

test("an emptied size names none until the page has read the sizes with none set there", async () => {
  // The settings were just saved with no size, and the sizes are still the ones read with both set.
  showScaling({ ceiling: "n2-standard-48", floor: "e2-highmem-16", between: { ...BETWEEN, smallest: BETWEEN.now, largest: { ...BETWEEN.largest, machine_type: "n2-standard-48" } } });
  await screen.findByRole("switch", { name: "Auto-scaling" });
  expect(screen.getAllByText("Automatic")).toHaveLength(2);
});

test.each<[string, Partial<AutoscaleStanding>, string | null]>([
  ["on", { on: true, between: BETWEEN }, "The server can run 12 task sandboxes at once now, for $528 per month."],
  ["off", { on: false, between: BETWEEN }, "The server can run 12 task sandboxes at once now, for $528 per month."],
  ["a VM of one slot", { on: true, between: { ...BETWEEN, now: { ...BETWEEN.now, slots: 1 } } }, "The server can run 1 task sandbox at once now, for $528 per month."],
  ["a VM whose price is not known", { on: true, between: { ...BETWEEN, now: { ...BETWEEN.now, usd_per_month: null } } }, "The server can run 12 task sandboxes at once now."],
  ["a VM whose size is not known", { on: true, between: { ...BETWEEN, now: null } }, null],
  ["a VM whose slots are not known", { on: true, between: { ...BETWEEN, now: { ...BETWEEN.now, slots: null } } }, null],
  ["no size it may pick", { on: true, between: null }, null],
  ["a planner that serves no sizes yet", { on: true }, null],
])("the box says how many task sandboxes the server runs now and what it costs: %s", async (_, standing, line) => {
  show({ ...SCALE, autoscale: { ...SCALE.autoscale!, ...standing } });
  await screen.findByTestId("scale-autoscale-said");
  expect(screen.queryByTestId("scale-autoscale-range")?.textContent ?? null).toBe(line);
});

test("the tile's info says the spare Muxxy adds, and nothing of it when there is none", async () => {
  const info = async (spare: Partial<VmDemand>) => {
    cleanup();
    forget();
    show({ ...SCALE, demand: { ...SCALE.demand!, ...spare } });
    fireEvent.mouseEnter(await screen.findByRole("button", { name: "About At the demand Muxxy sizes for" }));
    return (await screen.findByRole("tooltip")).textContent;
  };
  const demand = "The most task sandboxes work wanted for 10 minutes in a row on 2 of the last 28 days, against how many this size can run. Two days next to each other count once.";
  expect(await info({ spare_percent: 15, slots_with_spare: 10 })).toBe(`${demand} Muxxy sizes the server for that plus 15% spare.`);
  expect(await info({ spare_percent: 0, slots_with_spare: 8 })).toBe(demand);
  expect(await info({})).toBe(demand);
  // The tile itself says how the demand goes, with no spare in it.
  expect(screen.getByTestId("scale-figures").textContent).toContain("8 task sandboxes at once");
});

test("a saved size Machine prices no longer lists is marked, and a link opens its field", async () => {
  showScaling({ on: true, waits: "", machine_type: null }, { autoscale: true, autoscale_ceiling: "n2-highmem-64" }, "/sysadmin/scale?field=autoscale_ceiling");
  expect((await screen.findByTestId("autoscale_ceiling-unlisted")).textContent).toBe("Machine prices has no size named n2-highmem-64");
  expect(screen.getByRole("combobox", { name: "Most task sandboxes at once" })).toBeTruthy();
  expect(screen.queryByRole("combobox", { name: "Fewest task sandboxes at once" })).toBeNull();
});

test("a move that waits offers Move now and Stay, each for the size it names", async () => {
  const sent = showScaling({ on: true, waits: "quiet", machine_type: "e2-highmem-16" }, { autoscale: true });
  fireEvent.click(await screen.findByRole("button", { name: "Move now" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/costs/scale/move-now", body: { machine_type: "e2-highmem-16" } }]));
  await waitFor(() => expect(screen.getByRole("button", { name: "Move now" }).getAttribute("aria-busy")).not.toBe("true"));
  fireEvent.click(screen.getByRole("button", { name: "Stay on n2-standard-48" }));
  await waitFor(() => expect(sent[1]).toEqual({ url: "/v1/costs/scale/restart", body: { machine_type: "n2-standard-48" } }));
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
});

test("one who may only read the page sees where auto-scaling stands and is offered no way to change it", async () => {
  const settings = { autoscale: true, autoscale_ceiling: "n2-standard-48" };
  for (const waits of ["quiet", "failed"] as const) {
    // A link to a field opens it only for one who may change it.
    const sent = showScaling({ on: true, waits, machine_type: "e2-highmem-16", tries: 3 }, settings, "/sysadmin/scale?field=autoscale_ceiling", undefined, undefined, "read");
    expect((await screen.findByTestId("scale-autoscale-said")).textContent).toContain("e2-highmem-16");
    const box = screen.getByTestId("scale-autoscale");
    await waitFor(() => expect(box.textContent).toContain("14, $525 per month"));
    for (const name of [/Move now/, /Stay on/, /Try again/, /Edit/]) expect(screen.queryByRole("button", { name })).toBeNull();
    expect(screen.queryByRole("combobox")).toBeNull();
    for (const control of box.querySelectorAll<HTMLInputElement>("input")) expect(control.disabled).toBe(true);
    expect(sent).toEqual([]);
    cleanup();
    forget();
  }
});

test("a deploy GitHub would not start for Move now says why", async () => {
  showScaling({ on: true, waits: "next_deploy", machine_type: "e2-highmem-16" }, { autoscale: true }, "/sysadmin/scale", undefined, { ask: null, canceled: null, started: false, why: "GitHub answered 502" });
  fireEvent.click(await screen.findByRole("button", { name: "Move now" }));
  expect((await screen.findByTestId("scale-unstarted")).textContent).toBe("GitHub did not start a deploy: GitHub answered 502");
});

test("a failed move offers Try again and links the deploys, and one under way links them alone", async () => {
  const sent = showScaling({ on: true, waits: "failed", machine_type: "e2-highmem-16", tries: 3 }, { autoscale: true });
  expect((await screen.findByTestId("scale-autoscale-said")).textContent).toBe("Muxxy could not move to a server for 12 task sandboxes (e2-highmem-16) in 3 deploys.");
  expect(screen.getByRole("link", { name: "Deploys on GitHub" }).getAttribute("href")).toBe(SCALE.deploys_url);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/costs/scale/try-again", body: { machine_type: "e2-highmem-16" } }]));
  cleanup();
  forget();
  showScaling({ on: true, waits: "deploy", machine_type: "e2-highmem-16" }, { autoscale: true });
  expect((await screen.findByTestId("scale-autoscale-said")).textContent).toBe("A deploy is moving Muxxy to a server for 12 task sandboxes (e2-highmem-16).");
  expect(screen.getByRole("link", { name: "Deploys on GitHub" })).toBeTruthy();
  for (const name of ["Move now", "Try again", "Stay on n2-standard-48"]) expect(screen.queryByRole("button", { name })).toBeNull();
});

test("Restart says it turns auto-scaling off while that is on, and leaves Muxxy's own ask to the box", async () => {
  const ask = { asked_at: "2026-12-08T12:00:00+00:00", machine_type: "e2-highmem-16", asked_by: "auto-scaling", tries: 0, settled_at: null, outcome: null };
  show({ ...SCALE, ask, autoscale: { ...SCALE.autoscale!, on: true, waits: "quiet" } });
  fireEvent.click(await screen.findByRole("button", { pressed: false, name: /^12 task sandboxes/ }));
  const note = () => screen.getByTestId("scale-restart-note").textContent;
  expect(note()).toBe("Moves Muxxy to a server for 12 task sandboxes (e2-highmem-16). Running tasks finish first, then Muxxy stops while the server changes size. This turns auto-scaling off.");
  expect((screen.getByRole("button", { name: "Restart with new settings" }) as HTMLButtonElement).disabled).toBe(false);
  fireEvent.click(screen.getByRole("button", { pressed: false, name: /^14 task sandboxes/ }));
  expect(note()).toBe("Muxxy runs on this size now. Pick another size to model it.");
});
