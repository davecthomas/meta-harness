import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { api, type AutoscaleStanding, type Scale, type ServersCost, type ServersModel, type TaskServer, type VmDemand, type VmNow } from "../../api";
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

// The main server runs 12 task sandboxes and costs $543 per month. Each added one runs 7 more for $278.82.
const cost = (servers: number): ServersCost => {
  const servers_per_month = 543 + 278.82 * servers;
  const per_month = 2098 + servers_per_month;
  return { servers, slots: 12 + 7 * servers, servers_per_month, per_month, per_task: per_month / 100 };
};

const MODEL: ServersModel = { rows: [0, 1, 2, 3].map(cost), now: cost(1), pick: 2, other_per_month: 2098, unpriced: "" };

const SCALE: Scale = {
  from: "2026-12-01", to: "2026-12-07", cloud_connected: true, ai_usd: 420, cloud_usd: 364, compute_engine_usd: 350,
  delivered: 23, region: "us-central1",
  deploys_url: "https://github.com/octo/muxxy/actions/workflows/deploy.yml",
  by_servers: MODEL,
  demand: {
    days: ["2026-12-03", "2026-12-04", "2026-12-05"].map((day) => ({ day, recorded: true, demand: 22, alive: 19, waiting: 3, slots: 19, waited_minutes: 0 })),
    slots_needed: 22, came_from: ["2026-12-04", "2026-12-05"], minutes: 10, repeat_days: 2, days_read: 28, days_recorded: 28, marks: [],
  },
  autoscale: {
    on: false, limit: 300, up_to: 1, waits: "", more: 0, goes: [], comes: [], tasks: 0, after: null, tries: 0, raise_to: null, needed: 9, days_read: 28,
    can_run: 14, usd_per_month: 543, server: { machine_type: "e2-highmem-8", slots: 7, usd_per_month: 278.82 }, room_for_one: true,
  },
  memory: { runs: 0, most_bytes: null, kept_bytes: 8 * 1024 ** 3, at_limit: 0 },
  resizes: [],
  headroom: { percent: 0, busiest: 22, room: 14, days: 7, low: true, per_day: 0 },
};

const NOW: VmNow = { sandboxes: 3, limit: 14, waiting: 0, longest_wait_since: null, tasks_in_flight: 9, drain: null };

// What the parts of the page that every task changes read, each on its own.
const LIVE: Record<string, unknown> = { "/v1/costs/scale/now": NOW, "/v1/costs/scale/servers": { servers: [{ key: "control", name: "Main server", machine_type: "n2-standard-48", room: 14, state: "ready", in_use: 3, usd_per_month: 543 }] } };

const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

function show(found: Scale = SCALE, at = "/sysadmin/scale") {
  vi.stubGlobal("fetch", (url: string) => json(url === "/v1/costs/scale" ? found : (LIVE[url] ?? {})));
  render(<MantineProvider theme={theme}><MemoryRouter initialEntries={[at]}><ScalePage /></MemoryRouter></MantineProvider>);
}

// The address as the page left it.
const Address = () => <output data-testid="address">{useLocation().search}</output>;

test("the page opens at the servers there are, and picking a row models another number without changing anything", async () => {
  show();
  expect((await screen.findByTestId("scale-pick")).textContent).toBe("1 added server, 19 task sandboxes");
  const figures = () => screen.getByTestId("scale-figures").textContent ?? "";
  expect(figures()).toContain("Per month with these servers$2,920Same as now");
  expect(figures()).toContain("Per task with these servers$29.20Same as now");

  fireEvent.click(screen.getByRole("button", { pressed: false, name: /^3 added servers/ }));
  expect(screen.getByTestId("scale-pick").textContent).toBe("3 added servers, 33 task sandboxes");
  expect(figures()).toContain("$3,477$558 more per month than now");
  expect(figures()).toContain("$34.77$5.58 more per task than now");
  expect(figures()).toContain("At the demand Muxxy sizes forAll run22 task sandboxes at once. Now: 19 run, 3 wait");
  expect(screen.getByRole("button", { pressed: true }).getAttribute("data-servers")).toBe("3");
});

