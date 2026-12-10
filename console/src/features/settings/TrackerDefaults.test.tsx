import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { api, type UserSettings } from "../../api";
import { theme } from "../../theme";
import { AccountChoice } from "./TrackerDefaults";

afterEach(() => vi.unstubAllGlobals());

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

test("Use this account is busy from the press, and a refusal shows under it", async () => {
  // The save waits for its answer, so the test sees the button while the save is out.
  const answers: ((status: number, body: unknown) => void)[] = [];
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
    if (init?.method === "PUT") return new Promise<Response>((resolve) => answers.push((status, body) => resolve(json(body, status))));
    return Promise.resolve(json({ choices: [{ value: "acc-me", label: "Pat Lee (pat@example.com)" }], suggested: "acc-me" }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <AccountChoice scheme="jira" title="Jira" project="AAA" value={null} onCommit={async (v, run) => void (await run(api.saveSettings({ planner: { tracker_settings: { jira: { assignee: v } } } } as unknown as UserSettings)))} />
      </MemoryRouter>
    </MantineProvider>,
  );
  const button = await screen.findByRole("button", { name: "Use this account" });
  fireEvent.click(button);
  expect(button.getAttribute("aria-busy")).toBe("true");
  expect(button.textContent).toBe("Saving…");
  await waitFor(() => expect(answers).toHaveLength(1));
  answers[0](409, { detail: "That account can't be assigned issues in AAA." });
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("That account can't be assigned issues in AAA.");
  expect(button.parentElement?.contains(failed)).toBe(true);
});
