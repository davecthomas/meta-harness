import { cleanup, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test } from "vitest";
import { theme } from "../theme";
import { Notice, type Tone } from "./Notice";

// One box for every notice (Notice.tsx), and one place that says which page an outage shows on (NoticesFor.tsx).

afterEach(cleanup);

const sources = Object.entries(import.meta.glob("../**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>)
  .filter(([path]) => !/\.test\.tsx?$|test-setup|testWorld/.test(path))
  .map(([path, text]) => [path.replace(/^\.\.?\//, ""), text] as const);

test.each<[Tone, string]>([["info", "blue"], ["quiet", "gray"], ["warning", "yellow"], ["ask", "orange"], ["error", "red"], ["good", "teal"], ["ended", "cyan"], ["review", "violet"]])("a notice of the kind %s is %s", (tone, color) => {
  render(<MantineProvider theme={theme}><Notice tone={tone} title="A title" data-testid="notice">Some words</Notice></MantineProvider>);
  const notice = screen.getByTestId("notice");
  expect(notice.getAttribute("style") ?? "").toContain(`-${color}-`);
  expect(notice.textContent).toBe("A titleSome words");
});

test("only the shared piece draws an Alert", () => {
  expect(sources.length).toBeGreaterThan(100);
  const own = sources.filter(([, text]) => /<Alert\b|\bAlert\b[^;]*\} from "@mantine\/core"/.test(text)).map(([path]) => path);
  expect(own, "say what the notice is with <Notice tone=…> (components/Notice.tsx)").toEqual(["Notice.tsx"]);
});

test("no page reads the conditions itself or decides which of them it shows", () => {
  const own = sources.filter(([, text]) => /api\.conditions(Everywhere)?\(|useConditions\(|"\/v1\/conditions/.test(text)).map(([path]) => path);
  expect(own.sort(), "say what the page shows with <NoticesFor …> (components/NoticesFor.tsx)").toEqual(["NoticesFor.tsx", "api.ts"]);
});
