import { fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { Scale, ScaleSize } from "../../api";
import { forget } from "../../data";
import { theme } from "../../theme";
import { Holds } from "../../access";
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
};

const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

function show(found: Scale = SCALE, restart?: (body: { machine_type: string }) => unknown) {
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/costs/scale/restart" && restart) return json(restart(JSON.parse(String(init?.body))));
    return json(url === "/v1/costs/scale" ? found : {});
  });
  render(<MantineProvider theme={theme}><MemoryRouter><ScalePage /></MemoryRouter></MantineProvider>);
}

test("the page opens on the size Muxxy runs on, and picking a row models another without changing anything", async () => {
  show();
  expect((await screen.findByTestId("scale-pick")).textContent).toBe("14 on n2-standard-48");
  const figures = () => screen.getByTestId("scale-figures").textContent ?? "";
  expect(figures()).toContain("$3,800");
  expect(figures()).toContain("Same as now");
  expect(screen.getByText("14 now")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { pressed: false, name: /4 slots/ }));
  expect(screen.getByTestId("scale-pick").textContent).toBe("4 on e2-highmem-8");
  expect(figures()).toContain("$1,438 less per month than now");
  expect(figures()).toContain("2 run, 6 wait");
  expect(figures()).toContain("Now: all run");
  expect(screen.getByRole("button", { pressed: true }).getAttribute("data-size")).toBe("e2-highmem-8");
});

test("one who may only read the page models a size and is offered no restart", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push(`${init?.method ?? "GET"} ${url}`);
    return json(SCALE);
  });
  render(<MantineProvider theme={theme}><MemoryRouter><Holds level="read"><ScalePage /></Holds></MemoryRouter></MantineProvider>);

  fireEvent.click(await screen.findByRole("button", { pressed: false, name: /4 slots/ }));
  expect(screen.getByTestId("scale-pick").textContent).toBe("4 on e2-highmem-8");
  expect(screen.queryByTestId("scale-restart")).toBeNull();
  expect(screen.queryByRole("button", { name: /Restart/ })).toBeNull();
  expect(new Set(asked)).toEqual(new Set(["GET /v1/costs/scale"]));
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
    vi.stubGlobal("fetch", (url: string) => json(url === "/v1/costs/scale" ? found : {}));
    return { ask, canceled: null, started: true, why: "" };
  });
  const button = await screen.findByRole("button", { name: "Restart with new settings" });
  expect((button as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByTestId("scale-restart-note").textContent).toBe("Muxxy runs on this size now. Pick another size to model it.");

  fireEvent.click(screen.getByRole("button", { pressed: false, name: /12 slots/ }));
  expect(screen.getByTestId("scale-restart-note").textContent).toContain("Moves Muxxy to e2-highmem-16 with 12 run slots.");
  fireEvent.click(screen.getByRole("button", { name: "Restart with new settings" }));
  expect(await screen.findByRole("button", { name: "Restart asked" })).toBeTruthy();
  expect(asked).toEqual(["e2-highmem-16"]);
  expect(screen.getByTestId("scale-restart-note").textContent).toContain("Muxxy restarts on e2-highmem-16 at the next deploy.");
  expect(screen.getByRole("link", { name: "Deploys on GitHub" }).getAttribute("href")).toBe(SCALE.deploys_url);

  // Back on the size it runs, the button keeps it there, which cancels the ask.
  fireEvent.click(screen.getByRole("button", { pressed: false, name: /14 slots/ }));
  expect(screen.getByRole("button", { name: "Stay on n2-standard-48" })).toBeTruthy();
  expect(screen.getByTestId("scale-restart-note").textContent).toBe("A restart on e2-highmem-16 waits for a deploy.");
});

test("an ask whose deploys did not bring the VM to it says so, and the button asks again", async () => {
  show({ ...SCALE, ask: { asked_at: "2026-12-08T12:00:00+00:00", machine_type: "e2-highmem-8", asked_by: "ada", tries: 3, settled_at: "2026-12-08T15:00:00+00:00", outcome: "failed" } });
  expect((await screen.findByTestId("scale-restart-failed")).textContent).toBe("The restart on e2-highmem-8 failed in 3 deploys. Deploys on GitHub");
  fireEvent.click(screen.getByRole("button", { pressed: false, name: /4 slots/ }));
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

test("a price list problem points at its field", () => {
  expect(reasonTarget("machine_prices", {}, "machines.2.usd_per_hour needs the machine's price per hour in dollars, above 0")).toBe("machines.2.usd_per_hour");
  expect(reasonTarget("machine_prices", {}, "region needs the Google Cloud region the prices are for, such as us-central1")).toBe("region");
});

test("Restart is busy from the press, and a refusal shows under it", async () => {
  let answer: (status: number, body: unknown) => void = () => undefined;
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/costs/scale/restart") return new Promise<Response>((resolve) => (answer = (status, body) => resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }))));
    return json(url === "/v1/costs/scale" ? SCALE : {});
  });
  render(<MantineProvider theme={theme}><MemoryRouter><ScalePage /></MemoryRouter></MantineProvider>);
  await screen.findByRole("button", { name: "Restart with new settings" });
  fireEvent.click(screen.getByRole("button", { pressed: false, name: /12 slots/ }));
  const button = screen.getByRole("button", { name: "Restart with new settings" });
  fireEvent.click(button);
  expect(button.getAttribute("aria-busy")).toBe("true");
  expect(button.textContent).toBe("Asking…");
  answer(409, { detail: "A deploy is running." });
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("A deploy is running. Nothing changed.");
  expect(button.parentElement?.contains(failed)).toBe(true);
});
