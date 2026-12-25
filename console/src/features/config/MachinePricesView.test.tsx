import { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import type { Staging } from "./ConfigViews";
import { MachinePricesView } from "./MachinePricesView";
import { setIn } from "./staging";
import { theme } from "../../theme";

const PRICES = {
  region: "us-central1",
  machines: [
    { machine_type: "e2-highmem-8", vcpus: 8, memory_gib: 64, usd_per_hour: "0.3616" },
    { machine_type: "e2-highmem-16", vcpus: 16, memory_gib: 128, usd_per_hour: "0.7231" },
  ],
};

function Staged({ reasons = {} }: { reasons?: Record<string, string[]> }) {
  const [document, setDocument] = useState<Record<string, any>>(PRICES);
  const staging: Staging = {
    document,
    original: PRICES,
    stage: (path, value) => setDocument(setIn(document, path, value)),
    reasons: (at) => reasons[at] ?? [],
  };
  return (
    <>
      <MachinePricesView staging={staging} />
      <span data-testid="staged">{JSON.stringify(document.machines.map((m: { machine_type: string }) => m.machine_type))}</span>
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

test("each machine type shows its CPUs, memory and price per hour, and a save's problem beside its field", () => {
  show({ "machines.2.usd_per_hour": ["machines.2.usd_per_hour needs the machine's price per hour in dollars, above 0"] });
  expect(screen.getAllByTestId("machine-entry")).toHaveLength(2);
  expect(screen.getByText("$0.7231 per hour")).toBeTruthy();
  expect(screen.getByText("128 GiB")).toBeTruthy();
  expect(screen.getByText("machines.2.usd_per_hour needs the machine's price per hour in dollars, above 0")).toBeTruthy();
});

test("a machine type is added and removed in place", () => {
  show();
  fireEvent.click(screen.getByRole("button", { name: "Add a machine type" }));
  expect(screen.getAllByTestId("machine-entry")).toHaveLength(3);
  fireEvent.click(screen.getByRole("button", { name: "Remove e2-highmem-8" }));
  expect(screen.getByTestId("staged").textContent).toBe('["e2-highmem-16",""]');
});

test("the disk's price shows its default when none is set, and saves one beside the region", async () => {
  let staged: Record<string, any> = PRICES;
  const view = () => (
    <MantineProvider theme={theme}>
      <MachinePricesView staging={{ document: staged, original: PRICES, stage: (path, value) => { staged = setIn(staged, path, value); rerender(view()); }, reasons: () => [] }} />
    </MantineProvider>
  );
  const { rerender } = render(view());
  expect(screen.getByText("$0.10, the default")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Edit Disk, per GB per month" }));
  const field = screen.getByRole("textbox", { name: "Disk, per GB per month" });
  fireEvent.change(field, { target: { value: "0.17" } });
  fireEvent.keyDown(field, { key: "Enter" });
  await waitFor(() => expect(staged.disk_usd_per_gb_month).toBe("0.17"));
  expect(screen.getByText("$0.17")).toBeTruthy();
});