test("there is a row for each number, with now and Muxxy's pick, and its bar in the servers' part and the rest", async () => {
  show();
  const costs = await screen.findByTestId("scale-costs");
  expect(costs.textContent).toMatch(/^Per month, by added serversServersAI and other cloud/);
  const rows = within(costs).getAllByRole("button");
  expect(rows.map((row) => row.textContent)).toEqual([
    "0 added servers, 12 task sandboxes$2,641 per month$26.41 per task",
    "1 added server, 19 task sandboxesNow$2,920 per month$29.20 per task",
    "2 added servers, 26 task sandboxesMuxxy's pick$3,199 per month$31.99 per task",
    "3 added servers, 33 task sandboxes$3,477 per month$34.77 per task",
  ]);
  const parts = within(rows[3]).getAllByTitle(/per month$/);
  expect(parts.map((part) => part.title)).toEqual(["Servers $1,379 per month", "AI and other cloud $2,098 per month"]);
  // The dearest number fills the width, split as its costs are.
  expect(parts.map((part) => Math.round(parseFloat(part.style.width)))).toEqual([40, 60]);
  cleanup();
  forget();
  show({ ...SCALE, by_servers: { ...MODEL, pick: 1 } });
  expect((await screen.findByRole("button", { name: /^1 added server,/ })).textContent).toContain("Now, Muxxy's pick");
});

test("the servers are under the tiles, before the rest", async () => {
  show();
  const servers = await screen.findByTestId("scale-servers");
  expect(servers.previousElementSibling).toBe(screen.getByTestId("scale-now"));
  expect(servers.nextElementSibling).toBe(screen.getByTestId("scale-autoscale"));
});

test("the first tile is the headroom the page's own read gives, and there is none when that read has none", async () => {
  show();
  await screen.findByTestId("scale-servers");
  await waitFor(() => expect(screen.getByTestId("scale-now").textContent).toMatch(/^Headroom0%FlatBusiest in 7 days: 22 wanted, 14 fitTask sandboxes in use3 of 14/));
  cleanup();
  forget();
  show({ ...SCALE, headroom: null });
  await screen.findByTestId("scale-servers");
  await waitFor(() => expect(screen.getByTestId("scale-now").textContent).toMatch(/^Task sandboxes in use3 of 14/));
});

test("one who may only read the page models a number and is offered nothing that changes anything", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push(`${init?.method ?? "GET"} ${url}`);
    return json(LIVE[url] ?? SCALE);
  });
  render(<MantineProvider theme={theme}><MemoryRouter><Holds level="read"><ScalePage /></Holds></MemoryRouter></MantineProvider>);

  fireEvent.click(await screen.findByRole("button", { pressed: false, name: /^0 added servers/ }));
  expect(screen.getByTestId("scale-pick").textContent).toBe("0 added servers, 12 task sandboxes");
  for (const name of [/^Add/, /^Remove/, /^Change/, /^Edit/]) expect(screen.queryByRole("button", { name })).toBeNull();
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

test("the slider goes from none to the most the limit allows, with the number now marked", async () => {
  show();
  const thumb = await screen.findByRole("slider", { name: "Added servers" });
  const steps = () => [...document.querySelectorAll("[data-step]")].map((step) => step.textContent);
  expect(steps()).toEqual(["0", "1 now", "2", "3"]);
  for (const _ of [1, 2, 3, 4]) fireEvent.keyDown(thumb, { key: "ArrowRight" });
  expect(screen.getByTestId("scale-pick").textContent).toBe("3 added servers, 33 task sandboxes");
  for (const _ of [1, 2, 3, 4]) fireEvent.keyDown(thumb, { key: "ArrowLeft" });
  expect(screen.getByTestId("scale-pick").textContent).toBe("0 added servers, 12 task sandboxes");
});

test("with more servers than a lowered limit allows, the slider ends at the limit and the tiles still compare with now", async () => {
  show({ ...SCALE, by_servers: { ...MODEL, rows: MODEL.rows.slice(0, 2), now: cost(3), pick: 1 } });
  expect((await screen.findByTestId("scale-pick")).textContent).toBe("1 added server, 19 task sandboxes");
  expect([...document.querySelectorAll("[data-step]")].map((step) => step.textContent)).toEqual(["0", "1"]);
  expect(screen.getByTestId("scale-figures").textContent).toContain("$2,920$558 less per month than now");
});

