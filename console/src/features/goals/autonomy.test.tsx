import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { AutonomyPicker, forgetOfferedModes, approvesItself, mergesItself, type Autonomy } from "./autonomy";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  forgetOfferedModes();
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

test("YOLO merges its own pull requests, as Assertive does", () => {
  expect([mergesItself("ask"), mergesItself("standard"), mergesItself("full"), mergesItself("yolo")]).toEqual([false, false, true, true]);
});

test("only YOLO approves its own plan", () => {
  expect([approvesItself("ask"), approvesItself("standard"), approvesItself("full"), approvesItself("yolo")]).toEqual([false, false, false, true]);
});
