import { act, cleanup, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Condition } from "../api";
import { changed, READ_AGAIN_MS, streamIs } from "../data";
import { leaks } from "../said";
import { theme } from "../theme";
import { conditionWords, EveryPage, NoticesFor } from "./NoticesFor";

// Which notices a page shows: each condition the planner serves, only where something it affects shows.

const NOTHING = { everything: false, tasks: [], goals: [], repos: [] };
const ACTIONS: Condition = {
  key: "outside_down:github_actions", kind: "outside_down", tone: "info", since: "2026-12-02T10:00:00Z",
  says: "GitHub Actions is having an outage, so checks and merges are waiting. Muxxy picks up when it recovers.",
  url: "https://www.githubstatus.com", label: "GitHub Actions status", system: "github_actions",
  affects: { ...NOTHING, tasks: ["t-1", "t-2"], goals: ["g-1"], repos: ["o/r"] },
};
const DATABASE: Condition = { ...ACTIONS, key: "outside_down:database", says: "Muxxy's database is not answering.", url: null, label: null, system: "database", affects: { ...NOTHING, everything: true } };
// A kind no page has heard of.
const QUOTA: Condition = { key: "quota_low:model-a", kind: "quota_low", tone: "warning", since: null, says: "One model is near its limit for today.", url: null, label: null, system: null, affects: { ...NOTHING, goals: ["g-2"] } };

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

