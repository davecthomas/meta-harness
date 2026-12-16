import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { changed } from "../../data";
import { AUTONOMY, AutonomyPicker, approvesItself, mergesItself, type Autonomy } from "./autonomy";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function show(offered: Autonomy[] | null, value: Autonomy = "standard") {
  vi.stubGlobal("fetch", () =>
    Promise.resolve(
      offered === null
        ? new Response(JSON.stringify({ detail: "down" }), { status: 400, headers: { "Content-Type": "application/json" } })
        : new Response(JSON.stringify({ autonomy_modes: offered }), { status: 200, headers: { "Content-Type": "application/json" } }),
    ),
  );
  render(<MantineProvider theme={theme}><AutonomyPicker label="How much Muxxy does without asking" value={value} onChange={() => undefined} /></MantineProvider>);
}

test("YOLO is offered only where the sysadmin allows it", async () => {
  show(["ask", "standard", "full", "yolo"]);
  expect((await screen.findByTestId("autonomy-yolo")).textContent).toBe("YOLO");
  expect(screen.getByTestId("autonomy-full")).toBeTruthy();
});

test("a level the sysadmin left out is not offered", async () => {
  show(["standard", "full"]);
  await waitFor(() => expect(screen.queryByTestId("autonomy-ask")).toBeNull());
  expect(screen.queryByTestId("autonomy-yolo")).toBeNull();
  expect(screen.getByTestId("autonomy-full")).toBeTruthy();
});

test("when the offered levels cannot be read, every level but YOLO is offered", async () => {
  show(null);
  expect(await screen.findByTestId("autonomy-ask")).toBeTruthy();
  expect(screen.queryByTestId("autonomy-yolo")).toBeNull();
});

test("a goal at a level no longer offered still shows it chosen", async () => {
  show(["ask", "standard", "full"], "yolo");
  expect(await screen.findByTestId("autonomy-yolo")).toBeTruthy();
  expect(screen.getByTestId("autonomy-says").textContent).toContain("approves its own plan");
});

test("an account or config change reads the autonomy levels again", async () => {
  let offered: Autonomy[] = ["ask", "standard", "full"];
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ autonomy_modes: offered }), { status: 200, headers: { "Content-Type": "application/json" } })));
  render(<MantineProvider theme={theme}><AutonomyPicker label="How much Muxxy does without asking" value="standard" onChange={() => undefined} /></MantineProvider>);
  expect(await screen.findByTestId("autonomy-ask")).toBeTruthy();
  expect(screen.queryByTestId("autonomy-yolo")).toBeNull();
  // A sysadmin offers YOLO: every page showing the picker offers it, with no reload.
  offered = ["standard", "full", "yolo"];
  await act(() => changed({ kinds: ["config"] }));
  expect(await screen.findByTestId("autonomy-yolo")).toBeTruthy();
  expect(screen.queryByTestId("autonomy-ask")).toBeNull();
  offered = ["ask", "standard"];
  await act(() => changed({ kinds: ["account"] }));
  expect(await screen.findByTestId("autonomy-ask")).toBeTruthy();
  expect(screen.queryByTestId("autonomy-full")).toBeNull();
});

test("YOLO merges its own pull requests, as Assertive does", () => {
  expect([mergesItself("ask"), mergesItself("standard"), mergesItself("full"), mergesItself("yolo")]).toEqual([false, false, true, true]);
});

test("only YOLO approves its own plan", () => {
  expect([approvesItself("ask"), approvesItself("standard"), approvesItself("full"), approvesItself("yolo")]).toEqual([false, false, false, true]);
});

test("Assertive says you approve the plan", () => {
  expect(AUTONOMY.full.says).toContain("You approve the plan");
});
