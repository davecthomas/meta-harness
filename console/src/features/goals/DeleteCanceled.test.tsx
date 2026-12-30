import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { Notifications } from "@mantine/notifications";
import { afterEach, expect, test, vi } from "vitest";
import { CHECK_FIRST, NOTHING_CHANGED } from "../../action";
import { GoalsPage } from "./GoalsPage";
import { theme } from "../../theme";

afterEach(() => vi.unstubAllGlobals());

// The person's own goal, with the moves the planner serves its owner (planner/goal_moves.py): a canceled one offers delete.
const goal = (id: string, title: string, status: string) => ({
  id, title, statement: title, status, repos: ["o/r"], label: null, modality: "fix", created_at: "2026-12-01T00:00:00Z", max_usd: null, cost_usd: "0", cost_unknown: false,
  mine: true, moves: status === "canceled" ? ["reopen", "follow_up", "delete"] : status === "met" ? ["reopen", "follow_up"] : ["cancel", "change", "follow_up"],
});

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

// How a test makes a send fail: "lost" does the work and loses the answer, "refused" changes nothing and says why.
type Failing = { delete?: "lost" | "refused"; restore?: "lost" | "refused" };
const REFUSED = "A goal is in use.";

// The goals the server holds, by status; a delete takes the ids sent away and a restore brings them back. `failing`
// says which sends fail, and is read at each send, so a test can let the next one through.
function serve(goals: ReturnType<typeof goal>[], failing: Failing = {}) {
  const sent: string[] = [];
  let hidden: string[] = [];
  const answer = (how: "lost" | "refused" | undefined, body: () => unknown) => {
    if (how === "refused") return respond({ detail: REFUSED }, 409);
    const shown = body();
    return how === "lost" ? Promise.reject(new TypeError("Failed to fetch")) : respond(shown);
  };
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    sent.push(`${init?.method ?? "GET"} ${url}${init?.method === "DELETE" ? ` ${init.body}` : ""}`);
    const at = new URL(url, "http://x");
    if (init?.method === "DELETE") {
      return answer(failing.delete, () => {
        hidden = JSON.parse(init.body as string).goal_ids;
        return { deleted: hidden, left: {} };
      });
    }
    if (at.pathname === "/v1/goals/restore") {
      return answer(failing.restore, () => {
        const back = hidden;
        hidden = [];
        return { restored: back };
      });
    }
    const statuses = (at.searchParams.get("status") ?? "").split(",").filter(Boolean);
    const found = goals.filter((g) => !hidden.includes(g.id) && (!statuses.length || statuses.includes(g.status)));
    // A search gives the same goals, each with how close it is.
    return respond({ goals: at.searchParams.get("q") ? found.map((g) => ({ ...g, similarity: 0.5 })) : found, total: found.length });
  });
  return sent;
}

function show(path: string) {
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/goals" element={<GoalsPage />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("with nothing open, the Goals page opens on the goals that were met", async () => {
  serve([goal("g-1", "Shipped work", "met"), goal("g-2", "Dropped work", "canceled")]);
  show("/goals");
  expect((await screen.findAllByText("Shipped work")).length).toBeGreaterThan(0);
  expect(screen.queryAllByText("Dropped work")).toHaveLength(0);
});

test("Select all, then unchecking one goal, deletes the rest, and Undo brings them back", async () => {
  const sent = serve([goal("g-1", "Dropped one", "canceled"), goal("g-2", "Dropped two", "canceled"), goal("g-3", "Dropped three", "canceled")]);
  show("/goals?show=canceled");
  expect((await screen.findAllByText("Dropped one")).length).toBeGreaterThan(0);
  expect((screen.getByRole("button", { name: "Delete 0 goals" }) as HTMLButtonElement).disabled).toBe(true);

  fireEvent.click(screen.getByRole("checkbox", { name: "Select all" }));
  fireEvent.click(screen.getAllByRole("checkbox", { name: "Select Dropped two" })[0]);
  fireEvent.click(screen.getByRole("button", { name: "Delete 2 goals" }));
  expect(await screen.findByText("Deleted 2 canceled goals.")).toBeTruthy();
  expect(sent).toContain('DELETE /v1/goals {"goal_ids":["g-1","g-3"]}');
  await waitFor(() => expect(screen.queryAllByText("Dropped one")).toHaveLength(0));
  expect(screen.getAllByText("Dropped two").length).toBeGreaterThan(0);

  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  expect((await screen.findAllByText("Dropped one")).length).toBeGreaterThan(0);
});

