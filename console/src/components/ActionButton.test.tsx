import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import { theme } from "../theme";
import { NotSent, useAction, type Action } from "../action";
import { ActionButton } from "./ActionButton";

test("from the click until the answer, the button says what it is doing and takes no second click", async () => {
  let answer: () => void = () => undefined;
  let sent = 0;
  const run = () => {
    sent += 1;
    return new Promise<void>((resolve) => (answer = resolve));
  };
  render(<MantineProvider theme={theme}><ActionButton doing="Pausing…" run={run}>Pause</ActionButton></MantineProvider>);

  fireEvent.click(screen.getByRole("button", { name: "Pause" }));
  const busy = await screen.findByRole("button", { name: "Pausing…" });
  expect(busy.hasAttribute("disabled")).toBe(true);
  expect(busy.getAttribute("aria-busy")).toBe("true");
  fireEvent.click(busy);
  expect(sent).toBe(1);

  answer();
  await waitFor(() => expect(screen.getByRole("button", { name: "Pause" }).hasAttribute("disabled")).toBe(false));
});

test("a refusal gives the button back, for the caller to say why", async () => {
  const run = () => Promise.reject(new Error("refused"));
  render(<MantineProvider theme={theme}><ActionButton doing="Saving…" run={() => run().catch(() => undefined)}>Save</ActionButton></MantineProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Save" }).hasAttribute("disabled")).toBe(false));
});

test("a failure shows under the button, and the button is the same one it was, so it keeps the keyboard's focus", async () => {
  render(<MantineProvider theme={theme}><ActionButton doing="Saving…" run={() => Promise.reject(new Error("The service did not answer."))}>Save</ActionButton></MantineProvider>);
  const button = screen.getByRole("button", { name: "Save" });
  fireEvent.click(button);
  await screen.findByTestId("action-failed");
  expect(screen.getByRole("button", { name: "Save" })).toBe(button);
});

// A page that holds its other controls back shares one action among them. The one pressed says what it is doing
// and shows why it failed; the others only wait.
function Both({ run, press }: { run: () => Promise<unknown>; press?: (action: Action) => void }) {
  const action = useAction();
  return (
    <MantineProvider theme={theme}>
      <ActionButton action={action} doing="Pausing…" run={run}>Pause</ActionButton>
      <ActionButton action={action} doing="Stopping…" run={run}>Stop</ActionButton>
      {press && <button onClick={() => press(action)}>Elsewhere</button>}
    </MantineProvider>
  );
}

// Refused only when the test says so, with a reason of its own.
function refusing(): { run: () => Promise<unknown>; refuse: () => void } {
  let refuse: () => void = () => undefined;
  const run = () => new Promise((_, reject) => (refuse = () => reject(new NotSent("It is paused already.", "Reload the page."))));
  return { run, refuse: () => refuse() };
}

test("of the buttons that share one action, only the one pressed says it is busy and shows its failure", async () => {
  const { run, refuse } = refusing();
  render(<Both run={run} />);
  const pause = screen.getByRole("button", { name: "Pause" });
  const stop = screen.getByRole("button", { name: "Stop" });

  fireEvent.click(pause);
  expect(pause.textContent).toBe("Pausing…");
  expect(pause.getAttribute("aria-busy")).toBe("true");
  expect(stop.textContent).toBe("Stop");
  expect(stop.hasAttribute("aria-busy")).toBe(false);
  expect(stop.hasAttribute("disabled")).toBe(true);

  refuse();
  const failed = await screen.findByTestId("action-failed");
  expect(screen.getAllByTestId("action-failed")).toHaveLength(1);
  expect(pause.parentElement?.contains(failed)).toBe(true);
  expect(stop.hasAttribute("disabled")).toBe(false);
});

test("a press the page makes itself, naming no button, shows on every button that shares the action", async () => {
  const { run, refuse } = refusing();
  render(<Both run={run} press={(action) => void action.act(run)} />);
  fireEvent.click(screen.getByRole("button", { name: "Elsewhere" }));
  expect(screen.getByRole("button", { name: "Pausing…" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Stopping…" })).toBeTruthy();
  refuse();
  await waitFor(() => expect(screen.getAllByTestId("action-failed")).toHaveLength(2));
});

test("a refusal for a project with no pick-up status shows the button that opens Issue trackers beside it", async () => {
  const { ApiError } = await import("../client");
  const { MemoryRouter } = await import("react-router-dom");
  const said = "The Jira project VL has no pick-up status, so Muxxy picks up none of its issues and files none there";
  const run = () => Promise.reject(new ApiError(422, said, [], "NoPickupStatus"));
  render(<MantineProvider theme={theme}><MemoryRouter><ActionButton doing="Saving…" run={run}>Save</ActionButton></MemoryRouter></MantineProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain(said);
  expect(screen.getByRole("link", { name: "Open Issue trackers" }).getAttribute("href")).toBe("/config?kind=trackers");
});

test("a refusal with no place to fix it shows no such button", async () => {
  const { ApiError } = await import("../client");
  render(<MantineProvider theme={theme}><ActionButton doing="Saving…" run={() => Promise.reject(new ApiError(409, "The goal has ended.", [], "NotNow"))}>Save</ActionButton></MantineProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await screen.findByTestId("action-failed");
  expect(screen.queryByRole("link", { name: "Open Issue trackers" })).toBeNull();
});
