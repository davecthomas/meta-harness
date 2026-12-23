import { useState } from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { AdvancedView, CHOICES_UNLISTED, LABELS_UNLISTED } from "./AdvancedView";
import { viewOnly, type Staging } from "./ConfigViews";
import type { AdvancedServed } from "./api";
import { setIn } from "./staging";
import type { LabelCount } from "../../api";
import { theme } from "../../theme";

afterEach(() => vi.unstubAllGlobals());

const PRODUCT = "A product manager. They care about what users will get.";
const DEVELOPER = "A developer picking the work up. They care about what changed in the code.";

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
  model_calls_day_usd: { type: "whole_dollars", section: "spending", default: 100, least: "1", above: false, most: "1000" },
  default_overage_percent: { type: "percent", section: "spending", default: 10, least: "0", above: false, most: "1000" },
  max_split_parts: { type: "whole_number", section: "planning", default: 8, least: "1", above: false, most: "20" },
  narrative_readers: {
    type: "readers",
    section: "planning",
    default: { product: { label: "Product", reader: PRODUCT }, developer: { label: "Developer", reader: DEVELOPER } },
  },
  max_turns_by_size: { type: "sizes", section: "runs", each: "whole_number", sizes: ["small", "medium", "large"], default: { small: 100, medium: 200, large: 400 }, least: "0", above: true },
  disk_per_run_gb: { type: "whole_number", section: "runs", default: 10, least: "1", above: false, most: "100" },
  closed_run_days: { type: "days", section: "runs", default: 2, least: "0", above: true, most: "90" },
  merge_wait_minutes: { type: "whole_number", section: "pull_requests", default: 60, least: "0", above: false, switch_on: 60 },
  security_alert_label: { type: "label", section: "pull_requests", default: "muxxy-health-security" },
  label_watch_seconds: { type: "seconds", section: "timing", default: 300, least: "60", above: false, most: "3600", or_zero: true },
  updates_min_seconds: { type: "seconds", section: "timing", default: 90, least: "0", above: true },
  locale: { type: "choice", section: "display", default: "en-US", choices: ["de-DE", "en-GB", "en-US"] },
  autoscale: { type: "switch", section: "runs", default: false },
  autoscale_ceiling: { type: "choice", section: "runs", default: null, choices: ["e2-highmem-16", "n2-highmem-32"] },
  time_zone: { type: "choice", section: "display", default: "America/Chicago", choices: ["America/Chicago", "Europe/Berlin", "UTC"] },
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

// A setting's row, to look for its controls in it alone.
const rowOf = (key: string) => within(document.getElementById(`advanced-${key}`)!);

function show(node: React.ReactNode) {
  return render(<MantineProvider theme={theme}>{node}</MantineProvider>);
}

// Types a value into a choice's field, which offers its list in a box beside it, and presses Enter.
function choose(name: string, value: string) {
  const input = screen.getByRole("combobox", { name });
  fireEvent.change(input, { target: { value } });
  fireEvent.keyDown(input, { key: "Enter" });
}

// Types a value into a field and presses Enter.
function enter(name: string, value: string) {
  const input = screen.getByLabelText(name);
  fireEvent.change(input, { target: { value } });
  fireEvent.keyDown(input, { key: "Enter" });
}

async function tipOf(label: string): Promise<string> {
  fireEvent.mouseEnter(screen.getByRole("button", { name: `What ${label} is` }));
  return (await screen.findByRole("tooltip")).textContent ?? "";
}

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

