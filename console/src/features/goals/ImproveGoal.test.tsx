// Created by the meta-harness in run t-46c9a7c1ad78:run-1 on harness:pi-careful/claude:claude-opus-5-5.

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { NewGoal } from "./NewGoal";
import { ImproveGoal, useImprove } from "./ImproveGoal";
import { api } from "../../api";
import { useSent } from "./useSent";
import { CHECK_FIRST, NOTHING_CHANGED } from "../../action";

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

afterEach(() => vi.unstubAllGlobals());

// A goal's page saves the accepted description through an action; this stands in for it.
function SavingImprove({ saved }: { saved: string[] }) {
  const { send } = useSent();
  const statement = "Fix the save bugs";
  const improve = useImprove({
    statement,
    context: { goal_id: "g-1" },
    onAccept: async (next) => {
      const goal = await send(api.acceptEnrichment("g-1", next));
      saved.push(goal.statement);
    },
  });
  return <ImproveGoal statement={statement} improve={improve} />;
}

const PROPOSAL = {
  goal_id: null,
  statement: "Fix the save bugs in o/a. Out of scope: the export page. Done when saving twice keeps one record.",
  added: [{ what: "What is out of scope", why: "The planner would otherwise take in the export page." }],
  questions: ["Which release must the fix ship in?"],
  model: "m",
  usd_cost: "0.01",
};

// The New goal form, with an enrich call that answers as given; the goals it saves go into `created`.
function newGoal(enrich: () => Promise<Response>, asked: Record<string, unknown>[] = [], created: Record<string, unknown>[] = []) {
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/repos" || url === "/v1/repos?pushable=1") return respond({ repos: [{ name: "o/a" }] });
    if (url === "/v1/goals/enrich") {
      asked.push(JSON.parse(String(init?.body)));
      return enrich();
    }
    if (url === "/v1/goals" && init?.method === "POST") {
      created.push(JSON.parse(String(init.body)));
      return respond({ id: "g-1" }, 201);
    }
    return respond({ detail: "not stubbed" }, 404);
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/new"]}>
        <Routes>
          <Route path="/goals/new" element={<NewGoal />} />
          <Route path="/goals/:goalId" element={<p>Goal page</p>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

function description(): HTMLTextAreaElement {
  return screen.getByRole("textbox", { name: /^Description/ }) as HTMLTextAreaElement;
}

// Through the New goal flow to where a description is asked for: "I'll describe it", then the repositories.
async function typeAndImprove(text: string) {
  fireEvent.click(await screen.findByTestId("source-describe"));
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  fireEvent.click(within(screen.getByTestId("step-2")).getByRole("button", { name: "Continue" }));
  fireEvent.change(await screen.findByRole("textbox", { name: /^Description/ }), { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "Improve with AI" }));
}

test("the description is replaced at once, with the open questions under it and no proposal to accept", async () => {
  const asked: Record<string, unknown>[] = [];
  newGoal(() => respond(PROPOSAL), asked);
  await typeAndImprove("Fix the save bugs");

  expect((await screen.findByTestId("improve-done")).textContent).toBe("Rewritten. Undo");
  expect(description().value).toBe(PROPOSAL.statement);
  expect(screen.queryByRole("button", { name: "Accept" })).toBeNull();
  expect(screen.queryByTestId("improve-proposal")).toBeNull();
  // One question reads as one.
  expect(screen.getByTestId("improve-questions").textContent).toBe("Open questionAnswer it in the description.Which release must the fix ship in?");
  expect(asked[0]).toMatchObject({ statement: "Fix the save bugs", repos: ["o/a"] });
});

test("undo puts back the description as it was typed", async () => {
  newGoal(() => respond(PROPOSAL));
  await typeAndImprove("Fix the save bugs");
  const done = await screen.findByTestId("improve-done");

  fireEvent.click(within(done).getByRole("button", { name: "Undo" }));

  await waitFor(() => expect(description().value).toBe("Fix the save bugs"));
  expect(screen.queryByTestId("improve-done")).toBeNull();
});

test("a failed call says so, keeps the text, and the goal can still be saved", async () => {
  const created: Record<string, unknown>[] = [];
  newGoal(() => respond({ detail: "could not propose a statement: the model did not answer" }, 502), [], created);
  await typeAndImprove("Fix the save bugs");

  const failed = await screen.findByTestId("improve-failed");
  expect(failed.textContent).toContain("could not propose a statement: the model did not answer");
  // A gateway's 502 may come after the work was done: the next step is to check, not to press again.
  expect(failed.textContent).toContain(CHECK_FIRST);
  expect(description().value).toBe("Fix the save bugs");
  expect(screen.queryByTestId("improve-proposal")).toBeNull();

  fireEvent.click(within(screen.getByTestId("step-3")).getByRole("button", { name: "Continue" }));
  fireEvent.click(await screen.findByRole("button", { name: "Save" }));
  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({ statement: "Fix the save bugs" });
});

test("on a goal's page the new description is saved at once, and a refusal says so and saves nothing", async () => {
  const accepted: unknown[] = [];
  let refuse = true;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/goals/enrich") return respond({ ...PROPOSAL, goal_id: "g-1" });
    if (url === "/v1/goals/g-1/enrich/accept") {
      accepted.push(JSON.parse(String(init?.body)));
      return refuse ? respond({ detail: "the goal is met: reopen it to change it" }, 409) : respond({ id: "g-1", statement: PROPOSAL.statement });
    }
    return respond({ detail: "not stubbed" }, 404);
  });
  const saved: string[] = [];
  render(
    <MantineProvider theme={theme}>
      <SavingImprove saved={saved} />
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Improve with AI" }));
  const failed = await screen.findByTestId("improve-failed");
  expect(failed.textContent).toContain("the goal is met: reopen it to change it");
  expect(failed.textContent).toContain(NOTHING_CHANGED);
  expect(screen.queryByTestId("improve-done")).toBeNull();

  refuse = false;
  fireEvent.click(screen.getByRole("button", { name: "Improve with AI" }));
  await screen.findByTestId("improve-done");
  expect(accepted).toEqual([{ statement: PROPOSAL.statement }, { statement: PROPOSAL.statement }]);
  expect(saved).toEqual([PROPOSAL.statement]);
});

