# Classifier fallbacks: Jev, then Claude Haiku

## Why

Before a task runs, a classifier model reads it and picks its tier, which decides the models that do the
work. Muxxy names one classifier: `openai-decisions`, on the engine's default model. When that call fails or
times out, every task goes to the default tier, `standard`. Nothing breaks, and tasks still run. Routing stops
working: a hard task runs on the standard tier's models until OpenAI answers again, and a person sees no sign
of it apart from `method: default` on each task's routing record.

Muxxy tries these in order, so routing keeps working through one provider's outage:

1. `openai-decisions`, as now.
2. Jev (`jev-latest`), from TypeSafe AI: a hosted classifier made for routing. It reads a request, answers a
   tier, and writes no text.
3. Claude Haiku 5.5 (`claude-haiku-5-5`).
4. The default tier, when none of them answers.

## Today

- The tiers configuration has one `classifier`: an engine, a model and a minimum confidence.
- The router library, ai-api-unified, takes one classifier (`AIRouterClassifierConfig`). With none reachable it
  uses `default_tier`.
- The library classifies through any engine with structured output, so `claude` with `claude-haiku-5-5`
  works as a classifier already.
- The library has no engine for Jev.

## What changes

1. **ai-api-unified: a `jev` engine.** A classifier engine that calls TypeSafe's API with the request and the
   tiers' descriptions, and reads back the tier and its confidence when Jev gives one. Its key is a provider
   key like the others, under the name TypeSafe's documentation gives it.
2. **ai-api-unified: fallbacks.** `AIRouterClassifierConfig` takes `fallbacks`, a list of `{engine, model}`
   tried in order when a classifier call fails, times out or answers with no tier. `AIRouteDecision` records
   which one answered. Without `fallbacks` the library behaves as now. Both changes go to the ai-api-unified
   session to make and publish, then Muxxy moves to that version.
3. **Muxxy configuration.** The tiers document's `classifier` takes `fallbacks`, the same list. The check at
   save refuses a fallback on the same provider as one before it, since one outage would stop both.
4. **Console.** Under "Classifier model" on the Router tiers page, a row for each fallback, in order, with the
   same engine and model pickers, a way to add and remove one, and an info note: "Tried in order when the one
   before cannot be reached."
5. **Record.** `task_routed` gains `classifier`, the model that picked the tier. Decisions by AI then names the
   fallback when one decided.

## What the owner decides first

- **Whether task text may go to TypeSafe.** Jev reads each task it classifies, so a task's title and
  description goes to a company Muxxy sends nothing to today. Muxxy calls it only while OpenAI cannot be
  reached, since it is second.
- **The key.** TypeSafe issues it, and it goes in Secret Manager with the other provider keys.

## Not in this

- A fallback for the minimum confidence: a classifier that answers but is unsure still sends the task one
  tier up, as now.

## Status

Built on 2026-11-29: ai-api-unified 3.33.0 and ai-api-unified-http 1.22.0 carry the fallbacks and the jev engine. Muxxy ships the order above, edits it on the Router tiers page, and records the deciding classifier.