// The planner's answers to GET /v1/conditions and GET /v1/conditions/everywhere, changed by a test as it goes.
let answer: () => Promise<Response>;
let everywhere: () => Promise<Response>;
const serve = (...conditions: Condition[]) => {
  answer = () => respond({ conditions: conditions.filter((c) => !c.affects.everything), checked_at: "" });
  everywhere = () => respond({ conditions: conditions.filter((c) => c.affects.everything), checked_at: "" });
};
beforeEach(() => {
  serve();
  vi.stubGlobal("fetch", (url: string) => (url === "/v1/conditions" ? answer() : url === "/v1/conditions/everywhere" ? everywhere() : url === "/v1/kill-switch" ? respond({ engaged: false, draining: false, changed_by: "x", reason: null, changed_at: "2026-12-02T10:00:00Z", running: 0 }) : respond({ detail: "not stubbed" }, 404)));
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const show = (node: React.ReactNode) => render(<MantineProvider theme={theme}>{node}</MantineProvider>);
const drawn = () => screen.queryAllByTestId("condition").map((el) => el.getAttribute("data-condition"));

test("with nothing true now, a page shows no notice", async () => {
  show(<><EveryPage /><NoticesFor all="any" /></>);
  await act(async () => undefined);
  expect(drawn()).toEqual([]);
});

test("a page shows a condition once, and only when something it affects is on the page", async () => {
  serve(ACTIONS);
  show(
    <>
      <div data-testid="both"><NoticesFor tasks={["t-1", "t-2", "t-1", "t-9"]} /></div>
      <div data-testid="goal"><NoticesFor goals={["g-1"]} /></div>
      <div data-testid="repo"><NoticesFor repos={["O/R"]} /></div>
      <div data-testid="others"><NoticesFor tasks={["t-9", null, undefined]} goals={["g-9"]} repos={["o/other"]} /></div>
      <div data-testid="none"><NoticesFor /></div>
      <div data-testid="every"><EveryPage /></div>
    </>,
  );
  await screen.findAllByTestId("condition");
  const notices = (where: string) => within(screen.getByTestId(where)).queryAllByTestId("condition").length;
  expect(notices("both")).toBe(1);
  expect(notices("goal")).toBe(1);
  expect(notices("repo"), "a repo is the same repo however its name is written").toBe(1);
  for (const where of ["others", "none", "every"]) expect(notices(where), where).toBe(0);
});

test("a notice is one calm line: what it means, since when, and its own status page", async () => {
  serve(ACTIONS);
  show(<NoticesFor tasks={["t-1"]} />);
  const notice = await screen.findByTestId("condition");
  expect(notice.getAttribute("style") ?? "").toMatch(/-blue-/);
  expect(notice.getAttribute("role")).toBe("status");
  expect(notice.textContent).toMatch(/Muxxy picks up when it recovers\. Since .+\. GitHub Actions status$/);
  expect(screen.getByRole("link", { name: "GitHub Actions status" }).getAttribute("href")).toBe("https://www.githubstatus.com");
  expect(screen.queryByRole("button")).toBeNull();
});

test("what affects everything shows once, over every page, and no page says it again", async () => {
  serve(DATABASE, ACTIONS);
  show(<><EveryPage /><NoticesFor all="any" tasks={["t-1"]} /></>);
  await screen.findAllByTestId("condition");
  expect(drawn()).toEqual([DATABASE.key, ACTIONS.key]);
});

test("a page about all of the reader's work leaves out what affects none of it, and one about the deployment does not", async () => {
  serve({ ...ACTIONS, affects: NOTHING });
  show(<><div data-testid="mine"><NoticesFor all="mine" /></div><div data-testid="any"><NoticesFor all="any" /></div></>);
  await screen.findByTestId("condition");
  expect(screen.getByTestId("mine").textContent).toBe("");
  expect(screen.getByTestId("any").textContent).toContain("GitHub Actions is having an outage");
});

test("a new kind of condition shows where its work is, in its own tone, and no page changes for it", async () => {
  serve(QUOTA);
  show(<><div data-testid="its goal"><NoticesFor goals={["g-1", "g-2"]} /></div><div data-testid="another"><NoticesFor goals={["g-1"]} /></div></>);
  const notice = await screen.findByTestId("condition");
  expect(notice.getAttribute("style") ?? "").toMatch(/-yellow-/);
  expect(screen.getByTestId("its goal").textContent).toBe("One model is near its limit for today.");
  expect(screen.getByTestId("another").textContent).toBe("");
});

test("a page whose work waits on a system leaves out the notice about that system, and shows any other", async () => {
  const pulls = { ...ACTIONS, key: "outside_down:github_pulls", system: "github_pulls" };
  serve(ACTIONS, pulls, { ...QUOTA, affects: ACTIONS.affects });
  show(<NoticesFor goals={["g-1"]} waitsOn="github_actions" />);
  await screen.findAllByTestId("condition");
  expect(drawn()).toEqual([pulls.key, QUOTA.key]);
});

test("a read that fails keeps the last reading, and with none yet shows nothing", async () => {
  vi.useFakeTimers();
  const fails = () => respond({ detail: "the planner did not answer" }, 404);
  answer = fails;
  show(<NoticesFor tasks={["t-1"]} />);
  await act(async () => vi.advanceTimersByTimeAsync(10));
  expect(drawn()).toEqual([]);

  // A read that failed is read again a while later.
  serve(ACTIONS);
  await act(async () => vi.advanceTimersByTimeAsync(READ_AGAIN_MS));
  expect(drawn()).toEqual([ACTIONS.key]);

  // The stream says an outside system changed, and this read fails: the last reading stays.
  answer = fails;
  await act(() => changed({ kinds: ["outside"] }));
  expect(drawn()).toEqual([ACTIONS.key]);

  // The notice goes when the stream says the system is back.
  serve();
  await act(() => changed({ kinds: ["outside"] }));
  expect(drawn()).toEqual([]);
});

test("while the reader's work can't be read, its notices stay and what affects everything still shows", async () => {
  vi.useFakeTimers();
  serve(ACTIONS);
  show(<><EveryPage /><NoticesFor tasks={["t-1"]} /></>);
  await act(async () => vi.advanceTimersByTimeAsync(10));
  expect(drawn()).toEqual([ACTIONS.key]);

  serve(DATABASE);
  answer = () => respond({ detail: "the work these notices are about could not be read" }, 503);
  void changed({ kinds: ["outside"] });
  await act(async () => vi.advanceTimersByTimeAsync(READ_AGAIN_MS));
  expect(drawn()).toEqual([DATABASE.key, ACTIONS.key]);

  // It is read again by itself, with no change to say when.
  serve();
  answer = () => respond({ conditions: [{ ...ACTIONS, affects: NOTHING }], checked_at: "" });
  await act(async () => vi.advanceTimersByTimeAsync(2 * READ_AGAIN_MS));
  expect(drawn()).toEqual([DATABASE.key]);
});

test("the conditions are read again when the reader's work moves, and never on a pace", async () => {
  vi.useFakeTimers();
  let reads = 0;
  answer = () => {
    reads += 1;
    return respond({ conditions: [ACTIONS], checked_at: "" });
  };
  act(() => streamIs(true));
  show(<NoticesFor tasks={["t-1"]} />);
  await act(async () => vi.advanceTimersByTimeAsync(10));
  await act(async () => vi.advanceTimersByTimeAsync(60 * 60 * 1000));
  expect(reads).toBe(1);

  // The task's checks came back, so the outage is no longer its news.
  answer = () => {
    reads += 1;
    return respond({ conditions: [{ ...ACTIONS, affects: NOTHING }], checked_at: "" });
  };
  await act(() => changed({ kinds: ["task"], task: "t-1" }));
  expect(reads).toBe(2);
  expect(drawn()).toEqual([]);
});

test("an answer in another shape shows nothing and breaks no page", async () => {
  answer = () => respond({ conditions: [{ key: "x" }, null, "y"], checked_at: "" });
  show(<><EveryPage /><NoticesFor all="any" /></>);
  await act(async () => undefined);
  expect(drawn()).toEqual([]);
});

test("every string a notice can show is plain words", () => {
  // What a service could send as a condition's sentence, at its worst: written for a log.
  const logged = { ...ACTIONS, says: "GitHub GET /repos/o/r/actions/runs answered 503: {\"message\": \"Service Unavailable\"} at 06daae279d3d (github_actions outage_detected)" };
  const shown = [ACTIONS, DATABASE, QUOTA, logged].map(conditionWords);
  for (const text of shown) expect(leaks(text), text).toEqual([]);
  expect(shown.join(" ")).not.toMatch(/github_actions|\/repos\/|503|06daae279d3d/);
});
