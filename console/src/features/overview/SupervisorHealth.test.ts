import { act, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { createElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { changed } from "../../data";
import { saysOnce } from "../../saysOnce";
import { fakeTime, pass } from "../../testClock";
import { theme } from "../../theme";
import { SupervisorHealth, supervisorTrouble } from "./SupervisorHealth";

test("a supervisor that is keeping up has no trouble to say", () => {
  expect(supervisorTrouble({ every_seconds: 60, last_pass: { at: "2026-11-12T09:59:30Z", error: null, errors: [] } })).toEqual([]);
});

test("a supervisor that is off or failing says so, and one that has not run yet says nothing", () => {
  expect(supervisorTrouble({ every_seconds: 0, last_pass: null })[0]).toContain("turned off");
  expect(supervisorTrouble({ every_seconds: 60, last_pass: null })).toEqual([]);
  const failing = supervisorTrouble({ every_seconds: 60, last_pass: { at: "2026-11-12T09:59:30Z", error: "TaskApiError: 503", errors: ["t-1: KeyError"] } });
  expect(failing).toEqual(["The Task Manager could not check a task: t-1: KeyError"]);
});

afterEach(() => vi.unstubAllGlobals());

// What the page draws for a supervisor state: the card is read from GET /v1/supervisor.
async function card(state: unknown) {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(state), { status: 200, headers: { "Content-Type": "application/json" } })));
  render(createElement(MantineProvider, { theme }, createElement(MemoryRouter, null, createElement(SupervisorHealth))));
  return screen.findByTestId("supervisor-health");
}

const wordings = { "casual.low": "The Task Manager could not finish its last check. It checks again at 10:01 UTC." };

test("a check that fails while the page is open shows when Muxxy says so, and goes once it works again", async () => {
  fakeTime("2026-11-12T10:00:00Z");
  const fine = { every_seconds: 60, last_pass: { at: "2026-11-12T09:59:30Z", error: null, errors: [] as string[] } };
  let state = fine;
  const reads: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/supervisor") reads.push(url);
    return Promise.resolve(new Response(JSON.stringify(state), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(createElement(MantineProvider, { theme }, createElement(MemoryRouter, null, createElement(SupervisorHealth))));
  await pass(3_600_000);
  expect([reads.length, screen.queryByTestId("supervisor-health")]).toEqual([1, null]);
  state = { ...fine, last_pass: { ...fine.last_pass, errors: ["t-1: KeyError"] } };
  await act(() => changed({ kinds: ["muxxy_health"] }));
  expect(screen.getByTestId("supervisor-health").textContent).toContain("The Task Manager could not check a task: t-1: KeyError");
  state = fine;
  await act(() => changed({ kinds: ["muxxy_health"] }));
  expect([reads.length, screen.queryByTestId("supervisor-health")]).toEqual([3, null]);
});

test("a failed pass shows the served sentence once, and Muxxy's own raw error is not drawn again", async () => {
  const said = { text: wordings["casual.low"], raw: "KeyError: t-1", raw_by: "muxxy", kind: null, wordings, until: null, refs: [] };
  const shown = await card({ every_seconds: 60, last_pass: { at: "2026-11-12T09:59:30Z", error: "KeyError: t-1", errors: [] }, said });
  expect(shown.textContent).toContain("could not finish its last check");
  expect(shown.querySelector("[data-testid=said-details]")).toBeNull();
  saysOnce(shown);
});

test("a failed pass whose error is an outside system's keeps that error under Details", async () => {
  const said = { text: wordings["casual.low"], raw: "GitHub answered 502", raw_by: "outside", kind: null, wordings, until: null, refs: [] };
  const shown = await card({ every_seconds: 60, last_pass: { at: "2026-11-12T09:59:30Z", error: "GitHub answered 502", errors: [] }, said });
  expect(shown.querySelector("[data-testid=said-details]")?.textContent).toContain("GitHub answered 502");
  saysOnce(shown);
});
