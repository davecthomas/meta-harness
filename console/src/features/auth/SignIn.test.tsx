// Created by the meta-harness in run t-7bb976aba13f:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { SignIn } from "./SignIn";

afterEach(() => vi.unstubAllGlobals());

test("a failed sign-in shows no raw error message outside Details", async () => {
  vi.stubGlobal("fetch", () => Promise.reject(new TypeError("Failed to fetch")));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <SignIn onSignedIn={() => undefined} />
      </MemoryRouter>
    </MantineProvider>,
  );
  await waitFor(() => expect(screen.getByText("Muxxy could not be reached. Try again.")).toBeTruthy());
  const details = screen.getByTestId("said-details");
  expect(details.textContent).toContain("Failed to fetch");
  const outside = screen.getAllByText(/Failed to fetch/).filter((n) => !details.contains(n));
  expect(outside).toHaveLength(0);
});
