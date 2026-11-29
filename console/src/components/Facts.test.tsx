import { fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { expect, test } from "vitest";
import { theme } from "../theme";
import { Facts } from "./ui";

test("a setting's row can say what the setting is for, from an i beside its label", async () => {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Facts items={[["Classifier model", "openai-decisions", "Before a task runs, this model reads it and picks the tier that fits."], ["Default tier", "standard"]]} />
      </MemoryRouter>
    </MantineProvider>,
  );
  const info = screen.getByRole("button", { name: "What Classifier model is" });
  fireEvent.mouseEnter(info);
  expect(await screen.findByText("Before a task runs, this model reads it and picks the tier that fits.")).toBeTruthy();
  // A row with no note has no i.
  expect(screen.queryByRole("button", { name: "What Default tier is" })).toBeNull();
});
