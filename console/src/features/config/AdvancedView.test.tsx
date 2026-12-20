import { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import { AdvancedView } from "./AdvancedView";
import { viewOnly, type Staging } from "./ConfigViews";
import type { AdvancedServed } from "./api";
import { setIn } from "./staging";
import { theme } from "../../theme";

// What GET /v1/config serves for the Advanced settings (config/advanced.py `served`).
const SERVED: Record<string, AdvancedServed> = {
  max_usd_by_size: {
    type: "sizes",
    section: "spending",
    each: "amount",
    sizes: ["small", "medium", "large"],
    default: { small: "10.00", medium: "10.00", large: "10.00" },
    falls_to: "default_task_usd",
    least: "0.00",
    above: true,
    most: "100.00",
  },
  default_task_usd: { type: "amount", section: "spending", default: "10.00", least: "0.00", above: true, most: "1000.00" },
};

const DOCUMENT = { max_usd_by_size: { small: "10.00", medium: "25.00", large: "50.00" } };

// The view over a staged copy, with the staged document beside it so a test reads what a field staged.
function Staged({ start = DOCUMENT, served = SERVED, field = null, reasons = () => [] }: { start?: Record<string, any>; served?: Record<string, AdvancedServed> | null; field?: string | null; reasons?: (target: string) => string[] }) {
  const [document, setDocument] = useState<Record<string, any>>(start);
  const staging: Staging = { document, original: start, stage: (path, value) => setDocument(setIn(document, path, value)), reasons };
  return (
    <>
      <AdvancedView staging={staging} served={served} field={field} />
      <span data-testid="staged">{JSON.stringify(document)}</span>
    </>
  );
}

const staged = () => JSON.parse(screen.getByTestId("staged").textContent ?? "{}");

function show(node: React.ReactNode) {
  return render(<MantineProvider theme={theme}>{node}</MantineProvider>);
}

test("each setting shows its value, or the served default, in its section", () => {
  show(<Staged start={{ max_usd_by_size: { small: "10.00", large: "50.00" } }} />);
  expect(screen.getByRole("heading", { name: "Spending" })).toBeTruthy();
  expect(screen.getByText("Small: $10.00 per task")).toBeTruthy();
  // A size left out takes the spend limit with no size.
  expect(screen.getByText("Medium: $10.00 per task, the default")).toBeTruthy();
  expect(screen.getByText("Large: $50.00 per task")).toBeTruthy();
  expect(screen.getByText("$10.00 per task, the default")).toBeTruthy();
  expect(screen.getByRole("button", { name: "What Task spend limit by size is" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "What Task spend limit with no size is" })).toBeTruthy();
});

test("an empty size shows the limit with no size held to the most one task may spend, as a task runs at it", () => {
  show(<Staged start={{ max_usd_by_size: { small: "10.00" }, default_task_usd: "500.00" }} />);
  expect(screen.getByText("Medium: $100.00 per task, the default")).toBeTruthy();
  expect(screen.getByText("$500.00 per task")).toBeTruthy();
});

test("a service that serves no defaults still offers every field, naming no amount", () => {
  show(<Staged start={{}} served={null} />);
  expect(screen.getByText("The default")).toBeTruthy();
  expect(screen.getByText("Small: the default")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Edit Task spend limit with no size" })).toBeTruthy();
});

test("the limit with no size edits in place: refused outside the served range, staged to the cent, and emptied back to the default", async () => {
  show(<Staged />);
  fireEvent.click(screen.getByRole("button", { name: "Edit Task spend limit with no size" }));
  const input = screen.getByLabelText("Task spend limit with no size");
  fireEvent.change(input, { target: { value: "1200" } });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(await screen.findByText("At most $1,000")).toBeTruthy();
  fireEvent.change(input, { target: { value: "0" } });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(await screen.findByText("Set an amount above $0")).toBeTruthy();
  expect(staged().default_task_usd).toBeUndefined();

  fireEvent.change(input, { target: { value: "12.5" } });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(await screen.findByText("$12.50 per task")).toBeTruthy();
  expect(staged().default_task_usd).toBe("12.50");
  expect(screen.getByText("not saved")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Edit Task spend limit with no size" }));
  fireEvent.change(screen.getByLabelText("Task spend limit with no size"), { target: { value: "" } });
  fireEvent.keyDown(screen.getByLabelText("Task spend limit with no size"), { key: "Enter" });
  expect(await screen.findByText("$10.00 per task, the default")).toBeTruthy();
  expect("default_task_usd" in staged()).toBe(false);
});

test("a size edits on its own field, held to the most one task may spend, and emptying it removes only that size", async () => {
  show(<Staged />);
  fireEvent.click(screen.getByRole("button", { name: "Edit Task spend limit by size, large" }));
  const large = screen.getByLabelText("Task spend limit by size, large");
  fireEvent.change(large, { target: { value: "150" } });
  fireEvent.keyDown(large, { key: "Enter" });
  expect(await screen.findByText("At most $100")).toBeTruthy();
  fireEvent.change(large, { target: { value: "60" } });
  fireEvent.keyDown(large, { key: "Enter" });
  expect(await screen.findByText("Large: $60.00 per task")).toBeTruthy();
  expect(staged().max_usd_by_size).toEqual({ small: "10.00", medium: "25.00", large: "60.00" });

  fireEvent.click(screen.getByRole("button", { name: "Edit Task spend limit by size, medium" }));
  fireEvent.change(screen.getByLabelText("Task spend limit by size, medium"), { target: { value: "" } });
  fireEvent.keyDown(screen.getByLabelText("Task spend limit by size, medium"), { key: "Enter" });
  expect(await screen.findByText("Medium: $10.00 per task, the default")).toBeTruthy();
  expect(staged().max_usd_by_size).toEqual({ small: "10.00", large: "60.00" });
});

test("a size left empty shows the limit with no size staged beside it as its default", async () => {
  show(<Staged start={{ max_usd_by_size: { small: "5.00" } }} />);
  fireEvent.click(screen.getByRole("button", { name: "Edit Task spend limit with no size" }));
  fireEvent.change(screen.getByLabelText("Task spend limit with no size"), { target: { value: "20" } });
  fireEvent.keyDown(screen.getByLabelText("Task spend limit with no size"), { key: "Enter" });
  expect(await screen.findByText("Medium: $20.00 per task, the default")).toBeTruthy();
  expect(screen.getByText("Small: $5.00 per task")).toBeTruthy();
});

test("a refused save's reason shows beside the size or the setting it names", () => {
  const reasons = (target: string) =>
    ({
      "max_usd_by_size.large": ["max_usd_by_size.large is $150.00, above $100.00, the most one task may spend"],
      default_task_usd: ["default_task_usd must be an amount above $0.00"],
    })[target] ?? [];
  show(<Staged reasons={reasons} />);
  expect(screen.getByText(/max_usd_by_size.large is \$150.00/)).toBeTruthy();
  expect(screen.getByText("default_task_usd must be an amount above $0.00")).toBeTruthy();
});

test("a reader sees every value and no control that changes one", () => {
  show(<AdvancedView staging={viewOnly(DOCUMENT)} served={SERVED} field="default_task_usd" />);
  expect(screen.getByText("Medium: $25.00 per task")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /^Edit / })).toBeNull();
  expect(screen.queryByLabelText("Task spend limit with no size")).toBeNull();
});

test("a link to a setting opens its field", () => {
  show(<Staged field="default_task_usd" />);
  expect((screen.getByLabelText("Task spend limit with no size") as HTMLInputElement).tagName).toBe("INPUT");
  expect(screen.queryByLabelText("Task spend limit by size, small")).toBeNull();
});

test("a link to a size setting opens its first size", () => {
  show(<Staged field="max_usd_by_size" />);
  expect(screen.getByLabelText("Task spend limit by size, small")).toBeTruthy();
  expect(screen.queryByLabelText("Task spend limit by size, medium")).toBeNull();
});
