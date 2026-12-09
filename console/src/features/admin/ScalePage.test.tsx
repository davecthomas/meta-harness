import { fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { Scale, ScaleSize } from "../../api";
import { forget } from "../../data";
import { theme } from "../../theme";
import { reasonTarget } from "../config/staging";
import { ScalePage } from "./ScalePage";

afterEach(() => {
  vi.unstubAllGlobals();
  forget();
});

const size = (machine_type: string, slots: number, per_month: number, more: Partial<ScaleSize> = {}): ScaleSize => ({
  machine_type, vcpus: 16, memory_gib: 128, usd_per_hour: 0.72, slots, user_slots: Math.max(slots - 2, 0),
  vm_per_day: 17.35, per_day: per_month / 30.4, per_month, per_task: per_month / 100, waits: 0, current: false, ...more,
});

const SCALE: Scale = {
  from: "2026-12-01", to: "2026-12-07", cloud_connected: true, ai_usd: 420, cloud_usd: 364, compute_engine_usd: 350,
  other_per_day: 69.01, delivered: 23, busiest: { at: "2026-12-05T10:00:00+00:00", tasks: 8 }, system_slots: 2,
  current: { machine_type: "n2-standard-48", slots: 14 }, unpriced: [], region: "us-central1",
  sizes: [
    size("e2-highmem-8", 4, 2362, { waits: 6 }),
    size("e2-highmem-16", 12, 2625),
    size("n2-standard-48", 14, 3800, { current: true }),
  ],
};

function show(found: Scale = SCALE) {
  vi.stubGlobal("fetch", (url: string) =>
    Promise.resolve(new Response(JSON.stringify(url === "/v1/costs/scale" ? found : {}), { status: 200, headers: { "Content-Type": "application/json" } })),
  );
  render(<MantineProvider theme={theme}><MemoryRouter><ScalePage /></MemoryRouter></MantineProvider>);
}

test("the page opens on the size Muxxy runs on, and picking a row models another without changing anything", async () => {
  show();
  expect((await screen.findByTestId("scale-pick")).textContent).toBe("14 on n2-standard-48: 12 for users, 2 for System health");
  const figures = () => screen.getByTestId("scale-figures").textContent ?? "";
  expect(figures()).toContain("$3,800");
  expect(figures()).toContain("Same as now");
  expect(screen.getByText("14 now")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { pressed: false, name: /4 slots/ }));
  expect(screen.getByTestId("scale-pick").textContent).toBe("4 on e2-highmem-8: 2 for users, 2 for System health");
  expect(figures()).toContain("$1,438 less per month than now");
  expect(figures()).toContain("2 run, 6 wait");
  expect(figures()).toContain("Now: all run");
  expect(screen.getByRole("button", { pressed: true }).getAttribute("data-size")).toBe("e2-highmem-8");
});

test("the basis line says what the model is made of, and where the prices are changed", async () => {
  show({ ...SCALE, unpriced: ["n2-standard-64"] });
  const basis = await screen.findByTestId("scale-basis");
  expect(basis.textContent).toContain("From Dec 1 to Dec 7: 23 tasks merged, $420.00 of AI and $364.00 of Google Cloud.");
  expect(basis.textContent).toContain("n2-standard-64 has no price");
  expect(screen.getByRole("link", { name: "Configuration, Machine prices" }).getAttribute("href")).toBe("/config?kind=machine_prices");
});

test("a price list problem points at its field", () => {
  expect(reasonTarget("machine_prices", {}, "machines.2.usd_per_hour needs the machine's price per hour in dollars, above 0")).toBe("machines.2.usd_per_hour");
  expect(reasonTarget("machine_prices", {}, "region needs the Google Cloud region the prices are for, such as us-central1")).toBe("region");
});
