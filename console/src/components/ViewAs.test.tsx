// Created by the meta-harness in run t-a121fd1a4dff:run-8 on harness:pi-lean/claude:claude-opus-5-5.

import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../theme";
import { ViewAsBanner } from "./ViewAs";

afterEach(() => vi.unstubAllGlobals());

test("Back to sysadmin view is busy from the press, and a refusal says why in the strip", async () => {
  let answer!: (response: Response) => void;
  vi.stubGlobal("fetch", () => new Promise<Response>((done) => (answer = done)));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <ViewAsBanner />
      </MemoryRouter>
    </MantineProvider>,
  );
  const back = screen.getByRole("button", { name: "Back to sysadmin view" });

  fireEvent.click(back);
  // In the same frame as the press, before any answer.
  expect(back.getAttribute("aria-busy")).toBe("true");

  await act(async () => answer(new Response(JSON.stringify({ detail: "Only a sysadmin can switch views" }), { status: 403 })));
  const strip = await screen.findByTestId("view-as-banner");
  expect(strip.textContent).toContain("Could not switch back (Only a sysadmin can switch views)");
  expect(strip.textContent).toContain("Press the button again, or sign out and sign in.");
  expect(back.getAttribute("aria-busy")).toBeNull();
});
