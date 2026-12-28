import { moneyShort } from "../../display";
import { AUTONOMY, type Autonomy } from "../goals/autonomy";

// How a question's inputs, as the planner sent them, read in the panel.

// Every input of a question as the planner sent it, for the panel: a name people read and the lines of its value.
// The goal and the task are left out, since the question's `about` names them.
export type Input = [name: string, lines: string[]];

const NAMED: Record<string, string> = { amount: "Amount", max_usd: "Budget", words: "Words", autonomy: "Level", level: "Level", repos: "Repos", spec: "Spec" };
const readable = (key: string): string => {
  const words = key.replace(/_/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
};

// Where a new goal's spec comes from: its file and repo, or its issue.
function specLines(spec: Record<string, unknown>): string[] {
  const text = (value: unknown) => (typeof value === "string" && value ? value : "");
  const path = text(spec.path);
  const ref = text(spec.ref);
  if (path) return [text(spec.repo) ? `File ${path} in ${text(spec.repo)}` : `File ${path}`];
  if (ref) return [`Issue ${ref}`];
  return text(spec.source) ? [`Source ${text(spec.source)}`] : [];
}

function linesOf(key: string, value: unknown): string[] {
  if (key === "spec" && value && typeof value === "object" && !Array.isArray(value)) return specLines(value as Record<string, unknown>);
  if ((key === "autonomy" || key === "level") && typeof value === "string") return [value in AUTONOMY ? AUTONOMY[value as Autonomy].label : value];
  if (typeof value === "number") return [key === "amount" || key === "max_usd" ? moneyShort(value) : String(value)];
  if (typeof value === "boolean") return [value ? "Yes" : "No"];
  if (typeof value === "string") return value ? [value] : [];
  if (Array.isArray(value)) return value.filter((item): item is string | number => typeof item === "string" || typeof item === "number").map(String);
  return [];
}

// The inputs a question holds, in the order the planner sent them. One with no value to show is left out.
export function inputsOf(given: Record<string, unknown>): Input[] {
  const inputs: Input[] = [];
  // The model names a spec with dotted keys (spec.path, spec.repo, spec.ref): they read as one row, where the first sits.
  const spec: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(given)) if (key.startsWith("spec.")) spec[key.slice(5)] = value;
  let specShown = false;
  for (const [key, value] of Object.entries(given)) {
    if (key === "goal" || key === "task") continue;
    if (key.startsWith("spec.")) {
      if (specShown) continue;
      specShown = true;
      const lines = specLines(spec);
      if (lines.length) inputs.push(["Spec", lines]);
      continue;
    }
    const lines = linesOf(key, value);
    if (lines.length) inputs.push([NAMED[key] ?? readable(key), lines]);
  }
  return inputs;
}
