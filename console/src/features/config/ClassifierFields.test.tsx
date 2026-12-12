import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { TiersView } from "./TiersView";
import { useClassifierEngines, type ClassifierList } from "./ClassifierFields";
import { theme } from "../../theme";

// The router classifier's engine and model are picked from the list the router library offers.

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const ENGINES = [
  { engine: "claude", models: ["claude-haiku-5-5", "claude-sonnet-5-5"] },
  { engine: "openai-compatible", models: [] },
  { engine: "openai-decisions", models: ["gpt-6-luna"] },
  { engine: "none", models: [] },
];

function router(classifier: Record<string, unknown>) {
  const allowed = ENGINES.flatMap((e) => [e.engine, ...e.models.map((m) => `${e.engine}:${m}`)]);
  return { default_tier: "simple", classifier, allowed, tiers: [{ name: "simple", thinking: "low", models: ["harness:pi-lean/claude:claude-sonnet-5-5"], allowed: ["claude:claude-sonnet-5-5"] }] };
}

function Tiers({ document, list, staged }: { document: Record<string, any>; list?: ClassifierList; staged: [unknown[], any][] }) {
  const read = useClassifierEngines(list === undefined);
  return (
    <TiersView
      staging={{ document, original: document, stage: (path, value) => staged.push([path, value]), reasons: () => [] }}
      profiles={["pi-lean"]}
      models={["claude:claude-sonnet-5-5", "pi:tier-only"]}
      classifiers={list ?? read}
    />
  );
}

// list: the engines as given, or, when absent, read from GET /v1/config/classifiers.
function show(classifier: Record<string, unknown>, list?: ClassifierList) {
  const staged: [unknown[], any][] = [];
  render(
    <MantineProvider theme={theme}>
      <Tiers document={router(classifier)} list={list} staged={staged} />
    </MantineProvider>,
  );
  return staged;
}

function open(label: string) {
  fireEvent.click(screen.getByRole("button", { name: `Edit ${label}` }));
  return screen.getByRole("combobox", { name: label });
}

test("the engines are offered, the models follow the chosen engine, and a new engine drops a model it lacks", async () => {
  const staged = show({ engine: "claude", model: "claude-haiku-5-5" }, { engines: ENGINES, error: null });

  const model = open("Classifier model");
  expect(model.getAttribute("placeholder")).toBe("Pick a model");
  fireEvent.focus(model);
  fireEvent.change(model, { target: { value: "claude" } });
  expect(await screen.findByRole("option", { name: "claude-sonnet-5-5" })).toBeTruthy();
  expect(screen.queryByRole("option", { name: "gpt-6-luna" })).toBeNull();
  fireEvent.keyDown(model, { key: "Escape" });

  const engine = open("Classifier engine");
  expect(engine.getAttribute("placeholder")).toBe("Pick a classifier engine");
  fireEvent.focus(engine);
  fireEvent.change(engine, { target: { value: "openai" } });
  expect(await screen.findByRole("option", { name: "openai-decisions" })).toBeTruthy();
  fireEvent.change(engine, { target: { value: "OpenAI-Decisions" } });
  fireEvent.keyDown(engine, { key: "Enter" });
  await waitFor(() => expect(staged).toEqual([[["classifier"], { engine: "openai-decisions" }]]));
});

test("an empty engine and model keep meaning the defaults", () => {
  show({}, { engines: ENGINES, error: null });
  expect(screen.getByText("the default engine")).toBeTruthy();
  expect(screen.getByText("the engine's default")).toBeTruthy();
});

test("a name the list lacks is refused, and a saved one it lacks is marked", async () => {
  const staged = show({ engine: "claude", model: "gpt-6-luna" }, { engines: ENGINES, error: null });
  expect(screen.getByTestId("classifier-model-unknown").textContent).toBe("Engine claude has no model named gpt-6-luna");
  expect(screen.queryByTestId("classifier-engine-unknown")).toBeNull();

  const engine = open("Classifier engine");
  fireEvent.change(engine, { target: { value: "opnai-decisions" } });
  fireEvent.keyDown(engine, { key: "Enter" });
  expect(await screen.findByText(/The router has no classifier engine named opnai-decisions/)).toBeTruthy();

  const model = open("Classifier model");
  fireEvent.change(model, { target: { value: "claude-haiku-9" } });
  fireEvent.keyDown(model, { key: "Enter" });
  expect(await screen.findByText(/Engine claude has no model named claude-haiku-9/)).toBeTruthy();
  expect(staged).toEqual([]);
});

test("with the engine left at the library's default, a typed model is refused and a saved one is marked", async () => {
  const staged = show({ model: "gpt-6-lnua" }, { engines: ENGINES, error: null });
  expect(screen.getByTestId("classifier-model-unknown").textContent).toBe(
    "With no classifier engine picked, Muxxy cannot check gpt-6-lnua: pick the engine that offers it",
  );
  fireEvent.click(screen.getByRole("button", { name: "Edit Classifier model" }));
  const model = screen.getByRole("textbox", { name: "Classifier model" });
  fireEvent.change(model, { target: { value: "gpt-6-luna" } });
  fireEvent.keyDown(model, { key: "Enter" });
  expect(await screen.findByText(/Pick a classifier engine first/)).toBeTruthy();
  expect(staged).toEqual([]);
});

test("clearing the engine drops its model while the list is read", async () => {
  const staged = show({ engine: "claude", model: "claude-haiku-5-5", min_confidence: 0.5 }, { engines: ENGINES, error: null });
  const engine = open("Classifier engine");
  fireEvent.change(engine, { target: { value: "" } });
  fireEvent.keyDown(engine, { key: "Enter" });
  await waitFor(() => expect(staged).toEqual([[["classifier"], { min_confidence: 0.5 }]]));
});

