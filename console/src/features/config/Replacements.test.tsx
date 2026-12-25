import { MantineProvider } from "@mantine/core";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import type { CatalogModel, ModelReplacement } from "./api";
import { Replacements } from "./Replacements";

const NEXT: CatalogModel = {
  name: "a:next", provider: "A", engine: "a", model: "next", kinds: ["completions"],
  coding_output_limit: null,
  standing: "active", selectable: true, hidden: false, input_per_1m: "4", output_per_1m: "20", sunset_date: null, replacement: null,
};
const OLD: CatalogModel = {
  ...NEXT, model: "old", name: "a:old", standing: "overdue", sunset_date: "2026-12-01", input_per_1m: "3", replacement: NEXT.name,
};
const UNUSED: CatalogModel = { ...OLD, model: "oldest", name: "a:oldest", standing: "retired", selectable: false, replacement: "off:disabled" };
const ROWS: ModelReplacement[] = [
  { model: UNUSED, used_by: [], choices: [] },
  { model: OLD, used_by: ["Agent Chat", "Plan a goal"], choices: [NEXT, { ...NEXT, name: "a:unpriced", selectable: false }, OLD, UNUSED] },
  { model: { ...OLD, name: "a:embed", standing: "deprecated", kinds: ["embedding"], sunset_date: null }, used_by: ["Find similar goals"],
    choices: [{ ...NEXT, name: "a:search", kinds: ["embedding"] }] },
];

afterEach(() => vi.unstubAllGlobals());

function show(readOnly = false, reasons: string[] = []) {
  const send = vi.fn(async () => new Response(JSON.stringify(reasons.length ? { detail: { reasons } } : { version: 2 }), {
    status: reasons.length ? 422 : 200, headers: { "Content-Type": "application/json" },
  }));
  vi.stubGlobal("fetch", send);
  render(<MantineProvider theme={theme}><Replacements rows={ROWS} allowed={["a:old", "a:oldest", "a:embed", "a:search"]} readOnly={readOnly} /></MantineProvider>);
  return send;
}

test("reading a replacement's details does not pick it, and the choice can still be cleared", () => {
  const old = { ...OLD, description: "Older model.", description_url: "javascript:alert(1)" };
  const next = { ...NEXT, description_url: "https://example.org/new" };
  render(<MantineProvider theme={theme}>
    <Replacements rows={[{ model: old, choices: [next], used_by: ["Plan a goal"] }]} allowed={[OLD.name]} />
  </MantineProvider>);
  expect(screen.getByText("Older model.")).toBeTruthy();
  expect(screen.queryByLabelText("More about a:old")).toBeNull();
  const save = screen.getByRole("button", { name: "Replace models" }) as HTMLButtonElement;
  const trigger = screen.getByRole("button", { name: "Replace a:old" });
  fireEvent.click(trigger);
  fireEvent.click(screen.getByLabelText("More about a:next"));
  expect(screen.getByRole("link").getAttribute("href")).toBe("https://example.org/new");
  expect(save.disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: /^A · next .*Suggested · Adds to allowed models/ }));
  expect(save.disabled).toBe(false);
  fireEvent.click(trigger);
  fireEvent.click(screen.getByRole("button", { name: "Pick a model" }));
  expect(save.disabled).toBe(true);
});

test("suggestions stay blank, clearing disables the save, and only the chosen row is sent", async () => {
  const send = show();
  const pick = screen.getByLabelText("Replace a:old") as HTMLSelectElement;
  const save = screen.getByRole("button", { name: "Replace models" }) as HTMLButtonElement;
  expect([...pick.options].map((o) => o.text)).toEqual(["Pick a model", "A · next · $4.00 in, $20.00 out / 1M tokens · Suggested · Adds to allowed models"]);
  expect(pick.value).toBe("");
  expect(save.disabled).toBe(true);
  expect(screen.getByText("Was due Dec 1, 2026")).toBeTruthy();
  expect(screen.getByText("No longer works")).toBeTruthy();
  expect(screen.getByText("No date given")).toBeTruthy();
  expect(screen.getByText(/No active model fits/)).toBeTruthy();
  expect(screen.queryByText(/off:disabled/)).toBeNull();
  fireEvent.change(pick, { target: { value: NEXT.name } });
  expect(save.disabled).toBe(false);
  expect(screen.getByText("→ $4.00 in, $20.00 out")).toBeTruthy();
  expect(screen.getByText(/Everyone who uses Agent Chat/)).toBeTruthy();
  fireEvent.change(pick, { target: { value: "" } });
  expect(save.disabled).toBe(true);
  fireEvent.change(pick, { target: { value: NEXT.name } });
  fireEvent.click(save);
  await waitFor(() => expect(send).toHaveBeenCalledExactlyOnceWith("/v1/config/ai-models/replace", expect.objectContaining({
    method: "POST", body: JSON.stringify({ replacements: { "a:old": "a:next" } }),
  })));
  await waitFor(() => expect(pick.value).toBe(""));
});

