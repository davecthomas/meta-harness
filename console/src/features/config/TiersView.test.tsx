import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import { reasonTarget } from "./staging";
import { TiersView } from "./TiersView";
import { theme } from "../../theme";

// Tiers are added, removed and put in order in the view itself, with no JSON to edit.

const ROUTER = {
  default_tier: "simple",
  tiers: [
    { name: "simple", thinking: "low", models: ["harness:pi-lean/claude:claude-haiku-5"] },
    { name: "standard", thinking: "medium", models: ["harness:pi-lean/claude:claude-sonnet-5"] },
    { name: "complex", thinking: "high", models: ["harness:pi-careful/claude:claude-opus-5"] },
  ],
};

function show(document: Record<string, any> = ROUTER, readOnly = false) {
  const staged: [unknown[], any][] = [];
  render(
    <MantineProvider theme={theme}>
      <TiersView
        staging={{ document, original: ROUTER, stage: (path, value) => staged.push([path, value]), reasons: () => [], readOnly }}
        profiles={["pi-lean", "pi-careful"]}
        models={["claude:claude-sonnet-5"]}
        classifiers={{ engines: [{ engine: "claude", models: ["claude-haiku-5"], allowDefault: false }], error: null }}
      />
    </MantineProvider>,
  );
  return staged;
}

const names = (value: any) => (value as { name: string }[]).map((t) => t.name);

