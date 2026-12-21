import { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import type { Staging } from "./ConfigViews";
import { setIn } from "./staging";
import { TrustView } from "./TrustView";
import { theme } from "../../theme";

const NUMBERS = { to_start: 3, last: 10, trusted_percent: 80, spot_check_one_in: 5 };

function Staged({ reasons = {} }: { reasons?: Record<string, string[]> }) {
  const [document, setDocument] = useState<Record<string, any>>(NUMBERS);
  const staging: Staging = { document, original: NUMBERS, stage: (path, value) => setDocument(setIn(document, path, value)), reasons: (at) => reasons[at] ?? [] };
  return (
    <>
      <TrustView staging={staging} />
      <span data-testid="staged">{JSON.stringify(document)}</span>
    </>
  );
}

function show(reasons?: Record<string, string[]>) {
  render(
    <MantineProvider theme={theme}>
      <Staged reasons={reasons} />
    </MantineProvider>,
  );
}

test("each trust number shows as a field, with a save's problem beside it", () => {
  show({ last: ["last needs how many of a dev's latest entries the score counts, a whole number from 1 to 100"] });
  for (const label of ["Changes you review first", "Entries the score counts", "Trusted at", "Spot check one change in"]) expect(screen.getByText(label)).toBeTruthy();
  expect(screen.getByText("80%")).toBeTruthy();
  expect(screen.getByText(/^last needs how many/)).toBeTruthy();
});

test("a trust number is changed in place", () => {
  show();
  fireEvent.click(screen.getByRole("button", { name: "Edit Trusted at" }));
  const input = screen.getByRole("textbox", { name: "Trusted at" });
  fireEvent.change(input, { target: { value: "90" } });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(JSON.parse(screen.getByTestId("staged").textContent ?? "{}")).toEqual({ ...NUMBERS, trusted_percent: 90 });
});
