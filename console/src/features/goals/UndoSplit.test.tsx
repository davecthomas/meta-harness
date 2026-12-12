import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { CHECK_FIRST, NOTHING_CHANGED } from "../../action";
import { theme } from "../../theme";
import type { IssueProgress } from "../../api";
import { UndoSplit, UndoSplits } from "./UndoSplit";

afterEach(() => vi.unstubAllGlobals());

const split = (fields: Partial<IssueProgress>): IssueProgress =>
  ({ ref: "jira:VL-1", title: "Everything", repo: "o/r", state: "open", depends_on: [], split_into: ["jira:VL-2", "jira:VL-3"], ...fields }) as IssueProgress;

function answering(body: object, status = 200) {
  const asked: [string, string | undefined, string | undefined][] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push([url, init?.method, init?.body as string | undefined]);
    return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
  });
  return asked;
}

test("Undo split asks first with the planner's sentence, then undoes the split", async () => {
  const asked = answering({ ref: "jira:VL-1", taken_back: ["jira:VL-3"], done: ["jira:VL-2"], errors: [] });
  const onChanged = vi.fn();
  const says = "Undo the split: VL-1 takes back its 1 part that has not started.";
  render(
    <MantineProvider theme={theme}>
      <UndoSplit goalId="g-1" issue={split({ undo_split: { offered: true, says } })} onChanged={onChanged} />
    </MantineProvider>,
  );

  fireEvent.click(screen.getByRole("button", { name: "Undo the split of VL-1" }));
  expect((await screen.findByTestId("undo-split-confirm")).textContent).toContain(says);
  expect(asked.filter(([url]) => url.includes("undo-split"))).toEqual([]);
  fireEvent.click(screen.getByRole("button", { name: "Undo split" }));

  await waitFor(() => expect(onChanged).toHaveBeenCalled());
  expect(asked.filter(([url]) => url.includes("undo-split"))).toEqual([
    ["/v1/goals/g-1/issues/undo-split", "POST", JSON.stringify({ ref: "jira:VL-1" })],
  ]);
});

test("A split whose part is at work says to wait, with no button", () => {
  render(
    <MantineProvider theme={theme}>
      <UndoSplit goalId="g-1" issue={split({ undo_split: { offered: false, says: "Wait for VL-2 to finish, or cancel it." } })} onChanged={() => undefined} />
    </MantineProvider>,
  );

  expect(screen.getByTestId("undo-split").textContent).toBe("Wait for VL-2 to finish, or cancel it.");
  expect(screen.queryByRole("button")).toBeNull();
});

test("A refused undo keeps the window open with the reason", async () => {
  answering({ detail: "jira:VL-2 is at work. Wait for jira:VL-2 to finish, or cancel it." }, 409);
  const onChanged = vi.fn();
  render(
    <MantineProvider theme={theme}>
      <UndoSplit goalId="g-1" issue={split({ undo_split: { offered: true, says: "Undo the split: VL-1 takes back its 2 parts that have not started." } })} onChanged={onChanged} />
    </MantineProvider>,
  );

  fireEvent.click(screen.getByRole("button", { name: "Undo the split of VL-1" }));
  fireEvent.click(await screen.findByRole("button", { name: "Undo split" }));

  await waitFor(() => expect(screen.getByTestId("undo-split-confirm").textContent).toContain("Wait for jira:VL-2 to finish"));
  expect(within(screen.getByTestId("undo-split-confirm")).getByTestId("action-failed").textContent).toContain(`Wait for jira:VL-2 to finish, or cancel it. ${NOTHING_CHANGED}`);
  expect(onChanged).not.toHaveBeenCalled();
});

test("An undo with no answer says Muxxy may have undone the split, with the error under Details, and a new opening shows no failure", async () => {
  vi.stubGlobal("fetch", (url: string) =>
    url.includes("undo-split") ? Promise.reject(new TypeError("Failed to fetch")) : Promise.resolve(new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } })),
  );
  render(
    <MantineProvider theme={theme}>
      <UndoSplit goalId="g-1" issue={split({ undo_split: { offered: true, says: "Undo the split: VL-1 takes back its 2 parts that have not started." } })} onChanged={() => undefined} />
    </MantineProvider>,
  );

  fireEvent.click(screen.getByRole("button", { name: "Undo the split of VL-1" }));
  fireEvent.click(await screen.findByRole("button", { name: "Undo split" }));

  const failed = await within(screen.getByTestId("undo-split-confirm")).findByTestId("action-failed");
  expect(failed.textContent).toContain(CHECK_FIRST);
  expect(failed.textContent).not.toContain(NOTHING_CHANGED);
  expect(within(failed).getByTestId("said-details").textContent).toContain("Failed to fetch");

  fireEvent.click(screen.getByRole("button", { name: "Not now" }));
  await waitFor(() => expect(screen.queryByTestId("undo-split-confirm")).toBeNull());
  fireEvent.click(screen.getByRole("button", { name: "Undo the split of VL-1" }));
  await screen.findByTestId("undo-split-confirm");
  expect(screen.queryByTestId("action-failed")).toBeNull();
});

test("Below the Graph, only split issues with something to say are listed", () => {
  render(
    <MantineProvider theme={theme}>
      <UndoSplits
        goalId="g-1"
        issues={[split({ undo_split: { offered: true, says: "Undo the split: VL-1 takes back its 2 parts that have not started." } }), split({ ref: "jira:VL-9", title: "Small", split_into: [], undo_split: null })]}
        onChanged={() => undefined}
      />
    </MantineProvider>,
  );

  const listed = screen.getByTestId("graph-undo-splits");
  expect(listed.textContent).toContain("Everything");
  expect(listed.textContent).not.toContain("Small");
});
