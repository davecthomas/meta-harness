import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { forget } from "../../data";
import { theme } from "../../theme";
import type { Goal } from "../../api";
import { DocumentReview } from "./DocumentReview";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  forget();
});

const respond = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

const GOAL = { id: "g-1", status: "reviewing", label: null, stages: ["review", "plan", "build"], stage: "review", stop: "build" } as unknown as Goal;
const BLOCKS = { id: "d1-1", kind: "gap", severity: "blocking", says: "The export has no file size limit.", change: "Say the largest file an export may be.", asks: false, line: 12, status: "open" };
const ADVICE = { id: "d1-2", kind: "wording", severity: "advice", says: "Two names for one button.", change: "Call it Export.", line: 4, status: "open" };
const REVIEW = {
  model: "m", rounds: 1, state: "done", standing: "blocked", read_from: "o/r docs/exports.md at commit abc123", started: true, summary: "One gap.",
  findings: [BLOCKS, ADVICE], groups: { blocking: ["d1-1"], advice: ["d1-2"], settled: [] }, counts: { found: 2, fixed: 0, open: 1, advice: 1 },
};
const NEED = { key: "review_document:g-1", action: "review_document", asks: "Decide on the document's review", what: "The document's review found 1 problem that blocks.", title: "Exports", since: "", goal_id: "g-1", goal: "Exports", label: "", ref: "" };

function show(answers: (url: string, init?: RequestInit) => Promise<Response> | null, sent: string[] = [], goal: Goal = GOAL) {
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    sent.push(`${init?.method ?? "GET"} ${url}`);
    return answers(url, init) ?? respond({ detail: "not stubbed" }, 404);
  });
  render(<MantineProvider theme={theme}><MemoryRouter><DocumentReview goal={goal} /></MemoryRouter></MantineProvider>);
  return sent;
}

test("the review's findings show on the goal page, with Review again and Accept as it is from the goal's need", async () => {
  const sent = show((url) => {
    if (url === "/v1/goals/g-1/document-review") return respond({ review: REVIEW });
    if (url.startsWith("/v1/needs")) return respond({ needs: [NEED], waiting: [], informs: [], tasks: [], goals: [], total: 1 });
    if (url === "/v1/goals/g-1/document-review/accept") return respond({ ...GOAL, status: "planning" });
    return null;
  });
  const part = await screen.findByTestId("document-review");
  expect(await within(part).findByText("The review found 2 problems: 1 that blocks, 1 advice, 0 fixed.")).toBeTruthy();
  expect(within(part).getByText("Read from o/r docs/exports.md at commit abc123")).toBeTruthy();
  const [card] = within(part).getAllByTestId("document-finding");
  expect(card.textContent).toContain("The export has no file size limit.");
  expect(card.textContent).toContain("To fix it: Say the largest file an export may be.");
  expect(card.textContent).toContain("Line 12");
  expect(await within(part).findByRole("button", { name: "Review again" })).toBeTruthy();
  fireEvent.click(within(part).getByRole("button", { name: "Accept as it is" }));
  await waitFor(() => expect(sent).toContain("POST /v1/goals/g-1/document-review/accept"));
});

test("a goal with no review yet and nothing asked shows nothing", async () => {
  show((url) => {
    if (url === "/v1/goals/g-1/document-review") return respond({ review: null });
    if (url.startsWith("/v1/needs")) return respond({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 });
    return null;
  });
  await waitFor(() => expect(screen.queryByTestId("document-review")).toBeNull());
});

test("a review that read only the start of a long document says so beside where Muxxy read it", async () => {
  show((url) => {
    if (url === "/v1/goals/g-1/document-review") return respond({ review: { ...REVIEW, shown_chars: 60000 } });
    if (url.startsWith("/v1/needs")) return respond({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 });
    return null;
  });
  const part = await screen.findByTestId("document-review");
  expect(
    await within(part).findByText(
      "Read from o/r docs/exports.md at commit abc123. The document is longer than a review can read, so the review read only its first 60,000 characters.",
    ),
  ).toBeTruthy();
});

const needs = (...list: object[]) => respond({ needs: list, waiting: [], informs: [], tasks: [], goals: [], total: list.length });

test("a review that left a fix offers Improve the document first, which fixes it in a pull request", async () => {
  const sent = show((url) => {
    if (url === "/v1/goals/g-1/document-review") return respond({ review: REVIEW });
    if (url.startsWith("/v1/needs")) return needs({ ...NEED, improve: true });
    if (url === "/v1/goals/g-1/document-improve") return respond({ ...GOAL, stage: "improve", stop: "improve" });
    return null;
  });
  const part = await screen.findByTestId("document-review");
  const improve = await within(part).findByRole("button", { name: "Improve the document" });
  expect(within(part).getAllByRole("button").map((b) => b.textContent)).toEqual(["Improve the document", "Review again", "Accept as it is"]);
  fireEvent.click(improve);
  await waitFor(() => expect(sent).toContain("POST /v1/goals/g-1/document-improve"));
});

test("a fix that is open shows its pull request, and one that ended offers Improve again, Review again and Accept", async () => {
  const fix = { round: 1, state: "running", ref: "github:o/r#9", task_id: "t-9", repo: "o/r", path: "docs/exports.md", pr_url: "https://github.com/o/r/pull/12", why: null, new: true };
  show(
    (url) => {
      if (url === "/v1/goals/g-1/document-review") return respond({ review: REVIEW });
      if (url.startsWith("/v1/needs")) return needs();
      return null;
    },
    [],
    { ...GOAL, stage: "improve", document_fix: fix } as unknown as Goal,
  );
  const line = await screen.findByTestId("document-fix");
  expect(line.textContent).toContain("Muxxy fixed the document in a new file, docs/exports.md in o/r, and its pull request is open.");
  expect(within(line).getByRole("link", { name: "Open the pull request" }).getAttribute("href")).toBe("https://github.com/o/r/pull/12");
  cleanup();
  forget();

  const ended = { key: "improve_again:g-1", action: "improve_again", asks: "Decide on the document's fix", what: "Muxxy's fix of this goal's document did not land: its pull request was closed without merging. Improve again, Review again, or accept the document as it is.", title: "Exports", since: "", goal_id: "g-1", goal: "Exports", label: "", ref: "" };
  const sent = show(
    (url) => {
      if (url === "/v1/goals/g-1/document-review") return respond({ review: REVIEW });
      if (url.startsWith("/v1/needs")) return needs(ended);
      if (url === "/v1/goals/g-1/document-improve") return respond({ ...GOAL, stage: "improve" });
      return null;
    },
    [],
    { ...GOAL, stage: "improve", document_fix: { ...fix, state: "ended", why: "its pull request was closed without merging" } } as unknown as Goal,
  );
  const part = await screen.findByTestId("document-review");
  expect(await within(part).findByText(ended.what)).toBeTruthy();
  expect(screen.queryByTestId("document-fix")).toBeNull();
  expect(within(part).getAllByRole("button").map((b) => b.textContent)).toEqual(["Improve again", "Review again", "Accept as it is"]);
  fireEvent.click(within(part).getByRole("button", { name: "Improve again" }));
  await waitFor(() => expect(sent).toContain("POST /v1/goals/g-1/document-improve"));
});
