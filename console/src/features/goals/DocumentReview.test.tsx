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
const BLOCKS = { id: "d1-1", kind: "completeness", severity: "blocking", says: "The export has no file size limit.", change: "Say the largest file an export may be.", asks: false, tasks: ["docs/exports.md"], line: 12, status: "open" };
const LINES = { purpose: "The page tells you how to export your data.", problem: "A very large export would fail.", fix: "Say how large an export may be.", plain_ok: true };
const ADVICE = { id: "d1-2", kind: "quality", severity: "advice", says: "Two names for one button.", change: "Call it Export.", asks: true, tasks: ["docs/exports.md"], line: 4, status: "open" };
const SETTLED = { id: "d1-3", kind: "risk", severity: "blocking", says: "No one owns the export.", change: "", asks: false, tasks: [], line: null, status: "dismissed" };
// The review as the planner serves it (planner/document_review.py current): its line, its findings and their groups.
const REVIEW = {
  model: "m", rounds: 1, state: "done", standing: "blocked", read_from: "o/r docs/exports.md at commit abc123", started: true, summary: "One gap.",
  says: "The review found 3 problems: 1 that blocks, 1 suggestion, 0 fixed.",
  findings: [BLOCKS, ADVICE, SETTLED], groups: { blocking: ["d1-1"], advice: ["d1-2"], fixed: [], dismissed: ["d1-3"] },
  counts: { found: 3, fixed: 0, open: 1, advice: 1, dismissed: 1 },
};
// The buttons the goal's needs serve, in order, without the review's own counts that open.
const needButtons = (part: HTMLElement) => Array.from(part.querySelectorAll("[data-need-key] button")).map((b) => b.textContent);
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
  expect(await within(part).findByText(REVIEW.says)).toBeTruthy();
  expect(part.textContent).not.toContain("Read from");
  const [card] = within(part).getAllByTestId("review-finding");
  expect(card.textContent).toContain("Completeness");
  expect(card.textContent).toContain("The export has no file size limit.");
  expect(card.textContent).toContain("To fix it: Say the largest file an export may be.");
  expect(card.textContent).toContain("docs/exports.md:12");
  // What is only advice and what was dismissed are counts that open, drawn as a plan review's are.
  fireEvent.click(within(part).getByTestId("review-advice"));
  expect(within(part).getAllByTestId("review-finding")[1].textContent).toContain("Ask the author: Call it Export.");
  fireEvent.click(within(part).getByTestId("review-dismissed"));
  expect(within(part).getAllByTestId("review-finding")[1].textContent).toContain("No one owns the export.");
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
      "The document is longer than a review can read, so the review read only its first 60,000 characters.",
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
  expect(needButtons(part)).toEqual(["Improve the document", "Review again", "Accept as it is"]);
  fireEvent.click(improve);
  await waitFor(() => expect(sent).toContain("POST /v1/goals/g-1/document-improve"));
});

test("a fix that is open shows its pull request, and one that ended offers Improve again, Review again and Accept", async () => {
  const says = "Muxxy fixed the document in a new file, docs/exports.md in o/r, and its pull request is open.";
  const fix = { round: 1, state: "running", ref: "github:o/r#9", task_id: "t-9", repo: "o/r", path: "docs/exports.md", pr_url: "https://github.com/o/r/pull/12", why: null, new: true, says };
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
  expect(line.textContent).toContain(says);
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
    { ...GOAL, stage: "improve", document_fix: { ...fix, state: "ended", why: "its pull request was closed without merging", says: "" } } as unknown as Goal,
  );
  const part = await screen.findByTestId("document-review");
  expect(await within(part).findByText(ended.what)).toBeTruthy();
  expect(screen.queryByTestId("document-fix")).toBeNull();
  expect(needButtons(part)).toEqual(["Improve again", "Review again", "Accept as it is"]);
  fireEvent.click(within(part).getByRole("button", { name: "Improve again" }));
  await waitFor(() => expect(sent).toContain("POST /v1/goals/g-1/document-improve"));
});

test("a card opens in plain lines, links to its part of the document, and keeps the passage beside the new text", async () => {
  const url = "https://github.com/o/r/blob/abc123def456/docs/exports.md?plain=1#L12-L14";
  const found = { ...BLOCKS, ...LINES, passage: "Users export CSV.\nOne row per record.", url };
  const buttons = { improve: "Muxxy edits the document in a pull request that applies all 2 findings.", review: "Muxxy reviews the document as it is now.", accept: "The goal ends with 1 problem open." };
  show((url2) => {
    if (url2 === "/v1/goals/g-1/document-review") return respond({ review: { ...REVIEW, findings: [found, ADVICE, SETTLED] } });
    if (url2.startsWith("/v1/needs")) return respond({ needs: [{ ...NEED, improve: true, buttons }], waiting: [], informs: [], tasks: [], goals: [], total: 1 });
    return null;
  });
  const part = await screen.findByTestId("document-review");
  const [card] = await within(part).findAllByTestId("review-finding");
  expect(within(card).getAllByTestId("plain-line").map((line) => line.textContent)).toEqual([
    `What it is for: ${LINES.purpose}`, `The problem: ${LINES.problem} Read this part of the document`, `Suggested fix: ${LINES.fix}`,
  ]);
  expect(within(card).getByRole("link", { name: "Read this part of the document" }).getAttribute("href")).toBe(url);
  const fold = within(card).getByText("More detail").closest("details") as HTMLDetailsElement;
  expect(fold.open).toBe(false);
  expect(fold.textContent).toContain("The export has no file size limit.");
  expect(within(fold).getByTestId("review-finding-passage").textContent).toBe("Users export CSV.\nOne row per record.");
  expect(card.textContent).toContain("To fix it: Say the largest file an export may be.");
  expect(within(fold).getByRole("link", { name: "docs/exports.md:12" }).getAttribute("href")).toBe(url);
  const lines = await within(part).findByTestId("button-lines");
  expect(lines.textContent).toContain(`Improve the document: ${buttons.improve}`);
  expect(lines.textContent).toContain(`Accept as it is: ${buttons.accept}`);
});