const CANCELED = [goal("g-1", "Dropped one", "canceled"), goal("g-2", "Dropped two", "canceled")];

// Checks every canceled goal and presses Delete.
async function deleteBoth() {
  show("/goals?show=canceled");
  expect((await screen.findAllByText("Dropped one")).length).toBeGreaterThan(0);
  fireEvent.click(screen.getByRole("checkbox", { name: "Select all" }));
  fireEvent.click(screen.getByRole("button", { name: "Delete 2 goals" }));
}

test("a delete with no answer says Muxxy may have deleted the goals, never that they were not deleted, and the list shows which happened", async () => {
  serve(CANCELED, { delete: "lost" });
  await deleteBoth();

  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain(CHECK_FIRST);
  expect(failed.textContent).not.toContain("not deleted");
  expect(failed.textContent).not.toContain(NOTHING_CHANGED);
  expect(within(failed).getByTestId("said-details").textContent).toContain("Failed to fetch");
  // The delete went through before its answer was lost: the list, read again, shows the goals gone.
  await waitFor(() => expect(screen.queryAllByText("Dropped one")).toHaveLength(0));
});

test("a refused delete says why and that nothing changed", async () => {
  serve(CANCELED, { delete: "refused" });
  await deleteBoth();

  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain(`${REFUSED} ${NOTHING_CHANGED}`);
  expect(screen.getAllByText("Dropped one").length).toBeGreaterThan(0);
});

test("a failed Undo says why beside an Undo that tries again, which brings the goals back", async () => {
  const failing: Failing = { restore: "refused" };
  serve(CANCELED, failing);
  await deleteBoth();
  fireEvent.click(await screen.findByRole("button", { name: "Undo" }));

  const undo = await screen.findByTestId("undo-delete");
  const failed = await within(undo).findByTestId("action-failed");
  expect(failed.textContent).toContain(`${REFUSED} ${NOTHING_CHANGED}`);
  expect(failed.textContent).not.toContain("Press Undo again");

  failing.restore = undefined;
  fireEvent.click(within(undo).getByRole("button", { name: "Undo the delete" }));
  expect((await screen.findAllByText("Dropped one")).length).toBeGreaterThan(0);
  await waitFor(() => expect(screen.queryByTestId("undo-delete")).toBeNull());
});

test("an Undo with no answer says Muxxy may have brought the goals back, never that it did not", async () => {
  serve(CANCELED, { restore: "lost" });
  await deleteBoth();
  fireEvent.click(await screen.findByRole("button", { name: "Undo" }));

  const failed = await within(await screen.findByTestId("undo-delete")).findByTestId("action-failed");
  expect(failed.textContent).toContain(CHECK_FIRST);
  expect(failed.textContent).not.toContain("not brought back");
  expect(within(failed).getByTestId("said-details").textContent).toContain("Failed to fetch");
  // The restore went through before its answer was lost: the list, read again, shows the goals back.
  expect((await screen.findAllByText("Dropped one")).length).toBeGreaterThan(0);
});

test("a canceled goal a search found is deleted from what it shows, and Undo brings it back, each with one more search", async () => {
  const sent = serve([goal("g-1", "Old login", "canceled"), goal("g-2", "Older login", "canceled")]);
  const searches = () => sent.filter((call) => call.includes("q=login")).length;
  show("/goals?q=login&show=canceled");
  const row = () => within(screen.getByTestId("rows-table"));
  fireEvent.click(await waitFor(() => row().getByLabelText("Select Older login")));
  expect(searches()).toBe(1);
  fireEvent.click(screen.getByRole("button", { name: "Delete 1 goal" }));
  await waitFor(() => expect(row().queryByText("Older login")).toBeNull());
  expect(row().getByText("Old login")).toBeTruthy();
  expect(searches()).toBe(2);
  fireEvent.click(await screen.findByRole("button", { name: "Undo" }));
  await waitFor(() => expect(row().getByText("Older login")).toBeTruthy());
  expect(searches()).toBe(3);
});