test("each setting shows its value, or the served default, in its section", () => {
  show(<Staged start={{ max_usd_by_size: { small: "10.00", large: "50.00" } }} />);
  for (const name of ["Spending", "Planning", "Tasks and runs", "Pull requests and files", "Timing", "Numbers and dates"]) {
    expect(screen.getByRole("heading", { name })).toBeTruthy();
  }
  expect(screen.getByText("Small: $10.00 per task")).toBeTruthy();
  // A size left out takes the spend limit with no size.
  expect(screen.getByText("Medium: $10.00 per task, the default")).toBeTruthy();
  expect(screen.getByText("Large: $50.00 per task")).toBeTruthy();
  expect(screen.getByText("$10.00 per task, the default")).toBeTruthy();
  expect(screen.getByText("$100, the default")).toBeTruthy();
  expect(screen.getByText("10%, the default")).toBeTruthy();
  expect(screen.getByText("8, the default")).toBeTruthy();
  expect(screen.getByText("Small: 100 turns, the default")).toBeTruthy();
  expect(screen.getByText("10 GB, the default")).toBeTruthy();
  expect(screen.getByText("2 days, the default")).toBeTruthy();
  expect(screen.getByText("300 seconds, the default")).toBeTruthy();
  expect(screen.getByText("90 seconds, the default")).toBeTruthy();
  expect(screen.getByText("muxxy-health-security, the default")).toBeTruthy();
  expect(screen.getByText("en-US, the default")).toBeTruthy();
  expect(screen.getByText("America/Chicago, the default")).toBeTruthy();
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
  expect(screen.getAllByText("The default").length).toBeGreaterThan(1);
  expect(rowOf("max_usd_by_size").getByText("Small: the default")).toBeTruthy();
  expect(rowOf("narrative_readers").getByText("The default")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Edit Task spend limit with no size" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Edit Theme label of a security alert" })).toBeTruthy();
});

