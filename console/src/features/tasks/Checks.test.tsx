import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { api, CHECKS_ENDED_MS, type MhEvent, type PullCheck, type PullChecks } from "../../api";
import { retriesOf } from "../../components/ReadFailed";
import { changed, READS_AGAIN } from "../../data";
import { describe as terminalLine } from "../../terminal";
import { fakeTime, pass } from "../../testClock";
import { theme } from "../../theme";
import { Checks, checksLabel, checksLine, useChecks, useCommitChecks } from "./Checks";
import { CheckDiagram, countLine } from "./CheckFlow";
import { NowLine } from "./TaskPath";
import { timeWithSeconds } from "../../display";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const check = (name: string, more: Partial<PullCheck> = {}): PullCheck => ({
  name, status: "completed", ended: "passed", started_at: "2026-11-18T23:35:00Z", completed_at: "2026-11-18T23:36:40Z", seconds: 100, usual_seconds: 100, url: `https://github.com/o/r/runs/${name}`, ...more,
});
const going = (name: string, usual: number) => check(name, { status: "in_progress", ended: null, completed_at: null, seconds: null, usual_seconds: usual });
const CHECKS: PullChecks = {
  repo: "o/r", number: 9, sha: "d778a1925124", of: "pull_request", state: "pending", passed: 2, failed: [], total: 4, usual_seconds: 240,
  checks: [going("sandbox", 240), check("tests"), check("scan", { skipped: true, seconds: 1 }), going("e2e", 200)],
};
const NOW = Date.parse("2026-11-18T23:37:10Z");

test("the checks read in one line: how many passed, the slowest still going, and how long it usually takes", () => {
  expect(checksLine(CHECKS, NOW)).toBe("2 of 4 passed, sandbox running 2 min 10 s and 1 more, usually about 4 min in all");
  const failed = { ...CHECKS, state: "failed" as const, passed: 3, failed: ["tests"], checks: CHECKS.checks.map((c) => ({ ...c, status: "completed", seconds: 100 })) };
  expect(checksLine(failed, NOW)).toBe("3 of 4 passed, failed: tests");
  expect(checksLine({ ...CHECKS, total: 0, checks: [] }, NOW)).toBe("Waiting for GitHub to start the checks");
  expect(checksLine(null, NOW)).toBe("");
  // GitHub has workflows it has not started, so a count would look complete.
  const ended = { ...CHECKS, passed: 2, total: 2, waiting_to_start: true, checks: [check("tests"), check("scan")] };
  expect(checksLine(ended, NOW)).toBe("Waiting for GitHub to start the checks. 2 passed so far");
  // A check of the default branch that does not run here, such as a deploy, does not lengthen "usually".
  expect(checksLine({ ...CHECKS, usual_seconds: 462 }, NOW)).toContain("usually about 4 min in all");
});