test("a tier is added last with a name no other has, and is marked not saved", () => {
  const staged = show({ ...ROUTER, tiers: [...ROUTER.tiers, { name: "tier-4", models: [] }] });
  expect(screen.getByText(/tries a task on its tier's models in the order listed/)).toBeTruthy();
  expect(screen.getByTestId("tier-marks-tier-4").textContent).toContain("not saved");
  expect(screen.getByTestId("tier-marks-simple").textContent).not.toContain("not saved");

  fireEvent.click(screen.getByRole("button", { name: "Add a tier" }));
  const [path, value] = staged[0];
  expect(path).toEqual(["tiers"]);
  expect(names(value)).toEqual(["simple", "standard", "complex", "tier-4", "tier-5"]);
  expect(value.at(-1)).toEqual({ name: "tier-5", description: "", thinking: "medium", models: [] });
});

test("a tier moves earlier or later as one change, and the first and last cannot move past the ends", () => {
  const staged = show();
  expect((screen.getByRole("button", { name: "Move simple earlier" }) as HTMLButtonElement).disabled).toBe(true);
  expect((screen.getByRole("button", { name: "Move complex later" }) as HTMLButtonElement).disabled).toBe(true);

  fireEvent.click(screen.getByRole("button", { name: "Move complex earlier" }));
  fireEvent.click(screen.getByRole("button", { name: "Move simple later" }));
  expect(staged.map(([path, value]) => [path, names(value)])).toEqual([
    [["tiers"], ["simple", "complex", "standard"]],
    [["tiers"], ["standard", "simple", "complex"]],
  ]);
});

test("a tier is removed, but not the default one, and someone who only reads sees no controls", () => {
  const staged = show();
  expect((screen.getByRole("button", { name: "Remove simple" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Remove standard" }));
  expect(names(staged[0][1])).toEqual(["simple", "complex"]);
});

test("someone who only reads the configuration sees no way to change the tiers", () => {
  show(ROUTER, true);
  expect(screen.queryByRole("button", { name: "Add a tier" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Remove standard" })).toBeNull();
});

test("with no tier it says no task can be routed and what to do", () => {
  show({ tiers: [] });
  expect(screen.getByTestId("no-tiers").textContent).toContain("Add a tier, give it a model, and make it the default tier");
});

test("every classifier is one list numbered from the one tried first: the classifier's own model is 1", () => {
  const classifier = {
    engine: "openai-decisions",
    min_confidence: 0.7,
    fallbacks: [{ engine: "jev", model: "jev-latest" }, { engine: "claude", model: "claude-haiku-5-5" }],
  };
  show({ ...ROUTER, classifier });
  const rows = [0, 1, 2].map((i) => screen.getByTestId(`classifier-${i}`).textContent ?? "");
  expect(rows[0]).toMatch(/^1\..*openai-decisions/);
  expect(rows[1]).toMatch(/^2\..*jev/);
  expect(rows[2]).toMatch(/^3\..*claude/);
  // The first cannot move up, the last cannot move down.
  expect((screen.getByRole("button", { name: "Move classifier 1 up" }) as HTMLButtonElement).disabled).toBe(true);
  expect((screen.getByRole("button", { name: "Move classifier 3 down" }) as HTMLButtonElement).disabled).toBe(true);
});

test("moving a fallback to the top makes it the classifier, and the old one a fallback; its settings stay", () => {
  const classifier = { engine: "openai-decisions", min_confidence: 0.7, fallbacks: [{ engine: "jev", model: "jev-latest" }] };
  const staged = show({ ...ROUTER, classifier });

  fireEvent.click(screen.getByRole("button", { name: "Move classifier 2 up" }));

  expect(staged[0]).toEqual([["classifier"], { min_confidence: 0.7, engine: "jev", model: "jev-latest", fallbacks: [{ engine: "openai-decisions" }] }]);
});

test("a classifier is added last and one is removed; the only one left cannot be removed", () => {
  const classifier = { engine: "openai-decisions", fallbacks: [{ engine: "jev", model: "jev-latest" }] };
  const staged = show({ ...ROUTER, classifier });

  fireEvent.click(screen.getByRole("button", { name: "Add a classifier" }));
  expect(staged).toEqual([]);
  fireEvent.click(screen.getByRole("button", { name: "claude:claude-haiku-5" }));
  fireEvent.click(screen.getByRole("button", { name: "Remove classifier 1" }));

  expect(staged[0]).toEqual([["classifier"], { engine: "openai-decisions", fallbacks: [{ engine: "jev", model: "jev-latest" }, { engine: "claude", model: "claude-haiku-5" }] }]);
  // Removing the first makes the next one the classifier.
  expect(staged[1]).toEqual([["classifier"], { engine: "jev", model: "jev-latest" }]);
});

test("adding a coding model stages a complete profile and model pair only after selection", () => {
  const staged = show();
  fireEvent.click(screen.getByRole("button", { name: "Add a coding model to simple" }));
  expect(staged).toEqual([]);
  fireEvent.click(screen.getByRole("button", { name: "claude:claude-sonnet-5" }));
  expect(staged).toEqual([[["tiers", 0, "models"], ["harness:pi-lean/claude:claude-haiku-5", "harness:pi-lean/claude:claude-sonnet-5"]]]);
});

test("with one classifier, it cannot be removed, and someone who only reads sees no controls", () => {
  show({ ...ROUTER, classifier: { engine: "openai-decisions" } });
  expect((screen.getByRole("button", { name: "Remove classifier 1" }) as HTMLButtonElement).disabled).toBe(true);
  cleanup();
  show({ ...ROUTER, classifier: { engine: "openai-decisions", fallbacks: [{ engine: "jev", model: "jev-latest" }] } }, true);
  expect(screen.getByTestId("classifier-1")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Add a classifier" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Remove classifier 2" })).toBeNull();
});

test("a refusal about a tier or a classifier shows with its assignments", () => {
  const document = { ...ROUTER, classifier: { engine: "openai-decisions" } };
  const reasons = [
    "tier simple: claude:gone is not an allowed model.",
    "the classifiers use jev, which is not an allowed model.",
  ];
  const placed = (target: string) => reasons.filter((r) => reasonTarget("ai_models", { router: document, jobs: {} }, r) === target);
  render(
    <MantineProvider theme={theme}>
      <TiersView staging={{ document, original: document, stage: () => undefined, reasons: placed }} profiles={["pi-lean"]} models={["claude:claude-sonnet-5"]} />
    </MantineProvider>,
  );
  const tier = screen.getByTestId("tier-simple");
  expect(within(tier).getByText(reasons[0])).toBeTruthy();
  const classifiers = screen.getByTestId("classifier-models");
  expect(within(classifiers).getByText(reasons[1])).toBeTruthy();
});