test("the limit with no size edits in place: refused outside the served range, staged to the cent, and emptied back to the default", async () => {
  show(<Staged />);
  fireEvent.click(screen.getByRole("button", { name: "Edit Task spend limit with no size" }));
  enter("Task spend limit with no size", "1200");
  expect(await screen.findByText("At most $1,000")).toBeTruthy();
  enter("Task spend limit with no size", "0");
  expect(await screen.findByText("Set an amount above $0")).toBeTruthy();
  expect(staged().default_task_usd).toBeUndefined();

  enter("Task spend limit with no size", "12.5");
  expect(await screen.findByText("$12.50 per task")).toBeTruthy();
  expect(staged().default_task_usd).toBe("12.50");
  expect(screen.getByText("not saved")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Edit Task spend limit with no size" }));
  enter("Task spend limit with no size", "");
  expect(await screen.findByText("$10.00 per task, the default")).toBeTruthy();
  expect("default_task_usd" in staged()).toBe(false);
});

test("a size edits on its own field, held to the most one task may spend, and emptying it removes only that size", async () => {
  show(<Staged />);
  fireEvent.click(screen.getByRole("button", { name: "Edit Task spend limit by size, large" }));
  enter("Task spend limit by size, large", "150");
  expect(await screen.findByText("At most $100")).toBeTruthy();
  enter("Task spend limit by size, large", "60");
  expect(await screen.findByText("Large: $60.00 per task")).toBeTruthy();
  expect(staged().max_usd_by_size).toEqual({ small: "10.00", medium: "25.00", large: "60.00" });

  fireEvent.click(screen.getByRole("button", { name: "Edit Task spend limit by size, medium" }));
  enter("Task spend limit by size, medium", "");
  expect(await screen.findByText("Medium: $10.00 per task, the default")).toBeTruthy();
  expect(staged().max_usd_by_size).toEqual({ small: "10.00", large: "60.00" });
});

test("a size left empty shows the limit with no size staged beside it as its default", async () => {
  show(<Staged start={{ max_usd_by_size: { small: "5.00" } }} />);
  fireEvent.click(screen.getByRole("button", { name: "Edit Task spend limit with no size" }));
  enter("Task spend limit with no size", "20");
  expect(await screen.findByText("Medium: $20.00 per task, the default")).toBeTruthy();
  expect(screen.getByText("Small: $5.00 per task")).toBeTruthy();
});

test("a whole number stages a whole number, held to its range with its unit, and emptied back to the default", async () => {
  show(<Staged start={{}} />);
  expect(await tipOf("Disk per run")).toContain("How much disk one run may use. A run that uses more stops, and its task fails. From 1 GB to 100 GB.");
  fireEvent.click(screen.getByRole("button", { name: "Edit Disk per run" }));
  enter("Disk per run", "150");
  expect(await screen.findByText("At most 100 GB")).toBeTruthy();
  enter("Disk per run", "1");
  expect(await screen.findByText("1 GB")).toBeTruthy();
  expect(staged().disk_per_run_gb).toBe(1);

  fireEvent.click(screen.getByRole("button", { name: "Edit Most tasks from one issue" }));
  enter("Most tasks from one issue", "0");
  expect(await screen.findByText("At least 1")).toBeTruthy();
  enter("Most tasks from one issue", "12");
  expect(await screen.findByText("12")).toBeTruthy();
  expect(staged().max_split_parts).toBe(12);

  fireEvent.click(screen.getByRole("button", { name: "Edit Disk per run" }));
  enter("Disk per run", "");
  expect(await screen.findByText("10 GB, the default")).toBeTruthy();
  expect("disk_per_run_gb" in staged()).toBe(false);
});

test("a number of days takes a fraction, and a number of seconds a whole number", async () => {
  show(<Staged start={{}} />);
  fireEvent.click(screen.getByRole("button", { name: "Edit Days Muxxy keeps a closed run's folder" }));
  enter("Days Muxxy keeps a closed run's folder", "0");
  expect(await screen.findByText("Set a number above 0 days")).toBeTruthy();
  enter("Days Muxxy keeps a closed run's folder", "120");
  expect(await screen.findByText("At most 90 days")).toBeTruthy();
  enter("Days Muxxy keeps a closed run's folder", "1.5");
  expect(await screen.findByText("1.5 days")).toBeTruthy();
  expect(staged().closed_run_days).toBe(1.5);

  fireEvent.click(screen.getByRole("button", { name: "Edit Least time between two planner updates on a goal" }));
  enter("Least time between two planner updates on a goal", "120");
  expect(await screen.findByText("120 seconds")).toBeTruthy();
  expect(staged().updates_min_seconds).toBe(120);
});

test("a percent is a whole number from the served range", async () => {
  show(<Staged start={{}} />);
  expect(await tipOf("Default overage for a new goal")).toContain("From 0% to 1,000%.");
  fireEvent.click(screen.getByRole("button", { name: "Edit Default overage for a new goal" }));
  enter("Default overage for a new goal", "1200");
  expect(await screen.findByText("At most 1,000%")).toBeTruthy();
  enter("Default overage for a new goal", "25");
  expect(await screen.findByText("25%")).toBeTruthy();
  expect(staged().default_overage_percent).toBe(25);
  fireEvent.click(screen.getByRole("button", { name: "Edit Default overage for a new goal" }));
  enter("Default overage for a new goal", "");
  expect(await screen.findByText("10%, the default")).toBeTruthy();
  expect("default_overage_percent" in staged()).toBe(false);
});

test("a number that takes 0 below its range takes 0, and refuses a number between", async () => {
  show(<Staged start={{}} />);
  expect(await tipOf("How often label-watching goals look for new issues")).toContain("0, which stops every watch, or from 60 seconds to 3,600 seconds.");
  fireEvent.click(screen.getByRole("button", { name: "Edit How often label-watching goals look for new issues" }));
  enter("How often label-watching goals look for new issues", "30");
  expect(await screen.findByText("0, or at least 60 seconds")).toBeTruthy();
  expect("label_watch_seconds" in staged()).toBe(false);
  enter("How often label-watching goals look for new issues", "0");
  expect(await screen.findByText("0 seconds")).toBeTruthy();
  expect(staged().label_watch_seconds).toBe(0);
});

test("a whole number served as a switch stores what it serves when on and 0 when off, and Use the default removes it", async () => {
  show(<Staged start={{}} />);
  const row = rowOf("merge_wait_minutes");
  expect(row.getByText("On, the default")).toBeTruthy();
  expect(row.queryByRole("button", { name: "Use the default" })).toBeNull();

  fireEvent.click(row.getByRole("switch", { name: "Repair the default branch" }));
  expect(await row.findByText("Off")).toBeTruthy();
  expect(staged().merge_wait_minutes).toBe(0);

  fireEvent.click(row.getByRole("button", { name: "Use the default" }));
  expect(await row.findByText("On, the default")).toBeTruthy();
  expect("merge_wait_minutes" in staged()).toBe(false);
});

test("a whole number served as a switch, off in the document, turns on to what the service serves", async () => {
  show(<Staged start={{ merge_wait_minutes: 0 }} />);
  const row = rowOf("merge_wait_minutes");
  expect(row.getByText("Off")).toBeTruthy();
  fireEvent.click(row.getByRole("switch", { name: "Repair the default branch" }));
  expect(await row.findByText("On")).toBeTruthy();
  expect(staged().merge_wait_minutes).toBe(60);
  // On, as the default is: nothing to go back to.
  expect(row.queryByRole("button", { name: "Use the default" })).toBeNull();
});

const LABELS: LabelCount[] = [
  { label: "security", total: 3, repos: { "o/a": 3 }, held: 0, held_by: [] },
  { label: "bug", total: 2, repos: { "o/a": 2 }, held: 0, held_by: [] },
];

// The trackers, as GET /v1/trackers serves them: GitHub the default, which asks nothing of a goal.
const GITHUB_DEFAULT = { default: "github", trackers: [{ scheme: "github", goal_defaults: {} }] };

function serveLabels() {
  vi.stubGlobal("fetch", (url: string) =>
    url.startsWith("/v1/labels") ? respond({ repos: ["o/a"], labels: LABELS }) : url === "/v1/trackers" ? respond(GITHUB_DEFAULT) : respond({ detail: "not stubbed" }, 404),
  );
}

const ALERT_LABEL = "Theme label of a security alert";

test("a label is picked from the labels Muxxy lists", async () => {
  serveLabels();
  show(<Staged start={{}} />);
  fireEvent.click(screen.getByRole("button", { name: `Edit ${ALERT_LABEL}` }));
  const input = screen.getByRole("combobox", { name: ALERT_LABEL });
  fireEvent.focus(input);
  fireEvent.change(input, { target: { value: "sec" } });
  fireEvent.click(await screen.findByText("security"));
  expect((input as HTMLInputElement).value).toBe("security");
  expect(screen.queryByText("No open issue has this label yet.")).toBeNull();
  fireEvent.keyDown(input, { key: "Enter" });
  expect(await rowOf("security_alert_label").findByText("security")).toBeTruthy();
  expect(staged().security_alert_label).toBe("security");
});

test("a label no open issue has is taken, and the field says so", async () => {
  serveLabels();
  show(<Staged start={{}} />);
  fireEvent.click(screen.getByRole("button", { name: `Edit ${ALERT_LABEL}` }));
  const input = screen.getByRole("combobox", { name: ALERT_LABEL });
  fireEvent.change(input, { target: { value: "brand-new" } });
  expect(await screen.findByText("No open issue has this label yet.")).toBeTruthy();
  fireEvent.keyDown(input, { key: "Enter" });
  expect(await rowOf("security_alert_label").findByText("brand-new")).toBeTruthy();
  expect(staged().security_alert_label).toBe("brand-new");
});

test("None stores no label, and emptying the field goes back to the default", async () => {
  serveLabels();
  show(<Staged start={{}} />);
  fireEvent.click(screen.getByRole("button", { name: `Edit ${ALERT_LABEL}` }));
  const input = screen.getByRole("combobox", { name: ALERT_LABEL });
  fireEvent.focus(input);
  fireEvent.change(input, { target: { value: "None" } });
  fireEvent.click(await screen.findByText("None (no label)"));
  fireEvent.keyDown(input, { key: "Enter" });
  expect(await rowOf("security_alert_label").findByText("None")).toBeTruthy();
  expect(staged().security_alert_label).toBe("");

  fireEvent.click(screen.getByRole("button", { name: `Edit ${ALERT_LABEL}` }));
  const again = screen.getByRole("combobox", { name: ALERT_LABEL });
  expect((again as HTMLInputElement).value).toBe("None (no label)");
  fireEvent.change(again, { target: { value: "" } });
  fireEvent.keyDown(again, { key: "Enter" });
  expect(await screen.findByText("muxxy-health-security, the default")).toBeTruthy();
  expect("security_alert_label" in staged()).toBe(false);
});

test("the labels are read from the default tracker with what its setup gives a new goal, such as Jira's project", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url === "/v1/trackers") return respond({ default: "jira", trackers: [{ scheme: "github", goal_defaults: {} }, { scheme: "jira", goal_defaults: { project: "VL" } }] });
    return url.startsWith("/v1/labels") ? respond({ repos: ["o/a"], labels: LABELS }) : respond({ detail: "not stubbed" }, 404);
  });
  show(<Staged start={{}} />);
  fireEvent.click(screen.getByRole("button", { name: `Edit ${ALERT_LABEL}` }));
  const input = screen.getByRole("combobox", { name: ALERT_LABEL });
  fireEvent.focus(input);
  fireEvent.change(input, { target: { value: "sec" } });
  expect(await screen.findByText("security")).toBeTruthy();
  const labels = asked.filter((url) => url.startsWith("/v1/labels"));
  expect(labels).toHaveLength(1);
  const query = new URLSearchParams(labels[0].split("?")[1]);
  expect(query.get("tracker")).toBe("jira");
  expect(JSON.parse(query.get("settings") ?? "{}")).toEqual({ project: "VL" });
  expect(screen.queryByText(LABELS_UNLISTED)).toBeNull();
});

