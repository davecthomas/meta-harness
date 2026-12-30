import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { api } from "../../api";
import { timeOrDay } from "../../display";
import { theme } from "../../theme";
import type { HealthEvents as Events } from "./api";
import { HealthEvents } from "./HealthEvents";

afterEach(() => vi.unstubAllGlobals());

const NOW = "2026-12-22T10:00:00Z";
const FINE = { good: true, at: NOW, says: "", signature: "" };
const EVENTS: Events = {
  arrival: { ...FINE, seconds: 0.31 },
  loss: { ...FINE, at: null },
  changes: FINE,
  passes: [
    { name: "goal turn", on: [], why: "It reads every goal at each turn.", by_event: 0, by_timer: 1240, last_ran: null, last_error: "no room" },
    { name: "label watch", on: ["config_changed", "goal_created"], why: "", by_event: 3, by_timer: 12, last_ran: NOW, last_error: "" },
  ],
};

function draw(events: Partial<Events> = {}, status = 200) {
  const body = status === 200 ? { ...EVENTS, ...events } : { detail: "the planner is starting" };
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } })));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <HealthEvents />
      </MemoryRouter>
    </MantineProvider>,
  );
}

const states = () => ["arrival", "loss", "changes"].map((name) => screen.getByTestId(`events-${name}`).getAttribute("data-state"));

test("three lines say that events arrive, that none was lost and that every change had one", async () => {
  draw();
  const part = await screen.findByTestId("health-events");
  expect(within(part).getByRole("heading", { name: "Events" })).toBeTruthy();
  expect(screen.getByTestId("events-arrival").textContent).toBe(`Events arrive in 0.3 sChecked ${timeOrDay(NOW)}`);
  expect(screen.getByTestId("events-loss").textContent).toBe("No event lost in the last day");
  expect(screen.getByTestId("events-changes").textContent).toBe(`Every change had its eventChecked ${timeOrDay(NOW)}`);
  expect(states()).toEqual(["good", "good", "good"]);
  expect(within(part).queryByRole("link")).toBeNull();
  expect(within(part).queryByText("goal turn")).toBeNull();
});

test("a line that is not good gives its problem's own words and links to its card", async () => {
  const lost = { good: false, at: NOW, says: "events this service recorded were lost: 3", signature: "sig-lost" };
  draw({ loss: lost });
  const line = await screen.findByTestId("events-loss");
  expect(line.getAttribute("data-state")).toBe("attention");
  expect(within(line).getByText("Events were lost in the last day")).toBeTruthy();
  expect(within(line).getByText(lost.says)).toBeTruthy();
  expect(within(line).getByText(`Last seen ${timeOrDay(NOW)}`)).toBeTruthy();
  expect(within(line).getByRole("link", { name: "See the problem" }).getAttribute("href")).toBe("/sysadmin/health?q=sig-lost&view=all");
});

test("a problem System health has not kept yet has words and no link", async () => {
  draw({ arrival: { good: false, at: NOW, says: "The last event the planner sent did not come back.", signature: "", seconds: null } });
  const line = await screen.findByTestId("events-arrival");
  expect(within(line).getByText("An event did not arrive")).toBeTruthy();
  expect(within(line).getByText("The last event the planner sent did not come back.")).toBeTruthy();
  expect(within(line).queryByRole("link")).toBeNull();
});

test("a check that has not run says so, and one that cannot tell says why", async () => {
  const unknown = { good: null, at: null, says: "", signature: "" };
  const why = "The planner could not look for changes with no event: no room";
  draw({ arrival: { ...unknown, seconds: null }, changes: { ...unknown, says: why } });
  expect((await screen.findByTestId("events-arrival")).textContent).toBe("Not checked yet: whether events arrive");
  expect(screen.getByTestId("events-changes").textContent).toBe(why);
  expect(states()).toEqual(["info", "good", "warn"]);
});

test("opening the part lists each pass: what wakes it or why no event can, its turns and its last error", async () => {
  draw();
  const show = await screen.findByRole("button", { name: "Show 2 background passes" });
  expect(show.getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(show);
  const table = screen.getByTestId("rows-table");
  const [, turn, watch] = within(table).getAllByRole("row");
  expect(within(turn).getAllByRole("cell").map((c) => c.textContent)).toEqual([
    "goal turn", "Its timer alone. It reads every goal at each turn.", "0", "1,240", "Not yet", expect.stringContaining("o room"),
  ]);
  expect(within(watch).getAllByRole("cell").map((c) => c.textContent)).toEqual([
    "label watch", "config_changedgoal_created", "3", "12", timeOrDay(NOW), "None",
  ]);
  fireEvent.click(screen.getByRole("button", { name: "Hide 2 background passes" }));
  expect(screen.queryByTestId("rows-table")).toBeNull();
});

test("a read that failed says so in place of the lines", async () => {
  draw({}, 409);
  expect((await screen.findByTestId("read-failed")).textContent).toContain("Could not read how Muxxy's events are doing: the planner is starting");
  expect(screen.queryByTestId("events-loss")).toBeNull();
  cleanup();
});

test("the part is read each minute, since no event says that a check found nothing wrong", () => {
  expect(api.healthEvents().about.every?.ms).toBe(60_000);
});