// The need while a question of the review waits on the goal's owner (planner/stages.py Review.asks).
const QUESTION = {
  key: "document:d1-1", kind: "document", says: "The export has no owner. Who owns it?", finding: "d1-1", links: [], send: "Send the answer",
  note: "Muxxy writes your answer into the document in a pull request.",
  buttons: [
    { action: "choose_answer", label: "The data team owns it", option: 2, changes: "The team answers for failures.", recommended: true, why: "A failed export is fixed the same day." },
    { action: "choose_answer", label: "No one owns it", option: 1, changes: "The export goes." },
    { action: "write_answer", label: "Something else" },
  ],
};
const ASKS = { ...NEED, key: "answer_document:g-1:document:d1-1", action: "answer_document", what: `${QUESTION.says} The review asks 1 more question.`, buttons: { review: "Muxxy reviews the document as it is now.", accept: "The goal goes on." }, question: QUESTION };

test("a question of the review shows each answer with what it changes, and a press answers it with no second read", async () => {
  const answer = "Answered: The data team owns it. The team answers for failures.";
  const answered = { ...REVIEW, findings: [{ ...BLOCKS, ...LINES, asks: true, answered: answer }, ADVICE, SETTLED] };
  let body = "";
  const sent = show((url, init) => {
    if (url === "/v1/goals/g-1/document-review") return respond({ review: REVIEW });
    if (url.startsWith("/v1/needs")) return needs(ASKS);
    if (url === "/v1/goals/g-1/document-review/answers") {
      body = String(init?.body);
      return respond({ review: answered });
    }
    return null;
  });
  const part = await screen.findByTestId("document-review");
  expect(await within(part).findByText(ASKS.what)).toBeTruthy();
  expect(needButtons(part)).toEqual(["The data team owns it", "No one owns it", "Something else", "Review again", "Accept as it is"]);
  // What each answer changes is read before the press, over the answers; what the review's own buttons do is over those.
  expect(within(part).getAllByTestId("button-lines").map((lines) => [...lines.children].map((line) => line.textContent))).toEqual([
    ["The data team owns it: The team answers for failures.Recommended: A failed export is fixed the same day.", "No one owns it: The export goes."],
    ["Review again: Muxxy reviews the document as it is now.", "Accept as it is: The goal goes on."],
  ]);
  expect(within(part).getByText(QUESTION.note)).toBeTruthy();
  // The best answer alone stands out.
  const looks = Array.from(part.querySelectorAll("[data-need-key] button")).map((b) => b.getAttribute("data-variant"));
  expect(looks).toEqual(["filled", "default", "default", "default", "default"]);
  const reads = () => sent.filter((call) => call === "GET /v1/goals/g-1/document-review").length;
  const before = reads();
  fireEvent.click(within(part).getByRole("button", { name: "The data team owns it" }));
  expect((await within(part).findByTestId("finding-answered")).textContent).toBe(answer);
  expect(JSON.parse(body)).toEqual({ finding: "d1-1", option: 2 });
  expect(reads()).toBe(before);
});

test("an answer that was not taken says why beside its button, and the other answers can be pressed again", async () => {
  const why = "This question has an answer already, or it is no longer open. Reload the page to see where the document stands.";
  show((url) => {
    if (url === "/v1/goals/g-1/document-review") return respond({ review: REVIEW });
    if (url.startsWith("/v1/needs")) return needs(ASKS);
    if (url === "/v1/goals/g-1/document-review/answers") return respond({ detail: why }, 409);
    return null;
  });
  const part = await screen.findByTestId("document-review");
  fireEvent.click(await within(part).findByRole("button", { name: "No one owns it" }));
  expect(await within(part).findByText(new RegExp(why.slice(0, 40)))).toBeTruthy();
  expect(within(part).getByRole("button", { name: "The data team owns it" }).hasAttribute("disabled")).toBe(false);
});

test("a suggestion opens as a card with its passage", async () => {
  show((url) => {
    if (url === "/v1/goals/g-1/document-review") return respond({ review: { ...REVIEW, findings: [BLOCKS, { ...ADVICE, passage: "Two buttons." }, SETTLED] } });
    if (url.startsWith("/v1/needs")) return respond({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 });
    return null;
  });
  const part = await screen.findByTestId("document-review");
  fireEvent.click(await within(part).findByTestId("review-advice"));
  const cards = within(part).getAllByTestId("review-finding");
  expect(cards).toHaveLength(2);
  expect(cards[1].textContent).toContain("Two buttons.");
  expect(cards[1].textContent).toContain("Ask the author: Call it Export.");
});
