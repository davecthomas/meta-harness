import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { createElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { saysOnce } from "../../saysOnce";
import { theme } from "../../theme";
import { SupervisorHealth, supervisorTrouble } from "./SupervisorHealth";

const now = Date.parse("2026-11-12T10:00:00Z");

test("a supervisor that is keeping up has no trouble to say", () => {
  expect(supervisorTrouble({ every_seconds: 60, last_pass: { at: "2026-11-12T09:59:30Z", error: null, errors: [] } }, now)).toEqual([]);
});

test("a supervisor that is off, late, failing or has not run says so", () => {
  expect(supervisorTrouble({ every_seconds: 0, last_pass: null }, now)[0]).toContain("turned off");
  expect(supervisorTrouble({ every_seconds: 60, last_pass: null, late: true }, now)).toEqual(["The Task Manager has not finished checking the tasks yet."]);
  expect(supervisorTrouble({ every_seconds: 60, last_pass: { at: "2026-11-12T09:40:00Z" }, late: true }, now)).toEqual([
    "The Task Manager last finished checking the tasks 20 minutes ago. It should check every 60 seconds.",
  ]);
  const failing = supervisorTrouble({ every_seconds: 60, last_pass: { at: "2026-11-12T09:59:30Z", error: "TaskApiError: 503", errors: ["t-1: KeyError"] } }, now);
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
