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

type Fs = {
  readFileSync: (path: string, encoding: string) => string;
  readdirSync: (path: string, options: { recursive: boolean }) => string[];
};
const fs = (globalThis as unknown as { process: { getBuiltinModule: (id: string) => Fs } }).process.getBuiltinModule("node:fs");

// Every .tsx file of the console but tests, by its path under src.
function sources(): string[] {
  return fs.readdirSync("src", { recursive: true }).filter((path) => path.endsWith(".tsx") && !path.includes(".test.")).sort();
}

// A button's opening tag, from `<Button` to its closing `>`, braces counted so a handler's own `>` is skipped.
function openingTags(text: string): { tag: string; line: number }[] {
  const found: { tag: string; line: number }[] = [];
  for (const match of text.matchAll(/<(Button|ActionIcon|Anchor|Menu\.Item)\b/g)) {
    let depth = 0;
    let end = match.index!;
    for (; end < text.length; end += 1) {
      const c = text[end];
      if (c === "{") depth += 1;
      else if (c === "}") depth -= 1;
      else if (c === ">" && depth === 0) break;
    }
    found.push({ tag: text.slice(match.index!, end), line: text.slice(0, match.index!).split("\n").length });
  }
  return found;
}

test("no button sends to a service without saying what it is doing until the answer", () => {
  const silent = sources().flatMap((path) =>
    openingTags(fs.readFileSync(`src/${path}`, "utf8"))
      // A click that sends: a call to the API, or the goal page's act(). Opening a page or a dialog sends nothing.
      .filter(({ tag }) => /onClick=\{[\s\S]*(\bapi\.|\bact\(|\basync\b)/.test(tag))
      .filter(({ tag }) => !/\bloading=|\baria-busy=/.test(tag))
      .map(({ line }) => `${path}:${line}`),
  );
  expect(silent, "use ActionButton, or give the button loading= from the click until the answer").toEqual([]);
});