test("an engine that lists no models takes a typed model", async () => {
  const staged = show({ engine: "openai-compatible" }, { engines: ENGINES, error: null });
  const model = open("Classifier model");
  expect(model.getAttribute("placeholder")).toBe("Type its name");
  fireEvent.change(model, { target: { value: " qwen3-32b " } });
  fireEvent.keyDown(model, { key: "Enter" });
  await waitFor(() => expect(staged).toEqual([[["classifier"], { engine: "openai-compatible", model: "qwen3-32b" }]]));
});

test("engine none drops the model and refuses a typed one", async () => {
  const staged = show({ engine: "claude", model: "claude-haiku-5-5" }, { engines: ENGINES, error: null });
  const engine = open("Classifier engine");
  fireEvent.change(engine, { target: { value: "none" } });
  fireEvent.keyDown(engine, { key: "Enter" });
  await waitFor(() => expect(staged).toEqual([[["classifier"], { engine: "none" }]]));
  cleanup();

  const after = show({ engine: "none" }, { engines: ENGINES, error: null });
  expect(screen.getByText("none: no classifier runs")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Edit Classifier model" }));
  const model = screen.getByRole("textbox", { name: "Classifier model" });
  fireEvent.change(model, { target: { value: "qwen3-32b" } });
  fireEvent.keyDown(model, { key: "Enter" });
  expect(await screen.findByText(/Engine none routes without a classifier, so it takes no model/)).toBeTruthy();
  expect(after).toEqual([]);
});

test("a saved model under engine none is marked", () => {
  show({ engine: "None", model: "claude-haiku-5-5" }, { engines: ENGINES, error: null });
  expect(screen.getByTestId("classifier-model-unknown").textContent).toBe("Engine None takes no model, so claude-haiku-5-5 is not used");
});

test("when the list cannot be read the field says why and still takes a typed name", async () => {
  vi.stubGlobal("fetch", (url: string) =>
    Promise.resolve(
      url === "/v1/config/classifiers"
        ? new Response(JSON.stringify({ detail: "Forbidden" }), { status: 403 })
        : new Response("{}", { status: 200 }),
    ),
  );
  const staged = show({});
  expect(await screen.findByText(/classifier engines could not be listed, so type each exactly: Forbidden/)).toBeTruthy();

  const engine = open("Classifier engine");
  expect(engine.getAttribute("placeholder")).toBe("Type its name");
  fireEvent.change(engine, { target: { value: "openai-decisions" } });
  fireEvent.keyDown(engine, { key: "Enter" });
  await waitFor(() => expect(staged).toEqual([[["classifier"], { engine: "openai-decisions" }]]));
});

// The options of the open list with this accessible name, by their values.
function offered(label: string): string[] {
  const input = screen.getAllByLabelText(label).find((el) => el.tagName === "INPUT")!;
  fireEvent.focus(input);
  const list = screen.getAllByLabelText(label).find((el) => el.getAttribute("role") === "listbox")!;
  return [...list.querySelectorAll("[role=option]")].map((o) => o.getAttribute("value") ?? "");
}

test("the classifiers row and a tier each have their own allowed list, offered only what fits", () => {
  const staged = show({ engine: "claude" }, { engines: ENGINES, error: null });
  // The classifiers row offers engines and engine:model entries, not a tier's models, and not engine none.
  const forClassifiers = offered("Allowed classifier models");
  expect(forClassifiers).toContain("openai-decisions:gpt-6-luna");
  expect(forClassifiers).toContain("claude");
  expect(forClassifiers).not.toContain("pi:tier-only");

  // The tier's list offers the models a harness run can use, and no classifier entry. The embedding models are
  // read by the AI models page, not by this view: AiModelsView.test.tsx shows a tier is offered none of them.
  const forTier = offered("Allowed models of simple");
  expect(forTier).toEqual(["claude:claude-sonnet-5-5", "pi:tier-only"]);
  const option = [...document.querySelectorAll("[role=option]")].find((o) => o.getAttribute("value") === "pi:tier-only")!;
  fireEvent.click(option);
  expect(staged.at(-1)).toEqual([["tiers", 0, "allowed"], ["claude:claude-sonnet-5-5", "pi:tier-only"]]);
});

test("a tier's model is picked from its own allowed list only, and the classifier from the classifiers' list", () => {
  const staged: [unknown[], any][] = [];
  const document_ = { ...router({ engine: "claude" }), allowed: ["claude"] };
  render(
    <MantineProvider theme={theme}>
      <Tiers document={document_} list={{ engines: ENGINES, error: null }} staged={staged} />
    </MantineProvider>,
  );
  // pi:tier-only is among the models a harness run can use, and the tier does not allow it.
  const model = open("Model 1 in simple");
  fireEvent.focus(model);
  const values = [...document.querySelectorAll(".mantine-Select-option")].map((o) => o.textContent);
  expect(values).toEqual(["claude:claude-sonnet-5-5"]);
  fireEvent.keyDown(model, { key: "Escape" });
  // Only the allowed engine is offered to the classifier.
  const engine = open("Classifier engine");
  fireEvent.focus(engine);
  fireEvent.change(engine, { target: { value: "c" } });
  const engines = [...document.querySelectorAll("[role=option]:not(.mantine-MultiSelect-option)")].map((o) => o.textContent);
  expect(engines).toContain("claude");
  expect(engines).not.toContain("openai-decisions");
});