test("the address opens the page at a number, keeps the one picked, and any other value opens it at the servers there are", async () => {
  const pickAt = async (address: string) => {
    cleanup();
    forget();
    show(SCALE, `/sysadmin/scale?${address}`);
    return (await screen.findByTestId("scale-pick")).textContent;
  };
  expect(await pickAt("servers=0")).toBe("0 added servers, 12 task sandboxes");
  const now = "1 added server, 19 task sandboxes";
  // A link from when the page modeled the main server's machine type.
  expect(await pickAt("size=n2-highmem-32")).toBe(now);
  for (const other of ["servers=9", "servers=-1", "servers=1.5", "servers=", "servers=two"]) expect(await pickAt(other)).toBe(now);

  cleanup();
  forget();
  vi.stubGlobal("fetch", (url: string) => json(url === "/v1/costs/scale" ? SCALE : (LIVE[url] ?? {})));
  render(<MantineProvider theme={theme}><MemoryRouter initialEntries={["/sysadmin/scale"]}><ScalePage /><Address /></MemoryRouter></MantineProvider>);
  fireEvent.click(await screen.findByRole("button", { name: /^2 added servers/ }));
  expect(screen.getByTestId("address").textContent).toBe("?servers=2");
});

test("a server whose machine type has no price is named, with the way to add its price, in place of the model", async () => {
  show({ ...SCALE, by_servers: { ...MODEL, rows: [], now: null, unpriced: "n2-standard-48" } });
  expect((await screen.findByTestId("scale-unpriced")).textContent).toBe("Machine prices has no price for n2-standard-48. To see what the servers cost, add it in Configuration, Machine prices.");
  expect(screen.getByRole("link", { name: "Configuration, Machine prices" }).getAttribute("href")).toBe("/config?kind=machine_prices");
  expect(screen.queryByTestId("scale-figures")).toBeNull();
});

test("with no day recorded the page draws no chart, and still says what the servers can run", async () => {
  show({ ...SCALE, demand: { ...SCALE.demand!, days: SCALE.demand!.days.map((d) => ({ ...d, recorded: false, demand: 0, alive: 0 })), slots_needed: 0, came_from: [], days_recorded: 0 } });
  expect((await screen.findByTestId("scale-autoscale-said")).textContent).toBe("The servers can run 14 task sandboxes at once, for about $543 per month.");
  expect(screen.queryByTestId("scale-demand")).toBeNull();
  expect(screen.queryByTestId("scale-changes")).toBeNull();
  expect(screen.getByTestId("scale-memory").textContent).toBe("No run's memory is recorded yet.");
  expect(screen.getByTestId("scale-figures").textContent).toContain("No day's demand is recorded yet.");
});

test("a planner that has yet to restart, which serves no model of the servers, still shows the rest of the page", async () => {
  const { by_servers: _model, ...before } = SCALE;
  show(before);
  expect(await screen.findByTestId("scale-autoscale")).toBeTruthy();
  expect(screen.getByTestId("scale-demand")).toBeTruthy();
  expect(screen.queryByTestId("scale-slider")).toBeNull();
});

test("the task sandboxes in use and the servers are read again on each change and by no clock, and the cost model is not", async () => {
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
  // A drain, and the most task sandboxes at once: the cost model changes with the config too.
  await act(() => changed({ kinds: ["config"] }));
  expect(read()).toEqual(["/v1/costs/scale", ...both]);
  // Any user's task that got or left a task sandbox.
  await act(() => changed({ kinds: ["sandboxes"] }));
  expect(read()).toEqual(both);
  await pass(50_000);
  expect(read(), "nothing changed").toEqual([]);
  expect([api.costsScaleNow(), api.costsScaleServers()].map(({ about }) => about.every)).toEqual([undefined, undefined]);
});

test("a price list problem points at its field", () => {
  expect(reasonTarget("machine_prices", {}, "machines.2.usd_per_hour needs the machine's price per hour in dollars, above 0")).toBe("machines.2.usd_per_hour");
  expect(reasonTarget("machine_prices", {}, "region needs the Google Cloud region the prices are for, such as us-central1")).toBe("region");
  expect(reasonTarget("machine_prices", {}, "disk_usd_per_gb_month needs the price of a GB of disk per month in dollars, above 0 and at most 10, such as 0.10")).toBe("disk_usd_per_gb_month");
});

// The Auto-scaling box

