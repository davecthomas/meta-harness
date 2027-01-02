import { useCallback, useState } from "react";
import { api } from "../../api";
import { NotSent, useAction } from "../../action";
import { errorText } from "../../components/ReadFailed";
import { fresh, readNow, useData } from "../../data";
import { modelName } from "../../display";
import type { AiModelsState, ModelPlace } from "./api";
import { describeChanges, setIn } from "./staging";

// The AI models page draws the state the service gives for a version, saved or draft (config/ai_models.py `state`),
// and sends its edits as a draft. It keeps no rule of its own: what may go in a place, what stops a save and what a
// warning's fix does all come with the state.

type Doc = Record<string, any>;

// How a place's id starts (config/ai_models.py `Place.at`): a tier's is tier:<name> and a job's job:<key>. The
// classifiers' is `classifier`.
const TIER = "tier:";
const JOB = "job:";
export const isTier = (place: { at: string }): boolean => place.at.startsWith(TIER);

// The classifier section with these models in the order tried: the first as its own engine and model, the rest as
// its fallbacks. Its own settings, such as the confidence it needs, stay with it whichever model is first, and a
// fallback that stays a fallback keeps its own. With no model it names the engine `none`, which routes with no
// classifier.
function withClassifiers(classifier: Doc, names: string[]): Doc {
  const { engine: _engine, model: _model, fallbacks, ...kept } = classifier;
  const named = (entry: Doc) => (entry.model ? `${entry.engine}:${entry.model}` : entry.engine);
  const entries = names.map((name) => {
    const was = (Array.isArray(fallbacks) ? fallbacks : []).find((entry: Doc) => named(entry) === name);
    if (was) return was;
    const [engine, ...model] = name.split(":");
    return model.length ? { engine, model: model.join(":") } : { engine };
  });
  const [first, ...rest] = entries;
  if (!first) return { ...kept, engine: "none" };
  return { ...kept, engine: first.engine, ...(first.model ? { model: first.model } : {}), ...(rest.length ? { fallbacks: rest } : {}) };
}

// A tier as the draft route takes it: its one profile, and its models alone. The service writes the saved pairs.
function withTier(document: Doc, place: ModelPlace, changed: { models?: string[]; profile?: string }): Doc {
  const tiers: Doc[] = document.router?.tiers ?? [];
  const index = tiers.findIndex((tier) => `${TIER}${tier?.name}` === place.at);
  if (index < 0) return document;
  const { profile: _profile, ...tier } = tiers[index];
  const profile = changed.profile ?? place.profile;
  return setIn(document, ["router", "tiers", index], { ...tier, ...(profile ? { profile } : {}), models: changed.models ?? place.models });
}

// The document with a place's models changed, in the order tried.
export function withModels(document: Doc, place: ModelPlace, models: string[]): Doc {
  if (place.at.startsWith(JOB)) return setIn(document, ["jobs", place.at.slice(JOB.length), "models"], models);
  if (isTier(place)) return withTier(document, place, { models });
  return setIn(document, ["router", "classifier"], withClassifiers(document.router?.classifier ?? {}, models));
}

// The document with the harness profile of a tier or a sandbox job changed.
export function withProfile(document: Doc, place: ModelPlace, profile: string): Doc {
  if (place.at.startsWith(JOB)) return setIn(document, ["jobs", place.at.slice(JOB.length), "profile"], profile);
  return withTier(document, place, { profile });
}

// A document's settings that no place shows: what is left once the models, which the places say, are taken out.
function settings(document: Doc): Doc {
  const { allowed: _allowed, jobs: _jobs, router, ...rest } = document;
  if (typeof router !== "object" || router === null) return rest;
  const { engine: _engine, model: _model, fallbacks: _fallbacks, ...classifier } = router.classifier ?? {};
  const tiers = Array.isArray(router.tiers) ? router.tiers.map(({ models: _models, profile: _profile, ...tier }: Doc) => tier) : router.tiers;
  return { ...rest, router: { ...router, classifier, tiers } };
}

// The names of a document's tiers, in their order.
const tierNames = (document: Doc): string[] => (Array.isArray(document.router?.tiers) ? document.router.tiers.map((tier: Doc) => String(tier?.name)) : []);

