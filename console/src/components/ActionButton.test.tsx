import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import { theme } from "../theme";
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
