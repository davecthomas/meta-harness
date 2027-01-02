import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test } from "vitest";
import { theme } from "../theme";
import { Notice, type Tone } from "./Notice";
import { useClosedNotice } from "./useClosedNotice";

// One box for every notice (Notice.tsx), and one place that says which page an outage shows on (NoticesFor.tsx).

afterEach(() => {
  cleanup();
  window.localStorage.clear();
});

const sources = Object.entries(import.meta.glob("../**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>)
  .filter(([path]) => !/\.test\.tsx?$|test-setup|testWorld/.test(path))
  .map(([path, text]) => [path.replace(/^\.\.?\//, ""), text] as const);

test.each<[Tone, string]>([["info", "blue"], ["quiet", "gray"], ["warning", "yellow"], ["ask", "orange"], ["error", "red"], ["good", "teal"], ["ended", "cyan"], ["review", "violet"]])("a notice of the kind %s is %s", (tone, color) => {
  render(<MantineProvider theme={theme}><Notice tone={tone} title="A title" data-testid="notice" action={{ none: "ends" }}>Some words</Notice></MantineProvider>);
  const notice = screen.getByTestId("notice");
  expect(notice.getAttribute("style") ?? "").toContain(`-${color}-`);
  expect(notice.textContent).toBe("A titleSome words");
});

test("a notice that can be closed has an X beside its words that sends the close, and one that cannot has none", async () => {
  let closed = 0;
  const { rerender } = render(<MantineProvider theme={theme}><Notice tone="quiet" action={{ close: () => { closed += 1; } }}>Some words</Notice></MantineProvider>);
  const x = screen.getByRole("button", { name: "Close" });
  // An icon with no words: words in it are what a long notice squeezed out of sight.
  expect(x.textContent).toBe("");
  expect(x.querySelector("svg")).toBeTruthy();
  fireEvent.click(x);
  await waitFor(() => expect(closed).toBe(1));
  rerender(<MantineProvider theme={theme}><Notice tone="quiet" action={{ none: "beside" }}>Some words</Notice></MantineProvider>);
  expect(screen.queryByRole("button")).toBeNull();
});

test("a notice draws its controls under its words, in the order they are given", () => {
  render(
    <MantineProvider theme={theme}>
      <Notice tone="ask" action={<><button>Try again</button><a href="/settings">Open Settings</a></>}><p>Some words</p></Notice>
    </MantineProvider>,
  );
  const [words, first, second] = [screen.getByText("Some words"), screen.getByRole("button", { name: "Try again" }), screen.getByRole("link", { name: "Open Settings" })];
  expect(words.compareDocumentPosition(first)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  expect(first.compareDocumentPosition(second)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  expect(first.parentElement).toBe(second.parentElement);
  expect(words.parentElement).not.toBe(first.parentElement);
  expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
});

test("a notice the reader closed stays closed when the page is drawn again, and no other notice closes with it", () => {
  function Page({ name }: { name: string }) {
    const [closed, close] = useClosedNotice(name);
    return closed ? null : <Notice tone="info" action={{ close }}>Some words</Notice>;
  }
  const page = (name: string) => <MantineProvider theme={theme}><Page name={name} /></MantineProvider>;
  const first = render(page("one"));
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByText("Some words")).toBeNull();
  first.unmount();
  const again = render(page("one"));
  expect(screen.queryByText("Some words")).toBeNull();
  again.unmount();
  render(page("two"));
  expect(screen.getByText("Some words")).toBeTruthy();
});

// Type checked, never run: each line fails the build unless the line under its comment does not compile.
export const refusedByTheTypes = (some: boolean) => [
  // @ts-expect-error a notice says what the reader can do about it
  <Notice tone="info">Some words</Notice>,
  // @ts-expect-error false is no control: say what the reader does when there is none
  <Notice tone="info" action={false}>Some words</Notice>,
  // @ts-expect-error a control that shows only sometimes needs the same
  <Notice tone="info" action={some && <button>Try again</button>}>Some words</Notice>,
  // @ts-expect-error the reasons are these three
  <Notice tone="info" action={{ none: "later" }}>Some words</Notice>,
];

test("only the shared piece draws an Alert", () => {
  expect(sources.length).toBeGreaterThan(100);
  const own = sources.filter(([, text]) => /<Alert\b|\bAlert\b[^;]*\} from "@mantine\/core"/.test(text)).map(([path]) => path);
  expect(own, "say what the notice is with <Notice tone=…> (components/Notice.tsx)").toEqual(["Notice.tsx"]);
});

test("no page reads the conditions itself or decides which of them it shows", () => {
  const own = sources.filter(([, text]) => /api\.conditions(Everywhere)?\(|useConditions\(|"\/v1\/conditions/.test(text)).map(([path]) => path);
  expect(own.sort(), "say what the page shows with <NoticesFor …> (components/NoticesFor.tsx)").toEqual(["NoticesFor.tsx", "api.ts"]);
});