// What the info beside a name says, by the name of its button.
async function infoOf(name: string): Promise<string | null> {
  fireEvent.mouseEnter(await screen.findByRole("button", { name }));
  return (await screen.findByRole("tooltip")).textContent;
}

// Draws the page with these settings saved and the servers standing so. Returns every send, and answers a save of the
// settings as the service does, and a press as `press` says.
function showScaling(standing: Partial<AutoscaleStanding>, { settings = {}, at = "/sysadmin/scale", refuse, press = { started: true, why: "" }, status = 200, level = "change", servers = [] }: {
  settings?: Record<string, unknown>; at?: string; refuse?: string; press?: unknown; status?: number; level?: Level; servers?: TaskServer[];
} = {}) {
  const sent: { url: string; body: any }[] = [];
  let document = settings;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method && init.method !== "GET") {
      const body = JSON.parse(String(init.body));
      sent.push({ url, body });
      if (url !== "/v1/config/advanced") return json(press, status);
      if (refuse) return json({ detail: { reasons: [refuse] } }, 422);
      document = body.document;
    }
    if (url === "/v1/config/advanced") return json({ kind: "advanced", version: 4, document });
    if (url === "/v1/config") return json({ kinds: [], source: "db", advanced: { autoscale: { type: "switch", section: "runs", default: false }, added_servers_month_usd: { type: "whole_dollars", section: "runs", default: 300, least: "0", above: false, most: "1500" } } });
    if (url === "/v1/costs/scale/servers" && servers.length) return json({ servers });
    return json(url === "/v1/costs/scale" ? { ...SCALE, autoscale: { ...SCALE.autoscale, ...standing } } : (LIVE[url] ?? {}));
  });
  render(<MantineProvider theme={theme}><MemoryRouter initialEntries={[at]}><Holds level={level}><ScalePage /></Holds></MemoryRouter></MantineProvider>);
  return sent;
}

const LIMIT = "Most to spend on added servers per month";
const PRESS = "/v1/costs/scale/servers";
const TWO = { key: "mh-server-2", name: "Server 2" };
const THREE = { key: "mh-server-3", name: "Server 3" };