test("when the labels cannot be read, the field says to type the label and still takes a typed one", async () => {
  const reason = "Jira names its project by its key, the capitals before an issue's number. Set the goal's project.";
  vi.stubGlobal("fetch", (url: string) =>
    url.startsWith("/v1/labels") ? respond({ detail: reason }, 422) : url === "/v1/trackers" ? respond(GITHUB_DEFAULT) : respond({ detail: "not stubbed" }, 404),
  );
  show(<Staged start={{}} />);
  fireEvent.click(screen.getByRole("button", { name: `Edit ${ALERT_LABEL}` }));
  const input = screen.getByRole("combobox", { name: ALERT_LABEL });
  // The hint is one a sysadmin can act on, with the service's reason, about a goal, only under Details.
  expect(await screen.findByText(LABELS_UNLISTED)).toBeTruthy();
  expect(screen.queryByText(/Labels could not be loaded/)).toBeNull();
  fireEvent.change(input, { target: { value: "typed-label" } });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(await rowOf("security_alert_label").findByText("typed-label")).toBeTruthy();
  expect(staged().security_alert_label).toBe("typed-label");
});

test("the readers show the served default until the document sets its own", () => {
  show(<Staged start={{}} />);
  const row = rowOf("narrative_readers");
  expect(row.getByText("Product")).toBeTruthy();
  expect(row.getByText(DEVELOPER)).toBeTruthy();
  expect(row.getByText("The default readers")).toBeTruthy();
  expect(row.queryByRole("button", { name: "Use the default" })).toBeNull();
});

