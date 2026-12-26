import { date, moneyAsSet } from "../../display";
import type { CatalogModel, ModelCatalog, ModelKind } from "./api";
import { jobName, splitCandidate } from "./staging";

export const TYPES: Record<ModelKind, string> = {
  completions: "Text", embedding: "Embeddings", speech: "Voice", classification: "Classifiers",
};
export const KINDS = Object.keys(TYPES) as ModelKind[];

const PROVIDERS = new Map([
  ["openai", "OpenAI"], ["anthropic", "Anthropic"], ["google", "Google"], ["voyage", "Voyage AI"],
  ["typesafe", "TypeSafe (Jev)"], ["bedrock", "Amazon Bedrock"], ["aws", "AWS"], ["xai", "xAI"],
  ["openai-compatible", "OpenAI-compatible"],
]);

export function providerName(id: string): string {
  return PROVIDERS.get(id) ?? id.charAt(0).toUpperCase() + id.slice(1);
}

// Use the Gateway's provider, not an engine prefix. Its "anthropic" classifier runs on Bedrock.
export function configured(catalog: ModelCatalog | null, provider: string): boolean {
  return catalog?.provider_setup?.[provider]?.configured === true;
}

export interface Entry {
  name: string;
  provider: string;
  engine: string;
  kinds: ModelKind[];
  selectable: boolean;
  listed?: CatalogModel;
}

// A saved name can outlive a gateway version. Only an engine that accepts arbitrary
// names can offer such a name for a new job, and only as a classifier.
export function entries(catalog: ModelCatalog | null, allowed: string[]): Entry[] {
  if (!catalog) return allowed.map((name) => ({
    name, engine: name.split(":")[0], provider: "Saved and draft models", kinds: [], selectable: false,
  }));
  const selected = new Set(allowed);
  const rows = new Map<string, Entry>();
  for (const listed of catalog.models) {
    const { name, engine, provider, hidden } = listed;
    const kinds = KINDS.filter((kind) => listed.kinds.includes(kind));
    const selectable = listed.selectable && kinds.length > 0;
    if (engine !== "none" && (selected.has(name) || (selectable && !hidden))) {
      rows.set(name, { name, engine, provider, kinds, selectable: selectable && configured(catalog, provider), listed });
    }
  }
  for (const name of allowed) {
    if (rows.has(name)) continue;
    const engine = name.split(":")[0];
    const known = catalog.engines.find((e) => e.engine === engine);
    const typed = known?.lists_models === false && name.length > engine.length + 1;
    const provider = known?.provider ?? catalog.models.find((m) => m.engine === engine)?.provider ?? "Unlisted";
    rows.set(name, { name, engine, provider, kinds: typed ? ["classification"] : [], selectable: typed && configured(catalog, provider) });
  }
  return [...rows.values()];
}

export function choices(selected: Entry[], kind: ModelKind): string[] {
  return selected.filter((row) => row.selectable && row.kinds.includes(kind)).map((row) => row.name);
}

export function hasCodingLimit({ listed }: Entry): boolean {
  return listed?.coding_output_limit != null && listed.coding_output_limit > 0;
}

// Count each multi-purpose model once for every kind it serves. A kind that already
// has no usable model (for example, after a retirement) does not block other edits.
export function lostKinds(selected: Entry[], removed: Set<string>): ModelKind[] {
  return KINDS.filter((kind) => {
    const names = choices(selected, kind);
    return names.length && names.every((name) => removed.has(name));
  });
}

export function uses(document: Record<string, any>): Map<string, string[]> {
  const result = new Map<string, string[]>();
  function add(name: string, label: string) {
    if (!name) return;
    const labels = result.get(name) ?? [];
    if (!labels.includes(label)) labels.push(label);
    result.set(name, labels);
  }
  for (const [key, job] of Object.entries<{ models?: string[] }>(document.jobs ?? {})) {
    for (const name of job.models ?? []) add(name, jobName(key));
  }
  for (const tier of document.router?.tiers ?? []) {
    for (const candidate of tier.models ?? []) add(splitCandidate(candidate).model, `tier ${tier.name}`);
  }
  const first = document.router?.classifier ?? {};
  for (const item of [first, ...(Array.isArray(first.fallbacks) ? first.fallbacks : [])]) {
    if (item?.engine) add(item.model ? `${item.engine}:${item.model}` : item.engine, "the classifiers");
  }
  return result;
}

export function rate(model: CatalogModel | undefined, key: "input_per_1m" | "output_per_1m"): string | null {
  if (!model || (key === "output_per_1m" && model.kinds.includes("embedding"))) return null;
  return model[key] ?? null;
}

export function price(model: CatalogModel, withUnit = false): string {
  const input = rate(model, "input_per_1m");
  const output = rate(model, "output_per_1m");
  if (input === null && output === null) return "No price listed";
  const incoming = input === null ? "Input price unknown" : `${moneyAsSet(input, 2)} in`;
  const outgoing = output === null ? "output price unknown" : `${moneyAsSet(output, 2)} out`;
  const rates = model.kinds.includes("embedding") ? incoming : `${incoming}, ${outgoing}`;
  if (!withUnit) return rates;
  return `${rates} / ${model.kinds.includes("speech") ? "1M audio tokens" : "1M tokens"}`;
}

export function modelLabelWithPrice(model: CatalogModel): string {
  const name = model.model || (model.default_model ? `${model.default_model} (default)` : model.name);
  return `${providerName(model.provider)} · ${name} · ${price(model, true)}`;
}

export function stops(model: CatalogModel): string {
  if (model.standing === "retired") return "No longer works";
  if (!model.sunset_date) return "No date given";
  const day = date(model.sunset_date);
  return model.standing === "overdue" ? `Was due ${day}` : day;
}

export function deprecation(model: CatalogModel | undefined, catalog: ModelCatalog | null): string {
  if (model?.default_model) {
    const current = `${model.engine}:${model.default_model}`;
    model = catalog?.models.find((m) => m.name === current);
  }
  if (model?.standing === "overdue") return `Deprecated. ${stops(model)}`;
  if (model?.standing !== "deprecated") return "";
  return model.sunset_date ? `Deprecated, stops working ${stops(model)}` : "Deprecated. No end date given.";
}