test("one press turns auto-scaling on, and the save keeps the other settings and drops the two that are gone", async () => {
  const sent = showScaling({}, { settings: { task_steps: 40, autoscale_ceiling: "n2-highmem-64", autoscale_floor: "e2-highmem-8" } });
  fireEvent.click(await screen.findByRole("switch", { name: "Auto-scaling" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/config/advanced", body: { document: { task_steps: 40, autoscale: true }, note: "Changed on Scale and cost" } }]));
});

test("a save the service refuses says why under its field", async () => {
  const why = "autoscale must be true or false";
  showScaling({}, { refuse: why });
  fireEvent.click(await screen.findByRole("switch", { name: "Auto-scaling" }));
  expect(await screen.findByText(why)).toBeTruthy();
});

test("the limit shows how many servers it holds, and saves an amount in its range alone", async () => {
  const sent = showScaling({ up_to: 1 });
  const box = await screen.findByTestId("scale-autoscale");
  await waitFor(() => expect(within(box).getByTestId("scale-up-to").textContent).toBe("Up to 1 server"));
  expect(box.textContent).toContain("$300");
  fireEvent.click(screen.getByRole("button", { name: `Edit ${LIMIT}` }));
  const field = screen.getByRole("textbox", { name: LIMIT });
  fireEvent.change(field, { target: { value: "2000" } });
  fireEvent.keyDown(field, { key: "Enter" });
  expect(await screen.findByText("At most 1500")).toBeTruthy();
  expect(sent).toEqual([]);
  fireEvent.change(field, { target: { value: "900" } });
  fireEvent.keyDown(field, { key: "Enter" });
  await waitFor(() => expect(sent).toEqual([{ url: PRESS, body: { limit: 900 } }]));
});

test("a link to the limit opens its field, and so does Change the limit beside Add a server", async () => {
  showScaling({ room_for_one: false }, { at: "/sysadmin/scale?field=added_servers_month_usd" });
  expect(await screen.findByRole("textbox", { name: LIMIT })).toBeTruthy();
  fireEvent.keyDown(screen.getByRole("textbox", { name: LIMIT }), { key: "Escape" });
  expect(screen.queryByRole("textbox", { name: LIMIT })).toBeNull();
  expect((await screen.findByTestId("scale-add")).textContent).toBe("Change the limitAnother server goes over the $300 limit.");
  fireEvent.click(screen.getByRole("button", { name: "Change the limit" }));
  expect(await screen.findByRole("textbox", { name: LIMIT })).toBeTruthy();
});

test("the info says what a task sandbox is, and that the slider changes nothing", async () => {
  expect(TASK_SANDBOX_INFO).toBe("A task sandbox is where Muxxy works on one task. More task sandboxes mean more tasks worked on at the same time.");
  for (const [name, info] of [["About Task sandboxes in use", TASK_SANDBOX_INFO], ["About Added servers", "Servers that hold only task sandboxes. The slider shows what another number would cost, and changes nothing."]]) {
    showScaling({});
    expect(await infoOf(name)).toBe(info);
    cleanup();
    forget();
  }
});

test("the tile's info says the spare Muxxy keeps, and nothing of it when there is none", async () => {
  const info = async (spare: Partial<VmDemand>) => {
    cleanup();
    forget();
    show({ ...SCALE, demand: { ...SCALE.demand!, ...spare } });
    fireEvent.mouseEnter(await screen.findByRole("button", { name: "About At the demand Muxxy sizes for" }));
    return (await screen.findByRole("tooltip")).textContent;
  };
  const demand = "The most task sandboxes work wanted for 10 minutes in a row on 2 of the last 28 days, against how many these servers run. Two days next to each other count once.";
  expect(await info({ spare_percent: 15, slots_with_spare: 26 })).toBe(`${demand} Muxxy keeps room for that plus 15% spare.`);
  expect(await info({ spare_percent: 0, slots_with_spare: 22 })).toBe(demand);
  expect(await info({})).toBe(demand);
  // The tile itself says how the demand goes, with no spare in it.
  expect(screen.getByTestId("scale-figures").textContent).toContain("22 task sandboxes at once");
});

// Each case's buttons, with what each sends, and whether the deploys are linked.
test.each<[string, Partial<AutoscaleStanding>, [string, unknown][], boolean]>([
  ["the servers hold the work", {}, [], false],
  ["off, and the work needs more", { waits: "off_more", more: 2 }, [["Add 2 servers", { add: 2 }]], false],
  ["off, and the work needs less", { waits: "off_less", more: 1, goes: [TWO] }, [["Remove 1 server", { remove: "mh-server-2" }]], false],
  ["the record is too short", { on: true, waits: "days" }, [], false],
  ["a deploy adds one", { on: true, waits: "adding", more: 1, comes: [TWO] }, [], true],
  ["one waits for the next start", { on: true, waits: "add_waits", more: 1, comes: [TWO], after: "2026-12-25T22:10:00+00:00" }, [["Add it now", { now: true }]], false],
  ["one goes, with tasks on it", { on: true, waits: "removing", more: 1, goes: [TWO], tasks: 3 }, [["Keep it", { keep: "mh-server-2" }]], false],
  ["an empty one waits for the next start", { on: true, waits: "remove_waits", more: 1, goes: [TWO], after: "2026-12-25T22:10:00+00:00" }, [["Remove it now", { now: true }], ["Keep it", { keep: "mh-server-2" }]], false],
  ["a deploy removes one", { on: true, waits: "removing_now", more: 1, goes: [TWO] }, [], true],
  ["one takes another's place", { on: true, waits: "replacing", more: 1, goes: [TWO], comes: [THREE] }, [], false],
  ["the limit allows fewer", { on: true, waits: "limit", more: 2, raise_to: 900 }, [["Raise the limit to $900", { raise_to: 900 }]], false],
  ["no limit a sysadmin may set holds them", { on: true, waits: "limit", more: 9, raise_to: null }, [], false],
  ["no deploy could add one", { on: true, waits: "failed", comes: [TWO], tries: 3 }, [["Try again", { now: true }]], true],
])("the box offers what the case calls for: %s", async (_, standing, offered, deploys) => {
  for (const [name, body] of offered) {
    const sent = showScaling(standing);
    fireEvent.click(await screen.findByRole("button", { name }));
    // A higher limit asks first (the test below).
    if (standing.waits === "limit") fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name }));
    await waitFor(() => expect(sent).toEqual([{ url: PRESS, body }]));
    cleanup();
    forget();
  }
  showScaling(standing);
  await screen.findByRole("switch", { name: "Auto-scaling" });
  const box = within(screen.getByTestId("scale-autoscale"));
  const buttons = box.queryAllByRole("button").map((button) => button.textContent).filter(Boolean);
  expect(buttons).toEqual(offered.map(([name]) => name));
  expect(box.queryAllByRole("link").map((link) => link.getAttribute("href"))).toEqual(deploys ? [SCALE.deploys_url] : []);
  cleanup();
  forget();
  // One who may only read the page sees the sentence, and no button.
  showScaling(standing, { level: "read" });
  expect(await screen.findByTestId("scale-autoscale-said")).toBeTruthy();
  for (const [name] of offered) expect(screen.queryByRole("button", { name })).toBeNull();
});