test("a reader edits in place, and the whole list is staged", async () => {
  show(<Staged start={{}} />);
  const row = rowOf("narrative_readers");
  fireEvent.click(row.getByRole("button", { name: "Edit reader Product" }));
  const text = row.getByLabelText("Product: who reads it");
  fireEvent.change(text, { target: { value: "A product lead." } });
  fireEvent.keyDown(text, { key: "Enter", ctrlKey: true });
  expect(await row.findByText("A product lead.")).toBeTruthy();
  expect(staged().narrative_readers).toEqual({ product: { label: "Product", reader: "A product lead." }, developer: { label: "Developer", reader: DEVELOPER } });
  expect(row.queryByText("The default readers")).toBeNull();
  expect(row.getByText("not saved")).toBeTruthy();

  // A reader needs both a label and who reads it.
  fireEvent.click(row.getByRole("button", { name: "Edit reader Developer" }));
  const label = row.getByLabelText("Developer: label");
  fireEvent.change(label, { target: { value: " " } });
  fireEvent.keyDown(label, { key: "Enter", ctrlKey: true });
  expect(await row.findByText("Give the reader a label and say who reads it.")).toBeTruthy();
  expect(staged().narrative_readers.developer.label).toBe("Developer");
});

test("a reader is added with an id made from its label", async () => {
  show(<Staged start={{}} />);
  const row = rowOf("narrative_readers");
  fireEvent.click(row.getByRole("button", { name: "Add a reader" }));
  fireEvent.click(row.getByRole("button", { name: "Add" }));
  expect(row.getByText("Give the reader a label and say who reads it.")).toBeTruthy();
  fireEvent.change(row.getByLabelText("Label"), { target: { value: "Sales Lead" } });
  fireEvent.change(row.getByLabelText("Who reads it"), { target: { value: "Someone who sells it." } });
  fireEvent.click(row.getByRole("button", { name: "Add" }));
  expect(await row.findByText("Sales Lead")).toBeTruthy();
  expect(staged().narrative_readers.sales_lead).toEqual({ label: "Sales Lead", reader: "Someone who sells it." });
  expect(Object.keys(staged().narrative_readers)).toEqual(["product", "developer", "sales_lead"]);

  // A label whose id is taken gets one of its own.
  fireEvent.click(row.getByRole("button", { name: "Add a reader" }));
  fireEvent.change(row.getByLabelText("Label"), { target: { value: "Product" } });
  fireEvent.change(row.getByLabelText("Who reads it"), { target: { value: "Another product reader." } });
  fireEvent.click(row.getByRole("button", { name: "Add" }));
  await waitFor(() => expect(staged().narrative_readers.product_2).toEqual({ label: "Product", reader: "Another product reader." }));
});