test("an unused removal is explicit, and the embedding warning and input-only prices precede the save", async () => {
  const send = show();
  const remove = screen.getByRole("option", { name: "Remove from allowed" }) as HTMLOptionElement;
  const unused = screen.getByLabelText("Replace a:oldest");
  expect(unused.contains(remove)).toBe(true);
  fireEvent.change(unused, { target: { value: remove.value } });
  fireEvent.change(screen.getByLabelText("Replace a:embed"), { target: { value: "a:search" } });
  expect(screen.getByText("$3.00 in")).toBeTruthy();
  expect(screen.getByText("→ $4.00 in")).toBeTruthy();
  expect(screen.getByText(/next search rebuilds embeddings.*similarity cut-off/)).toBeTruthy();
  expect(send).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Replace models" }));
  await waitFor(() => expect(send).toHaveBeenCalledExactlyOnceWith("/v1/config/ai-models/replace", expect.objectContaining({
    body: JSON.stringify({ replacements: { "a:oldest": null, "a:embed": "a:search" } }),
  })));
});

test("a refusal stays beside the exact old model and keeps the picks", async () => {
  const reason = "a:oldest: a job now uses it.";
  show(false, [reason, "a:old: the provider is off."]);
  const pick = screen.getByLabelText("Replace a:old") as HTMLSelectElement;
  fireEvent.change(pick, { target: { value: NEXT.name } });
  fireEvent.change(screen.getByLabelText("Replace a:oldest"), { target: { value: "remove-from-allowed" } });
  fireEvent.click(screen.getByRole("button", { name: "Replace models" }));
  expect(await within(screen.getByRole("group", { name: "a:oldest" })).findByText(reason)).toBeTruthy();
  expect(within(screen.getByRole("group", { name: "a:old" })).getByText(/provider is off/)).toBeTruthy();
  expect(screen.getAllByText(reason)).toHaveLength(1);
  expect(pick.value).toBe(NEXT.name);
});

test("opening help never selects or clears a replacement", async () => {
  const send = show();
  const pick = screen.getByLabelText("Replace a:old") as HTMLSelectElement;
  fireEvent.click(screen.getByLabelText("What's this for? Replace a:old"));
  fireEvent.click(await screen.findByLabelText("Close help"));
  expect(pick.value).toBe("");
  fireEvent.change(pick, { target: { value: NEXT.name } });
  fireEvent.click(screen.getByLabelText("What's this for? Price per 1M tokens"));
  fireEvent.click(await screen.findByLabelText("Close help"));
  expect(pick.value).toBe(NEXT.name);
  expect(send).not.toHaveBeenCalled();
});

test("help explains why a replacement must fit the coding tier even when another job uses it", async () => {
  const row = { model: OLD, used_by: ["Plan a goal", "the standard tier"], choices: [{ ...NEXT, coding_output_limit: 8192 }] };
  render(<MantineProvider theme={theme}><Replacements rows={[row]} allowed={[OLD.name]} /></MantineProvider>);
  fireEvent.click(screen.getByLabelText("What's this for? Replace a:old"));
  const help = await screen.findByRole("dialog");
  expect(help.textContent).toContain("its replacement needs a verified output limit");
  expect(help.textContent).toContain("Plan a goal, the standard tier");
});

test.each(["Models to replace", "Replace a:old", "Price per 1M tokens", "Replace models"])("read-only: %s has help but no replacement controls", async (about) => {
  show(true);
  expect(screen.getByText("Agent Chat, Plan a goal")).toBeTruthy();
  expect(screen.queryByRole("combobox")).toBeNull();
  expect(screen.queryByRole("button", { name: "Replace models" })).toBeNull();
  fireEvent.click(screen.getByLabelText(`What's this for? ${about}`));
  expect(await screen.findByRole("dialog", { name: about })).toBeTruthy();
});