// Each change a draft makes to the saved version, in words, one line for each: a place's models and its tools and
// limits from the two states, and every other setting from the two documents. A renamed tier is the one place each
// state has that the other lacks. The same tiers in another order are one change, and their settings are then
// compared tier by tier.
export function draftChanges(saved: AiModelsState, draft: AiModelsState, before: Doc, after: Doc): string[] {
  const was = tierNames(before);
  const now = tierNames(after);
  const moved = was.join("\n") !== now.join("\n") && [...was].sort().join("\n") === [...now].sort().join("\n");
  const ordered = moved ? { ...after, router: { ...after.router, tiers: was.map((name) => after.router.tiers.find((tier: Doc) => String(tier?.name) === name)) } } : after;
  const gone = saved.places.filter((place) => !draft.places.some((now) => now.at === place.at));
  const come = draft.places.filter((place) => !saved.places.some((was) => was.at === place.at));
  const lines: string[] = [];
  for (const place of draft.places) {
    const was = saved.places.find((found) => found.at === place.at) ?? (gone.length === 1 && come.length === 1 && come[0] === place ? gone[0] : undefined);
    const had = was?.models ?? [];
    const added = place.models.filter((model) => !had.includes(model)).map(modelName);
    const removed = had.filter((model) => !place.models.includes(model)).map(modelName);
    const parts = [added.length ? `added ${added.join(", ")}` : "", removed.length ? `removed ${removed.join(", ")}` : ""].filter(Boolean);
    if (parts.length) lines.push(`${place.name}: ${parts.join("; ")}`);
    else if (had.join() !== place.models.join()) lines.push(`${place.name}: changed the order`);
    if (was && place.profile && place.profile !== was.profile) lines.push(`${place.name}: Tools and limits changed to ${place.profile}`);
  }
  return [...lines, ...(moved ? ["Tiers: changed the order"] : []), ...describeChanges(settings(before), settings(ordered))];
}

// What the AI models page draws, and how it changes its draft.
export interface ModelsDraft {
  // The state of the draft, or of the saved version while nothing is staged.
  state: AiModelsState;
  // The saved version's state, which a change is marked against.
  saved: AiModelsState;
  // The draft as a save would store it, or the saved version's document while nothing is staged.
  document: Doc;
  original: Doc;
  // Whether the page holds unsaved changes.
  staged: boolean;
  // Each change the draft makes, in words. Empty while nothing is staged.
  changes: string[];
  // Whether a change is being checked. A button that changes the draft waits until it is, since the next change
  // is made to the draft this one leaves.
  busy: boolean;
  // Whether the draft's state is being read again.
  checking: boolean;
  // Stages a document as the draft once the service has checked it, with the swaps to apply to it first. A draft that
  // changes nothing leaves nothing staged. One that could not be checked stages nothing and throws why, for the
  // control that asked to show.
  change: (next: Doc, swap?: Record<string, string>) => Promise<void>;
  // Reads the draft's state again, as opening the review does.
  check: () => void;
  // The place whose menu the page opens for the person, by its id, as a warning's button asks. null once the menu
  // has closed.
  picking: string | null;
  pick: (at: string | null) => void;
  readOnly: boolean;
}

const STILL_HERE = "Nothing changed on the page. Try again.";

// The page's draft: `staged` is the document it holds, or null while nothing is staged. The store holds each draft's
// state (api.aiModelsDraft), so the page keeps no copy, and it is read again when the configuration changes.
export function useModelsDraft(on: boolean, original: Doc, staged: Doc | null, stage: (next: Doc | null) => void, readOnly: boolean): ModelsDraft | null {
  const saved = useData(on ? api.aiModels() : null).data?.state ?? null;
  const read = useData(on && staged ? api.aiModelsDraft(staged) : null, { keep: true });
  // One change at a time, whichever control asks: each is made to the draft the last one left.
  const { busy, outcome } = useAction();
  const shown = staged ? read.data : null;
  const [picking, pick] = useState<string | null>(null);
  const change = useCallback(async (next: Doc, swap?: Record<string, string>) => {
    const why = await outcome(async () => {
      try {
        // The draft is staged only once its state is in the store, so the page never draws one draft with the
        // state of another.
        const checked = swap ? (await fresh(api.aiModelsDraft(next, swap))).document : next;
        const { state, document } = await fresh(api.aiModelsDraft(checked));
        stage(saved && !draftChanges(saved, state, original, document).length ? null : checked);
      } catch (err) {
        throw new NotSent(errorText(err), STILL_HERE);
      }
    });
    if (why) throw new NotSent(why.said, why.next);
  }, [outcome, stage, saved, original]);
  const state = shown?.state ?? saved;
  if (!on || !state || !saved) return null;
  const document = shown?.document ?? original;
  return {
    state,
    saved,
    document,
    original,
    staged: !!staged,
    changes: shown ? draftChanges(saved, shown.state, original, shown.document) : [],
    busy: busy || (!!staged && !shown),
    checking: !!staged && (read.loading || read.refreshing),
    change,
    check: () => void (staged && readNow(api.aiModelsDraft(staged))),
    picking,
    pick,
    readOnly,
  };
}
