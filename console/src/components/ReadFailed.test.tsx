import { render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { SupervisorHealth } from "../features/overview/SupervisorHealth";
import { TodaySpend } from "../features/overview/Overview";
import { Activity } from "../features/repos/Activity";
import { theme } from "../theme";
import { ApiError } from "../client";
import { errorText, ReadFailed, UNREACHED } from "./ReadFailed";

// A section that could not read what it lists says so. It never shows nothing, or its empty state, in place of
// a failure: "none" must mean there are none.

afterEach(() => vi.unstubAllGlobals());

test.each([
  ["the Task Manager's state", <SupervisorHealth key="s" />, /Could not read how the Task Manager is doing, so the list below may be missing something: the planner did not answer/],
  ["the pull requests", <Activity key="p" />, /Could not read the pull requests: the planner did not answer\. The page tries again in 30 seconds\./],
  ["today's spend", <TodaySpend key="t" />, /Could not read today's spend: the planner did not answer/],
])("a failed read of %s is said, with what to do", async (_, section, said) => {
  vi.stubGlobal("fetch", () =>
    Promise.resolve(new Response(JSON.stringify({ detail: "the planner did not answer" }), { status: 502, headers: { "Content-Type": "application/json" } })),
  );
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>{section}</MemoryRouter>
    </MantineProvider>,
  );
  expect((await screen.findByTestId("read-failed")).textContent).toMatch(said);
});

test("what an error said of itself shows under Details, and a read with nothing more shows no Details", () => {
  const { rerender } = render(
    <MantineProvider theme={theme}>
      <ReadFailed what="your setup" error={UNREACHED} more="socket hang up" />
    </MantineProvider>,
  );
  const failed = screen.getByTestId("read-failed");
  expect(within(failed).getByText(/Could not read your setup/).textContent).not.toContain("socket hang up");
  expect(within(failed).getByTestId("said-details").textContent).toContain("socket hang up");
  rerender(
    <MantineProvider theme={theme}>
      <ReadFailed what="your setup" error={UNREACHED} more="" />
    </MantineProvider>,
  );
  expect(screen.queryByTestId("said-details")).toBeNull();
});

test("errorText keeps an ApiError's detail and hides any other message", () => {
  expect(errorText(new ApiError(502, "The planner did not answer. Try again."))).toBe("The planner did not answer. Try again.");
  expect(errorText(new TypeError("Failed to fetch"))).toBe("Muxxy could not be reached. Try again.");
});