test("removing a reader stages the rest, and removing every one goes back to the default readers", async () => {
  show(<Staged start={{ narrative_readers: { exec: { label: "Executive", reader: "An executive." }, ops: { label: "Operations", reader: "Someone on call." } } }} />);
  const row = rowOf("narrative_readers");
  expect(row.queryByText("Product")).toBeNull();
  fireEvent.click(row.getByRole("button", { name: "Remove reader Executive" }));
  expect(staged().narrative_readers).toEqual({ ops: { label: "Operations", reader: "Someone on call." } });
  fireEvent.click(row.getByRole("button", { name: "Remove reader Operations" }));
  expect("narrative_readers" in staged()).toBe(false);
  expect(await row.findByText("The default readers")).toBeTruthy();
  expect(row.getByText("Product")).toBeTruthy();
});

test("Use the default removes the document's readers", async () => {
  show(<Staged start={{ narrative_readers: { exec: { label: "Executive", reader: "An executive." } } }} />);
  const row = rowOf("narrative_readers");
  fireEvent.click(row.getByRole("button", { name: "Use the default" }));
  expect("narrative_readers" in staged()).toBe(false);
  expect(await row.findByText("The default readers")).toBeTruthy();
});

test("a refused save's reason shows beside the size or the setting it names", () => {
  const reasons = (target: string) =>
    ({
      "max_usd_by_size.large": ["max_usd_by_size.large is $150.00, above $100.00, the most one task may spend"],
      default_task_usd: ["default_task_usd must be an amount above $0.00"],
      narrative_readers: ["narrative_readers must be an object of readers, each with a label and the text that says who reads it"],
    })[target] ?? [];
  show(<Staged reasons={reasons} />);
  expect(screen.getByText(/max_usd_by_size.large is \$150.00/)).toBeTruthy();
  expect(screen.getByText("default_task_usd must be an amount above $0.00")).toBeTruthy();
  expect(rowOf("narrative_readers").getByText(/narrative_readers must be an object of readers/)).toBeTruthy();
});

