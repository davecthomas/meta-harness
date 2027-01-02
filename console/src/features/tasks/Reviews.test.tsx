import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import type { ReviewRound, Task } from "../../api";
import { dateTimeWithZone } from "../../display";
import { theme } from "../../theme";
import { Reviews } from "./Reviews";

const TASK = {
  id: "t-1", external_ref: "github:o/r#1", repo: "o/r", task_type: "bug", title: "Fix", status: "ready", status_reason: "clean, auto-merge off",
  cancel_requested: false, goal_id: null, pr_url: "https://github.com/o/r/pull/9", acceptance_checks: [], created_at: "", updated_at: "",
} as Task;

const ROUNDS: ReviewRound[] = [
  { round: 1, verdict: "changes", reviewer: "harness:pi-review/claude:claude-opus-5-5", head_sha: "abc1234ff", summary: "Two gaps.",
    findings: [{ path: "a.py", line: 3, body: "Test it." }, { path: "docs/a.md", line: 7, body: "Say who." }], review_url: "https://github.com/o/r/pull/9#r1", reviewed_at: null, run_id: "r-2",
    next: { kind: "fix", run_id: "r-3", attempt: 3 } },
  { round: 2, verdict: "clean", reviewer: "harness:pi-review/claude:claude-opus-5-5", head_sha: "def5678ff", summary: "Good.",
    findings: [], review_url: null, reviewed_at: null, run_id: "r-4", next: { kind: "waiting", reason: "clean, auto-merge off" } },
];

test("each round shows its verdict, findings linked at the reviewed commit, and what came next", () => {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Reviews task={TASK} rounds={ROUNDS} />
      </MemoryRouter>
    </MantineProvider>,
  );
  const first = screen.getByTestId("review-1");
  // The verdict and the reviewer read in words, not as the service names them.
  expect(within(first).getByText("Changes requested")).toBeTruthy();
  // The reviewer is its model's name alone: the record's pair shows nowhere, a hover included.
  expect(within(first).getByTestId("candidate-name").textContent).toBe("claude-opus-5-5");
  expect(first.innerHTML).not.toContain("pi-review");
  expect(within(screen.getByTestId("review-2")).getByText("Clean")).toBeTruthy();
  expect(within(first).getByText("a.py:3").getAttribute("href")).toBe("https://github.com/o/r/blob/abc1234ff/a.py#L3");
  expect(within(first).getByText("docs/a.md:7").getAttribute("href")).toBe("https://github.com/o/r/blob/abc1234ff/docs/a.md?plain=1#L7");
  expect(within(first).getByText(/fix run 3/)).toBeTruthy();
  expect(within(screen.getByTestId("review-2")).getByText(/Waiting for a person/)).toBeTruthy();
});

test("a review names the exact model version, the time and the request ID in place of the pair it was asked of", () => {
  const at = "2026-12-26T15:04:05Z";
  const provenance = { model_version: "claude-opus-5-5-20260115", model: "claude-opus-5-5", provider: "anthropic", at, request_id: "0b3f8c1d2e4a", fell_back: false };
  const reviewed_at = "2026-12-26T15:06:00Z";
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Reviews task={TASK} rounds={[{ ...ROUNDS[0], reviewed_at, provenance }, { ...ROUNDS[1], reviewed_at, provenance: null }]} />
      </MemoryRouter>
    </MantineProvider>,
  );
  const known = screen.getByTestId("review-1");
  expect(within(known).getByTestId("model-call").textContent).toBe(`claude-opus-5-5-20260115${dateTimeWithZone(at)}Request ID 0b3f8c1d2e4a`);
  // The model and the time each show once.
  expect(within(known).queryByTestId("candidate-name")).toBeNull();
  expect(known.innerHTML).not.toContain("pi-review");
  expect(known.textContent).not.toContain(dateTimeWithZone(reviewed_at));
  // A review with no known call names the model it was sent to, and the time it was posted.
  const old = screen.getByTestId("review-2");
  expect(within(old).queryByTestId("model-call")).toBeNull();
  expect(within(old).getByTestId("candidate-name").textContent).toBe("claude-opus-5-5");
  expect(old.textContent).toContain(dateTimeWithZone(reviewed_at));
});

test("a pull request with no review yet says why", () => {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Reviews task={{ ...TASK, status: "running" }} rounds={[]} />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(screen.getByText(/The checks or the review are still running/)).toBeTruthy();
});


test("a round named in the address is marked, as a review's box on the timeline opens it", () => {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/tasks/t-1?tab=reviews&round=2"]}>
        <Reviews task={TASK} rounds={ROUNDS} />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(screen.getByTestId("review-2").getAttribute("data-asked")).toBe("true");
  expect(screen.getByTestId("review-1").getAttribute("data-asked")).toBeNull();
});

test("each finding says what became of it: fixed or not by the next reviewer, and nothing when no one judged it", () => {
  const rounds: ReviewRound[] = [
    { ...ROUNDS[0], findings: [
      { n: 1, id: "1.1", path: "a.py", line: 3, body: "Test it.", outcome: "fixed" },
      { n: 2, id: "1.2", path: null, line: null, body: "Name it.", outcome: "not_fixed" },
      { n: 3, id: "1.3", path: null, line: null, body: "Doc it.", outcome: null },
    ] },
  ];
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Reviews task={TASK} rounds={rounds} />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(within(screen.getByTestId("finding-1-1")).getByText("Fixed")).toBeTruthy();
  expect(within(screen.getByTestId("finding-1-2")).getByText("Not fixed")).toBeTruthy();
  expect(within(screen.getByTestId("finding-1-3")).queryByText("Fixed")).toBeNull();
  expect(within(screen.getByTestId("finding-1-3")).queryByText("Not fixed")).toBeNull();
});

test("a finding opens in the lines its pull request shows, and its link opens the code the review read", () => {
  const lines = { purpose: "The change counts every item once.", problem: "The last item is left out.", fix: "Count the last item too.", plain_ok: true };
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Reviews task={TASK} rounds={[{ ...ROUNDS[0], findings: [{ n: 1, path: "a.py", line: 3, body: "`total` skips `items[-1]`.", ...lines }] }]} />
      </MemoryRouter>
    </MantineProvider>,
  );
  const card = screen.getByTestId("finding-1-1");
  expect(within(card).getAllByTestId("plain-line").map((line) => line.textContent)).toEqual([
    `What it is for: ${lines.purpose}`, `The problem: ${lines.problem} Read this part of the code`, `Suggested fix: ${lines.fix}`,
  ]);
  expect(within(card).getByRole("link", { name: "Read this part of the code" }).getAttribute("href")).toBe("https://github.com/o/r/blob/abc1234ff/a.py#L3");
  const fold = within(card).getByText("More detail").closest("details") as HTMLDetailsElement;
  expect(fold.open).toBe(false);
  expect(fold.textContent).toContain("`total` skips `items[-1]`.");
});