test.each<[string, boolean, string]>([
  ["on", true, "Added servers can cost up to $900 per month. Muxxy adds 2 servers, for about $558 more per month."],
  ["off", false, "Added servers can cost up to $900 per month. You can then add 2 servers, for about $558 more per month."],
])("raising the limit asks first, and says what it makes room for with auto-scaling %s", async (_, on, says) => {
  const sent = showScaling({ on, waits: "limit", more: 2, raise_to: 900 });
  fireEvent.click(await screen.findByRole("button", { name: "Raise the limit to $900" }));
  const dialog = within(await screen.findByRole("dialog", { name: "Raise the limit to $900?" }));
  expect(dialog.getByText(says)).toBeTruthy();
  fireEvent.click(dialog.getByRole("button", { name: "Not now" }));
  expect(sent).toEqual([]);
});

test.each<[string, AutoscaleStanding["waits"], string]>([
  ["the Auto-scaling box, while work needs a server", "no_type", "scale-autoscale"],
  ["the place of Add a server, while it needs none", "", "scale-add"],
])("with no machine type that fits, the page says so once, with the way to add one: in %s", async (_, waits, at) => {
  showScaling({ on: true, waits, more: waits ? 1 : 0, server: null, up_to: 0, room_for_one: false });
  const place = within(await screen.findByTestId(at));
  await screen.findByRole("region", { name: "Main server" });
  expect(screen.getAllByText("No machine type in Machine prices holds 1 to 8 task sandboxes.")).toHaveLength(1);
  expect(screen.getAllByRole("link", { name: "Open Machine prices" })).toHaveLength(1);
  expect(place.getByText("No machine type in Machine prices holds 1 to 8 task sandboxes.")).toBeTruthy();
  expect(place.getByRole("link", { name: "Open Machine prices" }).getAttribute("href")).toBe("/config?kind=machine_prices");
  expect(screen.queryByRole("button", { name: "Add a server" })).toBeNull();
  await screen.findByRole("switch", { name: "Auto-scaling" });
  expect(screen.queryByTestId("scale-up-to"), "the limit holds no server nothing is known of").toBeNull();
});

test("a deploy GitHub would not start says why, and links the deploys", async () => {
  showScaling({ on: true, waits: "add_waits", more: 1, comes: [TWO] }, { press: { started: false, why: "GitHub answered 502" } });
  fireEvent.click(await screen.findByRole("button", { name: "Add it now" }));
  expect((await screen.findByTestId("scale-unstarted")).textContent).toBe("GitHub did not start a deploy: GitHub answered 502");
  expect(screen.getByRole("link", { name: "Deploys on GitHub" }).getAttribute("href")).toBe(SCALE.deploys_url);
});

test("Add a server says what one holds and costs, is busy from the press, and shows an error message under it", async () => {
  const sent = showScaling({}, { press: { detail: "A deploy is removing Server 1 now." }, status: 409 });
  expect((await screen.findByTestId("scale-add")).textContent).toBe("Add a server7 more task sandboxes for about $279 per month.");
  const button = screen.getByRole("button", { name: "Add a server" });
  fireEvent.click(button);
  expect([button.getAttribute("aria-busy"), button.textContent]).toEqual(["true", "Adding…"]);
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("A deploy is removing Server 1 now. Nothing changed.");
  expect(button.parentElement?.contains(failed)).toBe(true);
  expect(sent).toEqual([{ url: PRESS, body: { add: 1 } }]);
  cleanup();
  forget();
  showScaling({ on: true });
  expect((await screen.findByTestId("scale-add")).textContent).toContain("per month. Auto-scaling turns off.");
});