test("a reader sees every value and no control that changes one", () => {
  show(<AdvancedView staging={viewOnly({ ...DOCUMENT, merge_wait_minutes: 0, narrative_readers: { exec: { label: "Executive", reader: "An executive." } } })} served={SERVED} field="default_task_usd" />);
  expect(screen.getByText("Medium: $25.00 per task")).toBeTruthy();
  expect(screen.getByText("Executive")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /^Edit / })).toBeNull();
  expect(screen.queryByLabelText("Task spend limit with no size")).toBeNull();
  expect(screen.queryByRole("button", { name: "Use the default" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Add a reader" })).toBeNull();
  expect(screen.queryByRole("button", { name: /^Remove reader/ })).toBeNull();
  for (const control of screen.getAllByRole("switch")) expect((control as HTMLInputElement).disabled).toBe(true);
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

test("a choice is picked from the list the service serves, refused off it, and emptied back to the default", async () => {
  show(<Staged />);
  fireEvent.click(screen.getByRole("button", { name: "Edit Time zone" }));
  const input = screen.getByRole("combobox", { name: "Time zone" });
  fireEvent.focus(input);
  fireEvent.change(input, { target: { value: "Euro" } });
  expect(await screen.findByText("Europe/Berlin")).toBeTruthy();
  choose("Time zone", "Mars/Base");
  expect(await screen.findByText(/Muxxy has no time zone named Mars\/Base/)).toBeTruthy();
  expect("time_zone" in staged()).toBe(false);
  choose("Time zone", "europe/berlin");
  await waitFor(() => expect(staged().time_zone).toBe("Europe/Berlin"));

  fireEvent.click(screen.getByRole("button", { name: "Edit Time zone" }));
  choose("Time zone", "");
  await waitFor(() => expect("time_zone" in staged()).toBe(false));
});

test("a saved choice the list no longer holds is marked", () => {
  show(<Staged start={{ locale: "xx-NOPE" }} />);
  expect(rowOf("locale").getByText("Muxxy has no locale named xx-NOPE")).toBeTruthy();
});

test("a choice whose list the service did not send still takes a typed value", async () => {
  const { choices: _, ...unlisted } = SERVED.locale;
  show(<Staged served={{ ...SERVED, locale: unlisted }} />);
  fireEvent.click(screen.getByRole("button", { name: "Edit Number and date format" }));
  expect(screen.getByRole("combobox", { name: "Number and date format" }).getAttribute("placeholder")).toBe("Type its name");
  choose("Number and date format", "fr-FR");
  await waitFor(() => expect(staged().locale).toBe("fr-FR"));
  expect(CHOICES_UNLISTED).toMatch(/type the value exactly/);
});

test("a link to a choice opens its field", () => {
  show(<Staged field="locale" />);
  expect(screen.getByRole("combobox", { name: "Number and date format" })).toBeTruthy();
});

test("a choice with no default says what its empty field means, takes a value from its list, and names whose list it is", async () => {
  show(<Staged start={{}} />);
  const row = rowOf("autoscale_ceiling");
  expect(row.getByText("Automatic")).toBeTruthy();
  fireEvent.click(row.getByRole("button", { name: "Edit Most task sandboxes at once" }));
  choose("Most task sandboxes at once", "z9-huge-1");
  expect(await screen.findByText("Machine prices has no size named z9-huge-1: pick one from the list, or leave it empty for automatic")).toBeTruthy();
  choose("Most task sandboxes at once", "n2-highmem-32");
  await waitFor(() => expect(staged().autoscale_ceiling).toBe("n2-highmem-32"));
  // A service that does not serve what each size runs and costs leaves the machine type.
  expect(row.getByText("n2-highmem-32")).toBeTruthy();
});

test("a limit of auto-scaling reads as its task sandboxes and its cost per month, as on Scale and cost, and saves its machine type", async () => {
  const small = { machine_type: "e2-highmem-16", slots: 12, usd_per_month: 527.57 };
  const large = { machine_type: "n2-highmem-32", slots: 28, usd_per_month: 1529.39 };
  const limit = { ...SERVED.autoscale_ceiling, servers: [small, large], automatic: large };
  show(<Staged start={{}} served={{ ...SERVED, autoscale_ceiling: limit }} />);
  const row = rowOf("autoscale_ceiling");
  expect(row.getByText("Automatic (28, $1,529 per month)")).toBeTruthy();

  fireEvent.click(row.getByRole("button", { name: "Edit Most task sandboxes at once" }));
  fireEvent.focus(screen.getByRole("combobox", { name: "Most task sandboxes at once" }));
  expect((await screen.findAllByRole("option")).map((option) => option.textContent)).toEqual(["12, $528 per month (e2-highmem-16)", "28, $1,529 per month (n2-highmem-32)"]);
  choose("Most task sandboxes at once", "12, $528 per month (e2-highmem-16)");
  await waitFor(() => expect(staged()).toEqual({ autoscale_ceiling: "e2-highmem-16" }));
  expect(row.getByText("12, $528 per month")).toBeTruthy();
});

test("a saved limit that has left Machine prices is marked, and shows its machine type", () => {
  const servers = [{ machine_type: "e2-highmem-16", slots: 12, usd_per_month: 527.57 }];
  show(<Staged start={{ autoscale_ceiling: "n2-highmem-64" }} served={{ ...SERVED, autoscale_ceiling: { ...SERVED.autoscale_ceiling, servers, automatic: servers[0] } }} />);
  const row = rowOf("autoscale_ceiling");
  expect(row.getByText("n2-highmem-64")).toBeTruthy();
  expect(row.getByText("Machine prices has no size named n2-highmem-64")).toBeTruthy();
});
