import { act, cleanup, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { forget } from "../../data";
import { fakeTime, pass } from "../../testClock";
import { theme } from "../../theme";
import type { TalkLine, TalkLog } from "./api";
import { fakeTalk } from "./fakeTalk";
import { UnderstoodSection } from "./UnderstoodSection";

afterEach(() => {
  cleanup();
  forget();
  vi.unstubAllGlobals();
});

// One line of the log: a question answered, about nothing with a title, but for what `given` says.
const line = (given: Partial<TalkLine>): TalkLine => ({
  at: "2026-12-13T18:05:00+00:00", kind: "question", subject: "Your goals", about_kind: "", about_id: "", about_title: "", ended: "answered", reason: "", says: "", ...given,
});

const rows = (within: Element) => [...within.querySelectorAll("[data-ended]")];

function show(log: TalkLog | { detail: string }, status = 200, { conversation } = fakeTalk()) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    return Promise.resolve(new Response(JSON.stringify(log), { status, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <UnderstoodSection conversation={conversation} />
      </MemoryRouter>
    </MantineProvider>,
  );
  return asked;
}

test("each conversation is a box with a row for each request: its kind, what it was about, how it ended and why", async () => {
  const asked = show({
    conversations: [
      {
        conversation: "b",
        lines: [
          line({ kind: "change", subject: "Pauses the goal", about_kind: "goal", about_id: "g-1", about_title: "Export button", ended: "ran", says: "a" }),
          line({ kind: "change", subject: "Merges the task", about_kind: "task", about_id: "t-1", about_title: "Export", ended: "refused", reason: "Two checks are still running.", says: "b" }),
          line({ kind: "page", subject: "The logs", ended: "ran", says: "c" }),
        ],
      },
      { conversation: "a", lines: [line({ at: "2025-12-12T18:05:00+00:00", says: "d" }), line({ subject: "Checks", ended: "refused", reason: "Say which.", says: "e" })] },
    ],
  });
  expect((await screen.findByRole("heading", { level: 2 })).textContent).toBe("Muxxy speech-to-speech history");
  const [newest, oldest] = screen.getAllByTestId("understood-conversation");
  expect(asked).toEqual(["/v1/me/talk/log"]);
  expect(rows(newest).map((row) => row.textContent)).toEqual([
    "Pauses the goal Export buttonDone",
    "Merges the task ExportTwo checks are still running.Not done",
    "The logsOpened",
  ]);
  expect(rows(oldest).map((row) => row.textContent)).toEqual(["Your goalsAnswered", "ChecksSay which.Not answered"]);
  // The icon names the kind, and the end's icon says how it stands.
  expect(rows(newest).map((row) => [...row.querySelectorAll("[role=img]")].map((icon) => icon.getAttribute("aria-label")))).toEqual([
    ["Change", "Fine"],
    ["Change", "Warning"],
    ["Page", "Fine"],
  ]);
  expect([...newest.querySelectorAll("a")].map((link) => link.getAttribute("href"))).toEqual(["/goals/g-1", "/tasks/t-1"]);
  const heading = oldest.querySelector("h3")!;
  expect(heading.textContent).toContain("Dec 12, 2025");
  expect(heading.parentElement!.textContent).toMatch(/1 not done2 requests$/);
});

test("the same thing said again and again is one row that says how many times, and each still counts as a request", async () => {
  const talked = line({ kind: "reply", subject: "Something you said", says: "a" });
  show({ conversations: [{ conversation: "a", lines: [talked, talked, line({ says: "b" }), talked] }] });
  const box = await screen.findByTestId("understood-conversation");
  expect(rows(box).map((row) => row.textContent)).toEqual(["Something you said 2 timesAnswered", "Your goalsAnswered", "Something you saidAnswered"]);
  expect(box.textContent).toContain("4 requests");
});

test("a line from a planner that gives no kind yet shows its sentence", async () => {
  const { kind: _kind, subject: _subject, ...older } = line({ says: "Understood a question about your goals, and answered it." });
  show({ conversations: [{ conversation: "a", lines: [older as TalkLine] }] });
  expect(rows(await screen.findByTestId("understood-conversation"))[0].textContent).toBe("Understood a question about your goals, and answered it.Answered");
});

test("each thing Muxxy understands in this page's conversation is read as it is said, and nothing is read by the clock", async () => {
  fakeTime();
  const talk = fakeTalk();
  const log: TalkLog = { conversations: [] };
  const asked = show(log, 200, talk);
  await pass(3_600_000);
  expect(asked).toHaveLength(1);
  talk.conversation.press();
  await pass(0);
  const socket = await talk.started();
  await pass(0);
  expect(asked).toHaveLength(1);
  // The planner keeps the line, then says it.
  const says = "Understood: Pause the goal, 'Export button'. Done.";
  log.conversations.push({ conversation: "a", lines: [line({ kind: "change", subject: "Pause the goal", about_kind: "goal", about_id: "g-1", about_title: "Export button", ended: "ran", says })] });
  await act(async () => socket.hears.frame(JSON.stringify({ type: "understood", ended: "ran", says })));
  await pass(0);
  expect(screen.getByTestId("understood").textContent).toContain("Pause the goal Export button");
  await pass(3_600_000);
  expect(asked).toHaveLength(2);
});

test("someone who has never talked with Muxxy has no section", async () => {
  const asked = show({ conversations: [] });
  await vi.waitFor(() => expect(asked).toHaveLength(1));
  await new Promise((done) => setTimeout(done, 20));
  expect(screen.queryByTestId("understood")).toBeNull();
});
