import { cleanup, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test } from "vitest";
import { theme } from "../../theme";
import { holderLabel, holderName } from "./holder";
import { heldByWords, LabelOption } from "./LabelField";

afterEach(cleanup);

test("a goal that holds an issue is named by its id, and a System health goal in words", () => {
  expect(holderName("g-1")).toBe("goal g-1");
  expect(holderName("system")).toBe("a System health goal");
  expect(holderName("System")).toBe("a System health goal");
  expect(holderLabel("g-1")).toBe("g-1");
  expect(holderLabel("system")).toBe("a System health goal");
  expect(heldByWords(["g-1", "g-2"])).toBe("goal g-1, g-2");
  expect(heldByWords(["g-1", "system"])).toBe("goal g-1 and a System health goal");
  expect(heldByWords(["system"])).toBe("a System health goal");
});

test("a label whose issues a System health goal holds says so in words, never as goal system", () => {
  render(<MantineProvider theme={theme}><LabelOption row={{ label: "bug", count: 2, repos: [], allHeld: true, heldBy: ["system"] }} /></MantineProvider>);
  expect(screen.getByText(/all already in a System health goal/)).toBeTruthy();
  expect(screen.queryByText(/goal system/)).toBeNull();
});
