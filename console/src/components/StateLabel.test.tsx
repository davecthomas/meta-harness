import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import { theme } from "../theme";
import { StateLabel } from "./StateLabel";

test("a state is an icon and plain words, and nothing a person would press", () => {
  render(
    <MantineProvider theme={theme}>
      <StateLabel state="good" testId="s">Set up</StateLabel>
      <StateLabel state="warn" testId="w">Sign-in missing</StateLabel>
    </MantineProvider>,
  );
  const good = screen.getByTestId("s");
  expect(good.textContent).toBe("Set up");
  expect(good.getAttribute("data-state")).toBe("good");
  expect(good.querySelector("svg")?.getAttribute("aria-label")).toBe("Fine");
  expect(screen.getByTestId("w").querySelector("svg")?.getAttribute("aria-label")).toBe("Warning");
  expect(screen.queryByRole("button")).toBeNull();
  // No pill: no fill and no edge of its own.
  expect(good.className).not.toContain("Badge");
});