const SERVER: TaskServer = { key: "mh-server-1", name: "Server 1", machine_type: "e2-highmem-8", room: 7, state: "ready", in_use: 3, usd_per_month: 278.82 };
const MAIN: TaskServer = { ...SERVER, key: "control", name: "Main server", machine_type: "e2-highmem-16", room: 12 };

test("Remove asks first and says when the server goes, and the main server has none", async () => {
  const sent = showScaling({ on: true }, { servers: [MAIN, SERVER] });
  fireEvent.click(await screen.findByRole("button", { name: "Remove Server 1" }));
  expect(screen.queryByRole("button", { name: "Remove Main server" })).toBeNull();
  const dialog = await screen.findByRole("dialog");
  expect(dialog.textContent).toContain("Server 1 takes no new tasks and goes once its 3 tasks finish. Auto-scaling turns off.");
  expect(sent, "nothing is sent before the answer").toEqual([]);
  fireEvent.click(within(dialog).getByRole("button", { name: "Remove Server 1" }));
  await waitFor(() => expect(sent).toEqual([{ url: PRESS, body: { remove: "mh-server-1" } }]));
});

test("Remove on an empty server says a deploy starts now, and nothing of auto-scaling while that is off", async () => {
  showScaling({ on: false }, { servers: [MAIN, { ...SERVER, in_use: 0 }] });
  fireEvent.click(await screen.findByRole("button", { name: "Remove Server 1" }));
  expect((await screen.findByRole("dialog")).textContent).toContain("Server 1 takes no new tasks, and a deploy that starts now removes it.");
  expect(screen.getByRole("dialog").textContent).not.toContain("Auto-scaling");
});

test("a server that is to go offers Keep it, and none while a deploy removes or replaces it", async () => {
  const goes = [{ key: "mh-server-1", name: "Server 1" }];
  const sent = showScaling({ waits: "removing", more: 1, goes, tasks: 3 }, { servers: [MAIN, { ...SERVER, state: "finishing" }] });
  const block = within(await screen.findByRole("region", { name: "Server 1" }));
  fireEvent.click(await block.findByRole("button", { name: "Keep it" }));
  await waitFor(() => expect(sent).toEqual([{ url: PRESS, body: { keep: "mh-server-1" } }]));
  for (const waits of ["removing_now", "replacing", "adding"] as const) {
    cleanup();
    forget();
    showScaling({ waits, more: 1, goes, comes: waits === "removing_now" ? [] : [TWO] }, { servers: [MAIN, SERVER] });
    const now = within(await screen.findByRole("region", { name: "Server 1" }));
    await screen.findByTestId("scale-autoscale-said");
    expect(now.queryByRole("button"), waits).toBeNull();
  }
});

test.each<[string, Partial<AutoscaleStanding>, Level, number]>([
  ["with tasks on it", { on: true, waits: "removing", tasks: 3 }, "change", 1],
  ["empty", { on: true, waits: "remove_waits", after: "2026-12-25T22:10:00+00:00" }, "change", 1],
  ["with auto-scaling off", { on: false, waits: "removing", tasks: 3 }, "change", 0],
  ["to a reader, who has no button", { on: true, waits: "removing", tasks: 3 }, "read", 0],
])("the page says once that Keep it turns auto-scaling off: a server that is to go, %s", async (_, standing, level, times) => {
  showScaling({ ...standing, more: 1, goes: [{ key: "mh-server-1", name: "Server 1" }] }, { level, servers: [MAIN, { ...SERVER, state: "finishing" }] });
  await screen.findByRole("region", { name: "Server 1" });
  await screen.findByTestId("scale-autoscale-said");
  expect(screen.queryAllByRole("button", { name: "Keep it" })).toHaveLength(level === "change" ? 2 : 0);
  expect(screen.queryAllByText("Keep it turns Auto-scaling off.")).toHaveLength(times);
});

test("a Muxxy dev or a user sees each server and its cost, and no button", async () => {
  showScaling({}, { servers: [MAIN, SERVER], level: "read" });
  const block = await screen.findByRole("region", { name: "Server 1" });
  await screen.findByTestId("scale-autoscale-said");
  expect(block.textContent).toContain("3 of 7 task sandboxes in use" + "$279 per month");
  expect(within(block).queryByRole("button")).toBeNull();
  expect(screen.queryByTestId("scale-add")).toBeNull();
});
