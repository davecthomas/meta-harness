import type { ReactNode } from "react";
import { act, renderHook } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { does, opens, type Command } from "./commands";
import { useCommandRunner } from "./runCommand";

// The palette's and the Talk button's tests run commands that send (CommandPalette.test.tsx, TalkButton.test.tsx).

afterEach(() => vi.unstubAllGlobals());

const about = { says: "Does it.", takes: [], changes: false };
const tasks: Command = { id: "t.tasks", label: "Tasks", ...about, runs: opens(() => "/tasks") };
const issue: Command = { id: "t.issue", label: "Open the issue", ...about, runs: opens(() => "https://github.com/acme/app/issues/7") };

const inRouter = ({ children }: { children: ReactNode }) => <MemoryRouter>{children}</MemoryRouter>;
const runner = (pressed?: boolean) => renderHook(() => ({ ...useCommandRunner({ pressed }), at: useLocation().pathname }), { wrapper: inRouter }).result;

test("a page of the console opens in this tab, and one outside it in a new tab", async () => {
  const open = vi.fn();
  vi.stubGlobal("open", open);
  const result = runner();
  await act(async () => expect(await result.current.runCommand(tasks)).toBeNull());
  expect(result.current.at).toBe("/tasks");
  await act(async () => expect(await result.current.runCommand(issue)).toBeNull());
  expect(open.mock.calls).toEqual([["https://github.com/acme/app/issues/7", "_blank", "noopener"]]);
  expect(result.current.at).toBe("/tasks");
});

test("a run no press made opens nothing outside the console, and says what to do", async () => {
  const open = vi.fn();
  vi.stubGlobal("open", open);
  const result = runner(false);
  await act(async () =>
    expect(await result.current.runCommand(issue)).toMatchObject({ said: "That opens outside Muxxy, and the browser opens a new tab only when you press a button.", next: "Press its button on the page." }),
  );
  expect(open).not.toHaveBeenCalled();
  await act(async () => expect(await result.current.runCommand(tasks)).toBeNull());
  expect(result.current.at).toBe("/tasks");
});

test("what the console does itself runs at once, as its button runs it", async () => {
  const done = vi.fn();
  const result = runner();
  act(() => void result.current.runCommand({ id: "t.do", label: "Do it", ...about, runs: does(done) }));
  expect(done).toHaveBeenCalledTimes(1);
});
