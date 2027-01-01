import { cleanup, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import type { TalkLog } from "./api";
import { UnderstoodSection } from "./UnderstoodSection";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function show(log: TalkLog | { detail: string }, status = 200) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    return Promise.resolve(new Response(JSON.stringify(log), { status, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <UnderstoodSection />
      </MemoryRouter>
    </MantineProvider>,
  );
  return asked;
}

test("each conversation lists what Muxxy understood in order, and marks what did not happen", async () => {
  const asked = show({
    conversations: [
      {
        conversation: "b",
        lines: [
          { at: "2026-12-13T18:05:00+00:00", ended: "ran", says: "Understood: Pause the goal, 'Export button'. Done." },
          { at: "2026-12-13T18:05:20+00:00", ended: "refused", says: "Understood: Merge the task's pull request, 'Export'. Not run: Two checks are still running." },
        ],
      },
      {
        conversation: "a",
        lines: [
          { at: "2026-12-12T18:05:00+00:00", ended: "answered", says: "Understood a question about your goals, and answered it." },
          { at: "2026-12-12T18:05:30+00:00", ended: "missed", says: "Understood a question about what Muxxy can do for you. Found nothing." },
        ],
      },
    ],
  });
  const conversations = await screen.findAllByTestId("understood-conversation");
  expect(asked).toEqual(["/v1/me/talk/log"]);
  expect(conversations.map((one) => [...one.querySelectorAll("[data-ended]")].map((line) => line.textContent))).toEqual([
    ["Understood: Pause the goal, 'Export button'. Done.", "Understood: Merge the task's pull request, 'Export'. Not run: Two checks are still running."],
    ["Understood a question about your goals, and answered it.", "Understood a question about what Muxxy can do for you. Found nothing."],
  ]);
  expect(conversations[0].textContent).toContain("Dec 13, 2026");
  expect([...document.querySelectorAll("[data-ended]")].map((line) => line.querySelector("svg") !== null)).toEqual([false, true, false, true]);
});

test("someone who has never talked with Muxxy has no section", async () => {
  const asked = show({ conversations: [] });
  await vi.waitFor(() => expect(asked).toHaveLength(1));
  await new Promise((done) => setTimeout(done, 20));
  expect(screen.queryByTestId("understood")).toBeNull();
});
