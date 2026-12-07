// Created by the meta-harness in run t-943fcbf9acea:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test } from "vitest";
import { MAIN_ID, SkipLink } from "./SkipLink";
import { theme } from "../theme";

afterEach(cleanup);

test("the skip link is first in tab order and moves focus to main", () => {
  render(
    <MantineProvider theme={theme}>
      <SkipLink />
      <button>Other</button>
      <main id={MAIN_ID} tabIndex={-1}>
        <h1>Page</h1>
      </main>
    </MantineProvider>,
  );
  const link = screen.getByRole("link", { name: "Skip to main content" });
  const tabbable = Array.from(document.body.querySelectorAll<HTMLElement>("a[href], button, input, [tabindex]")).filter((e) => e.tabIndex >= 0);
  expect(tabbable[0]).toBe(link);
  link.focus();
  expect(document.activeElement).toBe(link);
  fireEvent.click(link);
  expect(document.activeElement).toBe(document.getElementById(MAIN_ID));
});