test("on a goal's page, a save of the new description that gets no answer says Muxxy may have saved it: check first", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/goals/enrich") return respond({ ...PROPOSAL, goal_id: "g-1" });
    if (url === "/v1/goals/g-1/enrich/accept") return Promise.reject(new TypeError("Failed to fetch"));
    return respond({ detail: "not stubbed" }, 404);
  });
  render(
    <MantineProvider theme={theme}>
      <SavingImprove saved={[]} />
    </MantineProvider>,
  );
  const button = screen.getByRole("button", { name: "Improve with AI" });
  fireEvent.click(button);
  // Busy from the press, in the same frame, until the failure shows.
  expect(button.hasAttribute("data-loading")).toBe(true);

  const failed = await screen.findByTestId("improve-failed");
  expect(failed.textContent).toContain(CHECK_FIRST);
  expect(failed.textContent).not.toContain(NOTHING_CHANGED);
  expect(within(failed).getByTestId("said-details").textContent).toContain("Failed to fetch");
  expect(screen.queryByTestId("improve-done")).toBeNull();
  await waitFor(() => expect(button.hasAttribute("data-loading")).toBe(false));
});

test("New goal's description says the model is writing for as long as Improve with AI is busy", async () => {
  let answer: (response: Response) => void = () => undefined;
  newGoal(() => new Promise<Response>((done) => (answer = done)));
  await typeAndImprove("Fix the save bugs");

  expect((await screen.findByTestId("ai-writing-field")).textContent).toBe("AI is improving it");
  answer(new Response(JSON.stringify(PROPOSAL), { status: 200, headers: { "Content-Type": "application/json" } }));
  await screen.findByTestId("improve-done");
  expect(screen.queryByTestId("ai-writing-field")).toBeNull();
});