test("a check that fails on the default branch too is named apart from the change's own, with no alarm", () => {
  const ended = CHECKS.checks.map((c) => ({ ...c, status: "completed", seconds: 100 }));
  const onBase = { ...CHECKS, state: "passed" as const, passed: 3, failed: [], inherited: ["e2e"], checks: ended.map((c) => (c.name === "e2e" ? { ...c, ended: "failed" as const } : c)) };
  expect(checksLine(onBase, NOW)).toBe("3 of 4 passed. e2e fails on the default branch too");
  const both = { ...onBase, state: "failed" as const, passed: 2, failed: ["tests"], inherited: ["e2e", "sandbox"] };
  expect(checksLine(both, NOW)).toBe("2 of 4 passed, failed: tests. e2e and sandbox fail on the default branch too");
  // While others run, the default branch's failures come after what still runs.
  const running = { ...CHECKS, inherited: ["lint"] };
  expect(checksLine(running, NOW)).toBe("2 of 4 passed, sandbox running 2 min 10 s and 1 more, usually about 4 min in all. lint fails on the default branch too");

  render(<MantineProvider theme={theme}><Checks checks={onBase} error={null} retries={READS_AGAIN} /></MantineProvider>);
  expect(screen.getByTestId("check-e2e").textContent).toContain("Fails on the default branch too");
  expect(screen.getByTestId("check-e2e").textContent).not.toContain("Failed");
  expect(screen.getByText(/fails on the default branch too doesn't hold up the review\. Fixing it is separate work\./)).toBeTruthy();
});

test("the Checks tab lists each check with its state, its time counted by the second, its usual time and its log", () => {
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
  render(<MantineProvider theme={theme}><Checks checks={CHECKS} error={null} retries={READS_AGAIN} /></MantineProvider>);

  expect(screen.getByTestId("checks-summary").textContent).toContain("2 of 4 passed, sandbox running 2 min 10 s");
  expect(screen.getByTestId("checks-summary").textContent).toContain("pull request #9's newest commit, d778a19");
  const sandbox = screen.getByTestId("check-sandbox").textContent ?? "";
  expect(sandbox).toContain("Running");
  expect(sandbox).toContain("2 min 10 s so far");
  expect(sandbox).toContain("4 min");
  expect(screen.getByTestId("check-tests").textContent).toContain("Passed1 min 40 s");
  expect(screen.getByTestId("check-scan").textContent).toContain("Skipped");
  expect(screen.getAllByRole("link", { name: "Log" })[0].getAttribute("href")).toBe("https://github.com/o/r/runs/sandbox");

  act(() => void vi.advanceTimersByTime(5000));
  expect(screen.getByTestId("check-sandbox").textContent).toContain("2 min 15 s so far");
});

test("checks that cannot be read say why, and a later failure keeps the last ones on show", () => {
  const again = retriesOf(api.pullChecks("t-1", true));
  const { rerender } = render(<MantineProvider theme={theme}><Checks checks={null} error="GitHub did not answer" retries={again} /></MantineProvider>);
  expect(screen.getByTestId("read-failed").textContent).toBe("Could not read this task's checks: GitHub did not answer. The page tries again in 5 seconds.");
  rerender(<MantineProvider theme={theme}><Checks checks={CHECKS} error="GitHub did not answer" retries={again} /></MantineProvider>);
  expect(screen.getByText(/The last read failed, so this may be out of date/)).toBeTruthy();
  expect(screen.getByTestId("check-tests")).toBeTruthy();
});

test("checks are read every few seconds while any is going, and not at all when nobody is looking", async () => {
  vi.useFakeTimers();
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => {
    asked.push(url);
    return new Response(JSON.stringify(CHECKS), { status: 200 });
  });
  function Watch({ active }: { active: boolean }) {
    const { checks } = useChecks("t-1", active);
    return <p>{checks ? checks.state : "none"}</p>;
  }
  const { rerender } = render(<Watch active={false} />);
  await act(() => vi.advanceTimersByTimeAsync(11_000));
  expect(asked).toEqual([]);

  rerender(<Watch active />);
  await act(() => vi.advanceTimersByTimeAsync(11_000));
  expect(asked).toEqual(["/v1/pulls/t-1/checks", "/v1/pulls/t-1/checks", "/v1/pulls/t-1/checks"]);
  expect(screen.getByText("pending")).toBeTruthy();
  // A page in the background is read once, then left alone until it is looked at.
  cleanup();
  asked.length = 0;
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  render(<Watch active />);
  await act(() => vi.advanceTimersByTimeAsync(11_000));
  expect(asked).toHaveLength(1);
  hidden.mockReturnValue(false);
  await act(async () => void document.dispatchEvent(new Event("visibilitychange")));
  expect(asked).toHaveLength(2);
  hidden.mockRestore();
});

test("checks that have all ended are read seldom while the task goes on, and only after an event once it has ended", async () => {
  fakeTime();
  const fetch = vi.fn(async () => new Response(JSON.stringify({ ...CHECKS, state: "passed", checks: [check("tests")] }), { status: 200 }));
  vi.stubGlobal("fetch", fetch);
  function Watch({ past }: { past: boolean }) {
    return <p>{useChecks("t-1", true, undefined, null, past).checks?.state ?? "none"}</p>;
  }
  const { rerender } = render(<Watch past={false} />);
  await screen.findByText("passed");
  await pass(CHECKS_ENDED_MS);
  expect(fetch).toHaveBeenCalledTimes(2);

  // A person can push a commit or run a check again on GitHub until the task ends.
  rerender(<Watch past />);
  await pass(20 * CHECKS_ENDED_MS);
  expect(fetch).toHaveBeenCalledTimes(2);
  await act(() => changed({ kinds: ["task"], task: "t-1" }));
  expect(fetch).toHaveBeenCalledTimes(3);
});

test("a commit the task no longer waits on is read once and when the task records a step, and on a pace only while one of its checks runs", async () => {
  vi.useFakeTimers();
  const asked: string[] = [];
  const over = { ...CHECKS, state: "passed" as const, checks: [check("tests")] };
  let replaced = { ...CHECKS, checks: [check("tests"), going("sandbox", 240)] };
  vi.stubGlobal("fetch", async (url: string) => {
    asked.push(url);
    return new Response(JSON.stringify(url.endsWith("old") ? replaced : over), { status: 200 });
  });
  const reads = (sha: string) => asked.filter((url) => url === `/v1/pulls/t-1/checks?sha=${sha}`).length;
  function Each() {
    return <p data-testid="each">{useCommitChecks("t-1", ["old", "done"]).map(({ checks }) => checks?.checks.length ?? "none").join(" ")}</p>;
  }
  render(<Each />);
  expect(screen.getByTestId("each").textContent).toBe("none none");
  await act(() => vi.advanceTimersByTimeAsync(11_000));
  expect(screen.getByTestId("each").textContent).toBe("2 1");
  expect([reads("old"), reads("done")]).toEqual([3, 1]);
  // The replaced commit's run ends: the next read says so, and nothing reads it on a pace after that.
  replaced = over;
  await act(() => vi.advanceTimersByTimeAsync(5000));
  expect([reads("old"), reads("done")]).toEqual([4, 1]);
  await act(() => vi.advanceTimersByTimeAsync(120_000));
  expect([reads("old"), reads("done")]).toEqual([4, 1]);
  await act(() => changed({ kinds: ["task"], task: "t-1" }));
  expect([reads("old"), reads("done")]).toEqual([5, 2]);
  expect(asked).toHaveLength(7);
});

let n = 0;
const ev = (event_type: string, at: string, payload: Record<string, unknown> = {}, run_id: string | null = null): MhEvent => ({
  position: ++n, event_id: String(n), event_type, time_utc: at, source: "", actor: null, run_id, task_id: "t", payload,
});

test("the line above the terminal, and a board's card, say the task waits for checks and how they stand", () => {
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
  const events = [
    ev("task_created", "2026-11-18T23:30:00Z", { status: "queued" }),
    ev("run_prompt", "2026-11-18T23:31:00Z", { kind: "task" }, "t:run-1"),
    ev("attempt_finished", "2026-11-18T23:34:00Z", { attempt: 1, tier: "standard", candidate: "harness:a/b:c", decision: "finished", spent_usd: "0.1" }, "t:run-1"),
    ev("pull_request_opened", "2026-11-18T23:35:00Z", { pr_url: "https://github.com/o/r/pull/9", files: ["a"] }),
  ];
  const { rerender } = render(<MantineProvider theme={theme}><NowLine events={events} checks={CHECKS} /></MantineProvider>);
  expect(screen.getByTestId("now-line").textContent).toBe("Waiting for the pull request's checks, 2 min 10 s so far. 2 of 4 passed, sandbox running 2 min 10 s and 1 more, usually about 4 min in all");

  rerender(<MantineProvider theme={theme}><NowLine events={events} compact /></MantineProvider>);
  expect(screen.getByTestId("now-line").textContent).toBe("Waiting for the pull request's checks, 2 min 10 s");

  // Once the checks are in, nothing is going until the review's run records its start.
  rerender(<MantineProvider theme={theme}><NowLine events={[...events, ev("pull_request_checks", "2026-11-18T23:39:00Z", { state: "passed", failed: [] })]} compact /></MantineProvider>);
  expect(screen.queryByTestId("now-line")).toBeNull();
});

test("the terminal says when a wait for checks starts and how it ends", () => {
  const at = "2026-11-18T23:35:00Z";
  const text = (type: string, payload: Record<string, unknown>) => terminalLine(ev(type, at, payload))?.text.slice(timeWithSeconds(at).length + 1);
  expect(text("pull_request_opened", { pr_url: "https://github.com/o/r/pull/9" })).toBe("pull request https://github.com/o/r/pull/9 opened. Waiting for the code host's checks: several minutes with nothing to print");
  expect(text("attempt_finished", { attempt: 3, tier: "fix", candidate: "harness:a/b:c", decision: "finished", spent_usd: "0.1" })).toContain("the code host's checks run on them");
  // The attempt's model by its name alone, and no "on" for a run that names none, as a planning run does.
  expect(text("attempt_finished", { attempt: 1, tier: "standard", candidate: "harness:a/b:c", decision: "finished", spent_usd: "0.1" })).toBe("attempt 1 on c: finished, $0.10");
  expect(text("attempt_finished", { attempt: 1, tier: "plan", candidate: "", decision: "finished", spent_usd: "0.1" })).toBe("attempt 1: finished, $0.10");
  expect(text("task_routed", { tier: "standard", method: "classifier", candidates: ["harness:pi-lean/claude:claude-sonnet-5", "harness:pi-careful/openai-responses:gpt-6-sol"] })).toBe("routed to tier standard (classifier): claude-sonnet-5, gpt-6-sol");
  expect(text("pull_request_checks", { state: "passed", failed: [], head_sha: "d778a1925124" })).toBe("checks passed at d778a19");
  expect(text("pull_request_checks", { state: "failed", failed: ["tests"] })).toBe("checks failed: tests");
  expect(text("pull_request_reviewed", { round: 1, verdict: "changes", findings: 2 })).toBe("review round 1: 2 findings, changes asked");
  expect(text("pull_request_merged", { merge_sha: "58e544902fca" })).toBe("merged as 58e5449. Waiting for the merge commit's checks");
  expect(text("merge_checks", { state: "passed", failed: [] })).toBe("merge commit's checks passed");
  expect(text("merged_on_approval", { approved_by: "root@example.com", merged_as: "" })).toBe("root@example.com approved this merge, and the GitHub App made it");
});

test("a merged task's run that a newer merge canceled shows the newer run, and says the checks run at the same time", () => {
  const replaced: PullChecks = {
    ...CHECKS,
    of: "merge",
    checks: [
      check("control plane tests", { replaced: { sha: "22d286d", ended: "stopped", said: "Stopped before finishing: a newer run took its place." } }),
      check("deploy", { status: "in_progress", ended: null, completed_at: null, seconds: null, replaced: { sha: "22d286d", ended: "failed", said: "" } }),
    ],
  };
  render(<MantineProvider theme={theme}><Checks checks={replaced} error={null} retries={READS_AGAIN} /></MantineProvider>);
  const notes = screen.getAllByTestId("check-replaced").map((n) => n.textContent);
  expect(notes).toEqual(["Stopped before finishing: a newer run took its place. The newer commit's run counts instead.", "Failed here. The newer commit's run counts instead."]);
  expect(screen.getByText(/The task closes when all of these checks pass/)).toBeTruthy();
  expect(screen.queryByText(/Failed \(cancelled\)/)).toBeNull();
});

test("a check that stopped reads Stopped with the server's words for why, and only a failed one is red", () => {
  // As the server serves them (GET /v1/pulls/{task_id}/checks): its words for each stop, none for any other check.
  const stopped = (name: string, said: string) => check(name, { ended: "stopped", said });
  const ended: PullChecks = {
    ...CHECKS, state: "failed", passed: 1, failed: ["tests"], stopped: ["console", "deploy", "e2e"], total: 5,
    checks: [
      stopped("console", "Stopped at its 10-minute time limit."),
      stopped("deploy", "Stopped before finishing: it was canceled."),
      stopped("e2e", "Stopped before finishing: the self-hosted runner: r-1 lost communication with the server."),
      check("tests", { ended: "failed" }),
      check("scan", { skipped: true }),
    ],
  };
  render(<MantineProvider theme={theme}><Checks checks={ended} error={null} retries={READS_AGAIN} /></MantineProvider>);

  const row = (name: string) => screen.getByTestId(`check-${name}`);
  expect(row("console").textContent).toContain("Stopped at its 10-minute time limit.");
  expect(row("deploy").textContent).toContain("Stopped before finishing: it was canceled.");
  expect(row("e2e").textContent).toContain("lost communication with the server");
  for (const name of ["console", "deploy", "e2e"]) {
    expect(row(name).textContent).toContain("Stopped");
    expect(row(name).textContent).not.toContain("Failed");
  }
  expect(row("tests").textContent).toContain("Failed");
  expect(within(row("tests")).queryByTestId("check-stopped")).toBeNull();
  expect(row("scan").textContent).toContain("Skipped");
  // Only the failed check's badge is red: a stop is no failure of the change.
  const badge = (name: string) => within(row(name)).getByText(/^(Failed|Stopped|Skipped)$/);
  expect(badge("tests").closest(".mantine-Badge-root")?.getAttribute("style") ?? "").toContain("red");
  expect(badge("console").closest(".mantine-Badge-root")?.getAttribute("style") ?? "").not.toContain("red");
  expect(screen.getByTestId("checks-summary").textContent).toContain("1 of 5 passed, failed: tests, stopped: console, deploy, e2e");
});

test("a workflow's jobs are drawn in the order they wait, a box opens its log, and one with no log shows its row", () => {
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
  const scroll = vi.fn();
  Element.prototype.scrollIntoView = scroll;
  const flows = [{
    name: "ci",
    path: ".github/workflows/ci.yml",
    jobs: [
      { id: "test", needs: [], checks: ["tests"] },
      { id: "after", needs: ["test"], checks: ["sandbox", "scan"] },
    ],
  }];
  const data: PullChecks = {
    ...CHECKS,
    flows,
    checks: [going("sandbox", 240), check("tests"), check("scan", { url: null, status: "queued", ended: null, started_at: null, completed_at: null, seconds: null })],
  };
  render(<MantineProvider theme={theme}><Checks checks={data} error={null} retries={READS_AGAIN} /><CheckDiagram checks={data} held={false} now={NOW} opened={new Set([".github/workflows/ci.yml"])} onToggle={() => undefined} /></MantineProvider>);

  expect(screen.getByTestId("checks-running").textContent).toContain("so far");
  expect(screen.getByTestId("checks-together").textContent).toContain("None waits on another");
  expect(screen.getByTestId("flow-open-.github/workflows/ci.yml")).toBeTruthy();
  expect(screen.getByTestId("flow-sandbox").querySelector(".mh-spin")).toBeTruthy();
  expect(screen.getByTestId("flow-sandbox").textContent).toContain("so far");
  expect(screen.getByRole("link", { name: /tests/ }).getAttribute("href")).toBe("https://github.com/o/r/runs/tests");
  expect(screen.getByTestId("flow-scan").textContent).toContain("Waiting to start");
  fireEvent.click(screen.getByTestId("flow-scan"));
  expect(scroll).toHaveBeenCalled();

  // On a step that has ended, the line over the workflows is in the past tense.
  cleanup();
  render(<MantineProvider theme={theme}><CheckDiagram checks={data} held={false} now={NOW} past opened={new Set()} onToggle={() => undefined} /></MantineProvider>);
  expect(screen.getByTestId("checks-together").textContent).toBe("These ran at the same time. None waited on another.");
});

const some = (count: number, more: Partial<PullCheck> = {}, name = "job") => Array.from({ length: count }, (_, i) => check(`${name}-${i}`, more));
const RUNS = { status: "in_progress", ended: null } as const;
const QUEUED = { status: "queued", ended: null } as const;
test.each<[string, PullCheck[], string, { held?: boolean }?]>([
  ["every check passed", some(11), "11 passed"],
  ["some were skipped", [...some(5, { skipped: true }), ...some(1)], "1 passed, 5 skipped"],
  ["every check was skipped", some(2, { skipped: true }), "2 skipped"],
  ["one of each, bad news first", [...some(1, { skipped: true }), ...some(1), ...some(1, QUEUED), ...some(1, RUNS), ...some(1, { ended: "stopped" }), ...some(1, { ended: "failed" })], "1 failed, 1 stopped, 1 running, 1 waiting to start, 1 passed, 1 skipped"],
  ["an ending the server did not name", some(2, { ended: null }), "2 stopped"],
  ["one that fails on the default branch too", [...some(3), ...some(1, { ended: "failed" }, "base")], "1 fails on the default branch too, 3 passed"],
  ["two that fail on the default branch too", [...some(1, { ended: "failed" }), ...some(2, { ended: "failed" }, "base")], "1 failed, 2 fail on the default branch too"],
  ["an outside system holds the task", [...some(1), ...some(2, { ended: "failed" })], "2 did not pass, 1 passed", { held: true }],
])("a closed box counts its checks by state: %s", (_, checks, said, { held = false } = {}) => {
  expect(countLine(checks, held, (name) => name.startsWith("base"))).toBe(said);
});

test("a matrix job GitHub skipped before expanding is named without the unfilled variable", () => {
  const name = "control plane tests part (${{ matrix.part }})";
  const data: PullChecks = {
    ...CHECKS,
    checks: [check(name, { skipped: true, seconds: 0 })],
    flows: [{ name: "control plane", path: "ci.yml", jobs: [{ id: "parts", needs: [], checks: [name] }] }],
  };
  render(<MantineProvider theme={theme}><Checks checks={data} error={null} retries={READS_AGAIN} /><CheckDiagram checks={data} held={false} now={NOW} opened={new Set(["ci.yml"])} onToggle={() => undefined} /></MantineProvider>);
  // The job's title is the words around the unfilled expression.
  expect(screen.getByTestId(`flow-${name}`).textContent).toContain("control plane tests part");
  expect(screen.getByTestId(`flow-${name}`).textContent).not.toContain("${{");
  expect(screen.getByTestId(`check-${name}`).textContent).not.toContain("${{");
});

test("on a narrow screen the jobs of one workflow run down the page", () => {
  const data: PullChecks = {
    ...CHECKS,
    flows: [{ name: "ci", path: "ci.yml", jobs: [{ id: "test", needs: [], checks: ["tests"] }, { id: "after", needs: ["test"], checks: ["sandbox"] }] }],
    checks: [going("sandbox", 240), check("tests")],
  };
  render(<MantineProvider theme={theme}><CheckDiagram checks={data} held={false} now={NOW} stacked opened={new Set(["ci.yml"])} onToggle={() => undefined} /></MantineProvider>);
  const flow = screen.getByRole("group", { name: /jobs in the order they run/ });
  expect(flow.getAttribute("data-stacked")).toBe("true");
  expect(flow.style.flexDirection).toBe("column");
  expect(flow.style.overflowX).toBe("hidden");
});

test("the Checks tab's name says how the checks stand: how many passed while they run, then failed or stopped", () => {
  const done = { ...CHECKS, passed: 4, total: 4, checks: CHECKS.checks.map((c) => ({ ...c, status: "completed", ended: "passed" as const })) };
  expect(checksLabel(null)).toBe("Checks");
  expect(checksLabel(CHECKS)).toBe("Checks (2/4)");
  expect(checksLabel({ ...done, state: "passed" })).toBe("Checks");
  expect(checksLabel({ ...done, state: "failed", failed: ["tests"] })).toBe("Checks (failed)");
  expect(checksLabel({ ...done, state: "stopped", stopped: ["console"] })).toBe("Checks (stopped)");
  expect(checksLabel({ ...done, state: "none", total: 0, checks: [] })).toBe("Checks");
  expect(checksLabel({ ...done, state: "stopped" }, true)).toBe("Checks (waiting)");
  expect(checksLabel({ ...done, state: "passed", waiting_to_start: true })).toBe("Checks (waiting)");
});

test("the live line under the path's waiting step names a check that stopped apart from one that failed", () => {
  const stopped = { ...CHECKS, state: "stopped" as const, passed: 3, stopped: ["sandbox"], checks: CHECKS.checks.map((c) => ({ ...c, status: "completed", seconds: 100 })) };
  expect(checksLine(stopped, NOW)).toBe("3 of 4 passed, stopped: sandbox");
});

test("the Checks tab on an older commit says it is not the newest and links to the newest", () => {
  const onNewest = vi.fn();
  const older = { ...CHECKS, sha: "41f6d3f2aaaa", newest: "80e1d6c0bbbb", state: "failed" as const, failed: ["tests"] };
  render(<MantineProvider theme={theme}><Checks checks={older} error={null} retries={READS_AGAIN} onNewest={onNewest} /></MantineProvider>);
  expect(screen.getByTestId("checks-summary").textContent).toContain("earlier commit, 41f6d3f");
  expect(screen.getByTestId("checks-not-newest").textContent).toContain("80e1d6c");
  fireEvent.click(screen.getByRole("button", { name: /Show the newest commit's checks/ }));
  expect(onNewest).toHaveBeenCalled();
  cleanup();
  render(<MantineProvider theme={theme}><Checks checks={{ ...CHECKS, newest: CHECKS.sha }} error={null} retries={READS_AGAIN} /></MantineProvider>);
  expect(screen.queryByTestId("checks-not-newest")).toBeNull();
});
